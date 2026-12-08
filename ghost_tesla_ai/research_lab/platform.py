"""Bounded, read-only platform views and receipts from the enrolled discovery worker."""
from contextlib import closing
from functools import lru_cache
import json
import math
from pathlib import Path
import sqlite3
import time

from . import sync

LOG = sync.ROOT/'discovery-platform.sqlite3'
EVIDENCE = Path('/opt/ghost-tesla-ai/research-lab/repair-evidence/v7')
SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_events(
 id INTEGER PRIMARY KEY, at REAL NOT NULL, job TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS discovery_receipts(
 job TEXT NOT NULL, steps INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(job,steps)
);
"""


def record(desktop, now):
    """Store only evidence present in authenticated worker snapshots."""
    discovery = desktop.get('discovery') or {}
    if discovery.get('protocol') != 1:
        return
    with closing(sqlite3.connect(LOG,timeout=.4)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        jobs=discovery.get('jobs') or []
        known={j['id'] for j in jobs}
        with db:
            for event in desktop.get('events') or []:
                if event.get('evidence') in known and type(event.get('id')) is int:
                    db.execute('INSERT OR IGNORE INTO discovery_events VALUES(?,?,?,?)',
                               (event['id'],event['at'],event['evidence'],sync.encode(event)))
            for job in jobs:
                if job.get('iteration') or job.get('state')=='completed' and job.get('result'):
                    db.execute('INSERT OR IGNORE INTO discovery_receipts VALUES(?,?,?)',
                               (job['id'],job['done'],sync.encode({'seen_at':now,**job})))
            db.execute('DELETE FROM discovery_events WHERE id <= (SELECT max(id)-2000 FROM discovery_events)')


@lru_cache(maxsize=2)
def context(bucket):
    """Expose published sensor and forecast inputs without coordinates or raw state."""
    now=time.time()
    out={}
    try:
        with sync.ro(sync.PRIMARY) as db:
            states=dict(db.execute("SELECT key,value FROM system_state WHERE key IN ('tessie_history_sync','winter_weather')"))
            history=json.loads(states.get('tessie_history_sync','{}'))
            weather=json.loads(states.get('winter_weather','{}'))
            out['history']={k:history.get(k) for k in ('status','checked_at','inserted_total','requests_total','last_request')}
            fetched=weather.get('fetched_at')
            out['weather']={'source':weather.get('source'),'at':fetched,'status':weather.get('status'),
                'hours':[{'at':r['ts'],'f':r.get('temp_f')} for r in weather.get('hours',[])
                         if isinstance(r.get('ts'),(float,int)) and r['ts']>=now-3600][:7]}
            row=db.execute("""SELECT ts,pack_current_a,pack_voltage_v,battery_level FROM telemetry
                              WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1""").fetchone()
            if row:out['electrical']=dict(row)
        with sync.ro(sync.LEDGER) as db:
            row=db.execute("""SELECT issued_at,observed_at,target_at,served_model,predictions,weather,scenario,label
                              FROM thermal_issues WHERE served_model IS NOT NULL ORDER BY issued_at DESC LIMIT 1""").fetchone()
            if row:
                out['production']={k:row[k] for k in ('issued_at','observed_at','target_at','served_model','scenario','label')}
                p=json.loads(row['predictions']).get('served')
                out['production'].update({'f':p[1] if isinstance(p,list) and len(p)==2 else None,
                    'has_weather_series':bool(json.loads(row['weather']).get('inputs_f'))})
    except (OSError,sqlite3.Error,ValueError):
        pass
    return out


@lru_cache(maxsize=1)
def retained():
    try:
        reference=json.loads((EVIDENCE/'cpu-development-evidence.json').read_text())
        ablation=json.loads((EVIDENCE/'warm-bias-ablation.json').read_text())
        return {'comparisons':[{k:r['report'].get(k) for k in ('family','candidate_id','scores','evaluation_visits','evaluation_utc_days')}
                               for r in reference['runs']],
                'ablation':ablation['ablation_metrics'],'sensitivities':ablation['scaled_fit_singular_values']}
    except (OSError,ValueError,KeyError):
        return {}


@lru_cache(maxsize=8)
def reconstruct(dataset, family, coefficients):
    """Replay one retained training visit with a fixed final point parameter set."""
    try:
        from .archive import digest
        source=json.loads((sync.ROOT/'discovery-v7.json').read_text())
        if digest(source)!=dataset:return None
        visit=source['visits'][0]  # Explicitly one development training example.
        rows=visit['rows']
        pack=fast=rows[0][1]
        out=[[0,pack,pack]]
        for prev,row in zip(rows,rows[1:]):
            dt=(row[0]-prev[0])/3600
            ambient,power=prev[2:4]
            rate=coefficients[0]
            if family=='gradient':rate*=1+coefficients[2]*math.tanh((pack-ambient)/24)
            def next_temp(current,k):
                return current+(-math.expm1(-k*dt))*(ambient-current+coefficients[1]*power/k)
            pack=next_temp(pack,rate)
            expected=pack
            if family=='dual':
                fast=next_temp(fast,coefficients[2])
                expected=pack*(1-coefficients[3])+fast*coefficients[3]
            out.append([round((row[0]-rows[0][0])/60,2),row[1],round(expected,3)])
        stride=max(1,len(out)//104)
        return {'at':rows[0][0],'points':out[:-1:stride]+[out[-1]],'kind':'Pi reconstruction · frozen final point parameters · measured training forcing'}
    except (OSError,KeyError,IndexError,TypeError,ValueError,ZeroDivisionError):
        return None


def read(job=None, after=0):
    output={'events':[],'receipts':[]}
    if not job:
        output.update({'context':context(int(time.time()//30)),'retained':retained() if not after else None})
    try:
        with sync.ro(LOG) as db:
            if job:
                events=db.execute('SELECT data FROM discovery_events WHERE job=? ORDER BY id LIMIT 60',(job,))
                output['receipts']=[json.loads(r[0]) for r in db.execute('SELECT data FROM discovery_receipts WHERE job=? ORDER BY steps LIMIT 16',(job,))]
            elif after:
                events=db.execute('SELECT data FROM discovery_events WHERE id>? ORDER BY id LIMIT 64',(after,))
            else:
                events=db.execute('SELECT data FROM (SELECT * FROM discovery_events ORDER BY id DESC LIMIT 48) ORDER BY id')
            output['events']=[json.loads(r[0]) for r in events]
    except (OSError,sqlite3.Error,ValueError):
        pass
    if job and output['receipts']:
        done=output['receipts'][-1]
        coefficients=(done.get('result') or {}).get('point_parameters')
        if coefficients:
            output['trajectory']=reconstruct(done['dataset'],done['config']['family'],tuple(coefficients))
    return output
