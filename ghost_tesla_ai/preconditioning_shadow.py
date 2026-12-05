"""Development-only duration-aware pack heating evidence and fit."""
from __future__ import annotations

import bisect
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import tempfile
import time

from . import config, level1_thermal, thermal_trajectory as thermal

HORIZONS = (1, 3, 5, 10, 15, 20, 30)
MAX_GAP = 125
TARGET_LATE = 30
MIN_TRAIN_EVENTS = 40
MIN_TEST_EVENTS = 20
MIN_DAYS = 7
REFRESH = 3600
DAY = 86400
QUANTIZATION_C = .25
POLICY = 'preconditioning-duration-shadow-v1'
FIELDS = ('id,ts,car_id,source,state,shift_state,speed_kmh,battery_heater_on,climate_on,'
          'preconditioning,battery_temp_c,inside_temp_c,outside_temp_c,battery_level,'
          'plugged_in,charging_state,charger_voltage,charger_power_kw,charge_input_kw')


def classify(row):
    if moving(row):
        return 'driving', None
    if (row['shift_state'] != 'P' or row['speed_kmh'] is None
            or row['state'] not in ('online', 'awake', 'charging')):
        return 'unknown', None
    charge = str(row['charging_state']).lower()
    if charge == 'charging':
        try:
            raw = json.loads(row['raw_json'] or '{}')['state']
            if not isinstance(raw, dict):
                return 'unverified_heat', None
        except (KeyError, TypeError, ValueError):
            return 'unverified_heat', None
        signals = raw.get('charge_state', raw)
        if not isinstance(signals, dict):
            return 'unverified_heat', None
        voltage = row['charger_voltage'] or 0
        power = row['charge_input_kw'] or 0
        if (signals.get('fast_charger_present') in (True, 1)
                or max(row['charger_power_kw'] or 0, power) >= 20):
            return 'dc_fast_charge', None
        if row['plugged_in'] == 1 and 90 <= voltage <= 135 and .15 < power <= 2:
            context = 'level1'
        elif row['plugged_in'] == 1 and 190 <= voltage <= 260 and (signals.get('charger_phases') or 0) > 0 and power > .15:
            context = 'other_ac'
        else:
            return 'unknown_charging', None
    elif row['plugged_in'] == 1 and charge in ('complete', 'completed', 'stopped'):
        # A heater can draw shore power before Tesla enters the Charging state.
        context = 'plugged_idle'
    elif row['plugged_in'] == 0 and charge == 'disconnected':
        context = 'unplugged'
    else:
        return 'unknown', None
    if row['battery_heater_on'] == 1:
        if (not thermal.timestamp_verified(row)
                or thermal.number(row['battery_temp_c']) is None):
            return 'unverified_heat', None
        return ('combined_heat' if row['climate_on'] == 1 else 'direct_heat'), context
    if row['battery_heater_on'] != 0:
        return 'unknown_heater', context
    return ('cabin_only' if row['climate_on'] == 1 or row['preconditioning'] == 1 else 'heater_off'), context


def moving(row):
    return (row['shift_state'] in ('D', 'R', 'N')
            or row['speed_kmh'] is not None and abs(row['speed_kmh']) > 2
            or row['state'] in ('drive', 'driving'))


def labels(samples):
    """Return measured pairs inside one uninterrupted direct-heating event."""
    times = [row['ts'] for row in samples]
    for index, origin in enumerate(samples[:-1]):
        for horizon in HORIZONS:
            target = origin['ts'] + horizon*60
            j = bisect.bisect_left(times, target, index+1)
            if j < len(times) and times[j] - target <= TARGET_LATE:
                yield horizon, index, j


def events_from_rows(rows):
    inventory = Counter()
    events = []
    active = {}
    previous = {}

    def close(key, reason, following=None):
        event = active.pop(key, None)
        if event is None:
            return
        event['end_reason'] = reason
        if following is not None and 0 < following['ts']-event['samples'][-1]['ts'] <= MAX_GAP:
            event['first_nonheating_observed_at'] = following['ts']
            event['first_nonheating_id'] = following['id']
        events.append(event)

    for row in rows:
        key = row['car_id'], row['source']
        last = previous.get(key)
        state, context = classify(row) if row['battery_heater_on'] == 1 else (
            'driving' if moving(row) else
            'cabin_only' if row['battery_heater_on'] == 0 and
            (row['climate_on'] == 1 or row['preconditioning'] == 1) else
            'heater_off' if row['battery_heater_on'] == 0 else 'unknown_heater', None)
        inventory[state] += 1
        continuous = last is not None and 0 < row['ts']-last['ts'] <= MAX_GAP
        if not continuous:
            close(key, 'gap_or_no_boundary')
        previous[key] = row
        if state not in ('combined_heat', 'direct_heat'):
            close(key, state, row if row['battery_heater_on'] == 0 else None)
            continue
        if key not in active:
            active[key] = {'source': row['source'], 'first_heating_id': row['id'],
                           'first_heating_observed_at': row['ts'],
                           'prior_observation_at': last['ts'] if continuous else None,
                           'samples': []}
        sample = {k: row[k] for k in ('id', 'ts', 'battery_temp_c', 'outside_temp_c',
                  'inside_temp_c', 'battery_level', 'climate_on', 'battery_heater_on',
                  'preconditioning', 'charging_state', 'plugged_in', 'charge_input_kw',
                  'charger_power_kw', 'charger_voltage')}
        sample.update(heating_state=state, charge_context=context,
                      observed_heating_seconds=row['ts']-active[key]['first_heating_observed_at'])
        active[key]['samples'].append(sample)
    for key in list(active):
        close(key, 'observation_ends')
    return events, inventory


def day(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def delta(origin, target):
    return target['battery_temp_c']-origin['battery_temp_c']


def error_metrics(errors):
    if not errors:
        return None
    errors = [value*1.8 for value in errors]
    return {'mae_f': statistics.mean(map(abs, errors)),
            'rmse_f': math.sqrt(statistics.mean(value*value for value in errors)),
            'bias_f': statistics.mean(errors)}


def basis(origin, elapsed, rate):
    """Ambient relaxation plus a positive, ramp-limited heat contribution."""
    pack, ambient, soc = (origin[k] for k in ('battery_temp_c','outside_temp_c','battery_level'))
    if thermal.number(ambient) is None or thermal.number(soc) is None:
        return None
    hours = elapsed/3600
    passive = ambient + (pack-ambient)*math.exp(-rate*hours)
    # Integrate a first-order turn-on ramp through the existing retention response.
    inverse_tau = 30.0  # two-minute ramp time constant, fixed before fitting
    warmup_fraction = math.exp(-inverse_tau*origin['observed_heating_seconds']/3600)
    ramp = level1_thermal.response(rate, hours) - warmup_fraction * (
        math.exp(-rate*hours)-math.exp(-inverse_tau*hours))/(inverse_tau-rate)
    charge = origin['charge_context']
    power = min(2, max(0, origin['charge_input_kw'] or 0)) if charge == 'level1' else 0
    terms = (1, min(1, max(0, (25-pack)/25)), min(1, max(0, (pack-ambient)/35)),
             min(1, max(0, (100-soc)/100)), power/2, float(charge=='plugged_idle'),
             float(charge=='other_ac'), float(origin['climate_on']==1))
    return passive, [max(0, ramp)*value for value in terms]


def collect_metrics(events):
    by_horizon = {h: [] for h in HORIZONS}
    for event in events:
        grouped = {h: [] for h in HORIZONS}
        samples = event['samples']
        for horizon, i, j in labels(samples):
            grouped[horizon].append((samples[i], samples[j]))
        event['last_heating_observed_at'] = samples[-1]['ts']
        event['eligible_labels'] = {str(h): len(pairs) for h, pairs in grouped.items()}
        for h, pairs in grouped.items():
            if pairs:
                by_horizon[h].append((event['first_heating_id'], len(pairs), *pairs[0]))
    return by_horizon


def add_post_heat(connection, events, car, now):
    """Record observed off-phase changes separately. Never use them as heat labels."""
    for event in events:
        onset = event.get('first_nonheating_observed_at')
        if onset is None:
            continue
        rows = connection.execute(f"""SELECT {FIELDS}, raw_json FROM telemetry
            WHERE car_id=? AND source=? AND ts BETWEEN ? AND ? ORDER BY ts,id""",
            (car, event['source'], onset, min(now, onset+30*60)))
        off = []
        for row in rows:
            if ((off and not 0 < row['ts']-off[-1]['ts'] <= MAX_GAP)
                    or row['shift_state'] != 'P' or row['speed_kmh'] is None
                    or abs(row['speed_kmh']) > 2 or row['state'] not in ('online','awake','charging')
                    or row['battery_heater_on'] != 0 or not thermal.timestamp_verified(row)
                    or thermal.number(row['battery_temp_c']) is None):
                break
            off.append({k: row[k] for k in ('id','ts','battery_temp_c','inside_temp_c',
                                           'outside_temp_c','climate_on','charging_state','charge_input_kw')})
        event['post_heat'] = off


def fit_shadow(by_horizon, retention_fit):
    """Fit a single bounded response using earlier event-days only."""
    if retention_fit is None:
        return None, 'No same-vehicle thermal reference available'
    candidates = {}
    for h, values in by_horizon.items():
        rows = [(event, origin, target) for event, _, origin, target in values
                if basis(origin, h*60, retention_fit.retention_rate) is not None]
        if len(rows) >= MIN_TRAIN_EVENTS+MIN_TEST_EVENTS:
            candidates[h] = sorted(rows, key=lambda row: row[1]['ts'])
    if not candidates:
        return None, 'Insufficient independent events for chronological training and holdout'
    # A single day split applies to every horizon and every row of a visit.
    event_days = {}
    for rows in candidates.values():
        for event, origin, target in rows:
            first, last = event_days.get(event, (day(origin['ts']), day(target['ts'])))
            event_days[event] = (min(first, day(origin['ts'])), max(last, day(target['ts'])))
    all_days = sorted({day(origin['ts']) for rows in candidates.values() for _, origin, _ in rows})
    eligible = {}
    for cutoff in reversed(all_days[MIN_DAYS:-MIN_DAYS+1]):
        split = {}
        for h, rows in candidates.items():
            train = [row for row in rows if event_days[row[0]][1] < cutoff]
            test = [row for row in rows if event_days[row[0]][0] >= cutoff]
            if (len(train) >= MIN_TRAIN_EVENTS and len(test) >= MIN_TEST_EVENTS
                    and len({day(row[1]['ts']) for row in train}) >= MIN_DAYS
                    and len({day(row[1]['ts']) for row in test}) >= MIN_DAYS
                    and min(row[1]['ts'] for row in test) > retention_fit.trained_through):
                split[h] = train, test
        if len(split) > len(eligible):
            eligible = split
    if not eligible:
        return None, 'Insufficient separated visit-days and post-reference holdout'
    import numpy as np
    from scipy.optimize import least_squares

    rate = retention_fit.retention_rate
    packed = [(event, a, b, h) for h, (train, _) in eligible.items() for event, a, b in train]
    weights = Counter(row[0] for row in packed)
    passive, x = zip(*(basis(a, h*60, rate) for _, a, _, h in packed))
    design = np.asarray(x)
    observed = np.asarray([b['battery_temp_c'] for _, _, b, _ in packed])-passive
    importance = np.asarray([1/math.sqrt(weights[row[0]]) for row in packed])

    def residual(coefficients):
        error = design @ coefficients-observed
        # A change smaller than one sensor step carries little directional information.
        return np.r_[importance*np.sign(error)*np.maximum(abs(error)-QUANTIZATION_C, 0),
                     .08*coefficients]

    result = least_squares(residual, np.ones(design.shape[1]), bounds=(0, 120), max_nfev=100)
    if not result.success:
        return None, 'Constrained fit did not converge'
    scores = {}
    for h, (train, test) in eligible.items():
        errors = {'candidate': [], 'persistence': [], 'passive_retention': []}
        for _, origin, target in test:
            passive, terms = basis(origin, h*60, rate)
            actual = target['battery_temp_c']
            errors['candidate'].append(passive + sum(a*b for a,b in zip(result.x,terms))-actual)
            errors['persistence'].append(origin['battery_temp_c']-actual)
            errors['passive_retention'].append(passive-actual)
        scores[h] = {'train_events': len(train), 'test_events': len(test),
                     'test_days': len({day(row[1]['ts']) for row in test}),
                     'holdout_from': min(row[1]['ts'] for row in test),
                     'holdout_through': max(row[2]['ts'] for row in test),
                     'errors': {name: error_metrics(values) for name,values in errors.items()}}
    membership = [(h, [row[0:1]+(row[1]['id'],row[2]['id']) for row in train])
                  for h, (train, _) in sorted(eligible.items())]
    artifact = {'status': 'SHADOW_ONLY', 'policy': POLICY, 'retention_rate': rate,
                'coefficients': result.x.tolist(), 'training_membership': membership,
                'retrospective_holdout': scores}
    artifact['generation'] = hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()
    return artifact, 'Chronological holdout available. Prospective qualification and approval pending.'


def run(path=None, output=None, now=None, *, force=False):
    now = time.time() if now is None else now
    path = Path(path or config.DB_PATH)
    output = Path(output or config.DATA_DIR/'preconditioning-shadow.json')
    try:
        with output.open() as handle:
            saved = json.load(handle)
        if not force and saved.get('policy') == POLICY and 0 <= now-saved['checked_at'] < REFRESH:
            return {'status': 'cached', 'checked_at': saved['checked_at']}
    except (OSError, ValueError, KeyError):
        pass
    since = now-config.TRAIN_LOOKBACK_DAYS*DAY
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        car = connection.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api'
                                  ORDER BY ts DESC LIMIT 1""").fetchone()
        if car is None:
            return {'status': 'waiting_for_live_vehicle'}
        car = car['car_id']
        reports = {}
        for source in ('tessie_api', 'tessie_history'):
            rows = connection.execute(f"""SELECT {FIELDS},
                CASE WHEN battery_heater_on=1 THEN raw_json END AS raw_json
                FROM telemetry INDEXED BY idx_telemetry_source_ts
                WHERE source=? AND ts BETWEEN ? AND ? AND car_id=? ORDER BY ts,id""",
                (source,since,now,car))
            events, inventory = events_from_rows(rows)
            add_post_heat(connection, events, car, now)
            series = collect_metrics(events)
            reports[source] = {'events': events, 'event_count': len(events), 'inventory': dict(inventory),
                               'horizons': {h: {'labels': sum(row[1] for row in pairs), 'events': len(pairs),
                                   'days': len({day(row[2]['ts']) for row in pairs}),
                                   'persistence': error_metrics([-delta(a,b) for _,_,a,b in pairs])}
                                   for h,pairs in series.items()}}
            if source == 'tessie_api':
                live_series = series
    candidate, reason = fit_shadow(live_series, level1_thermal.load(car, now))
    report = {'policy': POLICY, 'checked_at': now, 'lookback_start': since,
              'status': 'SHADOW_ONLY' if candidate else 'COLLECTING',
              'reason': reason, 'sources': reports, 'candidate': candidate}
    # Atomically publish a private, sidecar-only report. Nothing serves this model.
    with tempfile.NamedTemporaryFile(mode='w', dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(report, handle, allow_nan=False, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    return {'status': report['status'], 'reason': reason,
            'live_events': reports['tessie_api']['event_count'],
            'horizons': reports['tessie_api']['horizons']}


if __name__ == '__main__':
    print(json.dumps(run(), separators=(',', ':')), flush=True)
