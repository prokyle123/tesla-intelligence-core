"""Read-only research against the production Truth Lab and verified trip ledger."""
from contextlib import closing
import json
import math
import random
from pathlib import Path
import sqlite3
import statistics
import time
import urllib.request
from urllib.parse import urlsplit

import worker
import calibration
import session_research

LIVE = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
TRIPS = Path('/var/lib/ghost-tesla-ai/trip-shadow/prediction-eval-v3.sqlite3')
VERSION = 'audit-walk-forward-3'
DAY = worker.DAY
MIN_BATCH = 8
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_schedule (
    task TEXT PRIMARY KEY, last_checked INTEGER NOT NULL, priority REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calibration_trials (
    domain TEXT NOT NULL, dataset TEXT NOT NULL, config TEXT NOT NULL,
    created INTEGER NOT NULL, metrics TEXT NOT NULL, PRIMARY KEY(domain,dataset,config)
);
CREATE TABLE IF NOT EXISTS audit_trials (
    domain TEXT NOT NULL, dataset TEXT NOT NULL, config TEXT NOT NULL,
    run_at INTEGER NOT NULL, evidence_end REAL NOT NULL, metrics TEXT NOT NULL,
    seconds REAL NOT NULL, PRIMARY KEY(domain,dataset,config)
);
CREATE TABLE IF NOT EXISTS audit_coverage (
    domain TEXT PRIMARY KEY, checked INTEGER NOT NULL, windows INTEGER NOT NULL,
    days INTEGER NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_candidates (
    domain TEXT PRIMARY KEY, dataset TEXT NOT NULL, config TEXT NOT NULL, coefficients TEXT NOT NULL,
    frozen_at INTEGER NOT NULL, half_width REAL
);
CREATE TABLE IF NOT EXISTS audit_shadow (
    source_id INTEGER PRIMARY KEY, domain TEXT NOT NULL, issued INTEGER NOT NULL, target REAL NOT NULL,
    baseline REAL NOT NULL, challenger REAL NOT NULL, half_width REAL,
    status TEXT NOT NULL DEFAULT 'pending', actual REAL
);
CREATE TABLE IF NOT EXISTS audit_investigations (
    evidence TEXT PRIMARY KEY, created INTEGER NOT NULL, domain TEXT NOT NULL,
    summary TEXT NOT NULL, hypothesis TEXT, backend TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
"""


def open_source(path):
    connection = sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True, timeout=2)
    connection.execute('PRAGMA query_only=ON')
    return connection


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def independent(rows, margin):
    windows = []
    last_end = 0
    for row in sorted(rows, key=lambda item: item[0]):
        if row[0] > last_end + margin:
            windows.append(row)
            last_end = row[1]
    return windows


def truth_rows(source, model, generation, now, max_gap=300):
    # Use the exact origin and outcome telemetry records pinned by Truth Lab.
    # Favor tighter target alignment than its general purpose matching limit.
    sql = """
        SELECT a.predicted_at,max(a.target_ts,d.ts),a.resolved_at,a.predicted_value,
               a.actual_value,s.outside_temp_c,s.battery_temp_c,s.inside_temp_c,
               s.battery_level,s.charger_power_kw,s.shift_state,s.speed_kmh,s.state,
               s.climate_on,s.preconditioning,s.battery_heater_on,s.car_id,
               a.target_field,d.ts,a.target_ts,a.resolution_gap_seconds
        FROM prediction_audit a INDEXED BY idx_prediction_audit_model
        JOIN telemetry s ON s.id=a.source_telemetry_id
        JOIN telemetry d ON d.id=a.actual_telemetry_id AND s.car_id=d.car_id
        WHERE a.model_name=? AND a.generation=? AND a.status='resolved'
          AND a.resolved_at BETWEEN ? AND ? AND a.predicted_at=s.ts
          AND d.ts>a.predicted_at AND a.resolved_at>=d.ts
          AND a.resolution_gap_seconds BETWEEN 0 AND ?
          AND s.source='tessie_api' AND d.source='tessie_api'
        ORDER BY a.resolved_at DESC LIMIT 12000
    """
    groups = {}
    with closing(open_source(source)) as con:
        for row in con.execute(sql, (model, generation, now - 120*DAY, now - DAY, max_gap)):
            issue, end, maturity, pred, actual, outside, pack, cabin, soc, power = row[:10]
            shift, speed, state, climate, pre, heater, car, target = row[10:18]
            if not all(finite(x) for x in (issue, end, maturity, pred, actual)) or end > maturity:
                continue
            soc_target = target == 'battery_level'
            if not (-100 <= pred <= 160 and -100 <= actual <= 160):
                continue
            mode = str(state or '').lower()
            moving = str(shift or '').upper() in ('D','R','N') or (speed or 0) > 2 or mode == 'driving'
            active = moving or any(value == 1 for value in (climate, pre, heater))
            if model == 'park_soc_180m':
                # The existing audit accepts some climate/charging interruptions. Exclude
                # any parked specialist window without independently stable evidence.
                context = con.execute("""SELECT 1 FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ?
                    AND (upper(coalesce(shift_state,'')) IN ('D','R','N') OR speed_kmh>2
                      OR lower(coalesce(state,''))='driving' OR charger_power_kw>0.15
                      OR lower(coalesce(charging_state,''))='charging' OR climate_on=1
                      OR preconditioning=1 OR battery_heater_on=1) LIMIT 1""",
                                       (car, issue, end)).fetchone()
                if context or not 0 <= actual <= 100:
                    continue
            initial = soc if soc_target else (cabin if target == 'inside_temp_c' else pack)
            ambient = outside if finite(outside) and -80 <= outside <= 70 else None
            initial = initial if finite(initial) and -100 <= initial <= 160 else None
            passive = not active and all(value == 0 for value in (climate, pre, heater)) and power == 0
            regime = ('moving' if moving else 'thermal-active' if any(
                value == 1 for value in (climate, pre, heater)) else
                'charging' if (power or 0) > .15 else 'other')
            groups.setdefault(worker.digest(car)[:12], []).append(
                [issue, end, maturity, pred, actual, ambient, initial, passive, regime,
                 power if finite(power) and 0 <= power <= 250 else None])
    for car, rows in groups.items():
        yield f'truth/{model}/{generation}/{car}', independent(rows, 600)[-600:]


def trip_rows(path, now):
    groups = {'departure-time': [], 'trip-soc-use': []}
    with closing(open_source(path)) as con:
        rows = con.execute("""SELECT captured_at,actual_start_ts,actual_end_ts,evaluated_at,
            predicted_ts,predicted_soc_drop,actual_soc_drop FROM forecasts
            WHERE status='SCORED' AND destination_match=1 AND evaluated_at BETWEEN ? AND ?
            ORDER BY captured_at LIMIT 1000""", (now - 120*DAY, now - DAY))
        for issue, start, end, maturity, pred, expected_soc, actual_soc in rows:
            if not all(finite(x) for x in (issue, start, end, maturity, pred)):
                continue
            if not issue < start <= end <= maturity or pred <= issue:
                continue
            groups['departure-time'].append(
                [issue, end, maturity, (pred-issue)/60, (start-issue)/60, None, None, False, 'verified-trip'])
            if all(finite(x) and 0 <= x <= 100 for x in (expected_soc, actual_soc)):
                groups['trip-soc-use'].append([issue, end, maturity, expected_soc, actual_soc,
                                                None, None, False, 'verified-trip'])
    for domain, rows in groups.items():
        yield f'trip/{domain}', independent(rows, 0)


def split_days(rows):
    for day in sorted({int(row[0] // DAY) for row in rows}):
        train = [row for row in rows if row[2] < day * DAY]
        test = [row for row in rows if int(row[0] // DAY) == day]
        if len(train) >= 12 and len({int(row[0] // DAY) for row in train}) >= 5:
            yield train, test


def vector(row, kind):
    if kind == 'ambient':
        return (row[5] or 0) / 25
    if kind == 'initial':
        return (row[6] or 0) / 40
    return 0


def fit(train, method, penalty):
    if method == 'heated-day-balanced':
        selected=[row for row in train if thermal_inputs(row)]
        if sum(row[8]=='charging' for row in selected)<12 or sum(row[7] for row in selected)<8:
            return None
        days={}
        for row in selected:
            days.setdefault(int(row[0]//DAY),[]).append(row)
        if len(days)<7:
            return None
        def loss(model):
            return sum(sum(abs(project(row,method,model)-row[4]) for row in group)/len(group)
                       for group in days.values())/len(days)
        return min(((rate,gain,penalty,mix) for rate in (.03,.08,.16,.32)
                    for gain in (0,.15,.35,.75,1.5) for mix in (.25,.5,.75)),key=loss)
    if method == 'heated-relaxation':
        selected = [row for row in train if thermal_inputs(row)]
        if sum(row[8]=='charging' for row in selected)<12 or sum(row[7] for row in selected)<8:
            return None
        rates=(.03,.08,.16,.32)
        gains=(0,.15,.35,.75,1.5)
        return min(((rate,gain,penalty) for rate in rates for gain in gains),
                   key=lambda model:statistics.mean(abs(project(row,method,model)-row[4])
                                                    for row in selected))
    if method == 'regime':
        residuals = {}
        global_bias = statistics.median(row[4]-row[3] for row in train)
        for row in train:
            residuals.setdefault(row[8], []).append(row[4]-row[3])
        return {'fallback': global_bias, 'mode': {
            name: (len(errors)*statistics.median(errors)+penalty*global_bias)/(len(errors)+penalty)
            for name, errors in residuals.items() if len(errors) >= 12}}
    if method == 'relaxation':
        selected = [r for r in train if r[7] and r[5] is not None and r[6] is not None]
        if len(selected) < 8:
            return None
        def loss(rate):
            model = (rate, penalty)
            return statistics.mean(abs(project(row, method, model) - row[4]) for row in selected)
        rate = min((.03, .08, .16, .32, .64), key=loss)
        return rate, penalty
    if method in ('ambient', 'initial'):
        index = 5 if method == 'ambient' else 6
        train = [row for row in train if row[index] is not None]
        if len(train) < 8:
            return None
    values = [vector(row, method) for row in train]
    errors = [row[4] - row[3] for row in train]
    xbar, ybar = statistics.mean(values), statistics.mean(errors)
    slope = sum((x-xbar)*(y-ybar) for x, y in zip(values, errors)) / (
        penalty + sum((x-xbar)**2 for x in values))
    return ybar - slope*xbar, slope


def thermal_inputs(row):
    return len(row)>9 and row[5] is not None and row[6] is not None and (
        row[7] or (row[8]=='charging' and row[9] is not None and 0<row[9]<=3))


def project(row, method, coefficients):
    if coefficients is None:
        return row[3]
    if method in ('heated-relaxation','heated-day-balanced'):
        if not thermal_inputs(row):
            return row[3]
        rate,gain,forecast_hours,*mix=coefficients
        ambient,initial=row[5:7]
        power=row[9] if row[8]=='charging' else 0
        decay=math.exp(-rate*forecast_hours)
        physical=ambient+(initial-ambient)*decay+gain*power*(1-decay)/rate
        return row[3]+max(-15,min(15,(mix[0] if mix else .5)*(physical-row[3])))
    if method == 'regime':
        correction = coefficients['mode'].get(row[8], coefficients['fallback'])
        return row[3] + max(-30, min(30, correction))
    intercept, slope = coefficients
    if method == 'relaxation':
        if not row[7] or row[5] is None or row[6] is None:
            return row[3]
        ambient, initial = row[5:7]
        # Use the forecast horizon, never the observed telemetry endpoint.
        hours = slope[0]
        estimate = ambient + (initial-ambient)*math.exp(-intercept*hours)
        return row[3] + slope[1] * (estimate-row[3])
    if (method == 'ambient' and row[5] is None) or (method == 'initial' and row[6] is None):
        return row[3]
    return row[3] + max(-30, min(30, intercept + slope*vector(row, method)))


def quantile(errors, coverage=.90):
    index = math.ceil((len(errors)+1)*coverage)-1
    return sorted(errors)[index] if 0 <= index < len(errors) else None


def physically_bounded(domain, value):
    if domain.startswith(('truth/soc_', 'truth/charge_soc_', 'truth/park_soc_', 'trip/trip-soc')):
        return max(0, min(100, value))
    if domain.startswith(('session/observed-charge', 'session/drive-wh', 'trip/departure')):
        return max(0, value)
    return value


def evaluate(partitions, method, penalty, domain=''):
    daily = []
    prior = []
    conditions = {}
    for train, test in partitions:
        model = fit(train, method, penalty)
        cutoff = int(test[0][0] // DAY) * DAY
        previous = [error for maturity, error in prior if maturity < cutoff]
        width = quantile(previous) if len(previous) >= 30 else None
        baseline = []
        challenger = []
        hits = []
        for row in test:
            a = row[3]-row[4]
            b = physically_bounded(domain, project(row, method, model))-row[4]
            baseline.append(a)
            challenger.append(b)
            prior.append((row[2], abs(b)))
            conditions.setdefault(row[8], []).append((abs(a), abs(b)))
            if width is not None:
                hits.append(abs(b) <= width)
        daily.append((worker.metrics(baseline), worker.metrics(challenger), hits, width))
    return {
        'days': len(daily), 'windows': sum(len(test) for _, test in partitions),
        'baseline': {key: statistics.mean(day[0][key] for day in daily) for key in ('mae','rmse','bias')},
        'challenger': {key: statistics.mean(day[1][key] for day in daily) for key in ('mae','rmse','bias')},
        'interval_windows': sum(len(day[2]) for day in daily),
        'interval_hits': sum(sum(day[2]) for day in daily),
        'interval_half_width': next((day[3] for day in reversed(daily) if day[3] is not None), None),
        'regimes': {key: [len(v), statistics.mean(x[0] for x in v), statistics.mean(x[1] for x in v)]
                    for key, v in conditions.items()},
    }


def research(con, domain, rows, now):
    days = len({int(row[0] // DAY) for row in rows})
    partitions = list(split_days(rows))
    sufficient = len(partitions) >= 7 and sum(len(test) for _, test in partitions) >= 20
    con.execute("INSERT OR REPLACE INTO audit_coverage VALUES(?,?,?,?,?)",
                (domain, now, len(rows), days, 'eligible' if sufficient else 'experimental support insufficient'))
    if not sufficient:
        return
    end = rows[-1][1]
    dataset = worker.digest([VERSION, rows])
    previous = con.execute("SELECT max(evidence_end) FROM audit_trials WHERE domain=?", (domain,)).fetchone()[0]
    if previous is not None and sum(row[0] > previous for row in rows) < MIN_BATCH:
        calibration_research(con, domain, rows, now)
        return
    options = [('bias', 1)]
    for method, index in [('ambient',5), ('initial',6)]:
        if sum(r[index] is not None for r in rows) >= .8*len(rows):
            options.append((method, 4))
    if ('pack_' in domain or 'cabin_' in domain) and sum(r[7] for r in rows) >= 20:
        hours = 3 if '180m' in domain else .5 if '30m' in domain else 1
        options.append(('relaxation', (hours, .5)))
        if sum(thermal_inputs(r) and r[8]=='charging' for r in rows)>=20:
            options.extend([('heated-relaxation', hours), ('heated-day-balanced', hours)])
    errors_by_regime = {}
    for row in rows:
        errors_by_regime.setdefault(row[8], []).append(row[3]-row[4])
    bias_by_regime = [statistics.mean(errors) for errors in errors_by_regime.values() if len(errors) >= 20]
    if len(bias_by_regime) > 1 and max(bias_by_regime)-min(bias_by_regime) > .3:
        options.append(('regime', 20))
    coarse = []
    for method, penalty in options:
        start = time.monotonic()
        score = evaluate(partitions, method, penalty, domain)
        if method == 'relaxation':
            representative = next((r for r in reversed(rows)
                                   if r[7] and r[5] is not None and r[6] is not None), None)
            fitted = fit(rows, method, penalty)
            if representative is not None and fitted is not None:
                projected = []
                for delta in (-3, 0, 3):
                    scenario = list(representative)
                    scenario[5] += delta
                    projected.append(round(project(scenario, method, fitted), 3))
                rng = random.Random(int(dataset[:16],16))
                ensemble = []
                for _ in range(128):
                    hypothetical = list(representative)
                    hypothetical[5] += rng.triangular(-3, 3, 0)
                    ensemble.append(project(hypothetical, method, fitted))
                percentiles = statistics.quantiles(ensemble, n=10, method='inclusive')
                score['simulated_ambient_sensitivity_c'] = {
                    'ambient_delta_c': [-3, 0, 3], 'forecast_c': projected,
                    'relaxation_per_hour': fitted[0],
                    'simulated_p10_p90_c': [percentiles[0],percentiles[-1]],
                    'draws': len(ensemble), 'assumption': 'triangular ambient offset only',
                }
        if method in ('heated-relaxation','heated-day-balanced'):
            representative=next((row for row in reversed(rows) if thermal_inputs(row) and
                                 row[8]=='charging'),None)
            fitted=fit(rows,method,penalty)
            if representative and fitted:
                rng=random.Random(int(dataset[:16],16))
                cases=[]
                for _ in range(128):
                    hypothetical=list(representative)
                    hypothetical[5]+=rng.triangular(-3,3,0)
                    hypothetical[9]*=rng.triangular(.8,1.2,1)
                    cases.append(project(hypothetical,method,fitted))
                lo, *_, hi=statistics.quantiles(cases,n=10,method='inclusive')
                score['simulated_charge_sensitivity_c']={
                    'forecast_p10_p90':[lo,hi],'draws':len(cases),
                    'assumed_ambient_offset_c':[-3,3],'assumed_charge_power_multiplier':[.8,1.2],
                    'fit_loss_per_hour':fitted[0],'fit_charger_correlated_c_per_kwh':fitted[1],
                    'physical_blend':fitted[3] if len(fitted)>3 else .5}
        label = worker.canonical([method, penalty]).decode()
        con.execute("INSERT OR IGNORE INTO audit_trials VALUES(?,?,?,?,?,?,?)",
                    (domain, dataset, label, now, end, worker.canonical(score).decode(), time.monotonic()-start))
        coarse.append((score, method))
    shortlist = [(score, method) for score, method in coarse if method in ('ambient', 'initial') and
                 score['challenger']['mae'] < score['baseline']['mae']]
    if shortlist:
        _, method = min(shortlist, key=lambda pair: pair[0]['challenger']['mae'])
        for penalty in (1,16):
            start = time.monotonic()
            score = evaluate(partitions, method, penalty, domain)
            con.execute("INSERT OR IGNORE INTO audit_trials VALUES(?,?,?,?,?,?,?)",
                        (domain, dataset, worker.canonical([method,penalty]).decode(), now, end,
                         worker.canonical(score).decode(), time.monotonic()-start))
    choose_candidate(con, domain, dataset, rows, now)
    calibration_research(con, domain, rows, now)
    diagnostics = {key: val for key, val in coarse[0][0].items() if key in ('days','windows','baseline','regimes')}
    baseline = diagnostics['baseline']
    if baseline['mae'] > 0 and abs(baseline['bias']) > .20*baseline['mae']:
        con.execute("INSERT OR IGNORE INTO audit_investigations VALUES (?,?,?,?,NULL,NULL,0)",
                    (dataset, now, domain, worker.canonical(diagnostics).decode()))
    print('audit replay', domain.split('/')[1], len(coarse), 'coarse configurations', flush=True)


def cycle(con, now, live=LIVE, trips=TRIPS):
    con.executescript(SCHEMA)
    with closing(open_source(live)) as source:
        models = source.execute('SELECT model_name,generation FROM model_runs WHERE promoted=1 ORDER BY model_name').fetchall()
        current = source.execute("""SELECT outside_temp_c,charging_state FROM telemetry
            WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1""").fetchone()
    options = [(model, gen, f'truth/{model}/{gen}/%') for model, gen in models]
    options += [('trips', 0, 'trip/%')]
    options += [(kind, 'session', f'session/{label}%') for kind,label in session_research.TYPES.items()]
    selected=[]
    for model,generation,scope in options:
        task=f'{model}/{generation}'
        last=con.execute('SELECT last_checked FROM audit_schedule WHERE task=?',(task,)).fetchone()
        previous=last[0] if last else 0
        coverage=con.execute('SELECT max(windows),max(days) FROM audit_coverage WHERE domain LIKE ?',
                             (scope,)).fetchone()
        enough=(coverage[0] or 0)>=20 and (coverage[1] or 0)>=7
        if previous and now-previous<(3600 if enough else 4*3600):
            continue
        latest=con.execute("""SELECT json_extract(metrics,'$.baseline.mae'),
            abs(json_extract(metrics,'$.baseline.bias'))
            FROM audit_trials WHERE domain LIKE ? ORDER BY run_at DESC LIMIT 1""",(scope,)).fetchone()
        error,bias=(latest or (0,0))
        age=min(12,(now-previous)/3600) if previous else 12
        thermal=('pack' in model or 'cold_soak'==model or 'cabin' in model)
        urgency=.5 if enough else 0
        if current:
            outside,charging=current
            if thermal and finite(outside) and outside<0:
                urgency+=.8
            if ('charge' in model) and (charging or '').lower()=='charging':
                urgency+=.5
        alignment=con.execute("""SELECT 1 FROM investigation_actions WHERE domain LIKE ?
            AND hypothesis='check_target_alignment' AND status='measured' AND evaluated>? LIMIT 1""",
            (scope,now-7*DAY)).fetchone() if con.execute(
             "SELECT 1 FROM sqlite_schema WHERE name='investigation_actions'").fetchone() else None
        if alignment:
            urgency+=.25
        priority=age/4+urgency+min(2,(error or 0)*.25+(bias or 0)*.2)
        selected.append((priority,-previous,task,model,generation))
    if not selected:
        return
    priority,_,task,model,generation=max(selected)
    if generation == 'session':
        with closing(open_source(live)) as source:
            for domain, rows in session_research.streams(source, model, now):
                research(con, domain, rows, now)
    else:
        streams = trip_rows(trips, now) if model == 'trips' else truth_rows(live, model, generation, now)
        for domain, rows in streams:
            research(con, domain, rows, now)
    con.execute('INSERT OR REPLACE INTO audit_schedule VALUES (?,?,?)',(task,now,priority))


def calibration_research(con, domain, rows, now):
    if not domain.startswith('truth/') or not rows:
        return
    best = con.execute("""
        SELECT config FROM audit_trials WHERE domain=?
        ORDER BY json_extract(metrics,'$.challenger.mae') LIMIT 1
    """, (domain,)).fetchone()
    if not best:
        return
    config = best[0]
    digest = worker.digest(['day-coverage-4', rows])
    latest = con.execute("SELECT max(created) FROM calibration_trials WHERE domain=? AND json_extract(metrics,'$.pooled_rows.all_covered_days') IS NOT NULL", (domain,)).fetchone()[0]
    if latest is not None and (now-latest<7*DAY or con.execute(
            "SELECT 1 FROM calibration_trials WHERE domain=? AND dataset=? AND config=?",
            (domain,digest,config)).fetchone()):
        return
    method, penalty = json.loads(config)
    observations=[]
    for train,test in split_days(rows):
        fitted=fit(train,method,penalty)
        for row in test:
            error=row[4]-physically_bounded(domain,project(row,method,fitted))
            observations.append((row[0],row[2],row[8],abs(error),error))
    metrics=calibration.evaluate(observations)
    if metrics:
        con.execute("INSERT OR IGNORE INTO calibration_trials VALUES (?,?,?,?,?)",
                    (domain,digest,config,now,worker.canonical(metrics).decode()))


def choose_candidate(con, domain, dataset, rows, now):
    if not domain.startswith('truth/') or con.execute(
            'SELECT 1 FROM audit_candidates WHERE domain=?', (domain,)).fetchone():
        return
    candidate = con.execute("""
        SELECT config,metrics FROM audit_trials WHERE domain=? AND dataset=?
        AND json_extract(metrics,'$.windows') >= 30
        AND json_extract(metrics,'$.challenger.mae') < .95*json_extract(metrics,'$.baseline.mae')
        ORDER BY json_extract(metrics,'$.challenger.mae'), config LIMIT 1
    """, (domain, dataset)).fetchone()
    if not candidate:
        return
    label, metrics = candidate
    method, penalty = json.loads(label)
    coefficients = fit([row for row in rows if row[2] < now], method, penalty)
    if coefficients is not None:
        con.execute('INSERT OR IGNORE INTO audit_candidates VALUES(?,?,?,?,?,?)',
                    (domain, dataset, label, worker.canonical(coefficients).decode(),
                     now, json.loads(metrics)['interval_half_width']))


def live_shadow(con, live, now):
    pending = con.execute("""SELECT source_id,domain,issued FROM audit_shadow
                             WHERE status='pending' AND target<? ORDER BY target LIMIT 100""",
                          (now,)).fetchall()
    candidates = con.execute('SELECT * FROM audit_candidates ORDER BY frozen_at').fetchall()
    if not candidates and not pending:
        return
    with closing(open_source(live)) as source:
        for source_id, domain, issued in pending:
            row = source.execute("""
                SELECT a.status,a.actual_value,a.resolution_gap_seconds,d.ts,a.resolved_at,d.source
                FROM prediction_audit a LEFT JOIN telemetry d ON d.id=a.actual_telemetry_id
                WHERE a.id=?
            """, (source_id,)).fetchone()
            if row and row[0] == 'pending':
                continue
            verified = row and row[0] == 'resolved' and all(finite(x) for x in row[1:5]) and row[5] == 'tessie_api' and (
                row[3] > issued and row[4] >= row[3] and 0 <= row[2] <= 300)
            con.execute('UPDATE audit_shadow SET status=?,actual=? WHERE source_id=?',
                        ('scored' if verified else 'excluded', row[1] if verified else None, source_id))
        for domain, _, label, coefficients, frozen, width in candidates:
            _, model, generation, token = domain.split('/')
            # Old generations retain their evidence when the upstream champion changes.
            if not source.execute("""SELECT 1 FROM model_runs WHERE promoted=1
                                     AND model_name=? AND generation=?""", (model, generation)).fetchone():
                continue
            last = con.execute('SELECT max(target) FROM audit_shadow WHERE domain=?',
                               (domain,)).fetchone()[0]
            observations = source.execute("""
                SELECT a.id,a.predicted_at,a.target_ts,a.predicted_value,a.target_field,s.car_id,
                    s.outside_temp_c,s.battery_temp_c,s.inside_temp_c,s.battery_level,
                    s.charger_power_kw,s.shift_state,s.speed_kmh,s.state,
                    s.climate_on,s.preconditioning,s.battery_heater_on
                FROM prediction_audit a JOIN telemetry s ON s.id=a.source_telemetry_id
                WHERE a.status='pending' AND a.target_ts BETWEEN ? AND ?
                  AND a.model_name=? AND a.generation=? AND a.predicted_at=s.ts AND s.ts<=? AND s.source='tessie_api'
                ORDER BY a.predicted_at,a.id LIMIT 1000
            """, (now+301, now+14400, model, generation, now))
            for row in observations:
                key, issue, target, baseline, field, car, ambient, pack, cabin, soc, power = row[:11]
                if issue <= max(frozen, (last or 0)+600) or worker.digest(car)[:12] != token:
                    continue
                if not finite(baseline) or time.time() >= target-300:
                    continue
                shift, speed, state, climate, pre, heater = row[11:]
                stationary = str(shift or '').upper() not in ('D','R','N') and (speed or 0) <= 2
                passive = stationary and str(state or '').lower() != 'driving' and (
                    all(value == 0 for value in (climate, pre, heater)) and power == 0)
                initial = soc if field == 'battery_level' else cabin if field == 'inside_temp_c' else pack
                record = [issue,target,None,baseline,None,
                          ambient if finite(ambient) and -80 <= ambient <= 70 else None,
                          initial if finite(initial) and -100 <= initial <= 160 else None,
                          passive, ('moving' if not stationary or str(state or '').lower() == 'driving'
                                    else 'thermal-active' if any(x == 1 for x in (climate,pre,heater))
                                    else 'charging' if (power or 0) > .15 else 'other'),
                          power if finite(power) and 0<=power<=250 else None]
                challenger = physically_bounded(domain, project(record, json.loads(label)[0],
                                                                  json.loads(coefficients)))
                con.execute("""INSERT OR IGNORE INTO audit_shadow
                    (source_id,domain,issued,target,baseline,challenger,half_width)
                    VALUES (?,?,?,?,?,?,?)""",
                            (key, domain, int(time.time()), target, baseline, challenger, width))
                break


HYPOTHESES = ('check_regime_bias', 'check_target_alignment', 'check_interval_coverage')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def reason_remotely(con, now, endpoint):
    if not endpoint:
        return
    last = con.execute("SELECT value FROM metadata WHERE key='audit_inference_after'").fetchone()
    if last and int(last[0]) > now:
        return
    row = con.execute("""SELECT evidence,domain,summary FROM audit_investigations
                         WHERE (backend IS NULL OR backend='deterministic') AND attempts<3 AND created>?
                         ORDER BY created DESC LIMIT 1""", (now - 7*DAY,)).fetchone()
    if not row:
        return
    evidence, domain, summary = row
    # Explicit payload allowlist. The remote can select a diagnostic hypothesis.
    # Numerical replay remains the sole source of measured metrics.
    parsed = urlsplit(endpoint)
    next_check = now + 4*3600
    answer = 'check_regime_bias'
    backend = 'deterministic'
    try:
        if parsed.scheme != 'https' or not parsed.hostname or (
                parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('unsupported inference endpoint')
        prompt = ('Select one exact diagnostic label from the following list based on the aggregate '
                  'forecast audit. Do not add commentary. Labels: ' + ', '.join(HYPOTHESES)
                  + '. Target: ' + '/'.join(domain.split('/')[:2]) + '. Aggregate: ' + summary)
        payload = {'model':'qwen3.5:9b','messages':[{'role':'user','content':prompt}],
                   'stream':False,'think':False,'options':{'num_predict':16,'num_ctx':2048}}
        request = urllib.request.Request(endpoint.rstrip('/')+'/api/chat',
                                        data=worker.canonical(payload),
                                        headers={'Content-Type':'application/json'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=8) as response:
            result = worker.read_message(response)
        selected = result['message']['content'].strip()
        if selected not in HYPOTHESES or result.get('done') is not True:
            raise ValueError('invalid diagnostic label')
        answer, backend = selected, 'ghost-ai'
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        next_check = now + 1800
    # Retain the deterministic result while allowing recovery to retry it later.
    con.execute("UPDATE audit_investigations SET hypothesis=?,backend=?,attempts=attempts+1 WHERE evidence=?",
                (answer, backend, evidence))
    con.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('audit_inference_after', str(next_check)))
