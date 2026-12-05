"""Read-only diagnostics for synchronization, research and forecast performance."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import statistics
import time

from ghost_tesla_ai import thermal_outcomes, thermal_trajectory
from ghost_tesla_ai.tessie_reconcile import GAP, KEY

DATA = Path('/var/lib/ghost-tesla-ai')
LAB = Path('/var/lib/ghost-research-lab-pi')
BOOTSTRAP_SEED = 20261202
BOOTSTRAP_REPLICATES = 2048


def readonly(path):
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def scores(rows, keys):
    return {key: thermal_outcomes.metrics(rows, key) for key in keys} if rows else {}


def paired_day_delta(rows):
    """Estimate the served-minus-persistence MAE difference across whole days."""
    days = defaultdict(list)
    for row in rows:
        predictions = json.loads(row['predictions'])
        actual = row['actual_f']
        days[int(row['issued_at'] // 86400)].append(
            abs(actual - predictions['served'][1]) - abs(actual - predictions['persistence'][1]))
    values = [statistics.mean(days[day]) for day in sorted(days)]
    result = {'days': len(values), 'mean_difference_f': statistics.mean(values) if values else None,
              'bootstrap_95pct_f': None}
    if len(values) >= 7:
        rng = random.Random(BOOTSTRAP_SEED)
        samples = sorted(statistics.mean(rng.choices(values, k=len(values)))
                         for _ in range(BOOTSTRAP_REPLICATES))
        result.update(bootstrap_95pct_f=[samples[int(.025 * len(samples))],
                                         samples[int(.975 * len(samples))]],
                      replicates=BOOTSTRAP_REPLICATES, seed=BOOTSTRAP_SEED)
    return result


def prospective(ledger, since):
    exclusions = Counter()
    groups = defaultdict(list)
    states = Counter()
    with readonly(ledger) as db:
        for row in db.execute("SELECT * FROM thermal_issues WHERE issued_at>=? ORDER BY issued_at,id", (since,)):
            states[row['status']] += 1
            if row['status'] == 'EXCLUDED':
                exclusions[row['reason']] += 1
            if row['status'] == 'SCORED' and row['actual_f'] is not None:
                groups[row['scenario'], row['label'], row['served_model']].append(row)
    comparisons = []
    for (scope, horizon, generation), rows in sorted(groups.items()):
        paired = [row for row in rows if {'served', 'persistence'} <= json.loads(row['predictions']).keys()]
        independent = list(thermal_outcomes.independent(paired))
        below = [row for row in independent if row['band'] in ('below_20f', '20_to_32f')]
        bands = {
            'below_freezing': scores(below, ('served', 'persistence')),
            'above_freezing': scores([r for r in independent if r['band'] == 'above_freezing'],
                                     ('served', 'persistence')),
        }
        comparisons.append({'scenario': scope, 'horizon': horizon, 'generation': generation,
                            'scored_rows': len(rows), 'paired_day_delta': paired_day_delta(independent),
                            'paired_independent': scores(independent, ('served', 'persistence')),
                            'by_initial_outlook_band': bands})
    return {'since': since, 'statuses': dict(states), 'excluded_by_reason': dict(exclusions),
            'comparisons': comparisons}


def synchronization(path):
    with readonly(path) as db:
        row = db.execute('SELECT value FROM system_state WHERE key=?', (KEY,)).fetchone()
        state = json.loads(row[0]) if row else {}
        state.pop('vehicle', None)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='tessie_history_reconciled'").fetchone():
            row = db.execute("""SELECT count(*), min(measured_at), max(measured_at), max(retrieved_at)
                                FROM tessie_history_reconciled""").fetchone()
            state['archive'] = dict(zip(('observations', 'first_measured_at', 'last_measured_at',
                                         'last_retrieved_at'), row))
        return state


def gap_coverage(path, since):
    """Measure remaining gaps with eligible archive temperatures between live anchors."""
    with readonly(path) as db:
        live_car = db.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api'
                                ORDER BY ts DESC,id DESC LIMIT 1""").fetchone()
        if live_car is None:
            return {}
        car = live_car[0]
        stamps = [row[0] for row in db.execute(
            """SELECT DISTINCT ts FROM telemetry WHERE car_id=? AND source='tessie_api'
            AND ts>=? AND battery_temp_c IS NOT NULL ORDER BY ts""", (car, since))]
        archive_exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='tessie_history_reconciled'").fetchone()
        history = set()
        originals, remaining = [], []
        improved = 0
        for left, right in zip(stamps, stamps[1:]):
            if right - left <= GAP:
                continue
            # These are unique measurement times inside a genuine live gap.
            # Near-time samples outside the gap have no weight in this audit.
            points = {row[0] for row in db.execute(
                """SELECT ts FROM telemetry WHERE car_id=? AND source='tessie_history'
                AND ts>? AND ts<? AND battery_temp_c IS NOT NULL""", (car, left + 1, right - 1))}
            if archive_exists:
                points.update(row[0] for row in db.execute(
                    """SELECT measured_at FROM tessie_history_reconciled WHERE car_id=?
                    AND measured_at>? AND measured_at<?
                    AND json_extract(observation,'$.battery_temp_c') IS NOT NULL""", (car, left + 1, right - 1)))
            history.update(points)
            improved += bool(points)
            ordered = [left, *sorted(points), right]
            originals.append(right - left)
            remaining.append(max(b-a for a, b in zip(ordered, ordered[1:])))
        return {'live_gaps': len(originals), 'gaps_with_archived_observations': improved,
                'unique_archive_measurement_times': len(history),
                'gaps_with_all_subintervals_within_policy': sum(x <= thermal_trajectory.MAX_GAP for x in remaining),
                'mean_original_gap_minutes': statistics.mean(originals)/60 if originals else None,
                'mean_largest_remaining_gap_minutes': statistics.mean(remaining)/60 if remaining else None}


def recheck_exclusions(path, ledger, since):
    """Re-evaluate immutable issues with the current resolver and unchanged gates."""
    evidence_reasons = ('missing issue anchor or target telemetry',
                        'missing post-target charging-state telemetry',
                        'unverified interval due to telemetry gap or duplicate',
                        'missing verified measured temperature or vehicle timestamp',
                        'missing telemetry at minimum-window boundary')
    remaining = Counter()
    reconsidered = []
    checked = 0
    with readonly(path) as live, readonly(ledger) as forecasts:
        for row in forecasts.execute("""SELECT * FROM thermal_issues WHERE status='EXCLUDED'
                                     AND issued_at>=? ORDER BY id""", (since,)):
            if row['reason'] not in evidence_reasons or 'served' not in json.loads(row['predictions']):
                continue
            checked += 1
            anchor = json.loads(row['telemetry']).get('id')
            if live.execute("""SELECT 1 FROM telemetry WHERE id=? AND car_id=?
                            AND ts=? AND source='tessie_api'""",
                            (anchor, row['car'], row['observed_at'])).fetchone() is None:
                remaining['original live anchor unavailable'] += 1
                continue
            actual, observed, reason = thermal_outcomes.outcome(live, row)
            if actual is None:
                remaining[reason] += 1
                continue
            reconsidered.append({'issue_id': row['id'], 'issued_at': row['issued_at'],
                                 'generation': row['served_model'], 'original_reason': row['reason'],
                                 'actual_f': actual, 'measurement_at': observed})
    return {'issued_exclusions_rechecked': checked, 'still_excluded': dict(remaining),
            'passed_existing_resolver_on_recheck': reconsidered}


def historical_study(path, days):
    from . import event_engine, historical_evidence
    from .research_lab import archive

    now=time.time()
    with readonly(path) as con:
        row=con.execute("SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1").fetchone()
        if row is None:
            return {'status':'no_live_anchor'}
        cols=('id',*event_engine.EVENT_COLUMNS,'charger_voltage')
        rows=historical_evidence.select(con,row[0],now-days*86400,now,cols)
        groups=archive.collect(con,now,thermal_trajectory,research_history=True,lookback_days=days)
    events=Counter(event['event_type'] for event in event_engine.extract_events(rows,preselected=True))
    trials=[]
    for (scope,label),visits in groups.items():
        if len(visits)>=archive.MIN_VISITS:
            item={'scope':scope,'label':label,'rows':visits}
            trials.append({'dataset':archive.digest(item), 'scope':scope,'label':label,
                           'replay':archive.replay(item)})
    return {'policy':'retrospective_only_live_preferred_when_equivalent','lookback_days':days,
            'selected_by_source':dict(Counter(row['source'] for row in rows)),
            'selected_from_automatic_archive':sum(row['id']<0 for row in rows),
            'event_counts':dict(events),
            'strict_replay_visits_with_archived_evidence':{f'{s}/{l}':len(v) for (s,l),v in groups.items()},
            'level1_archive_drift': archive_drift(rows),
            'shadow_trials':trials}


def archive_drift(rows):
    """Research-only temperature drift for directly observed Level 1 intervals."""
    from .event_evidence import classify_event

    groups=defaultdict(dict)
    counts=Counter()
    for i,(first,second) in enumerate(zip(rows,rows[1:])):
        seconds=second['ts']-first['ts']
        if first['source']!=second['source'] or first['source']!='tessie_history' or not 270<=seconds<=620:
            continue
        if int(first['ts']//86400)!=int(second['ts']//86400):
            continue
        if (classify_event(first,rows[i-1] if i else None,second)!='charge' or
                classify_event(second,first,rows[i+2] if i+2<len(rows) else None)!='charge'):
            continue
        known_flags=[]
        for point in (first,second):
            voltage=thermal_trajectory.number(point['charger_voltage'])
            power=thermal_trajectory.number(point['charge_input_kw'])
            flags=[point.get(field) for field in thermal_trajectory.HEAT_FLAGS]
            if voltage is None or not 90<=voltage<=135 or power is None or not .15<power<=2 or 1 in flags:
                break
            known_flags.extend(flags)
        else:
            pack=thermal_trajectory.number(first['battery_temp_c'])
            ambient=thermal_trajectory.number(first['outside_temp_c'])
            actual=thermal_trajectory.number(second['battery_temp_c'])
            if None in (pack,ambient,actual) or abs(ambient-pack)<2:
                continue
            name='observed_flags_inactive' if all(flag==0 for flag in known_flags) else 'some_heating_flags_unavailable'
            counts[name]+=1
            day=int(first['ts']//86400)
            groups[name].setdefault(day,((ambient-pack)*seconds/3600,actual-pack))
    output={}
    for name,values in sorted(groups.items()):
        ordered=[values[day] for day in sorted(values)]
        record={'candidate_pairs':counts[name],'independent_days':len(ordered),'decision':'INSUFFICIENT_EVIDENCE'}
        if len(ordered)>=8:
            cut=len(ordered)*2//3
            fit,test=ordered[:cut],ordered[cut:]
            slope=max(0,min(1,statistics.median(y/x for x,y in fit)))
            record.update(decision='RETROSPECTIVE_ONLY',train_days=len(fit),test_days=len(test),
                          effective_gain_per_hour=slope,
                          persistence_mae_f=1.8*statistics.mean(abs(y) for _,y in test),
                          gradient_mae_f=1.8*statistics.mean(abs(y-slope*x) for x,y in test))
        output[name]=record
    return output


def research(path):
    try:
        snapshot = json.loads(path.read_text())
    except FileNotFoundError:
        snapshot = {}
    desktop = snapshot.get('desktop', {})
    hardware = desktop.get('hardware') or []
    jobs = desktop.get('jobs', [])
    searches=desktop.get('thermal_searches',[])
    worker = desktop.get('worker') or {}
    uptime = worker['at'] - worker['since'] if {'at', 'since'} <= worker.keys() else None
    verified = {}
    receipts = path.with_name('archive.sqlite3')
    if receipts.is_file():
        with readonly(receipts) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_cuda_receipts'").fetchone():
                row = db.execute("""SELECT count(*), coalesce(sum(paths),0),
                                    coalesce(sum(json_extract(result,'$.execution.kernel_seconds')),0)
                                    FROM archive_cuda_receipts""").fetchone()
                verified = dict(zip(('counterfactual_experiments', 'counterfactual_paths',
                                     'counterfactual_kernel_seconds'), row))
    return {'checked_at': snapshot.get('checked_at'), 'connected_at': snapshot.get('connected_at'),
            'transport_error': snapshot.get('transport_error'), 'worker': worker, 'worker_uptime_seconds': uptime,
            'queue_by_state': desktop.get('counts'), 'last_hardware_sample': hardware[-1] if hardware else None,
            'last_batch': desktop.get('last_batch'), 'execution_seconds': desktop.get('runtime_seconds'),
            'desktop_cuda_paths_reported': desktop.get('paths_total'), 'pi_cuda_receipts': verified,
            'desktop_release':desktop.get('desktop_release'),
            'thermal_searches':searches,
            'archived_visits': (snapshot.get('pi') or {}).get('archive'),
            'recent_jobs': [{key: job.get(key) for key in
                             ('id', 'kind', 'state', 'scope', 'priority', 'done', 'total', 'objective', 'backend')}
                            for job in jobs]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('section', choices=('tessie', 'gaps', 'research', 'forecast','historical'))
    parser.add_argument('--days', type=int, choices=range(1, 91), default=14, metavar='1-90')
    args = parser.parse_args()
    if args.section == 'tessie':
        result = synchronization(DATA/'ghost_ai.sqlite3')
    elif args.section == 'gaps':
        result = gap_coverage(DATA/'ghost_ai.sqlite3', time.time()-args.days*86400)
    elif args.section == 'historical':
        result = historical_study(DATA/'ghost_ai.sqlite3',args.days)
    elif args.section == 'research':
        result = research(LAB/'snapshot.json')
    else:
        since = time.time()-args.days*86400
        ledger = DATA/'thermal-v5.1-outcomes.sqlite3'
        result = prospective(ledger, since)
        result['reconciliation_audit'] = recheck_exclusions(DATA/'ghost_ai.sqlite3', ledger, since)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
