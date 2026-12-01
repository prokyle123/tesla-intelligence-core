"""Pi-side cached status and authenticated, bounded SSH exchange."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time

if __package__:
    from . import pi_archive
    from .engine import LABELS, SCENARIOS, STEPS, encode, metrics
else:
    import pi_archive
    from engine import LABELS, SCENARIOS, STEPS, encode, metrics

ROOT=Path(os.environ.get('GHOST_RESEARCH_STATE', '/var/lib/ghost-research-lab-pi'))
LEDGER=Path(os.environ.get('GHOST_AI_DATA_DIR', '/var/lib/ghost-tesla-ai'))/'thermal-v5.1-outcomes.sqlite3'
RESEARCH_DB=Path('/var/lib/ghost-tesla-research-v5/research.sqlite3')
PRIMARY=LEDGER.with_name('ghost_ai.sqlite3')
OP='research-lab-v1'
LIMIT=1_000_000
SCHEMA="""
CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, at REAL NOT NULL, action TEXT NOT NULL,
 value TEXT NOT NULL, ack REAL);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
"""


@contextmanager
def ro(path):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.45)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        yield db


def control_db():
    db=sqlite3.connect(ROOT/'control.sqlite3',timeout=.8)
    db.row_factory=sqlite3.Row
    db.executescript(SCHEMA)
    return db


def put(db,key,value):
    db.execute('INSERT OR REPLACE INTO state VALUES(?,?)',(key,encode(value)))


def read(db,key,default=None):
    row=db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
    return json.loads(row[0]) if row else default


def write_cache(payload):
    with tempfile.NamedTemporaryFile(mode='w',dir=ROOT,delete=False) as stream:
        serialized=Path(stream.name)
        try:
            stream.write(encode(payload))
            stream.flush()
            os.fsync(stream.fileno())
            serialized.replace(ROOT/'snapshot.json')
        finally:
            serialized.unlink(missing_ok=True)


def cache():
    try:
        return json.loads((ROOT/'snapshot.json').read_text())
    except (OSError,ValueError):
        return {}


def anon(key,value):
    return hmac.new(key,str(value).encode(),hashlib.sha256).hexdigest()


def outdoor(points,stamp,fallback):
    for (a,first),(b,last) in zip(points,points[1:]):
        if a<=stamp<=b and 0<b-a<=10800:
            return first+(last-first)*(stamp-a)/(b-a)
    return fallback


def export(cursor,key):
    if not LEDGER.is_file():
        return [],cursor
    with ro(LEDGER) as con:
        rows=con.execute("""SELECT * FROM thermal_issues WHERE status='SCORED' AND
              (resolved_at,id)>(?,?) ORDER BY resolved_at,id LIMIT 32""",tuple(cursor)).fetchall()
    result=[item for row in rows if (item:=encode_issue(row,key,scored=True))]
    return result,([rows[-1]['resolved_at'],rows[-1]['id']] if rows else cursor)


def encode_issue(row,key,*,scored):
    if row['scenario'] not in SCENARIOS or row['label'] not in LABELS or row['session']=='drive-boundary-unverified':
        return None
    tele=json.loads(row['telemetry'])
    weather=json.loads(row['weather'])
    if tele.get('outside_temp_c') is None or tele.get('battery_temp_c') is None:
        return None
    fallback=tele['outside_temp_c']*1.8+32
    item={'id':anon(key,row['id']),'scope':SCENARIOS[row['scenario']],'label':row['label'],
          'session':anon(key,row['session']),'issue':row['issued_at'],'target':row['window_end'],
          'pack_f':tele['battery_temp_c']*1.8+32,'outside_f':fallback,'generation':row['served_model'],
          'ambient_f':[outdoor(weather['inputs_f'],row['issued_at']+450+900*h,fallback) for h in range(STEPS)],
          # Preserve the enrolled worker's v1 benchmark allowlist.
          'predictions':{name:value for name,value in json.loads(row['predictions']).items()
                         if name in ('served','tree','neural','persistence','retention')}}
    if scored:
        item.update(actual_f=row['actual_f'],resolved=row['resolved_at'])
    return item


def pending_issues(now,key):
    if not LEDGER.is_file():
        return []
    with ro(LEDGER) as con:
        rows=con.execute("""SELECT * FROM thermal_issues WHERE status='PENDING' AND issued_at>=?
              AND window_end>? AND label IN ('h1','h3','h6') ORDER BY issued_at DESC,id LIMIT 32""",
              (now-86400,now+300)).fetchall()
    return [item for row in rows if (item:=encode_issue(row,key,scored=False))]


def remote(target,payload):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}',target):
        raise ValueError('invalid enrolled desktop target')
    filename=os.environ.get('GHOST_RESEARCH_SSH_CONFIG')
    args=['ssh',*(['-F',filename] if filename else []),'-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oConnectTimeout=3',
          '-oClearAllForwardings=yes','-oRequestTTY=no','-oUpdateHostKeys=no',target,os.environ.get('GHOST_WORKER_SSH_COMMAND','ghost-research-lab')]
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as process:
        import threading
        timer=threading.Timer(16,process.kill)
        timer.start()
        try:
            process.stdin.write(encode(payload).encode())
            process.stdin.close()
            response=process.stdout.read(LIMIT+1)
            if len(response)>LIMIT:
                raise ValueError('desktop response exceeds budget')
            if process.wait():
                raise ValueError('desktop exchange failed')
            obj=json.loads(response)
            if type(obj) is not dict or obj.get('operation')!=OP or type(obj.get('snapshot')) is not dict:
                raise ValueError('invalid desktop exchange response')
            return obj
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def pi_evidence(now):
    from collections import defaultdict
    result={'domains':[],'timeseries':[],'governance':[],'telemetry':None,'forecast_events':[]}
    if PRIMARY.is_file():
        with ro(PRIMARY) as con:
            row=con.execute("""SELECT ts,battery_temp_c,outside_temp_c FROM telemetry
                  WHERE source='tessie_api' AND battery_temp_c IS NOT NULL ORDER BY ts DESC LIMIT 1""").fetchone()
            if row:
                result['telemetry']={'at':row['ts'],'pack_f':row['battery_temp_c']*1.8+32,
                                     'outside_f':None if row['outside_temp_c'] is None else row['outside_temp_c']*1.8+32}
    try:
        with closing(pi_archive.connect(ROOT)) as local:
            result['archive']=pi_archive.snapshot(local)
    except (OSError,sqlite3.Error,ValueError):
        pass
    if RESEARCH_DB.is_file():
        try:
            with ro(RESEARCH_DB) as con:
                result['legacy_replays']=con.execute(
                    "SELECT count(*) FROM jobs WHERE status='done' AND metrics IS NOT NULL").fetchone()[0]
                rows=con.execute('SELECT domain,source,band,assessed,report FROM governed_thermal_reviews ORDER BY assessed DESC LIMIT 30')
                for row in rows:
                    result['governance'].append({'domain':row['domain'].rsplit('/',1)[0],'source':row['source'],
                        'band':row['band'],'at':row['assessed'],**json.loads(row['report'])})
        except sqlite3.Error:
            pass
    if not LEDGER.is_file():
        return result
    with ro(LEDGER) as con:
        rows=con.execute("""SELECT * FROM thermal_issues WHERE issued_at>=? ORDER BY issued_at,id LIMIT 9000""",
                         (now-60*86400,)).fetchall()
    grouped=defaultdict(list)
    trends=defaultdict(list)
    events=[]
    for row in rows:
        if row['status']!='SCORED':
            continue
        key=(row['scenario'],row['band'],row['label'],row['served_model'])
        grouped[key].append(row)
        if row['session']!='drive-boundary-unverified':
            trends[(int(row['issued_at']//86400),row['scenario'],row['label'],row['served_model'])].append(row)
        events.append({'at':row['resolved_at'],'source':'Pi ledger','kind':'Verified forecast outcome',
                       'detail':f"{row['scenario']} {row['label']} · signed error {row['signed_error_f']:+.1f}°F",
                       'evidence':f"Forecast #{row['id']}"})
    def summarize(group):
        unique={}
        for row in group:
            if row['session']!='drive-boundary-unverified':
                unique.setdefault(row['session'],row)
        chosen=list(unique.values())
        if not chosen:
            return {'windows':len(group),'sessions':0,'mae_f':None,'rmse_f':None,'bias_f':None,'coverage':None}
        values=metrics([row['signed_error_f'] for row in chosen])
        coverage=[row['low_f']<=row['actual_f']<=row['high_f'] for row in chosen
                  if row['low_f'] is not None and row['high_f'] is not None]
        values['coverage']=sum(coverage)/len(coverage) if coverage else None
        values['windows']=len(group)
        values['interval_sessions']=len(coverage)
        return values
    result['domains']=[{'scope':scope,'band':band,'horizon':horizon,'generation':gen,'evidence':'prospective measured',
                        'last_at':group[-1]['resolved_at'],**summarize(group)}
                       for (scope,band,horizon,gen),group in grouped.items()]
    result['timeseries']=[{'at':day*86400,'scope':scope,'horizon':horizon,'generation':gen,**summarize(group)}
                          for (day,scope,horizon,gen),group in sorted(trends.items())]
    result['forecast_events']=sorted(events,key=lambda row:row['at'],reverse=True)[:18]
    return result


def once(now):
    with (ROOT/'sync.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with closing(control_db()) as local:
            key=read(local,'anonymizer')
            if not key:
                key=secrets.token_hex(32)
                with local:
                    put(local,'anonymizer',key)
            cursor=read(local,'cursor',[0,0])
            secret=bytes.fromhex(key)
            try:
                rows,advance=export(cursor,secret)
                pending=pending_issues(now,secret)
            except (OSError,ValueError,sqlite3.Error):
                rows,advance,pending=[],cursor,[]
            commands=[{'id':row['id'],'action':row['action'],'value':json.loads(row['value'])}
                      for row in local.execute('SELECT * FROM commands WHERE ack IS NULL ORDER BY at LIMIT 12')]
            previous=cache()
            try:
                request={'operation':OP,'rows':rows,'pending':pending,'commands':commands}
                if previous.get('desktop',{}).get('archive_protocol')==1:
                    try:
                        with closing(pi_archive.connect(ROOT)) as research:
                            manifests=pi_archive.manifests(research)
                        known=set(previous['desktop'].get('archive_ids',[]))
                        missing=[item for item in manifests if pi_archive.archive.digest(item) not in known]
                        if missing:
                            request['archive']=missing
                    except (OSError,sqlite3.Error,ValueError):
                        pass
                target=os.environ.get('GHOST_RESEARCH_SSH','')
                if not target:
                    raise ValueError('desktop not configured')
                try:
                    result=remote(target,request)
                except ValueError:
                    # A rollback can restore an older bridge after its capability was cached.
                    if 'archive' not in request:
                        raise
                    del request['archive']
                    result=remote(target,request)
                if result.get('snapshot',{}).get('archive_protocol')==1:
                    try:
                        with closing(pi_archive.connect(ROOT)) as research, research:
                            ingested=pi_archive.ingest_results(research,result['snapshot'],now)
                        if ingested:
                            print(encode({'event':'cuda_results_ingested','experiments':ingested}),flush=True)
                    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as error:
                        print(encode({'event':'cuda_receipt_error','error':type(error).__name__}),flush=True)
                if result.get('accepted')!=[item['id'] for item in commands]:
                    raise ValueError('desktop did not acknowledge submitted controls')
                previous.update(desktop=result['snapshot'],connected_at=now,transport_error=None)
                with local:
                    put(local,'cursor',advance)
                    local.executemany('UPDATE commands SET ack=? WHERE id=?',[(now,item['id']) for item in commands])
            except (ValueError,OSError,subprocess.SubprocessError) as error:
                previous['transport_error']=type(error).__name__
            try:
                previous['pi']=pi_evidence(now)
            except (OSError,sqlite3.Error,ValueError):
                previous.setdefault('pi',{})
            previous['checked_at']=now
            write_cache(previous)
            print(encode({'checked_at':now,'connected':previous.get('connected_at')==now,
                          'pending_controls':len(commands),'submitted_outcomes':len(rows)}),flush=True)


if __name__=='__main__':
    once(time.time())
