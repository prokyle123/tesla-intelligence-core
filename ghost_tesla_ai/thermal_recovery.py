"""Measured post-drive pack recovery for a single vehicle and operating state."""

from contextlib import closing
from functools import lru_cache
import hashlib
import itertools
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

ROOT = Path('/var/lib/ghost-research-lab-pi')
POLICY = 'post-drive-recovery-v3'
MAX_TRACK = 6 * 3600
TIMES = (.25, .5, 1, 3, 6)
DAY = 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_archives (
 id TEXT PRIMARY KEY, vehicle TEXT NOT NULL, state TEXT NOT NULL,
 newest REAL NOT NULL, learned_at REAL NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS recovery_latest ON recovery_archives(vehicle,state,learned_at DESC);
"""


def drive_age(row, con):
    """Establish the boundary from consecutive, timestamp-verified observations."""
    from . import thermal_trajectory as thermal
    measured = row['ts']
    prefix = ','.join((*thermal.FIELDS, 'raw_json'))
    last = con.execute(f"""SELECT {prefix} FROM telemetry
        WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ?
        AND (upper(shift_state) IN ('D','R') OR abs(speed_kmh)>2 OR lower(state) IN ('drive','driving'))
        ORDER BY ts DESC,id DESC LIMIT 1""", (row['car_id'], measured-MAX_TRACK, measured)).fetchone()
    if last is None or not thermal.timestamp_verified(last):
        return None
    first = con.execute(f"""SELECT {prefix} FROM telemetry
        WHERE car_id=? AND source='tessie_api' AND ts BETWEEN ? AND ?
        ORDER BY ts,id LIMIT 3""", (row['car_id'], last['ts'], min(measured,last['ts']+thermal.MAX_GAP))).fetchall()
    if (len(first) < 2 or first[1]['ts'] <= last['ts'] or
            (len(first) > 2 and first[2]['ts'] == first[1]['ts']) or
            thermal.classify(first[1]) not in thermal.PASSIVE or not thermal.timestamp_verified(first[1])):
        return None
    return max(0., (measured-first[1]['ts'])/3600)


def continuous_issue(con, row, state):
    from . import thermal_trajectory as thermal
    prefix=','.join((*thermal.FIELDS,'raw_json'))
    observed=con.execute(f"""SELECT {prefix} FROM telemetry WHERE car_id=? AND source='tessie_api'
        AND ts BETWEEN ? AND ? ORDER BY ts DESC,id DESC LIMIT 3""",
        (row['car_id'],row['ts']-thermal.MAX_GAP,row['ts'])).fetchall()
    return (len(observed)>=2 and observed[0]['ts']==row['ts'] and observed[1]['ts']<row['ts']
            and (len(observed)<3 or observed[1]['ts']!=observed[2]['ts'])
            and thermal.classify(observed[1])==state and thermal.timestamp_verified(observed[1])
            and thermal.number(observed[1]['battery_temp_c']) is not None)


def collect(con, car, now, thermal, *, days=90, horizons=TIMES, include_issue_history=False):
    """Build one ordered, state-continuous recovery trajectory per observed drive."""
    from .historical_evidence import select
    fields = (*thermal.FIELDS, 'raw_json')
    track_seconds = max(MAX_TRACK, max(horizons, default=0)*3600)
    def observations():
        start = now-days*DAY
        while start < now:
            end = min(now,start+4*DAY)
            yield from (row for row in select(con,car,start,end,fields)
                        if row['source'] in ('tessie_api','tessie_history') and (row['ts'] < end or end==now))
            start = end

    records = observations()
    cohorts = {}
    drive = parked = segment = state = None
    anchor = None
    prior = None
    catalogued = set()

    def save():
        if not anchor or not segment or len(segment) < 3:
            return
        evidence = [anchor[0], anchor[1], anchor[2], anchor[3], anchor[4], []]
        for horizon in horizons:
            end = anchor[0] + 3600*horizon
            point = next((pair for pair in segment if pair[0] >= end), None)
            if point and point[0]-end <= thermal.MAX_GAP:
                evidence[-1].append([horizon, point[0], point[1]])
        if evidence[-1]:
            if include_issue_history:
                evidence.append([list(point) for point in segment[:2]])
            cohorts.setdefault(state, []).append(evidence)
            catalogued.add(state)

    for stamp, tied in itertools.groupby(records, key=lambda row: row['ts']):
        row = next(tied)
        verified = next(tied, None) is None and thermal.timestamp_verified(row)
        observed = thermal.classify(row, research_history=True) if verified else None
        if observed == 'driving':
            save()
            drive, parked, segment, state, anchor = stamp, None, None, None, None
            catalogued.clear()
            prior = stamp
            continue
        pack = thermal.fahrenheit(thermal.number(row['battery_temp_c']))
        ambient = thermal.fahrenheit(thermal.number(row['outside_temp_c']))
        power = thermal.number(row['charge_input_kw']) if observed == 'passive_level1' else 0.
        eligible = observed in thermal.PASSIVE and None not in (pack, ambient, power) and (
            -40 <= pack <= 150 and -80 <= ambient <= 135)
        # Any unknown or intervening state breaks the observed recovery path.
        if not eligible or prior is None or not 0 < stamp-prior <= thermal.MAX_GAP:
            save()
            drive = parked = segment = state = anchor = None
        elif state is not None and observed != state:
            save()
            segment = state = anchor = None
        if eligible and drive is not None:
            if parked is None:
                parked = stamp
            if segment is None and stamp-parked <= 45*60 and observed not in catalogued:
                segment, state = [], observed
            if segment is not None:
                if len(segment) == 1:
                    anchor = [stamp, (stamp-parked)/3600, pack, ambient, power]
                if not anchor or stamp <= anchor[0]+track_seconds+thermal.MAX_GAP:
                    segment.append((stamp,pack))
                else:
                    save()
                    drive = parked = segment = state = anchor = None
        prior = stamp
    save()
    return cohorts


def change(params, elapsed, age, pack_f, ambient_f, power):
    rate, heat, transient, hours = params
    if elapsed <= 0:
        return 0.
    return ((ambient_f-pack_f+heat*power/rate)*(-math.expm1(-rate*elapsed))
            + transient*math.exp(-age/hours)*transient_response(rate,hours,elapsed))


def transient_response(rate, decay, elapsed):
    difference = rate-1/decay
    integral = elapsed if abs(difference)<1e-8 else math.expm1(difference*elapsed)/difference
    return math.exp(-rate*elapsed)*integral/decay


def residuals(visits, params=None):
    by_horizon = {}
    for _, age, pack, ambient, power, targets in visits:
        for hour, _, actual in targets:
            forecast = pack if params is None else pack+change(params,hour,age,pack,ambient,power)
            by_horizon.setdefault(hour, []).append(actual-forecast)
    return by_horizon


def fit(visits, state):
    """Fit on earlier days, then compare the frozen candidate with persistence."""
    days = sorted({int(visit[0]//DAY) for visit in visits})
    if len(days) < 10:
        return None
    split = days[max(6, int(len(days)*.7))]
    train = [[*v[:5],[target for target in v[5] if target[1] < split*DAY]]
             for v in visits if v[0] < split*DAY]
    train = [v for v in train if v[5]]
    test = [v for v in visits if v[0] >= split*DAY]
    if len(train) < 12 or len(test) < 6:
        return None
    powers = (0., .20, .45, .75) if state == 'passive_level1' else (0.,)
    rates = (.015,.035,.06,.10,.16,.25)
    transient = (-4.,-2.,-1.,0.,1.,2.,4.)
    decay = (.25,.5,1.,1.5)

    def score(params):
        errors = residuals(train, params)
        return statistics.mean(statistics.mean(map(abs,group)) for group in errors.values())

    frozen = min(itertools.product(rates,powers,transient,decay), key=score)
    model = residuals(test, frozen)
    baseline = residuals(test)
    evaluation = {}
    for hour, errors in model.items():
        if len(errors) < 6:
            continue
        evaluation[str(hour)] = {'visits':len(errors), 'mae_f':round(statistics.mean(map(abs,errors)),3),
                                 'persistence_mae_f':round(statistics.mean(map(abs,baseline[hour])),3),
                                 'max_abs_error_f':round(max(map(abs,errors)),3)}
    if not evaluation:
        return None
    chosen = 'recovery' if statistics.mean(m['mae_f'] for m in evaluation.values()) < statistics.mean(
        m['persistence_mae_f'] for m in evaluation.values()) else 'persistence'
    return {'policy':POLICY,'state':state,'selected':chosen,'parameters':frozen,
            'training_visits':len(train),'holdout_visits':len(test),'holdout_days':len(days)-days.index(split),
            'training_end':split*DAY,'evaluation':evaluation,
            'ambient_bounds': [min(v[3] for v in train),max(v[3] for v in train)],
            'gap_bounds': [min(v[2]-v[3] for v in train),max(v[2]-v[3] for v in train)],
            'power_bounds': [min(v[4] for v in train),max(v[4] for v in train)]}


def refresh(root, con, car, now):
    from . import thermal_trajectory as thermal
    groups = collect(con, car, now, thermal)
    reports = {}
    with closing(sqlite3.connect(root/'archive.sqlite3',timeout=5)) as archive, archive:
        archive.executescript(SCHEMA)
        for state, visits in groups.items():
            latest = archive.execute('''SELECT max(newest) FROM recovery_archives
                  WHERE vehicle=? AND state=? AND json_extract(result,'$.policy')=?''',
                  (str(car),state,POLICY)).fetchone()[0]
            # A moved lookback alone does not commission a new study.
            if latest is not None and len({v[0]//DAY for v in visits if v[0]>latest}) < 4:
                continue
            report = fit(visits,state) or {'policy':POLICY,'state':state,'selected':'insufficient',
                                          'observed_visits':len(visits),'evaluation':{}}
            content = json.dumps([POLICY,state,visits],separators=(',',':'),allow_nan=False)
            key = hashlib.sha256(content.encode()).hexdigest()
            report.update(dataset=key,visits=visits)
            archive.execute('INSERT OR IGNORE INTO recovery_archives VALUES(?,?,?,?,?,?)',
                            (key,str(car),state,visits[-1][0],now,json.dumps(report,separators=(',',':'))))
            reports[state] = {k:v for k,v in report.items() if k != 'visits'}
    return reports


@lru_cache(maxsize=24)
def load(car, state, minute, path=ROOT/'archive.sqlite3'):
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            item = db.execute("""SELECT json_remove(result,'$.visits') FROM recovery_archives WHERE vehicle=? AND state=?
                AND learned_at<=? AND json_extract(result,'$.policy')=?
                ORDER BY learned_at DESC,id LIMIT 1""",(str(car),state,minute*60,POLICY)).fetchone()
        if item:
            result = json.loads(item[0])
            if (result['policy'] == POLICY and result['state']==state and
                    result['selected'] in ('recovery','persistence') and valid_fit(result)):
                return result
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
        return None
    return None


def valid_fit(report):
    rate,heat,transient,decay=report['parameters']
    if not (.005<=rate<=1 and 0<=heat<=2 and -10<=transient<=10 and .1<=decay<=3):
        return False
    if (not report['evaluation'] or not set(map(float,report['evaluation']))<=set(TIMES)
            or len(report['dataset'])!=64):
        return False
    return all(math.isfinite(low) and math.isfinite(high) and low<=high for low,high in (
        report['ambient_bounds'],report['gap_bounds'],report['power_bounds']))


def qualified(report, pack, ambient, power):
    if not report or None in (pack,ambient,power):
        return False
    # A small measurement tolerance does not materially extrapolate the cohort.
    return all(low-margin <= point <= high+margin for point, (low,high), margin in (
        (ambient,report['ambient_bounds'],3), (pack-ambient,report['gap_bounds'],3),
        (power,report['power_bounds'],.1)))


def tracking_hours(report):
    return min(6,max(.5,3*report['parameters'][3])) if report else .5


def main():
    from . import config
    now = time.time()
    with closing(sqlite3.connect(config.DB_PATH.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as source:
        source.row_factory = sqlite3.Row
        car = source.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api' AND ts<=?
                                ORDER BY ts DESC,id DESC LIMIT 1""",(now,)).fetchone()
        if car:
            print(json.dumps(refresh(ROOT,source,car[0],now),sort_keys=True))


if __name__ == '__main__':
    main()
