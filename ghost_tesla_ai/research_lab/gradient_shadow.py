"""Pi-local prospective scoring for the archived Level 1 six-hour gradient."""
import json
import math
import statistics

if __package__:
    from . import thermal_fit
else:
    import thermal_fit

SCHEMA = """
CREATE TABLE IF NOT EXISTS gradient_shadow(
 issue_id TEXT PRIMARY KEY, session TEXT NOT NULL, issued REAL NOT NULL,
 target REAL NOT NULL, frozen REAL NOT NULL, candidate TEXT NOT NULL,
 baseline REAL NOT NULL, predicted REAL NOT NULL, actual REAL, scored REAL);
CREATE TABLE IF NOT EXISTS gradient_shadow_exclusions(issue_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS gradient_shadow_regime(issue_id TEXT PRIMARY KEY, regime TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gradient_shadow_weather(issue_id TEXT PRIMARY KEY, predicted REAL NOT NULL);
"""


def candidate(archive_db):
    """Select the most recently received eligible fixed-horizon receipt."""
    row = archive_db.execute("""
        SELECT r.id,r.received,r.result FROM archive_fit_receipts r
        JOIN archive_replays a ON r.dataset=a.id
        WHERE a.scope='level1' AND a.label='h6'
        AND json_extract(r.result,'$.policy')=?
        AND json_extract(r.result,'$.selected_on_calibration')='gradient'
        AND json_extract(r.result,'$.decision')='SHADOW_ONLY'
        ORDER BY r.received DESC,r.id LIMIT 1
    """, (thermal_fit.POLICY,)).fetchone()
    if row is None:
        return None
    return row[0], row[1], thermal_fit.proposal(json.loads(row[2])['finalists']['gradient'],True)


def weather_prediction(weather, issue, pack, ambient, power, params):
    """Compute a paired diagnostic only with a complete, archived weather issue."""
    fetched=weather.get('fetched_at')
    points=weather.get('inputs_f')
    if (weather.get('status')!='ready' or type(fetched) not in (int,float)
            or not 0<=issue-fetched<=21600 or type(points) is not list or len(points)>96
            or not all(isinstance(p,list) and len(p)==2 and
                       all(type(x) in (int,float) and math.isfinite(x) for x in p)
                       and -120<=p[1]<=180 for p in points)):
        return None
    if any(a[0]>=b[0] for a,b in zip(points,points[1:])):
        return None
    schedule=[]
    for i in range(24):
        at=issue+450+i*900
        pair=next(((a,b) for a,b in zip(points,points[1:])
                   if a[0]<=at<=b[0] and 0<b[0]-a[0]<=10800),None)
        if pair is None:
            return None
        (a,x),(b,y)=pair
        schedule.append(x+(y-x)*(at-a)/(b-a))
    components=[]
    for decay,weight,heat in thermal_fit.nodes([issue,issue+21600,pack,ambient,power],params):
        pack_path=pack
        for outdoor in schedule:
            pack_path=outdoor+(pack_path-outdoor)*decay+heat
        components.append(weight*pack_path)
    value=math.fsum(components)
    return value if -120<=value<=200 else None


def freeze(db, ledger, model, now):
    if model is None:
        return
    identity,received,params=model
    rows=ledger.execute("""
        SELECT id,session,issued_at,window_end,telemetry,predictions,weather
        FROM thermal_issues WHERE status='PENDING' AND scenario='charging_passive' AND label='h6'
        AND issued_at>? AND issued_at<=? AND window_end>? ORDER BY issued_at,id LIMIT 64
    """, (max(received, now-21600),now,now+300))
    for key,session,issued,target,raw,forecasts,weather in rows:
        if session=='drive-boundary-unverified' or abs(target-issued-21600)>1:
            continue
        tele=json.loads(raw)
        if tele.get('source')!='tessie_api':
            continue
        power=tele.get('charge_input_kw')
        pack,outside=tele.get('battery_temp_c'),tele.get('outside_temp_c')
        served=json.loads(forecasts).get('served')
        if not served or not all(type(v) in (int,float) and math.isfinite(v)
                                 for v in (power,pack,outside,served[1])) or not .15<power<=2:
            continue
        forecast=thermal_fit.cpu_prediction(
            [issued,target,pack*1.8+32,outside*1.8+32,power],params,'h6')
        if not -120<=forecast<=200:
            continue
        created=db.execute("""INSERT OR IGNORE INTO gradient_shadow
            VALUES(?,?,?,?,?,?,?,?,NULL,NULL)""",
            (key,session,issued,target,now,identity,served[1],forecast)).rowcount
        if created:
            regime='at_or_below_freezing' if outside<=0 else 'above_freezing'
            db.execute('INSERT INTO gradient_shadow_regime VALUES(?,?)',(key,regime))
            weather_fit=weather_prediction(json.loads(weather),issued,pack*1.8+32,outside*1.8+32,power,params)
            if weather_fit is not None:
                db.execute('INSERT INTO gradient_shadow_weather VALUES(?,?)',(key,weather_fit))


def score(db, ledger, now):
    for key,session,issued,target in db.execute("""
        SELECT issue_id,session,issued,target FROM gradient_shadow
        WHERE scored IS NULL AND target BETWEEN ? AND ?
        AND NOT EXISTS (SELECT 1 FROM gradient_shadow_exclusions x WHERE x.issue_id=gradient_shadow.issue_id)
        ORDER BY target LIMIT 128
    """, (now-7*86400,now)).fetchall():
        row=ledger.execute("""SELECT status,actual_f,resolved_at FROM thermal_issues
            WHERE id=? AND session=? AND issued_at=? AND window_end=?
            AND status IN ('SCORED','EXCLUDED') AND resolved_at BETWEEN ? AND ?""", (key,session,issued,target,issued,now)).fetchone()
        if row is None:
            continue
        status,actual,resolved=row
        if status=='EXCLUDED':
            db.execute('INSERT OR IGNORE INTO gradient_shadow_exclusions VALUES(?)',(key,))
        elif resolved>=target and type(actual) in (int,float) and math.isfinite(actual):
            db.execute('UPDATE gradient_shadow SET actual=?,scored=? WHERE issue_id=? AND scored IS NULL',
                       (actual,resolved,key))


def summary(db, model, now):
    if model is None:
        return None
    identity=model[0]
    rows=db.execute("""SELECT g.session,g.issued,g.target,g.baseline,g.predicted,g.actual,x.issue_id IS NOT NULL,r.regime,w.predicted
        FROM gradient_shadow g LEFT JOIN gradient_shadow_exclusions x ON x.issue_id=g.issue_id
        LEFT JOIN gradient_shadow_regime r ON r.issue_id=g.issue_id
        LEFT JOIN gradient_shadow_weather w ON w.issue_id=g.issue_id
        WHERE g.candidate=? AND g.issued>=? ORDER BY g.issued,g.issue_id""",
        (identity,now-45*86400)).fetchall()
    accepted=[]
    sessions=set()
    end=-math.inf
    for session,issued,target,baseline,predicted,actual,excluded,regime,weather in rows:
        if actual is None or session in sessions or issued<end:
            continue
        accepted.append((issued,actual-predicted,actual-baseline,regime,None if weather is None else actual-weather))
        sessions.add(session)
        end=target
    regimes={}
    for band in ('at_or_below_freezing','above_freezing','unknown'):
        key=None if band=='unknown' else band
        cohort=[row for row in accepted if row[3]==key]
        regimes[band]={
            'frozen_windows':sum(row[7]==key for row in rows),
            'frozen_sessions':len({row[0] for row in rows if row[7]==key}),
            'matched_sessions':len(cohort),
            'matched_days':len({int(row[0]//86400) for row in cohort}),
            'mae_f':statistics.mean(abs(row[1]) for row in cohort) if cohort else None,
            'served_mae_f':statistics.mean(abs(row[2]) for row in cohort) if cohort else None,
        }
    paired=[row for row in accepted if row[4] is not None]
    forcing={'frozen_windows':sum(row[8] is not None for row in rows),
             'frozen_sessions':len({row[0] for row in rows if row[8] is not None}),
             'matched_sessions':len(paired),
             'matched_days':len({int(row[0]//86400) for row in paired}),
             'weather_mae_f':statistics.mean(abs(row[4]) for row in paired) if paired else None,
             'constant_mae_f':statistics.mean(abs(row[1]) for row in paired) if paired else None}
    return {'candidate':identity,'temperature_regimes':regimes,'weather_forcing':forcing,'classification':'prospective_research_only',
            'scope':'level1','horizon':'h6','frozen_windows':len(rows),'frozen_sessions':len({row[0] for row in rows}),
            'matched_sessions':len(accepted),
            'excluded_windows':sum(row[6] for row in rows),
            'unresolved_windows':sum(row[5] is None and not row[6] for row in rows),
            'awaiting_target_windows':sum(row[5] is None and not row[6] and row[2]>now for row in rows),
            'awaiting_verification_windows':sum(row[5] is None and not row[6] and row[2]<=now for row in rows),
            'matched_days':len({int(row[0]//86400) for row in accepted}),
            'mae_f':statistics.mean(abs(row[1]) for row in accepted) if accepted else None,
            'served_mae_f':statistics.mean(abs(row[2]) for row in accepted) if accepted else None}


def update(db, archive_db, ledger, now):
    db.executescript(SCHEMA)
    model=candidate(archive_db)
    with db:
        freeze(db,ledger,model,now)
        score(db,ledger,now)
        db.execute('DELETE FROM gradient_shadow WHERE issued<?',(now-90*86400,))
        db.execute('DELETE FROM gradient_shadow_weather WHERE issue_id NOT IN (SELECT issue_id FROM gradient_shadow)')
        db.execute('DELETE FROM gradient_shadow_regime WHERE issue_id NOT IN (SELECT issue_id FROM gradient_shadow)')
        db.execute('DELETE FROM gradient_shadow_exclusions WHERE issue_id NOT IN (SELECT issue_id FROM gradient_shadow)')
    return summary(db,model,now)
