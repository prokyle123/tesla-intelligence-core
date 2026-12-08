"""Chronological, shadow-only pack-temperature research on archived visits."""
import hashlib
import itertools
import json
import math
import statistics

DAY = 86400
HORIZONS = {'h1': 1, 'h3': 3, 'h6': 6}
STATES = {'passive_level1': 'level1', 'parked_unplugged': 'parked',
          'parked_plugged_stopped': 'stopped'}
RATES = (.015, .03, .05, .075, .10, .15, .225, .30)
MIN_VISITS = 20
NEW_VISITS = 4
MAX_VISITS = 96
AMBIENT_SHIFTS = (0, -5, 5)
HEAT_GRID = (0, .5, 1, 2, 3, 5)


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def collect(db, now, thermal, *, research_history=False, lookback_days=90):
    """Use observed drive boundaries, rejecting duplicate and discontinuous segments."""
    car = db.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api'
        AND ts<=? ORDER BY ts DESC LIMIT 1""", (now,)).fetchone()
    groups = {(scope, label): {} for scope in STATES.values() for label in HORIZONS}
    if car is None:
        return groups
    segment = []
    drive = None
    previous = None

    def save():
        if not segment:
            return
        start, pack, ambient, power, _ = segment[0]
        scope = STATES[previous]
        for label, hours in HORIZONS.items():
            end = start + hours*3600
            target = next((row for row in segment if row[0] >= end), None)
            if target and target[0] <= end + thermal.MAX_GAP:
                if research_history and not any(r[4]=='tessie_history' for r in segment if r[0]<=target[0]):
                    continue
                groups[scope, label].setdefault(drive, [start, target[0], pack, ambient, power, target[1]])

    lower = now - lookback_days*DAY
    fields=(*thermal.FIELDS,'raw_json')
    if research_history:
        from ghost_tesla_ai import historical_evidence
        records=historical_evidence.select(db,car[0],lower-DAY,now,fields)
    else:
        query = f"""SELECT {','.join(fields)} FROM telemetry
            WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ? ORDER BY ts,id"""
        records=db.execute(query,(car[0],lower-DAY,now))
    for stamp, samples in itertools.groupby(records,key=lambda row: row['ts']):
        row = next(samples)
        state = thermal.classify(row,research_history=research_history) if next(samples, None) is None else 'duplicate'
        eligible = (state in STATES and drive is not None and stamp >= max(lower, drive+3600)
                    and thermal.timestamp_verified(row) and all(
                        thermal.number(row[key]) is not None for key in ('battery_temp_c', 'outside_temp_c')))
        if segment and (not eligible or state != previous or stamp-segment[-1][0] > thermal.MAX_GAP):
            save()
            segment.clear()
        if state == 'duplicate':
            # The duplicate can hide a drive. Start a new, verified visit.
            drive = None
        elif state == 'driving':
            drive = stamp if thermal.timestamp_verified(row) else None
        elif eligible:
            segment.append([stamp, thermal.fahrenheit(row['battery_temp_c']),
                            thermal.fahrenheit(row['outside_temp_c']),
                            float(row['charge_input_kw']) if state == 'passive_level1' else 0.0,row['source']])
        previous = state
    save()
    return {key: sorted(visits.values())[-MAX_VISITS:] for key, visits in groups.items()}


def validate(item):
    if type(item) is not dict or set(item) != {'scope', 'label', 'rows'}:
        raise ValueError('Invalid archive manifest')
    scope, label, rows = item['scope'], item['label'], item['rows']
    if scope not in STATES.values() or label not in HORIZONS or type(rows) is not list or not MIN_VISITS <= len(rows) <= MAX_VISITS:
        raise ValueError('Invalid archive cohort')
    past = 0
    for row in rows:
        if type(row) is not list or len(row) != 6 or not all(type(v) in (int, float) and math.isfinite(v) for v in row):
            raise ValueError('Invalid archive observation')
        start, end, pack, ambient, power, actual = row
        if (not past < start < end < 5e9 or not 0 <= end-start-HORIZONS[label]*3600 <= 300
                or not all(-100 <= temp <= 150 for temp in (pack, ambient, actual))
                or not (.15 < power <= 2 if scope == 'level1' else power == 0)):
            raise ValueError('Invalid archive bounds or overlapping visits')
        past = end


def predict(row, rate, heat, *, horizon=None):
    start, end, pack, ambient, power, _ = row
    hours=horizon if horizon is not None else (end-start)/3600
    response = -math.expm1(-rate*hours)
    return pack+(ambient-pack+heat*power/rate)*response


def fit(rows, charging, *, horizon=None):
    candidates = []
    for rate in RATES:
        heat = 0
        if charging:
            xs = [-row[4]*math.expm1(-rate*(horizon if horizon is not None else (row[1]-row[0])/3600))/rate for row in rows]
            ys = [row[-1]-predict(row, rate, 0, horizon=horizon) for row in rows]
            heat = min(5, max(0, sum(x*y for x, y in zip(xs, ys))/sum(x*x for x in xs)))
        errors = [row[-1]-predict(row, rate, heat, horizon=horizon) for row in rows]
        candidates.append((statistics.mean(map(abs, errors)), rate, heat, statistics.median(errors)))
    _, rate, heat, bias = min(candidates)
    return {'rate': rate, 'heat': heat, 'residual': bias}


def metrics(errors, width=None):
    return {'visits': len(errors), 'mae_f': statistics.mean(map(abs, errors)),
            'rmse_f': math.sqrt(statistics.mean(error**2 for error in errors)),
            'bias_actual_minus_forecast_f': statistics.mean(errors),
            'coverage': statistics.mean(abs(error) <= width for error in errors) if width is not None else None}


def replay(item):
    validate(item)
    rows = item['rows']
    horizon=HORIZONS[item['label']]
    start_cal, start_test = len(rows)//2, 3*len(rows)//4
    train, calibration, holdout = rows[:start_cal], rows[start_cal:start_test], rows[start_test:]
    charging = item['scope'] == 'level1'
    coefficients = fit(train, charging, horizon=horizon)

    def errors(data, model):
        rate, heat, residual = (model[key] for key in ('rate', 'heat', 'residual'))
        forecasts = {'persistence': lambda row: row[2],
                     'retention_only': lambda row: predict(row, rate, 0, horizon=horizon),
                     'physical': lambda row: predict(row, rate, heat, horizon=horizon),
                     'residual': lambda row: predict(row, rate, heat, horizon=horizon)+residual,
                     'equal_weight_ensemble': lambda row: (row[2]+predict(row, rate, heat, horizon=horizon)+residual)/2}
        return {name: [row[-1]-forecast(row) for row in data] for name, forecast in forecasts.items()}

    scores = {}
    for name, residuals in errors(calibration, coefficients).items():
        absolute = sorted(map(abs, residuals))
        rank = math.ceil(.9*(len(absolute)+1))
        width = absolute[rank-1] if rank <= len(absolute) else None
        scores[name] = {'calibration_half_width_f': width}
    held_out = errors(holdout, coefficients)
    for name, residuals in held_out.items():
        scores[name].update(metrics(residuals, scores[name]['calibration_half_width_f']))
    walk = []
    for index in range(8, start_test-1, 4):
        forward = rows[index:min(index+4, start_test)]
        fitted = fit(rows[:index], charging, horizon=horizon)
        error = errors(forward, fitted)
        walk.append({'train_visits': index, 'test_start': forward[0][0], 'coefficients': fitted,
                     'scores': {name: metrics(values) for name, values in error.items()}})
    worst = sorted(zip(holdout, held_out['residual']), key=lambda pair: -abs(pair[1]))[:3]
    return {'evidence': 'retrospective telemetry replay at issue-time nominal horizon', 'decision': 'SHADOW_ONLY',
            'hypothesis': 'Initial ambient and effective charging warmth explain pack drift beyond persistence.',
            'split_visits': [len(train), len(calibration), len(holdout)],
            'holdout_start': holdout[0][0], 'coefficients': coefficients, 'candidates': scores,
            'walk_forward': walk, 'residual_fits': 1+len(walk),
            'largest_residuals': [{'issue': row[0], 'outside_f': row[3], 'error_f': error} for row, error in worst],
            'limitations': 'Single vehicle. Ambient and power are held at their initial values; the heat term estimates effective warmth.'}


def cuda_config(item):
    return {'label':item['label'],'visits':len(item['rows']),'rates_per_hour':RATES,
            'ambient_delta_f':AMBIENT_SHIFTS,'heat_grid_f_per_kwh':HEAT_GRID if item['scope']=='level1' else (0,)}


def cuda_id(dataset, config):
    return digest(['archive-sensitivity-1',dataset,config])


def cuda_cases(item):
    # Paired finite perturbations on every archived anchor. Parameters are
    # prespecified; measured holdout outcomes do not choose the search range.
    cfg = cuda_config(item)
    for row in item['rows']:
        for rate in cfg['rates_per_hour']:
            for heat in cfg['heat_grid_f_per_kwh']:
                for shift in cfg['ambient_delta_f']:
                    yield row, rate, heat, shift


def cuda_count(item):
    cfg = cuda_config(item)
    return len(item['rows'])*len(RATES)*len(AMBIENT_SHIFTS)*len(cfg['heat_grid_f_per_kwh'])


def cuda_inputs(item, offset, count):
    return [[row[2], math.exp(-rate/4), *([row[3]+shift]*48), *([heat*row[4]]*48)]
            for row, rate, heat, shift in itertools.islice(cuda_cases(item), offset, offset+count)]

def cuda_summary(item, paths, offset):
    hours = HORIZONS[item['label']]
    sums = {name: 0.0 for name in ('ambient_cold', 'ambient_warm', 'charging_warmth')}
    counts = dict.fromkeys(sums, 0)
    for (row, rate, heat, shift), path in zip(itertools.islice(cuda_cases(item), offset, None), paths):
        endpoint = path[hours*4-1]
        decay = math.exp(-rate/4)
        response = 1-decay**(hours*4)
        if shift:
            key = 'ambient_warm' if shift > 0 else 'ambient_cold'
            reference = row[3]+(row[2]-row[3])*decay**(hours*4)
            reference += heat*row[4]/4*response/(1-decay)
        elif heat:
            key = 'charging_warmth'
            reference = row[3]+(row[2]-row[3])*decay**(hours*4)
        else:
            continue
        sums[key] += endpoint-reference
        counts[key] += 1
    return {name: [sums[name], n] for name, n in counts.items() if n}


def combine_sensitivity(records):
    sums, counts = {}, {}
    for record in records:
        for key, (total, count) in record.items():
            sums[key] = sums.get(key, 0)+total
            counts[key] = counts.get(key, 0)+count
    return {key: {'mean_delta_f': sums[key]/count, 'paths': count}
            for key, count in counts.items()}


def check_sensitivity(item, reported):
    """Recompute the paired effects on the Pi from the immutable grid."""
    if not isinstance(reported, dict):
        return None
    totals = {}
    steps = HORIZONS[item['label']] * 4
    for row, rate, heat, shift in cuda_cases(item):
        decline = math.exp(-rate * steps / 4)
        if shift:
            key = 'ambient_warm' if shift > 0 else 'ambient_cold'
            effect = shift * (1 - decline)
        elif heat:
            key = 'charging_warmth'
            effect = heat * row[4] * (1 - decline) / (4 * -math.expm1(-rate / 4))
        else:
            continue
        totals.setdefault(key, []).append(effect)
    if reported.keys() != totals.keys():
        return None
    differences = []
    for key, values in totals.items():
        summary = reported[key]
        if not isinstance(summary, dict) or summary.get('paths') != len(values):
            return None
        value = summary.get('mean_delta_f')
        if type(value) not in (int, float) or not math.isfinite(value):
            return None
        differences.append(abs(math.fsum(values) / len(values) - value))
    disagreement = max(differences)
    return disagreement if disagreement <= 1e-9 else None

INTERRUPTION = 'charge-interruption-v1'
STOP_STEPS = (0, 4, 12, 20)


def interruption_config(item):
    if item['scope']!='level1' or item['label']!='h6':
        raise ValueError('Charge interruption requires a six-hour Level 1 archive')
    return {'scenario':INTERRUPTION,'label':'h6','visits':len(item['rows']),
            'stop_steps':STOP_STEPS,'rates_per_hour':RATES,'heat_grid_f_per_kwh':HEAT_GRID[1:]}


def interruption_cases(item, offset=0, count=None):
    cases=itertools.product(item['rows'],RATES,HEAT_GRID[1:],STOP_STEPS)
    return itertools.islice(cases,offset,None if count is None else offset+count)


def interruption_count(item):
    return len(item['rows'])*len(RATES)*len(HEAT_GRID[1:])*len(STOP_STEPS)


def interruption_inputs(item, offset, count):
    return [[row[2],math.exp(-rate/4),*([row[3]]*48),
             *([heat*row[4]]*stop),*([0.]*(48-stop))]
            for row,rate,heat,stop in interruption_cases(item,offset,count)]


def continuation_temperature(row, rate, heat):
    decay=math.exp(-rate/4)
    response=-math.expm1(-6*rate)
    return row[3]+(row[2]-row[3])*decay**24+heat*row[4]/4*response/(1-decay)


def interruption_summary(item, paths, offset):
    values={}
    for (row,rate,heat,stop),path in zip(interruption_cases(item,offset,len(paths)),paths):
        key=f'stop_after_{stop*15}m'
        aggregate=values.setdefault(key,[0.,0])
        aggregate[0]+=path[23]-continuation_temperature(row,rate,heat)
        aggregate[1]+=1
    return values


def check_interruption(item, reported):
    expected={}
    for row,rate,heat,stop in interruption_cases(item):
        still_charging=24-stop
        removed=heat*row[4]/4*(-math.expm1(-rate*still_charging/4))/-math.expm1(-rate/4)
        expected.setdefault(f'stop_after_{stop*15}m',[]).append(-removed)
    if type(reported) is not dict or reported.keys()!=expected.keys():
        return None
    error=0.
    for key,effects in expected.items():
        record=reported[key]
        value=record.get('mean_delta_f') if isinstance(record,dict) else None
        if (type(value) not in (float,int) or not math.isfinite(value)
                or record.get('paths')!=len(effects)):
            return None
        error=max(error,abs(value-math.fsum(effects)/len(effects)))
    return error if error<=1e-9 else None
