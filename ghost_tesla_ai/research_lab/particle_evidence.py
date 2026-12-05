"""Extract immutable passive visits from timestamp-verified Tessie measurements."""
from contextlib import closing
from itertools import groupby
import json
import sqlite3

if __package__:
    from . import archive, particle
else:
    import archive
    import particle

SCHEMA = '''CREATE TABLE IF NOT EXISTS particle_exports(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, hours INTEGER NOT NULL,
    last_end REAL NOT NULL, manifest TEXT NOT NULL);
'''


def collect(db, now, thermal):
    car = db.execute("""SELECT car_id FROM telemetry WHERE source='tessie_api'
                 AND ts<=? ORDER BY ts DESC,id DESC LIMIT 1""", (now,)).fetchone()
    if not car:
        return {}
    fields = ','.join((*thermal.FIELDS,'raw_json'))
    lower = now-90*archive.DAY
    records = db.execute(f"""SELECT {fields} FROM telemetry WHERE source='tessie_api'
                          AND car_id=? AND ts BETWEEN ? AND ? ORDER BY ts,id""",
                         (car[0],lower-archive.DAY,now))
    results = {(scope,hour):{} for scope in archive.STATES.values() for hour in particle.HOURS}
    visit_start, previous_state = None, None
    segment = []

    def save():
        if len(segment)<4:
            return
        start = segment[0][0]
        issue = next((i for i,row in enumerate(segment) if row[0]>=start+particle.BURN_IN_SECONDS),None)
        if issue is None or not 3<=issue<=31:
            return
        targets = {}
        for hour in particle.HOURS:
            expected = segment[issue][0]+hour*3600
            row = next((r for r in segment if r[0]>=expected),None)
            if not row or row[0]-expected>thermal.MAX_GAP:
                break
            targets[str(hour)] = [row[0],row[1],row[4]]
            results[archive.STATES[previous_state],hour].setdefault(visit_start,
                {'observations':segment[:issue+1], 'targets':dict(targets)})

    for stamp, rows in groupby(records,key=lambda row:row['ts']):
        row = next(rows)
        duplicate = next(rows,None) is not None
        verified = not duplicate and thermal.timestamp_verified(row)
        state = thermal.classify(row) if verified else 'unknown'
        outside, pack = (thermal.number(row[name]) for name in ('outside_temp_c','battery_temp_c'))
        eligible = (state in archive.STATES and visit_start is not None and stamp>=max(lower,visit_start+3600)
                    and pack is not None and outside is not None
                    and -100<=thermal.fahrenheit(pack)<=150 and -100<=thermal.fahrenheit(outside)<=150)
        if segment and (not eligible or state!=previous_state or stamp-segment[-1][0]>thermal.MAX_GAP):
            save()
            segment.clear()
        if duplicate or (not verified and thermal.classify(row)=='driving'):
            visit_start = None
        elif state=='driving':
            visit_start = stamp
        elif eligible:
            segment.append([stamp,thermal.fahrenheit(pack),thermal.fahrenheit(outside),
                            float(row['charge_input_kw']) if state=='passive_level1' else 0.,row['source']])
        previous_state = state
    save()
    return {key:sorted(visits.values(),key=lambda v:v['observations'][0][0])[-particle.MAX_VISITS:]
            for key,visits in results.items()}


def refresh(db, source, now):
    from ghost_tesla_ai import thermal_trajectory

    db.executescript(SCHEMA)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=2)) as live:
        live.row_factory = sqlite3.Row
        cohorts = collect(live,now,thermal_trajectory)
    for scope in archive.STATES.values():
        for hour in reversed(particle.HOURS):
            visits = cohorts.get((scope,hour),[])
            if len(visits)<particle.MIN_VISITS:
                continue
            prior = db.execute('SELECT max(last_end) FROM particle_exports WHERE scope=? AND hours=?',
                               (scope,hour)).fetchone()[0] or 0
            newer = [v for v in visits if v['observations'][0][0]>=
                     ((int(prior)//archive.DAY)+bool(prior%archive.DAY))*archive.DAY]
            if prior and len({int(v['observations'][-1][0]//archive.DAY) for v in newer})<4:
                break
            item = {'scope':scope,'hours':hour,'visits':visits,'previous_end':prior}
            particle.validate(item)
            with db:
                db.execute('INSERT OR IGNORE INTO particle_exports VALUES(?,?,?,?,?)',
                           (archive.digest(item),scope,hour,visits[-1]['targets'][str(hour)][0],archive.encode(item)))
            break
    return {f'{scope}/{hour}h':len(visits) for (scope,hour),visits in cohorts.items()}


def exports(db):
    return [(row[0],json.loads(row[1])) for row in db.execute('''SELECT id,manifest FROM particle_exports a
            WHERE id=(SELECT id FROM particle_exports b WHERE a.scope=b.scope
                      ORDER BY hours DESC,last_end DESC,id LIMIT 1)
            ORDER BY (scope='level1') DESC,scope''')]
