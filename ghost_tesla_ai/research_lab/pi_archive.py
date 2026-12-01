"""Pi-only collection and durable shadow results, independent of desktop SSH."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import statistics
import time

if __package__:
    from . import archive, archive_models
else:
    import archive
    import archive_models

LIVE = Path(os.environ.get('GHOST_AI_DB', '/var/lib/ghost-tesla-ai/ghost_ai.sqlite3'))
ROOT = Path(os.environ.get('GHOST_RESEARCH_STATE', '/var/lib/ghost-research-lab-pi'))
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
    for event in events:
        print(archive.encode(event),flush=True)
    print(archive.encode({'event':'archive_coverage','min_visits':archive.MIN_VISITS,
          'cohorts':{f'{scope}/{label}':len(rows) for (scope,label),rows in groups.items()}}),flush=True)


def manifests(db):
    return [json.loads(row[0]) for row in db.execute('''SELECT manifest FROM archive_replays a WHERE id=(
        SELECT id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1) ORDER BY scope,label''')]


def ingest_results(db, desktop, now):
    inserted = 0
    for job in desktop.get('jobs', []):
        if job.get('kind')!='sensitivity' or job.get('state')!='completed' or job.get('backend')!='CUDA':
            continue
        row = db.execute('SELECT manifest FROM archive_replays WHERE id=?',(job.get('dataset'),)).fetchone()
        if not row:
            continue
        item = json.loads(row[0])
        count = archive.cuda_count(item)
        if job.get('id')!=archive.cuda_id(job['dataset'],archive.cuda_config(item)):
            continue
        result = job.get('result') or {}
        execution = result.get('execution') or {}
        if (job.get('done')!=count or job.get('total')!=count or result.get('paths')!=count
                or result.get('decision')!='SENSITIVITY_ONLY' or execution.get('backend')!='CUDA'
                or not execution.get('kernel_seconds',0)>0 or 'TITAN X' not in execution.get('device','').upper()
                or not 0 <= execution.get('max_cpu_disagreement_f',float('inf')) <= 1e-9):
            continue
        inserted += db.execute('INSERT OR IGNORE INTO archive_cuda_receipts VALUES(?,?,?,?,?)',
                               (job['id'],job['dataset'],now,count,archive.encode(result))).rowcount
    return inserted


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
    return {'replays':totals[0], 'model_fits':totals[1], 'jobs':jobs,
            'coverage':[dict(row) for row in db.execute('SELECT * FROM archive_coverage ORDER BY scope,label')],
            'min_visits':archive.MIN_VISITS,
            'cuda_receipts':db.execute('SELECT count(*) FROM archive_cuda_receipts').fetchone()[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--source', type=Path, default=LIVE)
    args = parser.parse_args()
    study(args.root, args.source, time.time())


if __name__ == '__main__':
    main()
