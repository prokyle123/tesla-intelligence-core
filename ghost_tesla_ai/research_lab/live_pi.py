"""Pi-side qualification, bounded CUDA exchange and immutable forecast outcomes."""
from contextlib import closing
import json
import math
import os
import sqlite3
import subprocess
import time

from ghost_tesla_ai import thermal_trajectory as thermal
from . import sync

OP='research-live-v1'
FILE=sync.ROOT/'live-forecast.sqlite3'
AGE=600
HOURS=(1,3,6)
SCOPES={'passive_level1':'level1', 'parked_unplugged':'parked', 'parked_plugged_stopped':'stopped'}
LEDGER_SCOPE={'level1':'charging_passive','parked':'unplugged_passive','stopped':'stopped_passive'}
SCHEMA="""
CREATE TABLE IF NOT EXISTS live_status (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS live_visual (id INTEGER PRIMARY KEY CHECK(id=1), stamp REAL NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS live_forecasts (stamp REAL PRIMARY KEY, data TEXT NOT NULL, production TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS live_outcomes (
 stamp REAL NOT NULL, hour INTEGER NOT NULL, at REAL, temperature REAL, condition TEXT, status TEXT NOT NULL,
 PRIMARY KEY(stamp,hour)
);
CREATE TABLE IF NOT EXISTS computation_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT NOT NULL, event_key TEXT NOT NULL,
 issue REAL NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
 UNIQUE(origin,event_key)
);
CREATE INDEX IF NOT EXISTS computation_issue ON computation_events(issue,id);
CREATE INDEX IF NOT EXISTS live_observed_at ON live_outcomes(at DESC) WHERE status='observed';
"""


def qualified(now):
    try:
        with sync.ro(sync.PRIMARY) as db:
            fields=','.join((*thermal.FIELDS,'car_id','raw_json','module_temp_min_c','module_temp_max_c','pack_current_a','pack_voltage_v'))
            records=db.execute(f"""SELECT {fields} FROM telemetry WHERE source='tessie_api'
                      AND ts BETWEEN ? AND ? ORDER BY ts DESC,id DESC LIMIT 42""",(now-3600,now+5)).fetchall()
            if not records:
                return None,{'reason':'No Tessie observations in the last hour'}
            first=records[0]
            scope=SCOPES.get(thermal.classify(first,now))
            quality={'at':first['ts'],'observed_state':thermal.classify(first,now),
                     'measured_f':thermal.fahrenheit(thermal.number(first['battery_temp_c']))}
            if quality['observed_state']=='stale':
                return None,{**quality,'reason':'The latest Tessie measurement is older than the qualification window'}
            if not scope or not thermal.timestamp_verified(first):
                return None,{**quality,'reason':'Waiting for a timestamp-verified passive operating condition'}
            if thermal.recent_drive(first,db):
                return None,{**quality,'reason':'Waiting one hour after the last observed drive'}
            rows=[]
            for index,r in enumerate(records):
                if (r['car_id']!=first['car_id'] or thermal.classify(r)!=thermal.classify(first) or
                        not thermal.timestamp_verified(r) or (index+1<len(records) and r['ts']==records[index+1]['ts']) or
                        rows and not 0 < rows[-1][0]-r['ts'] <= 300):
                    break
                pack=thermal.fahrenheit(thermal.number(r['battery_temp_c']))
                ambient=thermal.fahrenheit(thermal.number(r['outside_temp_c']))
                power=thermal.number(r['charge_input_kw']) if scope=='level1' else 0
                if (pack is None or ambient is None or power is None or not -100<=pack<=150 or
                        not -100<=ambient<=150 or not .15<=power<=2 and scope=='level1'):
                    break
                rows.append([r['ts'],pack,ambient,power,'tessie_api'])
                if len(rows)==36:
                    break
            if len(rows)<2:
                return None,{**quality,'reason':'Waiting for two continuous qualified pack and ambient readings'}
            sensors={'module_min_f':thermal.fahrenheit(thermal.number(first['module_temp_min_c'])),
                     'module_max_f':thermal.fahrenheit(thermal.number(first['module_temp_max_c'])),
                     'current_a':thermal.number(first['pack_current_a']), 'voltage_v':thermal.number(first['pack_voltage_v']),
                     'soc_pct':thermal.number(first['battery_level']), 'reported_kw':thermal.number(first['charger_power_kw'])}
            return {'scope':scope,'rows':list(reversed(rows)),'sensors':sensors},{**quality,'qualified':True,'reason':None}
    except (OSError,sqlite3.Error):
        return None,{'reason':'Pi telemetry store unavailable'}


def production(stamp,scope):
    """Match the production row on the same observed anchor and horizon."""
    forecasts={}
    try:
        with sync.ro(sync.LEDGER) as db:
            for row in db.execute("""SELECT label,served_model,predictions,issued_at,target_at
                FROM thermal_issues WHERE observed_at=? AND scenario=? AND label IN ('h1','h3','h6')
                AND served_model IS NOT NULL ORDER BY issued_at DESC LIMIT 12""",(stamp,LEDGER_SCOPE[scope])):
                served=json.loads(row['predictions']).get('served')
                value=served[1] if isinstance(served,list) and len(served)==2 and served[0]==row['served_model'] else None
                if isinstance(value,(float,int)) and math.isfinite(value):
                    forecasts.setdefault(row['label'][1:],{'mean':value,'at':row['issued_at'],
                        'target_at':row['target_at'],'model':row['served_model']})
    except (OSError,sqlite3.Error,ValueError):
        pass
    return forecasts


def emit(db,origin,key,issue,at,kind,data):
    db.execute('INSERT OR IGNORE INTO computation_events(origin,event_key,issue,at,kind,data) VALUES(?,?,?,?,?,?)',
               (origin,str(key),issue,at,kind,sync.encode(data)))


def trace_exchange(db, result):
    for event in result.get('trace',[]):
        if (type(event.get('id')) is not int or not 1 <= event['id'] < 2**63
                or not isinstance(event.get('data'),dict) or len(sync.encode(event['data']))>22000):
            raise ValueError('Invalid computation event')
        emit(db,'desktop',event['id'],event['issue'],event['at'],event['kind'],
             {**event['data'],'attempt':str(event['attempt'])})


def trace_events(after=0,issue=None):
    out={'events':[],'issues':[],'server_at':time.time()}
    try:
        with sync.ro(FILE) as db:
            status=db.execute('SELECT data FROM live_status').fetchone()
            if status:
                state=json.loads(status[0])
                out['worker_trace_capable']=bool(state.get('trace_capable'))
            if issue is not None:
                rows=db.execute('SELECT * FROM computation_events WHERE issue=? ORDER BY id LIMIT 512',(issue,)).fetchall()
                forecast=db.execute('SELECT data,production FROM live_forecasts WHERE stamp=?',(issue,)).fetchone()
                if forecast:
                    out['forecast']=json.loads(forecast['data'])
                    out['production']=json.loads(forecast['production'])
            else:
                if after:
                    rows=db.execute('SELECT * FROM computation_events WHERE id>? ORDER BY id LIMIT 60',(after,)).fetchall()
                else:
                    rows=db.execute('SELECT * FROM (SELECT * FROM computation_events ORDER BY id DESC LIMIT 24) ORDER BY id').fetchall()
                out['issues']=[dict(r) for r in db.execute("""SELECT issue, max(CASE WHEN origin='desktop' THEN 1 ELSE 0 END) AS instrumented,
                    max(CASE WHEN kind='prediction_published' THEN 1 ELSE 0 END) AS complete
                    FROM computation_events GROUP BY issue ORDER BY issue DESC LIMIT 32""")]
            out['events']=[{k:r[k] for k in ('id','origin','issue','at','kind')}|
                           {'data':json.loads(r['data'])} for r in rows]
    except (OSError,sqlite3.Error,ValueError):
        pass
    return out


def resolve(db,now):
    try:
        with sync.ro(sync.PRIMARY) as source:
            fields=','.join((*thermal.FIELDS,'raw_json'))
            for hour in HOURS:
                duration=hour*3600
                issues=db.execute("""SELECT f.stamp,f.data FROM live_forecasts f
                    LEFT JOIN live_outcomes o ON o.stamp=f.stamp AND o.hour=?
                    WHERE f.stamp BETWEEN ? AND ? AND o.stamp IS NULL ORDER BY f.stamp LIMIT 48""",
                    (hour,now-14*86400,now-duration-315)).fetchall()
                for row in issues:
                    car=source.execute("SELECT DISTINCT car_id FROM telemetry WHERE source='tessie_api' AND ts=? LIMIT 2",
                                       (row['stamp'],)).fetchall()
                    if len(car)!=1:
                        db.execute("INSERT OR IGNORE INTO live_outcomes VALUES(?,?,NULL,NULL,NULL,'missing')",
                                   (row['stamp'],hour))
                        continue
                    target=row['stamp']+duration
                    samples=source.execute(f"""SELECT {fields} FROM telemetry WHERE source='tessie_api' AND car_id=?
                          AND ts BETWEEN ? AND ? AND battery_temp_c IS NOT NULL ORDER BY ts LIMIT 8""",
                          (car[0][0],target,target+300)).fetchall()
                    actual=next((r for r in samples if thermal.timestamp_verified(r) and
                                 (temp:=thermal.fahrenheit(thermal.number(r['battery_temp_c']))) is not None and -100<=temp<=150),None)
                    values=(actual['ts'],thermal.fahrenheit(thermal.number(actual['battery_temp_c'])),
                            thermal.classify(actual),'observed') if actual else (None,None,None,'missing')
                    db.execute('INSERT OR IGNORE INTO live_outcomes VALUES(?,?,?,?,?,?)',(row['stamp'],hour,*values))
                    if actual:
                        issue=row['stamp']
                        key=f'{issue}/{hour}'
                        emit(db,'pi',key+'/outcome',issue,time.time(),'actual_outcome_received',
                             {'horizon':hour,'observation_at':values[0],'measured_f':values[1],'condition':values[2]})
                        q=json.loads(row['data'])['forecast'][str(hour)]['q']
                        emit(db,'pi',key+'/error',issue,time.time(),'prediction_error_evaluated',
                             {'horizon':hour,'measured_f':values[1],'predicted_f':q[3],
                              'actual_minus_predicted_f':values[1]-q[3],'in_95_interval':q[0]<=values[1]<=q[6]})
    except (OSError,sqlite3.Error):
        return


def once():
    now=time.time()
    payload,quality=qualified(now)
    snapshot=sync.cache()
    desktop=snapshot.get('desktop',{})
    checked=snapshot.get('checked_at',0)
    defer=(snapshot.get('transport_error')=='DesktopTransportError'
           and 0<=now-checked<=90)
    cap=desktop.get('live_protocol')==1
    trace_cap=desktop.get('trace_protocol')==1
    with closing(sqlite3.connect(FILE,timeout=2)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        old=db.execute('SELECT stamp FROM live_visual').fetchone()
        status={'checked_at':now,'quality':quality,'capable':cap,'trace_capable':trace_cap}
        stamp=quality.get('at')
        if stamp and now-stamp<AGE:
            emit(db,'pi',f'{stamp}/observation',stamp,now,'observation_received',
                 {'observation_at':stamp,'measured_f':quality.get('measured_f'),'condition':quality.get('observed_state')})
            if payload:
                emit(db,'pi',f'{stamp}/qualified',stamp,time.time(),'measurement_qualified',
                     {'observation_at':stamp,'scope':payload['scope'],'continuous_readings':len(payload['rows']),
                      'ambient_f':payload['rows'][-1][2],'power_kw':payload['rows'][-1][3]})
            db.commit()
        issues=[]
        if cap and defer:
            status['transport_error']='DesktopTransportError'
            status['transport_deferred']=True
        if cap and not defer:
            try:
                request={'operation':OP,'input':payload,'known':old['stamp'] if old else None}
                if trace_cap:
                    request['trace_after']=db.execute("""SELECT coalesce(max(CAST(event_key AS INTEGER)),0)
                           FROM computation_events WHERE origin='desktop'""").fetchone()[0]
                result=sync.remote(os.environ.get('GHOST_RESEARCH_SSH',''),request)
                if trace_cap:
                    trace_exchange(db,result)
                status['worker']=result.get('status')
                status['linked_at']=time.time()
                issues=result['issues']
                visual=result.get('visualization')
                if visual and issues and visual.get('issue')==issues[0].get('issue'):
                    db.execute('INSERT OR REPLACE INTO live_visual VALUES(1,?,?)',(visual['issue'],sync.encode(visual)))
                for issue in issues:
                    stamp=issue['issue']
                    if db.execute('SELECT 1 FROM live_forecasts WHERE stamp=?',(stamp,)).fetchone():
                        continue
                    db.execute('INSERT INTO live_forecasts VALUES(?,?,?)',
                        (stamp,sync.encode(issue),sync.encode(production(stamp,issue['scope']))))
            except (ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
                status['transport_error']=type(error).__name__
        if status.get('transport_error'):
            last=db.execute('SELECT data FROM live_status').fetchone()
            if last:
                status['linked_at']=json.loads(last[0]).get('linked_at')
        db.execute('INSERT OR REPLACE INTO live_status VALUES(1,?)',(sync.encode(status),))
        resolve(db,now)
        db.execute('DELETE FROM computation_events WHERE id <= (SELECT max(id)-14000 FROM computation_events)')
        db.execute('DELETE FROM live_forecasts WHERE stamp<?',(now-14*86400,))
        db.execute('DELETE FROM live_outcomes WHERE stamp<?',(now-14*86400,))
        db.commit()


def published(known):
    out={'server_at':time.time(),'status':None,'forecast':None,'resolved':[]}
    try:
        with sync.ro(FILE) as db:
            status=db.execute('SELECT data FROM live_status').fetchone()
            if status:
                out['status']=json.loads(status[0])
            found=db.execute('SELECT * FROM live_forecasts ORDER BY stamp DESC LIMIT 1').fetchone()
            if found:
                out['forecast']=json.loads(found['data'])
                out['production']=json.loads(found['production'])
                if known != found['stamp']:
                    visual=db.execute('SELECT data FROM live_visual WHERE stamp=?',(found['stamp'],)).fetchone()
                    if visual:
                        out['visualization']=json.loads(visual[0])
            for row in db.execute("""SELECT f.data,f.production,o.* FROM live_outcomes o
                JOIN live_forecasts f ON f.stamp=o.stamp WHERE o.status='observed' ORDER BY o.at DESC LIMIT 12"""):
                issue=json.loads(row['data'])
                h=str(row['hour'])
                q=issue['forecast'][h]['q']
                output={key:row[key] for key in ('stamp','hour','at','temperature','condition')}
                out['resolved'].append({**output,'scope':issue['scope'],'particle':q[3],
                    'interval95':[q[0],q[6]],'persistence':issue['measured_f'],
                    'physical':issue['physical'][h],'production':json.loads(row['production']).get(h)})
    except (OSError,sqlite3.Error):
        pass
    return out


if __name__=='__main__':
    once()
