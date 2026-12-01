"""Advisory episode memory. No changes to production predictions or vehicle controls."""
import contextlib, hashlib, json, os, sqlite3, tempfile, time, fcntl
from pathlib import Path
import adaptive_v4 as a

# Conservative maximum length of the V4 one-hour measurement window.
MIN_SEPARATION=3900
MAX_CONTIGUOUS=6*3600


def advance(old, t, ts):
    """Pure episode state machine. Only distinct nonoverlapping eligible windows count."""
    r=dict(old or {})
    if ts<=r.get('last_seen',0): return r
    r['last_seen']=ts
    status=t.get('status')
    if status not in ('outside_historical_range','within_watch_margin'):
        r['evidence']='insufficient'
        if r.get('active'): r['phase']='suspended'
        r['deviations']=0; r['recoveries']=0
        return r
    r['evidence']='qualified'
    if status=='outside_historical_range':
        direction='faster_cooling' if t['observed_f_per_hour']<t['p10_f_per_hour'] else 'higher_rate'
        if not r.get('active') or direction!=r.get('direction'):
            r.update(active=True,phase='watch',direction=direction,opened_at=ts,last_counted=ts,deviations=1,recoveries=0)
        else:
            r['recoveries']=0
            if ts-r.get('last_counted',0)>=MIN_SEPARATION:
                r['deviations']=r.get('deviations',0)+1 if ts-r.get('last_counted',0)<=MAX_CONTIGUOUS else 1
                r['last_counted']=ts
            # A new excursion following missing evidence or a recovery requires renewed confirmation.
            r['phase']='repeated' if r.get('deviations',0)>=2 else 'watch'
        r['last_deviation_at']=ts
    elif r.get('active'):
        r['deviations']=0
        if ts-r.get('last_counted',0)>=MIN_SEPARATION:
            r['recoveries']=r.get('recoveries',0)+1 if ts-r.get('last_counted',0)<=MAX_CONTIGUOUS else 1
            r['last_counted']=ts
        r['phase']='recovering'
        if r.get('recoveries',0)>=2:
            r.update(active=False,phase='resolved',resolved_at=ts)
    elif r.get('phase')!='resolved': r['phase']='no_watch'
    return r


def update(result, db, path):
    if result.get('status')!='ok': return {'status':'unavailable','reason':'no_fresh_adaptive_evidence'}
    ts=a.num(result.get('source_ts'))
    if ts is None or not 0<=time.time()-ts<=180: return {'status':'unavailable','reason':'stale_source'}
    with contextlib.closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        rows=c.execute('SELECT car_id, '+a.FIELDS+' FROM telemetry WHERE ts=? AND source=? LIMIT 2',(ts,'tessie_api')).fetchall()
    if len(rows)!=1 or rows[0]['car_id'] is None: return {'status':'unavailable','reason':'ambiguous_source'}
    mode=a.mode(rows[0])
    if mode is None: return {'status':'unavailable','reason':'not_passive_regime'}
    key=hashlib.sha256(('thermal-v41:'+str(rows[0]['car_id'])+':'+mode).encode()).hexdigest()
    path=Path(path)
    with open(str(path)+'.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try: doc=json.loads(path.read_text())
        except FileNotFoundError: doc={}
        if not isinstance(doc,dict): raise ValueError('invalid episode memory')
        old=doc.get(key,{})
        if ts<old.get('last_seen',0): return {'status':'unavailable','reason':'out_of_order_source'}
        state=advance(old,result.get('thermal',{}),ts)
        doc[key]=state
        fd,tmp=tempfile.mkstemp(prefix='.thermal-watch-',dir=str(path.parent))
        try:
            with os.fdopen(fd,'w') as f:
                json.dump(doc,f,allow_nan=False); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    out={'status':'ok','regime':mode,**state}
    phase=state.get('phase')
    lines={
        'watch':'Thermal watch opened: a qualified historical deviation was observed. Repeated independent evidence is not yet established.',
        'repeated':'Thermal watch persists across separate, nonoverlapping measurement windows. The deviation is repeated; a vehicle fault or cause is not established.',
        'suspended':'Previous thermal watch remains unresolved. Comparable evidence is currently insufficient; no new anomaly or recovery is established.',
        'recovering':'Thermal watch: recent qualified evidence is within the watch margin. Recovery is not yet established across separate windows.',
        'resolved':'Thermal watch resolved by two separate qualified windows within the historical watch margin. This does not establish mechanical condition.'}
    if phase in lines:
        if phase!='resolved' or ts-state.get('resolved_at',0)<=3600:
            result['findings'].insert(0,{'id':'EPISODE','severity':'watch' if phase in ('watch','repeated','suspended','recovering') else 'info','text':lines[phase]})
    return out
