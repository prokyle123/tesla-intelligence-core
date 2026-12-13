"""Bounded read-only research notification projection. No promotion authority."""
import json, math, sqlite3, time
from contextlib import closing
from pathlib import Path
DB=Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
PRODUCTION={'PRODUCTION','PRODUCTION_ACTIVE','PROMOTED','ACTIVE_PRODUCTION'}
ROLLBACK={'ROLLBACK','ROLLED_BACK','ROLLBACK_COMPLETE'}
def state(value):return str(value or '').strip().upper().replace('-','_').replace(' ','_')
def event(identifier,category,title,body,at):
    return {'id':identifier,'category':category,'title':title,'body':body,'at':float(at)}
def governance(path):
    if not path.is_file():raise RuntimeError('Governance database unavailable')
    events=[]; registry={}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'neural_v4_governor_events' in tables:
            for i,ts,g,old,new,kind in db.execute('SELECT id,ts,generation,from_stage,to_stage,event FROM neural_v4_governor_events ORDER BY id DESC LIMIT 80'):
                category='promotion' if state(new) in PRODUCTION and state(old) not in PRODUCTION else 'rollback' if state(new) in ROLLBACK or state(kind) in ROLLBACK else None
                if category:events.append(event(f'neural:{i}',category,'GHOST neural governor: '+('promotion' if category=='promotion' else 'rollback'),f'Generation {g}: governor recorded {str(new)[:60]}.',ts))
        if 'specialist_soc_events_v1' in tables:
            for i,ts,scope,model,stage in db.execute('SELECT rowid,at,scope,model,stage FROM specialist_soc_events_v1 ORDER BY rowid DESC LIMIT 80'):
                category='promotion' if state(stage) in PRODUCTION else 'rollback' if state(stage) in ROLLBACK else None
                if category:events.append(event(f'specialist:{i}',category,'GHOST specialist governor: '+('promotion' if category=='promotion' else 'rollback'),f'{str(model)[:80]} / {str(scope)[:40]}: governor recorded {str(stage)[:60]}.',ts))
        for table in ('model_runs','event_model_runs'):
            if table not in tables:continue
            for name,g,i in db.execute(f'''SELECT model_name,generation,id FROM {table} a WHERE promoted=1 AND id=(SELECT max(id) FROM {table} b WHERE b.model_name=a.model_name AND promoted=1) ORDER BY model_name LIMIT 200'''):
                registry[f'{table}/{str(name)[:100]}']=f'generation {g} (record {i}) marked promoted'
    return events,registry

def snapshot(db, now=None, path=DB):
    now=time.time() if now is None else now
    events,registry=governance(path)
    # Certified retrospective comparisons only; never call them production improvements.
    for job,submitted,raw in db.execute("""SELECT id,submitted,receipt FROM jobs WHERE state='finished' AND submitted>=? AND json_extract(receipt,'$.validation')='PI_INTELLIGENCE_CERTIFIED' ORDER BY submitted DESC LIMIT 100""",(now-86400,)):
        try:
            r=json.loads(raw); baseline=r['development_baselines']['production']; candidates=r['development_candidates']; b=float(baseline['day_balanced_mae']); days=int(baseline['utc_days']); best=min(float(v['day_balanced_mae']) for v in candidates.values())
            if not (days>=3 and math.isfinite(b) and math.isfinite(best) and b>0 and 0<=best<=.8*b):continue
            units=r.get('units',''); delta=b-best
            if units in ('°C','C'):b,best,delta=b*1.8,best*1.8,delta*1.8;units='°F'
            if units not in ('°F','F','percentage points','kWh','Wh','binary outcome score'):continue
            if delta < (.1 if units in ('°F','F','percentage points','kWh','Wh') else .02):continue
            scope=str(r.get('source_model',r.get('scope','model')))[:80]
            events.append(event('discovery:'+job,'discovery','GHOST development result',f'{scope}: {b:.2f} to {best:.2f} {units} MAE on {days} development days. Not independent qualification or production promotion.',submitted))
        except (KeyError,ValueError,TypeError,ArithmeticError):continue
    day=int(now//86400)*86400
    finished=db.execute("SELECT count(*) FROM jobs WHERE state='finished'").fetchone()[0]
    yesterday=db.execute("SELECT count(*) FROM jobs WHERE state='finished' AND submitted>=? AND submitted<?",(day-86400,day)).fetchone()[0]
    events=sorted(events,key=lambda x:(x['at'],x['id']))[-160:]
    workers={str(w)[:80]:now-seen>600 for w,seen in db.execute('SELECT id,seen FROM workers')}
    return {'version':1,'server_at':now,'events':events,'registry':registry,'workers':workers,'finished':finished,'summary_day':day,'summary_count':yesterday}
