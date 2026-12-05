"""Pi-only collection and durable shadow results, independent of desktop SSH."""
import argparse
from contextlib import closing
import fcntl
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

if __package__:
    from . import archive, archive_models
    from . import engine, particle_evidence, particle_jobs, thermal_fit
else:
    import archive
    import archive_models
    import engine, particle_evidence, particle_jobs, thermal_fit

from .. import config

LIVE = config.DB_PATH
ROOT = Path(config.get('GHOST_RESEARCH_LAB_STATE', '/var/lib/ghost-research-lab-pi'))
SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_coverage(
 scope TEXT NOT NULL, label TEXT NOT NULL, visits INTEGER NOT NULL, checked REAL NOT NULL,
 median_drift_f REAL,
 PRIMARY KEY(scope,label));
CREATE TABLE IF NOT EXISTS archive_replays(
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, label TEXT NOT NULL, manifest TEXT NOT NULL,
 last_end REAL NOT NULL, started REAL NOT NULL, finished REAL NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_model_trials(
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL REFERENCES archive_replays(id),
 scope TEXT NOT NULL, label TEXT NOT NULL, started REAL NOT NULL, finished REAL NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_cuda_receipts(
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL, received REAL NOT NULL, paths INTEGER NOT NULL,
 result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_fit_receipts(
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL REFERENCES archive_replays(id),
 received REAL NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_history_studies(
 dataset TEXT PRIMARY KEY, checked REAL NOT NULL, result TEXT NOT NULL);
"""


def connect(root):
    db = sqlite3.connect(root/'archive.sqlite3', timeout=1)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def study(root, source, now):
    from ghost_tesla_ai import thermal_trajectory

    with (root/'archive.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=1)) as live:
            live.row_factory = sqlite3.Row
            groups = archive.collect(live, now, thermal_trajectory)
            history_id=history_identity(live,now)
        events = []
        with closing(connect(root)) as db, db:
            for (scope, label), rows in groups.items():
                drift = statistics.median(row[-1]-row[2] for row in rows) if len(rows)>=3 else None
                db.execute('INSERT OR REPLACE INTO archive_coverage VALUES(?,?,?,?,?)',
                           (scope,label,len(rows),now,drift))
                if len(rows)<archive.MIN_VISITS:
                    continue
                prior = db.execute('SELECT max(last_end) FROM archive_replays WHERE scope=? AND label=?',
                                   (scope,label)).fetchone()[0]
                if prior is not None and sum(row[0]>prior for row in rows)<archive.NEW_VISITS:
                    continue
                item = {'scope':scope,'label':label,'rows':rows}
                key = archive.digest(item)
                started = time.time()
                result = archive.replay(item)
                finished = time.time()
                db.execute('INSERT INTO archive_replays VALUES(?,?,?,?,?,?,?,?)',
                           (key,scope,label,archive.encode(item),rows[-1][1],started,finished,archive.encode(result)))
                events.append({'event':'archive_replay','dataset':key,'scope':scope,'horizon':label,
                     'split':result['split_visits'],'residual_fits':result['residual_fits'],
                     'mae_f':{name:round(score['mae_f'],4) for name,score in result['candidates'].items()},
                     'backend':'Pi CPU','decision':'SHADOW_ONLY'})
            for item in manifests(db):
                dataset = archive.digest(item)
                key = archive.digest([archive_models.POLICY,dataset])
                if db.execute('SELECT 1 FROM archive_model_trials WHERE id=?',(key,)).fetchone():
                    continue
                started = time.time()
                trial = archive_models.replay(item)
                finished = time.time()
                db.execute('INSERT INTO archive_model_trials VALUES(?,?,?,?,?,?,?)',
                           (key,dataset,item['scope'],item['label'],started,finished,archive.encode(trial)))
                events.append({'event':'archive_architecture_trial','dataset':dataset,'trial':key,
                     'scope':item['scope'],'horizon':item['label'],'split':trial['split_visits'],
                     'residual_fits':trial['residual_fits'],'ensemble':trial['ensemble'],
                     'mae_f':{name:round(score['mae_f'],4) for name,score in trial['candidates'].items()},
                     'backend':'Pi CPU','decision':'SHADOW_ONLY'})
        try:
            particle_research(root,source,now)
        except (OSError, sqlite3.Error, ValueError) as error:
            print(archive.encode({'event':'particle_replay_error','error':str(error)[:180]}),flush=True)
        if history_id:
            study_history(root,source,history_id,now)
    for event in events:
        print(archive.encode(event),flush=True)
    print(archive.encode({'event':'archive_coverage','min_visits':archive.MIN_VISITS,
          'cohorts':{f'{scope}/{label}':len(rows) for (scope,label),rows in groups.items()}}),flush=True)


def particle_research(root, source, now):
    with closing(connect(root)) as db:
        coverage = particle_evidence.refresh(db,source,now)
        exports = particle_evidence.exports(db)
    with closing(engine.connect(root/'particle.sqlite3')) as db:
        engine.recover(db,now)
        with db:
            for _,item in exports:
                particle_jobs.ingest(db,[item],now)
            particle_jobs.plan(db,now,cpu=True)
        while (job:=engine.select(db,engine.DEFAULT,time.time())) is not None:
            engine.run_batch(db,job,engine.DEFAULT,{},None,time.time())
    print(archive.encode({'event':'particle_evidence','visits':coverage,
                          'datasets':[key for key,_ in exports]}),flush=True)


def history_identity(live,now):
    since=now-14*archive.DAY
    manual=tuple(live.execute("""SELECT count(*),max(id) FROM telemetry
                                 WHERE source='tessie_history' AND ts>=?""",(since,)).fetchone())
    automatic=(0,None)
    if live.execute("SELECT 1 FROM sqlite_master WHERE name='tessie_history_reconciled'").fetchone():
        automatic=tuple(live.execute("""SELECT count(*),max(retrieved_at) FROM tessie_history_reconciled
                                         WHERE measured_at>=?""",(since,)).fetchone())
    if manual[0] or automatic[0]:
        return archive.digest(['historical-shadow-audit-1',manual,automatic,int(now//archive.DAY)])
    return None


def study_history(root,source,dataset,now):
    from ghost_tesla_ai.research_audit import historical_study

    with closing(connect(root)) as db:
        if db.execute('SELECT 1 FROM archive_history_studies WHERE dataset=?',(dataset,)).fetchone():
            return
        result=historical_study(source,14)
        with db:
            db.execute('INSERT OR IGNORE INTO archive_history_studies VALUES(?,?,?)',
                       (dataset,now,archive.encode(result)))
        print(archive.encode({'event':'historical_shadow_audit','dataset':dataset,
                              'selected_by_source':result.get('selected_by_source'),
                              'strict_replay_visits':result.get('strict_replay_visits_with_archived_evidence'),
                              'level1_archive_drift':result.get('level1_archive_drift')}),flush=True)


def manifests(db):
    return [json.loads(row[0]) for row in db.execute('''SELECT manifest FROM archive_replays a WHERE id=(
        SELECT id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1) ORDER BY scope,label''')]


def ingest_results(db, desktop, now):
    inserted = 0
    for job in desktop.get('jobs', []):
        if job.get('kind')!='sensitivity' or job.get('state')!='completed' or job.get('backend')!='CUDA':
            continue
        if db.execute('SELECT 1 FROM archive_cuda_receipts WHERE id=?',(job.get('id'),)).fetchone():
            continue
        row = db.execute('SELECT manifest FROM archive_replays WHERE id=?',(job.get('dataset'),)).fetchone()
        if not row:
            continue
        item = json.loads(row[0])
        interruption=(job.get('config') or {}).get('scenario')==archive.INTERRUPTION
        if interruption and (item['scope']!='level1' or item['label']!='h6'):
            continue
        count=archive.interruption_count(item) if interruption else archive.cuda_count(item)
        cfg=archive.interruption_config(item) if interruption else archive.cuda_config(item)
        if job.get('id')!=archive.cuda_id(job['dataset'],cfg):
            continue
        result = job.get('result') or {}
        execution = result.get('execution') or {}
        if (job.get('done')!=count or job.get('total')!=count or result.get('paths')!=count
                or result.get('decision')!='SENSITIVITY_ONLY' or execution.get('backend')!='CUDA'
                or not execution.get('kernel_seconds',0)>0 or 'TITAN X' not in execution.get('device','').upper()
                or not 0 <= execution.get('max_cpu_disagreement_f',float('inf')) <= 1e-9):
            continue
        check=archive.check_interruption if interruption else archive.check_sensitivity
        disagreement=check(item,result.get('effects'))
        if disagreement is None:
            continue
        result = dict(result, pi_reference_max_disagreement_f=disagreement, scenario=cfg.get('scenario'))
        inserted += db.execute('INSERT OR IGNORE INTO archive_cuda_receipts VALUES(?,?,?,?,?)',
                               (job['id'],job['dataset'],now,count,archive.encode(result))).rowcount
    return inserted


def ingest_thermal_fits(db,desktop,now):
    accepted=0
    for job in desktop.get('thermal_searches',[]):
        if job.get('kind')!='thermal_fit' or job.get('state')!='completed' or job.get('backend') not in ('CUDA','CPU'):
            continue
        key,dataset=job.get('id'),job.get('dataset')
        if key!=archive.digest([thermal_fit.POLICY,dataset]) or job.get('done')!=thermal_fit.CANDIDATES:
            continue
        if db.execute('SELECT 1 FROM archive_fit_receipts WHERE id=?',(key,)).fetchone():
            continue
        row=db.execute('SELECT manifest FROM archive_replays WHERE id=?',(dataset,)).fetchone()
        if row is None:
            continue
        result=job.get('result') or {}
        timing=result.get('execution') or {}
        finalists=result.get('finalists')
        if not isinstance(finalists,dict) or set(finalists)!=set(thermal_fit.FAMILIES):
            continue
        backend=job['backend']
        if timing.get('backend')!=backend:
            continue
        if backend=='CUDA' and ('TITAN X' not in timing.get('device','').upper()
                or not 0<timing.get('kernel_seconds',0)<300
                or not 0<=timing.get('max_cpu_disagreement_f',float('inf'))<=1e-9):
            continue
        if backend=='CPU' and timing.get('method')!='analytical-cpu-v1':
            continue
        try:
            manifest=json.loads(row[0])
            if backend=='CPU':
                best=thermal_fit.analytical_batch(manifest,0,thermal_fit.CANDIDATES)
                if {family:choice[1] for family,choice in best.items()}!=finalists:
                    continue
            replayed=thermal_fit.report(manifest,finalists)
        except (TypeError,ValueError,ArithmeticError):
            continue
        if not same_result(replayed,{k:v for k,v in result.items() if k!='execution'}):
            continue
        accepted+=db.execute('INSERT OR IGNORE INTO archive_fit_receipts VALUES(?,?,?,?)',
                (key,dataset,now,archive.encode({**replayed,'execution':timing}))).rowcount
    return accepted


def same_result(first,second):
    if type(first)!=type(second):
        return False
    if isinstance(first,dict):
        return first.keys()==second.keys() and all(same_result(v,second[k]) for k,v in first.items())
    if isinstance(first,list):
        return len(first)==len(second) and all(same_result(a,b) for a,b in zip(first,second))
    if isinstance(first,float):
        return math.isclose(first,second,rel_tol=1e-12,abs_tol=1e-10)
    return first==second


def snapshot(db):
    history = '''SELECT id,id AS dataset,scope,label,started,finished,result FROM archive_replays
        UNION ALL SELECT id,dataset,scope,label,started,finished,result FROM archive_model_trials'''
    totals = db.execute(f"""SELECT count(*), COALESCE(sum(json_extract(result,'$.residual_fits')),0)
                           FROM ({history})""").fetchone()
    jobs = []
    for row in db.execute(history+' ORDER BY finished DESC LIMIT 9'):
        result = json.loads(row['result'])
        result.update(horizon=row['label'], finding=result['hypothesis'])
        for score in result['candidates'].values():
            score.update(windows=score['visits'],sessions=score['visits'])
        jobs.append({'id':row['id'],'dataset':row['dataset'],'kind':'replay','scope':row['scope'],
                     'objective':result['hypothesis'],'priority':None,'created':row['started'],
                     'started':row['started'],'finished':row['finished'],'runtime':row['finished']-row['started'],
                     'total':result['split_visits'][-1],'done':result['split_visits'][-1],
                     'config':{'label':row['label'],'split_visits':result['split_visits']},'state':'completed',
                     'backend':'CPU','result':result})
    nominal=[]
    for row in db.execute("""SELECT a.scope,a.label,r.received,r.result FROM archive_fit_receipts r
            JOIN archive_replays a ON a.id=r.dataset WHERE json_extract(r.result,'$.policy')=?
            ORDER BY r.received DESC LIMIT 8""",(thermal_fit.POLICY,)):
        result=json.loads(row['result'])
        nominal.append({'backend':result.get('execution',{}).get('backend'),
                        **{key:row[key] for key in ('scope','label','received')},
                        **{key:result[key] for key in ('selected_on_calibration','metrics','partitions','policy')}})
    return {'replays':totals[0], 'model_fits':totals[1], 'jobs':jobs,
            'coverage':[dict(row) for row in db.execute('SELECT * FROM archive_coverage ORDER BY scope,label')],
            'min_visits':archive.MIN_VISITS,
            'nominal_horizon_fits':nominal,
            'counterfactuals':[{'received':row['received'],'result':json.loads(row['result'])} for row in db.execute(
                "SELECT received,result FROM archive_cuda_receipts WHERE json_extract(result,'$.scenario')=? ORDER BY received DESC LIMIT 3",
                (archive.INTERRUPTION,))],
            'cuda_receipts':db.execute('SELECT count(*) FROM archive_cuda_receipts').fetchone()[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--source', type=Path, default=LIVE)
    args = parser.parse_args()
    study(args.root, args.source, time.time())


if __name__ == '__main__':
    main()
