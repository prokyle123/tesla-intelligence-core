"""Prospective thermal scorecard. Forecast inputs are inserted once and never replaced."""
from collections import defaultdict
from dataclasses import replace
from contextlib import closing
import json
import math
import sqlite3
import statistics

from . import config, level1_thermal as level1
from . import thermal_trajectory as thermal

DAY = 86400
TARGET_TOLERANCE = 300
MAX_PENDING = 48
SCHEMA = """
CREATE TABLE IF NOT EXISTS thermal_issues (
    id INTEGER PRIMARY KEY,
    car TEXT NOT NULL, bucket INTEGER NOT NULL, issued_at REAL NOT NULL,
    observed_at REAL NOT NULL, target_at REAL NOT NULL, window_end REAL NOT NULL,
    observed_state TEXT NOT NULL, scenario TEXT NOT NULL, band TEXT NOT NULL,
    label TEXT NOT NULL, telemetry TEXT NOT NULL, weather TEXT NOT NULL,
    served_model TEXT NOT NULL, predictions TEXT NOT NULL,
    low_f REAL, high_f REAL,
    status TEXT NOT NULL, reason TEXT, actual_f REAL, actual_at REAL, resolved_at REAL,
    session TEXT NOT NULL, signed_error_f REAL, absolute_error_f REAL,
    UNIQUE(car,bucket,scenario,label)
);
CREATE INDEX IF NOT EXISTS thermal_issues_due ON thermal_issues(status,window_end);
CREATE INDEX IF NOT EXISTS thermal_issues_cohort ON thermal_issues(car,scenario,band,resolved_at);
CREATE TABLE IF NOT EXISTS thermal_outcome_corrections (
    issue_id INTEGER PRIMARY KEY REFERENCES thermal_issues(id),
    corrected_at REAL NOT NULL, method TEXT NOT NULL,
    previous TEXT NOT NULL, corrected TEXT NOT NULL
);
"""

LIVE_SOURCE_REPAIR_IDS = (412, 401, 407, 413, 402, 408, 405, 411, 417)
DISPOSITION_FIELDS = ('status', 'reason', 'actual_f', 'actual_at', 'resolved_at',
                      'signed_error_f', 'absolute_error_f')


def open_ledger(path=None):
    path = path or config.DATA_DIR / 'thermal-v5.1-outcomes.sqlite3'
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    connection = sqlite3.connect(path, timeout=.3)
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript(SCHEMA)
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def band(outside_f):
    if outside_f is None:
        return 'unknown'
    if outside_f < 20:
        return 'below_20f'
    return '20_to_32f' if outside_f < 32 else 'above_freezing'


def session_at(live, car, observed):
    # Drive boundaries define parking visits. Gaps and restarts do not create
    # extra independent sessions. Use telemetry points if event rebuild lags.
    row = live.execute("""
        SELECT ts FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ?
        AND source='tessie_api' AND (upper(shift_state) IN ('D','R')
              OR abs(speed_kmh)>2 OR lower(state) IN ('driving','drive')) ORDER BY ts DESC LIMIT 1
    """, (car, observed-14*DAY, observed)).fetchone()
    return str(row[0]) if row is not None else 'drive-boundary-unverified'


def predicted_value(curve, label, target, model):
    if label == 'coldest12':
        points = [curve.project(curve.issued_at + step*900, model)[0] for step in range(49)]
        return None if any(point is None for point in points) else min(points)
    return curve.project(target, model)[0]


def issue(store, live, row, curve, cards, *, weather_metadata=None, benchmarks=None):
    from . import thermal_ranges

    at, car = curve.issued_at, row['car_id']
    bucket = int(at//3600)
    if store.execute('SELECT 1 FROM thermal_issues WHERE car=? AND bucket=? AND scenario=?',
                     (car, bucket, curve.scenario)).fetchone():
        return 0
    start = {field: row[field] for field in thermal.FIELDS}
    start['id'] = row['id']
    weather = {'inputs_f': curve.weather, 'retention_rate': curve.retention_rate,
               'retention_evidence': curve.retention_samples, **(weather_metadata or {})}
    if curve.level1_selection is not None:
        weather['level1_selection'] = {key: curve.level1_selection[key] for key in
                                       ('input_gate', 'issue_band', 'outlook_weather_coverage')}
    records = []
    session = session_at(live, car, row['ts']) if curve.model != 'unavailable' else 'drive-boundary-unverified'
    for label, card in cards.items():
        target = card.get('target_ts')
        if target is None:
            target = at + (12 if label == 'coldest12' else int(label[1:]) if label.startswith('h') else 0)*3600
        end = at + 12*3600 if label == 'coldest12' else target
        prediction = thermal.number(card.get('pack_f'))
        candidates = {}
        record_weather = weather
        served_generation = card.get('generation', curve.generation)
        if prediction is not None:
            candidates['served'] = [served_generation, prediction]
            for model, generation in (
                    ('persistence', '5.1-persistence'), ('retention', curve.retention_generation),
                    ('charging_retention', curve.level1_fit.generation if curve.level1_fit else None)):
                if generation is None:
                    continue
                point = predicted_value(curve, label, target, model)
                if point is not None:
                    candidates[model] = [generation, round(point, 1)]
            candidates.update((benchmarks or {}).get(label, {}))
            if label == 'coldest12' and 'charging_retention' in candidates:
                candidate = thermal_ranges.charging_card(curve, card, label)
                if candidate:
                    record_weather = dict(weather, charging_minimum_band=band(candidate['outside_f']),
                                          charging_minimum_at=candidate['target_ts'])
        limits = card.get('range_f') or (None, None)
        records.append((car, bucket, at, row['ts'], target, end, curve.observed_state,
                        curve.scenario, band(card.get('outside_f')), label, json.dumps(start),
                        json.dumps(record_weather), served_generation, json.dumps(candidates), *limits,
                        'PENDING' if prediction is not None else 'EXCLUDED',
                        None if prediction is not None else f'forecast unavailable: {curve.observed_state}', session))
    with store:
        before = store.total_changes
        store.executemany("""INSERT OR IGNORE INTO thermal_issues
            (car,bucket,issued_at,observed_at,target_at,window_end,observed_state,scenario,band,label,
             telemetry,weather,served_model,predictions,low_f,high_f,status,reason,session)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", records)
        return store.total_changes-before


def outcome(live, forecast):
    start, issue_time, end = (forecast[name] for name in ('observed_at', 'issued_at', 'window_end'))
    rows = live.execute(f"""SELECT {','.join(thermal.FIELDS)},raw_json FROM telemetry
        WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ? ORDER BY ts""",
        (forecast['car'], start, end+TARGET_TOLERANCE)).fetchall()
    targets = [row for row in rows if row['ts'] > issue_time and abs(row['ts']-end) <= TARGET_TOLERANCE]
    if not start <= issue_time < end or not rows or rows[0]['ts'] != start or not targets:
        return None, None, 'missing issue anchor or target telemetry'
    target = min(targets, key=lambda row: (abs(row['ts']-end), row['ts']))
    path_end = max(end, target['ts'])
    if forecast['observed_state'] == 'passive_level1':
        # Verify charging through the horizon even when the nearest pack
        # reading is just before it. An ambiguous completion is excluded.
        boundary = next((row for row in targets if row['ts'] >= end), None)
        if boundary is None:
            return None, None, 'missing post-target charging-state telemetry'
        path_end = max(path_end, boundary['ts'])
    path = [row for row in rows if row['ts'] <= path_end]
    if len(path) < 3 or any(not 0 < b['ts']-a['ts'] <= thermal.MAX_GAP for a,b in zip(path,path[1:])):
        return None, None, 'unverified interval due to telemetry gap or duplicate'
    for row in path:
        if not thermal.timestamp_verified(row) or thermal.number(row['battery_temp_c']) is None:
            return None, None, 'missing verified measured temperature or vehicle timestamp'
        if thermal.classify(row) != forecast['observed_state']:
            return None, None, 'observed operating-state transition'
    actual = target
    if forecast['label'] == 'coldest12':
        in_window = [row for row in path if issue_time <= row['ts'] <= end]
        if (not in_window or in_window[0]['ts']-issue_time > thermal.MAX_GAP
                or end-in_window[-1]['ts'] > thermal.MAX_GAP):
            return None, None, 'missing telemetry at minimum-window boundary'
        actual = min(in_window, key=lambda row: row['battery_temp_c'])
    return thermal.fahrenheit(actual['battery_temp_c']), actual['ts'], 'verified measured outcome'


def resolve(store, live, now):
    due = store.execute("""SELECT * FROM thermal_issues WHERE status='PENDING' AND window_end+?<=?
        ORDER BY window_end LIMIT ?""", (1200, now, MAX_PENDING)).fetchall()
    results = []
    for row in due:
        actual, observed, reason = outcome(live, row)
        signed = None if actual is None else actual-json.loads(row['predictions'])['served'][1]
        results.append(('EXCLUDED' if actual is None else 'SCORED', reason, actual, observed, now,
                        signed, None if signed is None else abs(signed), row['id']))
    with store:
        store.executemany("""UPDATE thermal_issues SET status=?,reason=?,actual_f=?,actual_at=?,
            resolved_at=?,signed_error_f=?,absolute_error_f=? WHERE id=? AND status='PENDING'""", results)
    return len(results)


def correct_live_source_outcomes(store, live, now):
    """Record the reviewed December 2 corrections in one idempotent transaction."""
    corrected = []
    with store:
        store.execute('BEGIN IMMEDIATE')
        for issue_id in LIVE_SOURCE_REPAIR_IDS:
            if store.execute('SELECT 1 FROM thermal_outcome_corrections WHERE issue_id=?',
                             (issue_id,)).fetchone():
                continue
            row = store.execute('SELECT * FROM thermal_issues WHERE id=?', (issue_id,)).fetchone()
            if (row is None or row['status'] != 'EXCLUDED'
                    or row['reason'] != 'observed operating-state transition'
                    or row['label'] not in ('h1', 'h3', 'h6', 'departure')
                    or row['window_end'] + 1200 > now):
                raise ValueError(f'Unexpected original disposition for thermal issue {issue_id}')
            actual, observed, reason = outcome(live, row)
            if actual is None:
                raise ValueError(f'Thermal issue {issue_id} failed live-source verification: {reason}')
            signed = actual - json.loads(row['predictions'])['served'][1]
            result = ('SCORED', reason, actual, observed, now, signed, abs(signed))
            previous = {key: row[key] for key in DISPOSITION_FIELDS}
            store.execute('INSERT INTO thermal_outcome_corrections VALUES(?,?,?,?,?)',
                          (issue_id, now, 'verified-live-source-v1', json.dumps(previous),
                           json.dumps(dict(zip(DISPOSITION_FIELDS, result)))))
            store.execute("""UPDATE thermal_issues SET status=?,reason=?,actual_f=?,actual_at=?,
                resolved_at=?,signed_error_f=?,absolute_error_f=? WHERE id=?""", (*result, issue_id))
            corrected.append(issue_id)
    return corrected


def independent(rows):
    """Use at most one nonoverlapping outcome per observed parking visit."""
    seen = set()
    end = -math.inf
    for row in sorted(rows, key=lambda item: (item['issued_at'], item['id'])):
        session = row['session']
        if session in seen or session == 'drive-boundary-unverified' or row['issued_at'] < end:
            continue
        seen.add(session)
        end = row['window_end']+TARGET_TOLERANCE
        yield row


def metrics(rows, model):
    pairs = [(row, json.loads(row['predictions'])[model][1]) for row in rows]
    errors = [row['actual_f']-value for row,value in pairs]
    intervals = [row['low_f'] <= row['actual_f'] <= row['high_f'] for row,_ in pairs
                 if model == 'served' and row['low_f'] is not None and row['high_f'] is not None]
    return {'windows': len(rows), 'sessions': len({row['session'] for row in rows}),
            'mae_f': statistics.mean(map(abs, errors)), 'rmse_f': math.sqrt(statistics.mean(e*e for e in errors)),
            'bias_actual_minus_forecast_f': statistics.mean(errors), 'interval_windows':len(intervals),
            'interval_coverage': statistics.mean(intervals) if intervals else None}


def cohort(store, car, scenario, now):
    return store.execute("""SELECT * FROM thermal_issues WHERE car=? AND scenario=?
        AND status='SCORED' AND resolved_at<? AND issued_at>=? AND actual_at<?
        ORDER BY issued_at""", (car, scenario, now, now-60*DAY, now)).fetchall()


def paired(rows, generation):
    groups = defaultdict(list)
    for row in rows:
        candidates = json.loads(row['predictions'])
        if candidates.get('retention', [None])[0] == generation and 'persistence' in candidates:
            groups[row['band'], row['label']].append(row)
    return {key: list(independent(group)) for key, group in groups.items()}


def degraded(rows, generation):
    # Look for a material loss on both chronological halves of the same
    # temperature band and horizon. Persistence is the conservative rollback.
    for group in paired(rows, generation).values():
        if len(group) < 12:
            continue
        halfway = len(group)//2
        if all(metrics(block, 'retention')['mae_f'] > max(
                metrics(block, 'persistence')['mae_f'] * 1.2,
                metrics(block, 'persistence')['mae_f'] + .5)
               for block in (group[:halfway], group[halfway:])):
            return True
    return False


def planning_range(rows, card, label, curve=None, telemetry=None, *, candidate=False):
    from . import thermal_ranges

    # Scope and transition checks require the issue-time trajectory and telemetry.
    if curve is not None and telemetry is not None:
        thermal_ranges.apply(rows, card, label, curve, telemetry, candidate=candidate)


def summary(rows, generation, now):
    by_scope = defaultdict(list)
    for row in rows:
        if row['served_model'] == generation:
            by_scope[row['band'],row['label']].append(row)
    result = {}
    for (temp_band, label), group in sorted(by_scope.items()):
        selected = list(independent(group))
        if selected:
            result[f'{temp_band}/{label}'] = dict(metrics(selected,'served'),
                evidence_age_days=round((now-selected[-1]['issued_at'])/DAY,2))
    comparisons = defaultdict(list)
    for row in rows:
        candidates = json.loads(row['predictions'])
        for model, (model_generation, _) in candidates.items():
            if model != 'served' and 'persistence' in candidates:
                comparisons[(row['band'],row['label'],model,model_generation)].append(row)
    paired_scores = []
    for (temp_band, label, model, model_generation), group in sorted(comparisons.items()):
        matched = list(independent(group))
        if matched:
            comparison = {'band':temp_band,'label':label,'model':model,
                          'generation':model_generation,'metrics':metrics(matched,model),
                          'persistence_on_same_windows':metrics(matched,'persistence')}
            if model == 'charging_retention' and all('retention' in json.loads(row['predictions']) for row in matched):
                comparison['retention_on_same_windows'] = metrics(matched, 'retention')
            paired_scores.append(comparison)
    return {'status':'COLLECTING' if not result else 'EVALUATING', 'verified_windows':len(rows),
            'independent_sessions':len({row['session'] for row in rows if row['session'] != 'drive-boundary-unverified'}),
            'served_generation_metrics':result, 'paired_model_metrics':paired_scores}


def read_cohort(car, scenario, now):
    path = config.DATA_DIR / 'thermal-v5.1-outcomes.sqlite3'
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.15)) as store:
            store.row_factory = sqlite3.Row
            return cohort(store, car, scenario, now)
    except (OSError, sqlite3.Error):
        return []


def approved_curve(curve, car, previous):
    from . import approved_thermal_v5, thermal_calibration

    # Standalone corrections need a reviewed 3h and 6h anchor for the same
    # baseline and sufficient prospective coverage on that baseline.
    if curve.model != 'retention':
        return curve
    cards = [curve.card(3), curve.card(6)]
    for card in cards:
        label = f"h{card['hours']}"
        if not coverage_supported(previous, card, label):
            return curve
    status = thermal_calibration.vehicle_status(car, curve.issued_at)
    thermal_calibration.apply_ranges(cards, {}, status, car, curve.scenario, True, curve.issued_at)
    before = [card['pack_f'] for card in cards]
    approved_thermal_v5.apply(cards, car, curve.scenario, curve.issued_at)
    evidence = [card.get('range_evidence') or {} for card in cards]
    if any(item.get('basis') != 'approved prospective passive thermal correction' for item in evidence):
        return curve
    offsets = tuple((card['hours'], card['pack_f'] - point) for card, point in zip(cards,before))
    candidate = replace(curve, model='approved_retention', correction=((0,0),*offsets,(12,0)),
                        generation=curve.generation+'/'+ '+'.join(item['generation'] for item in evidence),
                        source=curve.source+' · approved V5 thermal correction')
    current = curve.pack_f
    for step in range(48):
        stamp = curve.issued_at+step*900
        ambient = curve.ambient(stamp+450)[0]
        point = candidate.project(stamp+900)[0]
        if not min(current,ambient)-.01 <= point <= max(current,ambient)+.01:
            return curve
        current = point
    return candidate


def coverage_supported(rows, card, label):
    matches = [row for row in rows if row['label'] == label and row['band'] == band(card.get('outside_f'))
               and row['served_model'] == card['generation'] and row['low_f'] is not None
               and row['high_f'] is not None]
    outcomes = list(independent(matches))
    return len(outcomes) >= 20 and metrics(outcomes, 'served')['interval_coverage'] >= .8


LEVEL1_LABELS = ('h1', 'h3', 'h6', 'h12', 'coldest12')
LEVEL1_REQUIRED_WINDOWS = 20
LEVEL1_REQUIRED_DAYS = 7
LEVEL1_MIN_IMPROVEMENT = .05
LEVEL1_MAX_BIAS_F = 1.5


def level1_review(previous, generation, issue_band):
    groups = defaultdict(list)
    for row in previous:
        candidates = json.loads(row['predictions'])
        if candidates.get('charging_retention', [None])[0] != generation:
            continue
        if not {'retention', 'persistence'} <= candidates.keys():
            continue
        inputs = json.loads(row['weather']).get('level1_selection') or {}
        if inputs.get('input_gate') == 'eligible' and inputs.get('issue_band') == issue_band:
            groups[row['label']].append(row)
    review = {}
    for label in LEVEL1_LABELS:
        matched = list(independent(groups[label]))
        days = len({int(row['issued_at']//DAY) for row in matched})
        result = review[label] = {'windows': len(matched), 'days': days, 'qualified': False}
        if not matched:
            continue
        models = ('persistence', 'retention', 'charging_retention')
        scores = result['matched_metrics'] = {model: metrics(matched, model) for model in models}
        if len(matched) < LEVEL1_REQUIRED_WINDOWS or days < LEVEL1_REQUIRED_DAYS:
            continue
        half = len(matched)//2
        result['qualified'] = (
            abs(scores['charging_retention']['bias_actual_minus_forecast_f']) <= LEVEL1_MAX_BIAS_F
            and all(metrics(block, 'charging_retention')['mae_f'] <
                    (1-LEVEL1_MIN_IMPROVEMENT) * min(metrics(block, model)['mae_f'] for model in models[:2])
                    for block in (matched[:half], matched[half:])))
    return review


def select_level1(curve, row, previous):
    fit = curve.level1_fit
    issue_band = band(curve.ambient_f)
    coverage = curve.weather_coverage(curve.issued_at + level1.HORIZON_HOURS*3600)
    input_gate = 'eligible'
    if fit is None:
        input_gate = 'missing_pack_temperature' if curve.pack_f is None else (
            'missing_outside_temperature' if curve.ambient_f is None else 'no_local_fit')
    elif fit.heat_f_per_kwh <= 0:
        input_gate = 'no_positive_fitted_heat'
    elif not fit.power_min_kw <= curve.level1_power_kw <= fit.power_max_kw:
        input_gate = 'power_outside_training_range'
    elif coverage < .9:
        input_gate = 'insufficient_hourly_weather'
    elif (remaining := thermal.number(row['minutes_to_full_charge'])) is not None and (
            0 < remaining < level1.HORIZON_HOURS*60):
        input_gate = 'charge_completion_expected_within_outlook'
    review = level1_review(previous, fit.generation, issue_band) if fit else {}
    qualified = bool(review and all(result['qualified'] for result in review.values()))
    reason = input_gate if input_gate != 'eligible' else (
        'matched_prospective_improvement' if qualified else 'prospective_evidence_below_gate')
    curve.level1_selection = {
        'status': 'SERVED' if input_gate == 'eligible' and qualified else ('SHADOW' if fit else 'UNAVAILABLE'),
        'reason': reason, 'input_gate': input_gate, 'issue_band': issue_band,
        'served_model': curve.model, 'candidate_model': 'charging_retention',
        'candidate_generation': fit.generation if fit else None,
        'training_sessions': fit.sessions if fit else 0, 'training_days': fit.days if fit else 0,
        'heat_f_per_kwh': fit.heat_f_per_kwh if fit else None,
        'power_kw': curve.level1_power_kw, 'horizon_hours': level1.HORIZON_HOURS,
        'outlook_weather_coverage': round(coverage, 3), 'prospective': review,
        'assumption': 'Level 1 charging continues at the observed input power with heater and climate off.',
        'requirements_per_horizon': {'windows': LEVEL1_REQUIRED_WINDOWS, 'days': LEVEL1_REQUIRED_DAYS,
                                     'mae_improvement': LEVEL1_MIN_IMPROVEMENT, 'max_bias_f': LEVEL1_MAX_BIAS_F},
    }
    if curve.level1_selection['status'] == 'SERVED':
        curve.level1_selection['served_model'] = 'charging_retention'
        return replace(curve, model='charging_retention', generation=fit.generation,
                       source=f'Level 1 charging-aware retention ({fit.generation})')
    return curve


def select(row, now, hours):
    curve = thermal.build(row, now, hours)
    previous = read_cohort(row['car_id'], curve.scenario, now) if curve.model != 'unavailable' else []
    if curve.recovery_context is not None:
        return curve, previous
    if curve.observed_state == 'passive_level1':
        return select_level1(curve, row, previous), previous
    if curve.model == 'retention' and degraded(previous, curve.retention_generation):
        curve.model = 'persistence'
        curve.generation = '5.1-persistence'
        curve.source = 'Pack persistence after measured retention degradation'
    return approved_curve(curve, row['car_id'], previous), previous


def recorded_benchmarks(live, row, issued):
    # These come from the existing collector audit, before any target reading.
    # Restrict the anchor offset so both systems share one target tolerance.
    if abs(issued-row['ts']) > 120:
        return {}
    result = defaultdict(dict)
    for model, generation, horizon, value in live.execute("""
        SELECT model_name,generation,horizon_minutes,predicted_value FROM prediction_audit
        WHERE source_telemetry_id=? AND model_name IN ('pack_temp_60m','pack_temp_180m')
        AND target_field='battery_temp_c' AND predicted_at=? ORDER BY generation DESC
    """, (row['id'], row['ts'])):
        temperature = thermal.number(value)
        if temperature is not None and horizon in (60, 180):
            result[f'h{horizon//60}'].setdefault('tree', [f'{model}/{generation}', thermal.fahrenheit(temperature)])
    for target, generation, horizon, value in live.execute('''
        SELECT target_name,generation,horizon_minutes,predicted_value FROM neural_v4_audit
        WHERE source_telemetry_id=? AND target_name IN ('pack_60m','pack_180m')
        AND target_field='battery_temp_c' AND predicted_at=? ORDER BY generation DESC
    ''', (row['id'], row['ts'])):
        temperature = thermal.number(value)
        if temperature is not None and horizon in (60,180):
            result[f'h{horizon//60}'].setdefault('neural', [f'{target}/{generation}', thermal.fahrenheit(temperature)])
    return result


def record(row, curve, cards, weather):
    from . import db
    try:
        with closing(open_ledger()) as store, closing(db.connect()) as live:
            already_issued = store.execute(
                'SELECT 1 FROM thermal_issues WHERE car=? AND bucket=? AND scenario=?',
                (row['car_id'], int(curve.issued_at//3600), curve.scenario)).fetchone()
            resolved = resolve(store, live, curve.issued_at)
            if already_issued:
                return {'status': 'READY', 'issued': 0, 'resolved': resolved}
            count = issue(store, live, row, curve, cards,
                          weather_metadata={key: weather.get(key) for key in ('source', 'status', 'fetched_at')},
                          benchmarks=recorded_benchmarks(live, row, curve.issued_at)
                          if curve.model != 'unavailable' else None)
        return {'status': 'READY', 'issued': count, 'resolved': resolved}
    except (OSError, sqlite3.Error):
        return {'status': 'UNAVAILABLE', 'issued': 0, 'resolved': 0}


def resolve_scheduled():
    """Retry pending resolution from the existing calibration timer."""
    import time
    primary = config.DB_PATH
    path = config.DATA_DIR / 'thermal-v5.1-outcomes.sqlite3'
    if not path.is_file():
        return
    try:
        with closing(open_ledger(path)) as store, closing(sqlite3.connect(
                primary.as_uri()+'?mode=ro', uri=True, timeout=1)) as live:
            live.row_factory = sqlite3.Row
            count = resolve(store, live, time.time())
            print(f'Thermal V5.1 pending outcomes resolved: {count}')
    except (OSError, sqlite3.Error) as error:
        print(f'Thermal V5.1 outcome resolution unavailable: {type(error).__name__}')
