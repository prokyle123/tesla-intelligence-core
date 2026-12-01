"""V4.3 advisory episode memory; never modifies production telemetry or models."""
import contextlib, fcntl, hashlib, json, os, sqlite3, tempfile, time
from pathlib import Path
import adaptive_v4 as a

KINDS={'CHARGE_POWER':('Charging power',1950), 'PARK_DRAIN':('Parked battery drain',7350)}
QUALIFIED={'watch','no_watch_threshold_crossed'}

def advance(old, assessment, ts, separation):
    s=dict(old or {})
    if ts<=s.get('last_seen',0): return s
    s['last_seen']=ts
    status=assessment.get('status')
    s['latest_assessment']=status
    if status not in QUALIFIED:
        s['evidence']='insufficient'
        if s.get('active'):
            s.update(phase='suspended',deviations=0,recoveries=0)
        return s
    s['evidence']='qualified'
    gap=ts-s.get('last_counted',0)
    if gap<separation:
        s['evidence']='overlapping'
        return s
    if gap>max(6*3600,3*separation):
        s.update(deviations=0,recoveries=0)
    s['last_counted']=ts
    if status=='watch':
        if not s.get('active'):
            s.update(active=True,opened_at=ts,deviations=0,recoveries=0)
            s.pop('resolved_at',None)
        s['recoveries']=0
        s['deviations']=s.get('deviations',0)+1
        s['phase']='repeated' if s['deviations']>=2 else 'watch'
    elif s.get('active'):
        s['deviations']=0
        s['recoveries']=s.get('recoveries',0)+1
        s['phase']='recovering'
        if s['recoveries']>=2:
            s.update(active=False,phase='resolved',resolved_at=ts)
    else:
        s.update(phase='no_watch',deviations=0,recoveries=0)
    return s

def update(result, db, path):
    if result.get('status')!='ok': return {'status':'unavailable','reason':'no_verified_source'}
    ts=a.num(result.get('source_ts'))
    if ts is None or not 0<=time.time()-ts<=180:
        return {'status':'unavailable','reason':'stale_source'}
    with contextlib.closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
        c.execute('PRAGMA query_only=ON')
        rows=c.execute('SELECT DISTINCT car_id,source FROM telemetry WHERE ts=?',(ts,)).fetchall()
    if len(rows)!=1 or rows[0][0] is None or rows[0][1]!='tessie_api':
        return {'status':'unavailable','reason':'ambiguous_source'}
    assessments=result.get('behavior_v42')
    if not isinstance(assessments,dict) or set(assessments)!=set(KINDS):
        return {'status':'unavailable','reason':'missing_behavior_assessments'}
    path=Path(path); out={}
    with open(str(path)+'.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try: doc=json.loads(path.read_text())
        except FileNotFoundError: doc={}
        if not isinstance(doc,dict): raise ValueError('Invalid investigation memory')
        for kind,(title,sep) in KINDS.items():
            key=hashlib.sha256(('behavior-v43:'+str(rows[0][0])+':'+kind).encode()).hexdigest()
            old=doc.get(key,{})
            if ts<old.get('last_seen',0):
                out[kind]={'status':'unavailable','reason':'out_of_order_source'}
                continue
            st=advance(old,assessments[kind],ts,sep)
            doc[key]=st; out[kind]={'status':'ok',**st}
            phase=st.get('phase')
            lines={
                'watch':'Historical deviation watch opened; independent repetition not yet established.',
                'repeated':'Watch repeated across separate qualified measurement windows; cause unknown.',
                'suspended':'Earlier watch remains unresolved; current comparable evidence is insufficient.',
                'recovering':'A separate qualified window did not cross the watch threshold; recovery not yet established.',
                'resolved':'Watch resolved after two separate qualified windows without a threshold crossing; not a fault assessment.'}
            if phase in lines and (phase!='resolved' or ts-st.get('resolved_at',0)<=3600):
                text=title+': '+lines[phase]
                if st.get('evidence')=='overlapping':
                    text+=' Latest window overlaps prior evidence and does not advance confirmation or recovery.'
                result['findings'].insert(0,{'id':'EPISODE_'+kind,'severity':'watch' if st.get('active') else 'info','text':text})
        fd,tmp=tempfile.mkstemp(prefix='.behavior-watch-',dir=str(path.parent))
        try:
            with os.fdopen(fd,'w') as f:
                json.dump(doc,f,allow_nan=False); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    return {'status':'ok','detectors':out}
