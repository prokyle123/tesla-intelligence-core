"""Persistent thermal experiments. Measurements and synthetic paths use separate tables."""
from contextlib import closing
import argparse
import hashlib
import fcntl
import json
import math
import os
from pathlib import Path
import random
import signal
import socket
import sqlite3
import statistics
import time

if __package__:
    from . import archive
    from . import particle, particle_jobs, thermal_fit, discovery
else:
    import archive
    import particle, particle_jobs, thermal_fit, discovery

GPU_KINDS = ('simulation', 'sensitivity', 'thermal_fit', 'particle', 'discovery')

MODES = {'STANDBY': (0, 0), 'ECO': (20,40), 'CONTINUOUS': (60,85), 'MAXIMUM': (90,100)}
SCOPES = ('parked', 'stopped', 'level1', 'heating', 'cold_soak')
LABELS = ('h1','h3','h6','coldest12','departure')
SCENARIOS = {'unplugged_passive':'parked','stopped_passive':'stopped',
             'charge_complete_passive':'complete','charging_passive':'level1'}
DEFAULT = {'mode':'CONTINUOUS','paused':False,'limit_c':68,'vram_mb':128,'power_ceiling_w':0,'rate_kwh':0.0,'priority':'stopped'}
VERSION = '1.0.0'
try:
    DESKTOP_RELEASE = Path(__file__).with_name('VERSION').read_text(encoding='ascii').strip()
except (OSError, UnicodeError):
    DESKTOP_RELEASE = None
STEPS = 48
BATCH = 1024
BATCH_MULTIPLIER = {'ECO':1,'CONTINUOUS':2,'MAXIMUM':4}
BATCH_CEILING = {'ECO':2,'CONTINUOUS':8,'MAXIMUM':8}
BATCH_TARGET_SECONDS = .5
PATHS = 8192
DAY = 86400
AMBIENT_CYCLE = tuple(2*math.sin(step*math.pi/STEPS) for step in range(STEPS))
RESIDUAL_DECAY = tuple(math.exp(-step/6) for step in range(STEPS))
OBJECTIVES = {
    'parked':'Measure sensitivity of passive pack cooling to thermal retention and changing ambient.',
    'stopped':'Stress-test a connected pack at zero charge power under uncertain ambient and sensor readings.',
    'level1':'Bound modeled charging warmth and interruption effects across plausible heat-transfer assumptions.',
    'heating':'Stress-test heater input uncertainty and pack inertia under low ambient temperatures.',
    'cold_soak':'Examine low-ambient boundary conditions, residual heat decay and sheltered/exposed sensitivity.',
}
SCHEMA = particle_jobs.SCHEMA + discovery.SCHEMA + """
CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inference_leases(token TEXT PRIMARY KEY, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY, scope TEXT NOT NULL, label TEXT NOT NULL,
 issue REAL NOT NULL, target REAL NOT NULL, resolved REAL NOT NULL, session TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, objective TEXT NOT NULL,
 priority INTEGER NOT NULL, dataset TEXT NOT NULL, config TEXT NOT NULL, created REAL NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued', total INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0,
 started REAL, finished REAL, runtime REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
 backend TEXT, result TEXT, error TEXT, retry_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS archive_datasets(
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, label TEXT NOT NULL, data TEXT NOT NULL,
 last_end REAL NOT NULL, received REAL NOT NULL);
CREATE TABLE IF NOT EXISTS prospective(
 job TEXT NOT NULL,issue_id TEXT NOT NULL,at REAL NOT NULL,issue REAL NOT NULL,target REAL NOT NULL,
 session TEXT NOT NULL,band TEXT NOT NULL,baseline REAL NOT NULL,prediction REAL NOT NULL,half_width REAL,
 PRIMARY KEY(job,issue_id));
CREATE TABLE IF NOT EXISTS batches(job TEXT NOT NULL, offset INTEGER NOT NULL, paths INTEGER NOT NULL,
 at REAL NOT NULL, seconds REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY(job,offset));
CREATE TABLE IF NOT EXISTS telemetry(at REAL PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at REAL NOT NULL, source TEXT NOT NULL,
 kind TEXT NOT NULL, detail TEXT NOT NULL, evidence TEXT);
CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY CHECK(id=1), at REAL NOT NULL, since REAL NOT NULL,
 state TEXT NOT NULL, reason TEXT);
CREATE INDEX IF NOT EXISTS evidence_domain ON evidence(scope,label,issue);
CREATE INDEX IF NOT EXISTS research_batches_at ON batches(at);
"""


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def identity(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def connect(path):
    db = sqlite3.connect(path,timeout=8)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(SCHEMA)
    import live_forecast
    db.executescript(live_forecast.SCHEMA)
    db.execute('INSERT OR IGNORE INTO config VALUES(1,?)',(encode(DEFAULT),))
    db.commit()
    return db


def config(db):
    return {**DEFAULT,**json.loads(db.execute('SELECT data FROM config').fetchone()[0])}


def event(db, at, source, kind, detail, evidence=None):
    db.execute('INSERT INTO events(at,source,kind,detail,evidence) VALUES(?,?,?,?,?)',
               (at,source,kind,detail,evidence))


def bounded(value, low, high):
    return type(value) in (int,float) and math.isfinite(value) and low<=value<=high


def validate_command(action, value):
    if action == 'mode' and isinstance(value,str) and value in MODES:
        return
    if action in ('pause','resume','cycle') and value is None:
        return
    if action == 'priority' and isinstance(value,str) and value in SCOPES:
        return
    if action == 'limits' and type(value) is dict and set(value)=={'limit_c','vram_mb','rate_kwh','power_ceiling_w'} and (
            bounded(value['limit_c'],50,75) and bounded(value['vram_mb'],32,512)
            and bounded(value['power_ceiling_w'],0,300) and bounded(value['rate_kwh'],0,5)):
        return
    raise ValueError('invalid research control')


def apply_command(db, request, now):
    if type(request) is not dict or set(request) != {'id','action','value'} or not isinstance(request['id'],str) or len(request['id'])!=32:
        raise ValueError('invalid control envelope')
    action,value = request['action'],request['value']
    validate_command(action,value)
    if db.execute('INSERT OR IGNORE INTO requests VALUES(?,?)',(request['id'],now)).rowcount!=1:
        return
    settings = config(db)
    if action in ('mode','priority'):
        settings[action]=value
    elif action in ('pause','resume'):
        settings['paused']=action=='pause'
    elif action=='limits':
        settings.update(value)
    elif action=='cycle':
        plan(db,now)
    db.execute('UPDATE config SET data=?',(encode(settings),))
    event(db,now,'operator','Control applied',action,request['id'])


def validate_issue(row):
    needed = {'id','scope','label','issue','target','resolved','session','pack_f','outside_f','actual_f',
              'ambient_f','generation','predictions'}
    if type(row) is not dict or set(row)!=needed:
        raise ValueError('invalid evidence fields')
    if any(type(row[key]) is not str or not 1<=len(row[key])<=96
           for key in ('id','session','generation')) or row['scope'] not in (*SCOPES,'complete') or row['label'] not in LABELS:
        raise ValueError('invalid evidence identity')
    if not all(bounded(row[key],1,5e9) for key in ('issue','target','resolved')):
        raise ValueError('invalid evidence timestamps')
    if not row['issue'] < row['target'] <= row['resolved']:
        raise ValueError('invalid forecast causality')
    if any(not bounded(row[key],-120,200) for key in ('pack_f','outside_f','actual_f')):
        raise ValueError('invalid evidence temperatures')
    if (type(row['ambient_f']) is not list or len(row['ambient_f'])!=STEPS
            or not all(bounded(x,-120,180) for x in row['ambient_f'])):
        raise ValueError('invalid issue weather')
    if type(row['predictions']) is not dict or set(row['predictions'])-{'served','tree','neural','persistence','retention'}:
        raise ValueError('invalid benchmark identity')
    for item in row['predictions'].values():
        if type(item) is not list or len(item)!=2 or type(item[0]) is not str or len(item[0])>100 or not bounded(item[1],-120,200):
            raise ValueError('invalid benchmark value')


def ingest(db, rows, now):
    if type(rows) is not list or len(rows)>32:
        raise ValueError('evidence batch too large')
    count = 0
    for item in rows:
        validate_issue(item)
        if item['resolved']>now+30:
            raise ValueError('future evidence')
        previous = db.execute('SELECT data FROM evidence WHERE id=?',(item['id'],)).fetchone()
        if previous:
            if previous[0] != encode(item):
                raise ValueError('evidence identity changed')
            continue
        db.execute('INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?)',
                   (item['id'],item['scope'],item['label'],item['issue'],item['target'],
                    item['resolved'],item['session'],encode(item)))
        count+=1
    if count:
        event(db,now,'Pi outcome ledger','Verified outcomes imported',f'{count} immutable measured outcomes',rows[-1]['id'])
    return count


def cohorts(db, scope, label):
    seen = set()
    end = -math.inf
    result = []
    for row in db.execute('SELECT * FROM evidence WHERE scope=? AND label=? ORDER BY issue,id',(scope,label)):
        if row['session'] in seen or row['issue']<end:
            continue
        seen.add(row['session'])
        end = row['target']
        result.append(json.loads(row['data']))
    return result


def partitions(rows):
    if len(rows)<24:
        return None
    train_end = rows[int(len(rows)*.5)]['issue']
    holdout = rows[int(len(rows)*.75)]['issue']
    train = [row for row in rows if row['issue']<train_end and row['resolved']<train_end]
    validate = [row for row in rows if train_end<=row['issue']<holdout and row['resolved']<holdout]
    test = [row for row in rows if row['issue']>=holdout]
    if min(len(train),len(validate),len(test))<5:
        return None
    # Independent vehicle sessions are selected before the split.
    return train,validate,test


def enqueue(db,kind,scope,dataset,settings,priority,total,now):
    key = identity([VERSION,kind,scope,dataset,settings])
    objective = ('Regularized ensemble thermal inversion · '+settings['family']) if kind=='discovery' else OBJECTIVES[scope] if kind=='simulation' else 'Evaluate a frozen physical coefficient and residual correction on later independent parking sessions.'
    db.execute("""INSERT OR IGNORE INTO jobs
      (id,kind,scope,objective,priority,dataset,config,created,total) VALUES(?,?,?,?,?,?,?,?,?)""",
               (key,kind,scope,objective,priority,dataset,encode(settings),now,total))
    return key


def thermal(row, rate):
    fraction = (row['target']-row['issue'])/900
    full_steps = int(fraction)
    value = row['pack_f']
    decay = math.exp(-rate/4)
    for ambient in row['ambient_f'][:full_steps]:
        value = ambient+(value-ambient)*decay
    if full_steps<STEPS and fraction>full_steps:
        ambient=row['ambient_f'][full_steps]
        value=ambient+(value-ambient)*math.exp(-rate*(fraction-full_steps)/4)
    return value


def estimate_rate(row):
    start = row['pack_f']-row['outside_f']
    end = row['actual_f']-row['outside_f']
    if start<=2 or not .02<end/start<1:
        return None
    return -math.log(end/start)/((row['target']-row['issue'])/3600)


def plan(db,now):
    settings = config(db)
    for scope in SCOPES:
        evidence = cohorts(db,scope,'h3')
        rates = [x for row in evidence if (x:=estimate_rate(row)) is not None and .005<=x<=.3] if scope in ('parked','stopped') else []
        # A revision advances only after eight newly available independent
        # sessions. Its inputs are frozen so workers can resume deterministically.
        count = min(256,len(rates)//8*8)
        digest = identity([scope,rates[:count]])
        simulation={'seed':1051,'inertia_rate':sorted(rates[:count]),'provenance':'measured retention proxy' if count else 'exploratory prior'}
        enqueue(db,'simulation',scope,digest,simulation,50 if scope==settings['priority'] else 35,PATHS,now)
        if scope not in ('parked','stopped'):
            continue
        for label in ('h1','h3','h6'):
            rows = cohorts(db,scope,label)
            split = partitions(rows)
            if not split:
                continue
            newest = db.execute("SELECT config FROM jobs WHERE kind='replay' AND scope=? ORDER BY created DESC",(scope,)).fetchall()
            prior = next((item['sessions'] for row in newest if (item:=json.loads(row[0]))['label']==label),0)
            if len(rows)<prior+6:
                continue
            recent = [abs(row['actual_f']-row['predictions']['served'][1]) for row in rows[-8:] if 'served' in row['predictions']]
            priority = 75+min(15,round(statistics.mean(recent))) if recent else 75
            payload = {'label':label,'sessions':len(rows),'ids':[[row['id'] for row in part] for part in split]}
            enqueue(db,'replay',scope,identity(payload['ids']),payload,priority,len(split[-1]),now)
    plan_archive(db,now)
    plan_thermal_fits(db,now)
    particle_jobs.plan(db,now)
    for row in db.execute('SELECT id,data FROM discovery_datasets'):
        designs=[({'family':family,'ensemble':ensemble,'block':block,'policy':discovery.POLICY},143)
                 for family,ensemble,block in discovery.DESIGNS]
        designs.extend(({'family':family,'ensemble':ensemble,'block':96,
                         'policy':discovery.POLICY,'execution':'fused-v1'},138)
                       for family,ensemble in discovery.FUSED_DESIGNS)
        calibrated={'family':'single','ensemble':384,'block':96,'policy':discovery.POLICY,
                    'execution':'fused-v1','calibration':'chronological-day-90-v1'}
        try:
            discovery.study_partitions(json.loads(row['data']),calibrated)
        except ValueError:
            pass
        else:
            designs.append((calibrated,137))
        for cfg,priority in designs:
            plan_discovery_replay(db,row['id'],cfg,priority,now)


def plan_discovery_replay(db,dataset,cfg,priority,now):
    """Reuse a completed fit when the evaluation clock alone changed."""
    old_id=identity([VERSION,'discovery','level1',dataset,cfg])
    old=db.execute('SELECT state FROM jobs WHERE id=?',(old_id,)).fetchone()
    corrected={**cfg,'replay_clock':discovery.FIXED_REPLAY_CLOCK}
    total=discovery.ITERATIONS+1
    if old and old['state'] in ('queued','running'):
        return
    if old and old['state']=='completed' and db.execute(
            'SELECT 1 FROM batches WHERE job=? AND offset=?',(old_id,discovery.ITERATIONS-1)).fetchone():
        corrected['training_job']=old_id
        total=1
    enqueue(db,'discovery','level1',dataset,corrected,priority,total,now)


def plan_coupled_replay(db, dataset, now):
    for family in discovery.coupled_cuda.BOUNDS:
        config={'family':family,'ensemble':384,'block':96,'policy':discovery.POLICY,
                'execution':discovery.coupled_cuda.PROTOCOL,'calibration':'chronological-day-90-v1'}
        plan_discovery_replay(db,dataset,config,139,now)



def ingest_archive(db, manifests, now):
    if type(manifests) is not list or len(manifests)>9:
        raise ValueError('Invalid archive batch')
    for item in manifests:
        archive.validate(item)
        last_end = item['rows'][-1][1]
        if last_end>now:
            raise ValueError('Future archive observation')
        db.execute('INSERT OR IGNORE INTO archive_datasets VALUES(?,?,?,?,?,?)',
                   (archive.digest(item),item['scope'],item['label'],encode(item),last_end,now))


def plan_archive(db, now):
    # Keep one evidence-driven GPU experiment in flight. Existing admission
    # checks still control temperature, load and duty cycle per batch.
    if db.execute("SELECT 1 FROM jobs WHERE kind='sensitivity' AND state IN ('queued','running')").fetchone():
        return
    anchor=db.execute("""SELECT id,data FROM archive_datasets WHERE scope='level1' AND label='h6'
        ORDER BY last_end DESC,id LIMIT 1""").fetchone()
    if anchor:
        item=json.loads(anchor['data'])
        cfg=archive.interruption_config(item)
        key=archive.cuda_id(anchor['id'],cfg)
        created=db.execute("""INSERT OR IGNORE INTO jobs
           (id,kind,scope,objective,priority,dataset,config,created,total)
           VALUES(?,'sensitivity','level1',?,?,?,?,?,?)""",
           (key,'Estimate six-hour pack temperature change if Level 1 charging stops early',
            100,anchor['id'],encode(cfg),now,archive.interruption_count(item))).rowcount
        if created:
            return
    candidates = []
    for row in db.execute('''SELECT a.* FROM archive_datasets a WHERE a.id=(
        SELECT b.id FROM archive_datasets b WHERE b.scope=a.scope AND b.label=a.label
        ORDER BY b.last_end DESC,b.id LIMIT 1)'''):
        item = json.loads(row['data'])
        prior = db.execute('''SELECT max(a.last_end) FROM jobs j JOIN archive_datasets a ON j.dataset=a.id
              WHERE j.kind='sensitivity' AND json_extract(j.config,'$.scenario') IS NULL AND a.scope=? AND a.label=?''',(row['scope'],row['label'])).fetchone()[0]
        if prior is not None and sum(sample[0]>prior for sample in item['rows'])<archive.NEW_VISITS:
            continue
        drift = statistics.median(abs(x[-1]-x[2]) for x in item['rows'][-8:])
        spread = statistics.pstdev(x[3] for x in item['rows'])
        cost = archive.cuda_count(item)
        priority = round(min(20, 4*drift)+min(15, spread)+10*math.log1p(len(item['rows']))
                         +10*(row['scope']=='level1')-math.log1p(cost))
        candidates.append((priority,row['id'],item,cost))
    if not candidates:
        return
    priority,dataset,item,cost = max(candidates)
    cfg = archive.cuda_config(item)
    key = archive.cuda_id(dataset, cfg)
    objective = 'Measure pack sensitivity to ambient, heat retention and effective charging warmth on archived start conditions.'
    db.execute('''INSERT OR IGNORE INTO jobs
       (id,kind,scope,objective,priority,dataset,config,created,total) VALUES(?,'sensitivity',?,?,?,?,?,?,?)''',
       (key,item['scope'],objective,priority,dataset,encode(cfg),now,cost))


def plan_thermal_fits(db,now):
    for row in db.execute('''SELECT a.* FROM archive_datasets a WHERE a.id=(
        SELECT b.id FROM archive_datasets b WHERE a.scope=b.scope AND a.label=b.label
        ORDER BY b.last_end DESC,b.id LIMIT 1)'''):
        item=json.loads(row['data'])
        split=thermal_fit.partitions(item)
        if not split:
            continue
        previous=db.execute('''SELECT max(a.last_end) FROM jobs j JOIN archive_datasets a ON j.dataset=a.id
                          WHERE j.kind='thermal_fit' AND a.scope=? AND a.label=?
                            AND json_extract(j.config,'$.policy')=?''',
                            (row['scope'],row['label'],thermal_fit.POLICY)).fetchone()[0]
        if previous is not None and sum(r[0]>previous for r in item['rows'])<archive.NEW_VISITS:
            continue
        key=identity([thermal_fit.POLICY,row['id']])
        cfg={'policy':thermal_fit.POLICY,'label':row['label'],'partition_sizes':list(map(len,split)),
             'execution':'analytical-cpu-v1'}
        error=statistics.median(abs(r[2]-r[-1]) for r in split[0])
        priority=65+min(15,round(error*4))+(5 if row['scope']=='level1' else 0)
        db.execute('''INSERT OR IGNORE INTO jobs
           (id,kind,scope,objective,priority,dataset,config,created,total)
           VALUES(?,'thermal_fit',?,?,?,?,?,?,?)''',
                   (key,row['scope'],'Optimize thermal dynamics against persistence on independent visits.',
                    priority,row['id'],encode(cfg),now,thermal_fit.CANDIDATES))


def metrics(errors, inside=None):
    return {'mae_f':statistics.mean(abs(x) for x in errors),'rmse_f':math.sqrt(statistics.mean(x*x for x in errors)),
            'bias_f':statistics.mean(errors),'coverage':statistics.mean(inside) if inside is not None else None,
            'windows':len(errors),'sessions':len(errors)}


def replay(db,job):
    cfg = json.loads(job['config'])
    train,validation,test = [[json.loads(db.execute('SELECT data FROM evidence WHERE id=?',(key,)).fetchone()[0])
                              for key in part] for part in cfg['ids']]
    grid = [index/1000 for index in range(5,305,5)]
    rate = min(grid,key=lambda x:sum(abs(row['actual_f']-thermal(row,x)) for row in train))
    residual = statistics.median(row['actual_f']-thermal(row,rate) for row in train)
    corrected = lambda row:thermal(row,rate)+residual
    cal = sorted(abs(row['actual_f']-corrected(row)) for row in validation)
    rank = math.ceil(.9*(len(cal)+1))
    width = cal[rank-1] if rank<=len(cal) else None
    methods = {
        'persistence':lambda row:row['pack_f'], 'fitted_retention':lambda row:thermal(row,rate),
        'retention_residual':corrected,
    }
    errors = {name:metrics([row['actual_f']-fn(row) for row in test],
                           [abs(row['actual_f']-fn(row))<=width for row in test]
                           if name=='retention_residual' and width is not None else None)
              for name,fn in methods.items()}
    paired = {}
    for name in ('served','tree','neural','retention'):
        groups = {}
        for row in test:
            value = row['predictions'].get(name)
            if value:
                groups.setdefault(value[0],[]).append((row,value[1]))
        for generation, group in groups.items():
            paired[name+'/'+generation] = {
                'archived':metrics([row['actual_f']-value for row,value in group]),
                'challenger':metrics([row['actual_f']-corrected(row) for row,_ in group]),
                'persistence':metrics([row['actual_f']-row['pack_f'] for row,_ in group])}
    win = errors['retention_residual']['mae_f'] < errors['persistence']['mae_f']*.95
    return {'evidence':'historical replay','decision':'PROSPECTIVE_EVIDENCE_REQUIRED' if win else 'REJECTED_REPLAY',
            'horizon':cfg['label'],'candidates':errors,'paired_archived':paired,'candidate':job['id'][:16],
            'rate_per_hour':rate,'residual_f':residual,'planning_half_width_f':width,
            'split_sessions':[len(train),len(validation),len(test)],
            'test_first_issue':test[0]['issue'],'test_last_issue':test[-1]['issue'],
            'finding':'Residual challenger beat persistence on the sealed replay cohort.' if win
            else 'Residual challenger failed to improve persistence by the required 5% on replay.',
            'method':'Grid retention fit with median residual, earlier validation and later sealed evaluation'}


def capture_prospective(db, rows, now):
    if type(rows) is not list or len(rows)>32:
        raise ValueError('prospective batch too large')
    candidates={}
    for record in db.execute("""SELECT * FROM jobs WHERE kind='replay' AND state='completed'
                AND json_extract(result,'$.decision')='PROSPECTIVE_EVIDENCE_REQUIRED'
                ORDER BY finished DESC,id"""):
        result=json.loads(record['result'])
        candidates.setdefault((record['scope'],result['horizon']),(record,result))
    count=0
    for row in rows:
        if type(row) is not dict or 'actual_f' in row or 'resolved' in row:
            raise ValueError('expected an unresolved issue')
        validate_issue({**row,'actual_f':row.get('pack_f'),'resolved':row.get('target')})
        candidate=candidates.get((row['scope'],row['label']))
        if not candidate or not row['issue'] <= now < row['target']-300 or 'served' not in row['predictions']:
            continue
        job,result=candidate
        if not job['finished'] < row['issue']:
            continue
        estimate=thermal(row,result['rate_per_hour'])+result['residual_f']
        band='below_20f' if row['outside_f']<20 else '20_to_32f' if row['outside_f']<32 else 'above_freezing'
        count+=db.execute("""INSERT OR IGNORE INTO prospective VALUES(?,?,?,?,?,?,?,?,?,?)""",
                         (job['id'],row['id'],now,row['issue'],row['target'],row['session'],band,
                          row['predictions']['served'][1],estimate,result['planning_half_width_f'])).rowcount
    if count:
        event(db,now,'desktop shadow','Prospective predictions frozen',f'{count} predictions created before their targets')
    return count


def prospective_reviews(db,now):
    groups={}
    for row in db.execute("""SELECT p.*,e.data,j.scope,json_extract(j.result,'$.horizon') horizon
          FROM prospective p JOIN evidence e ON p.issue_id=e.id AND e.target=p.target AND e.session=p.session
          JOIN jobs j ON j.id=p.job WHERE p.issue>=? AND p.at<p.target
          ORDER BY p.issue,p.issue_id""",(now-45*DAY,)):
        key=(row['job'],row['scope'],row['horizon'],row['band'])
        groups.setdefault(key,[]).append(row)
    output=[]
    for key,rows in groups.items():
        sessions=set()
        end=-math.inf
        accepted=[]
        for row in rows:
            if row['session'] in sessions or row['issue']<end:
                continue
            sessions.add(row['session'])
            end=row['target']
            accepted.append(row)
        labels=[json.loads(row['data'])['actual_f'] for row in accepted]
        errors=[actual-row['prediction'] for row,actual in zip(accepted,labels)]
        base=metrics([actual-row['baseline'] for row,actual in zip(accepted,labels)])
        inside=[abs(error)<=row['half_width'] for row,error in zip(accepted,errors)
                if row['half_width'] is not None]
        score=metrics(errors,inside if inside else None)
        days=len({int(row['issue']//DAY) for row in accepted})
        split=len(errors)//2
        stable=bool(split and all(
          statistics.mean(map(abs,candidate))<=statistics.mean(map(abs,incumbent))
          for candidate,incumbent in ((errors[:split],
            [a-r['baseline'] for a,r in zip(labels[:split],accepted[:split])]),
            (errors[split:],[a-r['baseline'] for a,r in zip(labels[split:],accepted[split:])]))))
        eligible=(len(inside)>=20 and days>=7 and score['coverage']>=.8 and abs(score['bias_f'])<=1.5
                  and score['mae_f']<base['mae_f']*.95 and stable and key[2] in ('h3','h6'))
        output.append({'job':key[0],'scope':key[1],'horizon':key[2],'band':key[3],'days':days,
                       'metrics':score,'matched_production':base,'last_at':accepted[-1]['target'],
                       'status':'REVIEW_EVIDENCE_READY' if eligible else 'COLLECTING_OR_BELOW_GATE'})
    return output[-60:]


def parameters(job,offset,count):
    cfg = json.loads(job['config'])
    seed = cfg['seed']+int(job['id'][:14],16)
    rows,samples = [],[]
    for index in range(offset,offset+count):
        rng=random.Random(seed+index)
        scope=job['scope']
        start=rng.uniform(26,66) if scope!='cold_soak' else rng.uniform(-2,42)
        ambient=rng.uniform(-30,18) if scope=='cold_soak' else rng.uniform(5,47)
        swing=rng.uniform(-14,9)
        rates=cfg['inertia_rate']
        rate=rng.choice(rates) if rates else rng.uniform(.028,.13)
        # Other inputs are explicit stress-test priors, entirely synthetic.
        inertia=rng.uniform(.7,1.3)
        exposure=rng.uniform(.8,1.25)
        spread=rng.uniform(0,8)
        offset_sensor=rng.uniform(-spread/2,spread/2) if rng.random()<.15 else 0
        sleep_after=rng.randrange(12,STEPS+1) if scope in ('parked','stopped','cold_soak') and rng.random()<.4 else STEPS
        residual=rng.uniform(0,4) if rng.random()<.25 else 0
        input_kw=rng.uniform(.8,1.55) if scope=='level1' else rng.uniform(1,4) if scope=='heating' else 0
        cutoff=rng.randrange(8,STEPS+1) if input_kw and rng.random()<.4 else STEPS
        efficiency=rng.uniform(.05,.28) if scope=='level1' else rng.uniform(.35,.78)
        conversion=rng.uniform(.6,1.5)
        outside=[ambient+swing*j/(STEPS-1)+AMBIENT_CYCLE[j] for j in range(STEPS)]
        heating=[(input_kw*efficiency*conversion if j<cutoff else 0)+residual*RESIDUAL_DECAY[j]
                 for j in range(STEPS)]
        heating=[heat+(0.08 if j<sleep_after and scope in ('parked','stopped','cold_soak') else 0)
                 for j,heat in enumerate(heating)]
        rows.append([start+offset_sensor,math.exp(-rate*exposure/inertia/4),*outside,*heating])
        if index<8:
            samples.append({'ambient_f':outside,'module_spread_f':spread,'charge_power_kw':input_kw,
                            'retention_rate':rate,'inertia_multiplier':inertia,'interrupt_after_hours':cutoff/4,
                            'sleep_after_hours':sleep_after/4,'sensor_offset_f':offset_sensor,
                            'exposure_multiplier':exposure})
    return rows,samples


def reference_paths(rows):
    result=[]
    for row in rows:
        value,decay=row[:2]
        path=[]
        for outside, heat in zip(row[2:2+STEPS],row[2+STEPS:]):
            value=outside+(value-outside)*decay+heat*.25
            path.append(value)
        result.append(path)
    return result


def summarize_paths(paths):
    # One-degree bins preserve the quantile envelope across checkpoints.
    n = 321
    hist = [[0]*n for _ in range(STEPS)]
    for path in paths:
        for step, temp in enumerate(path):
            if not math.isfinite(temp) or not -120<=temp<201:
                raise ValueError('simulation exceeded bounded histogram')
            hist[step][math.floor(temp)+120]+=1
    return hist


def envelope(batches):
    hist=[[0]*321 for _ in range(STEPS)]
    sample=[]
    for batch in batches:
        sample.extend(batch.get('sample',[]))
        for combined,values in zip(hist,batch['hist']):
            for index,value in enumerate(values):
                combined[index]+=value
    def percentile(bins, fraction):
        threshold=max(1,math.ceil(sum(bins)*fraction))
        cumulative=0
        for index,n in enumerate(bins):
            cumulative+=n
            if cumulative>=threshold:
                return index-119.5
        return None
    return {'paths':sample[:8],
            'p05_f':[percentile(b,.05) for b in hist],'median_f':[percentile(b,.5) for b in hist],
            'p95_f':[percentile(b,.95) for b in hist]}


def recover(db,now):
    with db:
        count=db.execute("UPDATE jobs SET state='queued' WHERE state='running'").rowcount
        if count:
            event(db,now,'desktop worker','Checkpoints recovered',f'{count} batches will resume from the last commit')


def cancel_job(db,job_id,now):
    """Cancel a queued or running work unit and retain its checkpoints."""
    if len(job_id)!=64 or any(c not in '0123456789abcdef' for c in job_id):
        raise ValueError('Expected a complete lowercase research job ID')
    with db:
        updated=db.execute("""UPDATE jobs SET state='cancelled',finished=?,retry_at=0,error=NULL
            WHERE id=? AND state IN ('queued','running')""",(now,job_id))
        if updated.rowcount:
            event(db,now,'operator','Experiment cancelled','Committed checkpoints retained',job_id)
        row=db.execute('SELECT state,done,total FROM jobs WHERE id=?',(job_id,)).fetchone()
    if row is None:
        raise ValueError('Unknown research job ID')
    return dict(row)



def select(db,settings,now,*,cpu_only=False):
    jobs=db.execute("""SELECT * FROM jobs WHERE state IN ('queued','running') AND retry_at<=?
        AND (kind!='particle' OR json_extract(config,'$.population')*48<=?)
        ORDER BY priority+CASE WHEN scope=? THEN 8 ELSE 0 END DESC,created,id""",
        (now,settings['vram_mb']*1048576,settings['priority']))
    if not cpu_only:
        return jobs.fetchone()
    return next((job for job in jobs if not needs_gpu(job)),None)


def needs_gpu(job):
    """Reserve the GPU for trajectory checkpoints that actually use CUDA."""
    if job is None or job['kind'] not in GPU_KINDS:
        return False
    if job['kind']=='thermal_fit':
        return json.loads(job['config']).get('execution')!='analytical-cpu-v1'
    if job['kind']!='discovery':
        return True
    cfg=json.loads(job['config'])
    if cfg.get('family')=='gradient':
        return False
    return not (job['done']+1<job['total'] and cfg.get('execution')=='fused-v1')


def run_batch(db,job,settings,probe,runner,now,*,batch_limit=None,particle_step=None,particle_guard=None):
    with db:
        update=db.execute("""UPDATE jobs SET state='running',started=COALESCE(started,?)
            WHERE id=? AND done=? AND state IN ('queued','running')""",(now,job['id'],job['done']))
        if update.rowcount!=1:
            return 0
        if job['started'] is None:
            event(db,now,'desktop worker','Experiment started',job['objective'],job['id'])
    try:
        wall=time.perf_counter()
        if job['kind']=='replay':
            completion,result,backend=job['total'],replay(db,job),'CPU'
            record=None
        elif job['kind']=='particle':
            completion=job['done']+1
            data=particle_jobs.batch(db,job,particle_step,guard=particle_guard)
            backend=data['execution']['backend']
            result=None
            record=(job['id'],job['done'],1,now,None,encode(data))
        elif job['kind']=='discovery':
            if needs_gpu(job) and particle_step is None:
                raise RuntimeError('CUDA trajectory checkpoint requires the configured worker')
            item=json.loads(db.execute('SELECT data FROM discovery_datasets WHERE id=?',(job['dataset'],)).fetchone()[0])
            cfg=json.loads(job['config'])
            training_job=cfg.get('training_job')
            if training_job:
                expected=dict(cfg)
                expected.pop('training_job')
                expected.pop('replay_clock')
                base=db.execute("SELECT dataset,config,state FROM jobs WHERE id=? AND kind='discovery'",
                                (training_job,)).fetchone()
                if not base or base['dataset']!=job['dataset'] or base['state']!='completed' or json.loads(base['config'])!=expected:
                    raise ValueError('Discovery training checkpoint identity mismatch')
            previous=db.execute('SELECT data FROM batches WHERE job=? ORDER BY offset DESC LIMIT 1',
                                (training_job or job['id'],)).fetchone()
            previous=json.loads(previous[0]) if previous else None
            completion=job['done']+1
            if cfg.get('family')=='gradient':
                backend='CPU'
            else:
                backend='CPU + CUDA' if cfg.get('execution')=='fused-v1' else 'CUDA'
            if completion==job['total']:
                result=discovery.evaluate(item,cfg,previous,particle_guard,particle_step)
                record=None
            else:
                training_step=None if cfg.get('execution')=='fused-v1' else particle_step
                data=discovery.iteration(item,cfg,previous,training_step,particle_guard)
                backend=data['execution']['backend']
                result=None
                record=(job['id'],job['done'],data['execution']['state_updates'],now,None,encode(data))
        elif job['kind']=='thermal_fit':
            manifest=json.loads(db.execute('SELECT data FROM archive_datasets WHERE id=?',
                                          (job['dataset'],)).fetchone()[0])
            train,_,_=thermal_fit.partitions(manifest)
            path_limit=batch_limit or BATCH
            completion=min(job['total'],job['done']+thermal_candidates(path_limit,len(train)))
            if needs_gpu(job):
                data,count=thermal_fit.batch(manifest,job['done'],completion,probe['gpu'],
                                             settings['vram_mb'],runner,reference_paths)
                backend='CUDA'
            else:
                best=thermal_fit.analytical_batch(manifest,job['done'],completion,particle_guard)
                data={'best':best,'execution':{'backend':'CPU','method':'analytical-cpu-v1'}}
                count=completion-job['done']
                backend='CPU'
            result=None
            record=(job['id'],job['done'],count,now,None,encode(data))
        else:
            limit=batch_limit if batch_limit is not None else BATCH*BATCH_MULTIPLIER[settings['mode']]
            completion=min(job['total'],job['done']+limit)
            manifest=None
            interruption=False
            count=completion-job['done']
            if job['kind']=='sensitivity':
                manifest=json.loads(db.execute('SELECT data FROM archive_datasets WHERE id=?',(job['dataset'],)).fetchone()[0])
                interruption=json.loads(job['config']).get('scenario')==archive.INTERRUPTION
                inputs=archive.interruption_inputs if interruption else archive.cuda_inputs
                rows,samples=inputs(manifest,job['done'],count),[]
            else:
                rows,samples=parameters(job,job['done'],count)
            paths,backend_metrics=runner(rows,probe['gpu'],settings['vram_mb'])
            if backend_metrics.get('backend')!='CUDA' or not backend_metrics.get('kernel_seconds',0)>0:
                raise RuntimeError('desktop simulator returned an unexpected backend')
            backend='CUDA'
            started=time.perf_counter()
            if len(paths)!=len(rows) or any(len(path)!=STEPS or not all(map(math.isfinite,path)) for path in paths):
                raise ValueError('Invalid CUDA trajectories')
            reference=reference_paths(rows if manifest else rows[:16])
            gap=max(abs(cpu-gpu) for a,b in zip(reference,paths) for cpu,gpu in zip(a,b))
            if gap>1e-9:
                raise ValueError('CUDA numerical agreement failed')
            replay_seconds=time.perf_counter()-started
            data={'execution':{**backend_metrics,'max_cpu_disagreement_f':gap,'reference_seconds':replay_seconds,
                               'prelaunch_power_w':probe.get('gpu',{}).get('power_w')}}
            if manifest:
                summarize=archive.interruption_summary if interruption else archive.cuda_summary
                data['sensitivity']=summarize(manifest,paths,job['done'])
            else:
                data.update(hist=summarize_paths(paths),
                            sample=[{**item,'pack_f':path} for item,path in zip(samples,paths)])
            record=(job['id'],job['done'],len(rows),now,None,encode(data))
            result=None
        seconds=time.perf_counter()-wall
        with db:
            if record:
                db.execute('INSERT INTO batches VALUES(?,?,?,?,?,?)',(*record[:4],seconds,record[5]))
            finished=completion==job['total']
            if finished and job['kind']=='particle':
                records=[json.loads(row[0]) for row in db.execute(
                    'SELECT data FROM batches WHERE job=? ORDER BY offset',(job['id'],))]
                result=particle_jobs.report(job,records)
                result['finding']=job['objective']
            if finished and job['kind']=='thermal_fit':
                records=[json.loads(row[0]) for row in db.execute(
                    'SELECT data FROM batches WHERE job=? ORDER BY offset',(job['id'],))]
                best={}
                for batch in records:
                    for family,candidate in batch['best'].items():
                        best[family]=min(best.get(family,candidate),candidate)
                result=thermal_fit.report(manifest,{family:choice[1] for family,choice in best.items()})
                result['execution']={**data['execution'],'batches':len(records)}
                if backend=='CUDA':
                    result['execution'].update(
                        kernel_seconds=sum(r['execution']['kernel_seconds'] for r in records),
                        max_cpu_disagreement_f=max(r['execution']['max_cpu_disagreement_f'] for r in records))
            if finished and job['kind']=='sensitivity':
                records=[json.loads(row[0]) for row in db.execute(
                    'SELECT data FROM batches WHERE job=? ORDER BY offset',(job['id'],))]
                execution={**backend_metrics,'batches':len(records),
                           'kernel_seconds':sum(row['execution']['kernel_seconds'] for row in records),
                           'max_cpu_disagreement_f':max(row['execution']['max_cpu_disagreement_f'] for row in records)}
                result={'evidence':'counterfactual paths anchored to measured visit starts',
                        'decision':'SENSITIVITY_ONLY','finding':job['objective'],'paths':completion,
                        'effects':archive.combine_sensitivity(row['sensitivity'] for row in records),
                        'execution':execution}
            if finished and result is None:
                result={'evidence':'synthetic stress simulation',
                        'decision':'SIMULATION_ONLY','finding':OBJECTIVES[job['scope']],
                        'paths':completion,'parameters':json.loads(job['config']),
                        'horizon_hours':12,'execution':backend_metrics}
            updated=db.execute("""UPDATE jobs SET done=?,runtime=runtime+?,backend=?,state=?,finished=?,
                attempts=0,error=NULL,result=? WHERE id=? AND done=? AND state='running'""",
                (completion,seconds,backend,'completed' if finished else 'queued',now+seconds if finished else None,
                 encode(result) if result else None,job['id'],job['done']))
            if updated.rowcount!=1:
                raise particle.YieldToInference
            if finished:
                if job['kind']=='particle':
                    event(db,now,'particle worker','Particle study completed',result['finding'],job['id'])
                elif job['kind']=='discovery':
                    event(db,time.time(),'discovery worker','Inversion development comparison completed',result['finding'],job['id'])
                elif job['kind']=='thermal_fit':
                    event(db,now,'desktop worker','Thermal search evaluated',result['finding'],job['id'])
                else:
                    event(db,now,'desktop worker','Simulation completed' if record else 'Replay evaluated',
                          f'{completion} paths on CUDA' if record else result['finding'],job['id'])
                if result['decision']=='PROSPECTIVE_EVIDENCE_REQUIRED':
                    event(db,now,'governance intake','Shadow evidence required',
                          'Published a reproducible replay candidate for external prospective validation',job['id'])
        if job['kind']=='discovery' and not finished:
            with db:
                event(db,time.time(),'discovery worker','Ensemble inversion iteration committed',
                      f"Iteration {completion}: objective {data['metrics']['before']:.4f} → {data['metrics']['after']:.4f}",job['id'])
        print(encode({'event':'checkpoint','job':job['id'],'backend':backend,'completed':completion,
                      'total':job['total'],'seconds':round(seconds,6),'at':now+seconds}),flush=True)
        return seconds
    except particle.YieldToInference:
        with db:
            db.execute("UPDATE jobs SET state='queued' WHERE id=? AND done=? AND state='running'",(job['id'],job['done']))
        return 0
    except (OSError,ValueError,RuntimeError,ArithmeticError,AttributeError) as error:
        attempts=job['attempts']+1
        with db:
            updated=db.execute("""UPDATE jobs SET state=?,attempts=?,retry_at=?,error=?
                 WHERE id=? AND done=? AND state='running'""",
                 ('failed' if attempts>=3 else 'queued',attempts,now+min(600,30*2**attempts),
                  str(error)[:180],job['id'],job['done']))
            if not updated.rowcount:
                return 0
            event(db,now,'desktop worker','Experiment failed',str(error)[:180],job['id'])
        print(encode({'event':'experiment_error','job':job['id'],'attempt':attempts,
                      'error':str(error)[:180],'at':now}),flush=True)
        return 0


def public_hardware(hardware):
    return {**hardware,'gpu':{key:value for key,value in hardware.get('gpu',{}).items() if key not in ('bus','uuid')}}


def record_state(db,now,since,state,reason,resources,*,sample):
    with db:
        db.execute('INSERT OR REPLACE INTO heartbeat VALUES(1,?,?,?,?)',(now,since,state,reason))
        if sample:
            # Admission may probe several times per second. Retain only the
            # regular device samples so the history window remains stable.
            saved=db.execute('''INSERT OR IGNORE INTO telemetry
                SELECT ?,? WHERE NOT EXISTS
                (SELECT 1 FROM telemetry WHERE at>? AND at<=?)''',
                (now,encode(public_hardware(resources)),now-10,now)).rowcount
            if saved:
                db.execute('DELETE FROM telemetry WHERE at<?',(now-36*DAY,))


def work(path):
    with path.with_name('worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        worker(path)



def thermal_candidates(path_limit, visits):
    # Each candidate emits up to two paths per training visit.
    return max(1,min(256,path_limit//(2*visits)))


def gpu_batch_pause(mode, elapsed):
    """Keep checkpoint duty proportional to measured elapsed time."""
    duty=MODES[mode][1]/100
    return max(.03,elapsed*(1/duty-1))


def worker_delay(gpu_work, ready, remaining):
    if not ready:
        return 2
    if gpu_work:
        return min(.2,max(.03,remaining))
    return .03


def next_batch_size(mode,count,seconds):
    if seconds < BATCH_TARGET_SECONDS/2:
        return min(count*2,BATCH*BATCH_CEILING[mode])
    if seconds > BATCH_TARGET_SECONDS:
        return max(BATCH,count//2)
    return count


def notify_watchdog():
    address = os.environ.get('NOTIFY_SOCKET')
    if not address:
        return
    if address.startswith('@'):
        address = '\0' + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.settimeout(.25)
            client.sendto(b'WATCHDOG=1', address)
    except OSError:
        # The service manager enforces the deadline if it stops receiving pulses.
        pass


def worker(path):
    import gpu_lease
    import live_forecast
    import hardware
    from particle_cuda import CUDAParticles
    from trajectory_cuda import CUDATrajectories
    from coupled_cuda import CUDACoupled, PROTOCOL
    stop=False
    def halt(*_):
        nonlocal stop
        stop=True
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,halt)
    since=time.time()
    check_after=probe_after=next_batch=0
    watchdog_after=0
    resources={}
    cooling=hardware.ResearchCooling()
    memory=hardware.ResearchMemory()
    cpu_pressure=hardware.ResearchCPU()
    limits={mode:BATCH*multiplier for mode,multiplier in BATCH_MULTIPLIER.items()}
    with closing(hardware.CUDAPaths()) as cuda, closing(hardware.CUDAEndpoints()) as endpoints, \
            closing(CUDAParticles()) as particles, \
            closing(CUDATrajectories()) as trajectories, closing(CUDACoupled()) as coupled, closing(connect(path)) as db:
        recover(db,since)
        while not stop:
            now=time.time()
            if now>=check_after:
                with db:
                    plan(db,now)
                check_after=now+60
            sample=now>=probe_after
            if sample:
                resources=hardware.snapshot()
                probe_after=now+10
            settings=config(db)
            job=select(db,settings,now)
            gpu_work=needs_gpu(job)
            blocked=None
            mode=settings['mode']
            live=live_forecast.pending(db,now)
            if live is not None:
                if settings['paused'] or mode=='STANDBY':
                    live_forecast.phase(db,live['stamp'],'waiting','Research is paused or in standby',now+5)
                else:
                    if not sample:
                        resources=hardware.snapshot()
                        probe_after=now+10
                        sample=True
                    live_reason=hardware.admission(resources,settings,MODES[mode])
                    live_reason=memory.reason(resources) or live_reason
                    if cooling.blocked(resources,settings['limit_c']):
                        live_reason='GPU cooling or thermal telemetry unavailable'
                    if gpu_lease.active(db,time.time()):
                        live_reason='Enrolled inference lease'
                    if live_reason:
                        live_forecast.phase(db,live['stamp'],'waiting',live_reason,now+3)
                    else:
                        try:
                            with gpu_lease.slot(path):
                                live_forecast.phase(db,live['stamp'],'running')
                                try:
                                    live_recheck_after=time.monotonic()+2
                                    def live_step(*inputs):
                                        nonlocal live_recheck_after, resources
                                        if gpu_lease.active(db,time.time()):
                                            raise particle.YieldToInference
                                        if stop:
                                            raise live_forecast.LivePreempted
                                        if time.monotonic()>=live_recheck_after:
                                            live_recheck_after=time.monotonic()+2
                                            resources=hardware.snapshot()
                                            if hardware.inflight_reason(resources,settings,cooling,memory):
                                                raise live_forecast.LivePreempted
                                        budget=hardware.particle_budget_mib(resources,settings['vram_mb'],
                                            particles.capacity*particles.bytes_per_particle)
                                        if len(inputs[0])*particles.bytes_per_particle>budget*1048576:
                                            raise live_forecast.LivePreempted
                                        notify_watchdog()
                                        return particles.step(*inputs,gpu=resources['gpu'],budget_mib=budget)
                                    record_state(db,now,since,'active','Live experimental forecast',resources,sample=sample)
                                    result=live_forecast.calculate(db,live,live_step)
                                    if result:
                                        with db:
                                            event(db,time.time(),'live forecast','CUDA experimental forecast committed',
                                                  f"{result['new_observations']} new Tessie readings; {result['population']} particles")
                                finally:
                                    particles.close()
                        except (BlockingIOError,particle.YieldToInference,live_forecast.LivePreempted):
                            live_forecast.phase(db,live['stamp'],'waiting','GPU slot or inference lease',time.time()+2)
                        except (OSError,RuntimeError,ValueError,ArithmeticError) as error:
                            live_forecast.phase(db,live['stamp'],'waiting',type(error).__name__,time.time()+15)
                            print(encode({'event':'live_forecast_error','error':str(error)[:180]}),flush=True)
                        else:
                            notify_watchdog()
                            continue

            if (settings['paused'] or mode=='STANDBY' or not gpu_work
                    or now>next_batch+20):
                cuda.close()
            if settings['paused'] or mode=='STANDBY':
                record_state(db,now,since,'standby','Manual pause' if settings['paused'] else 'Standby mode',resources,sample=sample)
            elif job is None:
                record_state(db,now,since,'idle',particle_jobs.idle_reason(db),resources,sample=sample)
            else:
                blocked=hardware.admission(resources,settings,MODES[settings['mode']]) if gpu_work else None
                blocked=memory.reason(resources) or blocked
                if not gpu_work:
                    blocked=blocked or cpu_pressure.reason(resources)
                if gpu_work and gpu_lease.active(db,now):
                    blocked='Enrolled inference lease'
                if gpu_work and now>=next_batch and not blocked and not sample:
                    # Recheck competing processes immediately before launching.
                    resources=hardware.snapshot()
                    sample=True
                    blocked=memory.reason(resources) or hardware.admission(resources,settings,MODES[settings['mode']])
                    probe_after=now+10
                if gpu_work and cooling.blocked(resources,settings['limit_c']):
                    blocked='GPU cooling or thermal telemetry unavailable'
                if gpu_work and not blocked and job['kind']=='particle':
                    budget=hardware.particle_budget_mib(resources,settings['vram_mb'])
                    if json.loads(job['config'])['population']*particles.bytes_per_particle>budget*1048576:
                        blocked='Waiting for particle allocation headroom'
                if gpu_work and (blocked or now<next_batch):
                    # GPU admission constrains GPU jobs only. Keep CPU discovery
                    # moving when the host memory gate still admits research.
                    if not (memory.reason(resources) or cpu_pressure.reason(resources)):
                        candidate=select(db,settings,now,cpu_only=True)
                        if candidate is not None:
                            job,gpu_work,blocked=candidate,False,None
                            cuda.close()
                if blocked:
                    cuda.close()
                if blocked or now<next_batch and gpu_work:
                    record_state(db,now,since,'throttled',blocked or 'Configured research duty cycle',resources,sample=sample)
                else:
                    record_state(db,now,since,'active',job['objective'],resources,sample=sample)
                    limit=limits[mode]
                    if gpu_work:
                        try:
                            with gpu_lease.slot(path):
                                if gpu_lease.active(db,time.time()):
                                    record_state(db,now,since,'throttled','Enrolled inference lease',resources,sample=False)
                                    continue
                                try:
                                    recheck_after=time.monotonic()+2
                                    def guard():
                                        nonlocal recheck_after, resources
                                        at=time.time()
                                        if stop or gpu_lease.active(db,at) or live_forecast.pending(db,at) is not None:
                                            raise particle.YieldToInference
                                        if time.monotonic()>=recheck_after:
                                            resources=hardware.snapshot()
                                            recheck_after=time.monotonic()+2
                                            if hardware.inflight_reason(resources,settings,cooling,memory):
                                                raise particle.YieldToInference
                                        notify_watchdog()
                                    def paths(rows, _gpu, ceiling):
                                        guard()
                                        budget=hardware.particle_budget_mib(resources,ceiling,
                                            cuda.capacity*hardware.BYTES_PER_PATH)
                                        if len(rows)*hardware.BYTES_PER_PATH>budget*1048576:
                                            raise particle.YieldToInference
                                        return cuda.paths(rows,resources['gpu'],budget)
                                    def endpoint_paths(rows, _gpu, ceiling):
                                        guard()
                                        budget=hardware.particle_budget_mib(resources,ceiling,
                                            endpoints.capacity*endpoints.bytes_per_path)
                                        if len(rows)*endpoints.bytes_per_path>budget*1048576:
                                            raise particle.YieldToInference
                                        return endpoints.paths(rows,resources['gpu'],budget)
                                    paths.endpoints=endpoint_paths
                                    def step(*inputs):
                                        guard()
                                        budget=hardware.particle_budget_mib(resources,settings['vram_mb'],
                                            particles.capacity*particles.bytes_per_particle)
                                        if len(inputs[0])*particles.bytes_per_particle>budget*1048576:
                                            raise particle.YieldToInference
                                        return particles.step(*inputs,gpu=resources['gpu'],budget_mib=budget)
                                    if job['kind']=='discovery' and json.loads(job['config']).get('execution')=='fused-v1':
                                        def trajectory(*inputs):
                                            guard()
                                            budget=hardware.particle_budget_mib(resources,settings['vram_mb'],trajectories.capacity)
                                            if budget<16:
                                                raise particle.YieldToInference
                                            return trajectories.paths(*inputs,gpu=resources['gpu'],budget_mib=budget)
                                        step.trajectory=trajectory
                                    if job['kind']=='discovery' and json.loads(job['config']).get('execution')==PROTOCOL:
                                        def coupled_path(*inputs):
                                            guard()
                                            budget=hardware.particle_budget_mib(resources,settings['vram_mb'],coupled.capacity)
                                            if budget<16:
                                                raise particle.YieldToInference
                                            return coupled.paths(*inputs,gpu=resources['gpu'],budget_mib=budget)
                                        step.coupled=coupled_path
                                    elapsed=run_batch(db,job,settings,resources,paths,now,batch_limit=limit,
                                                      particle_step=step,particle_guard=guard)
                                finally:
                                    coupled.close()
                                    trajectories.close()
                                    endpoints.close()
                                    particles.close()
                                    cuda.close()
                        except BlockingIOError:
                            time.sleep(.15)
                            continue
                    else:
                        cpu_recheck_after=time.monotonic()+2
                        def cpu_guard():
                            nonlocal cpu_recheck_after
                            if stop:
                                raise particle.YieldToInference
                            if time.monotonic()>=cpu_recheck_after:
                                cpu_recheck_after=time.monotonic()+2
                                host=hardware.desktop_resources()
                                if memory.reason(host) or cpu_pressure.reason(host):
                                    raise particle.YieldToInference
                            notify_watchdog()
                        elapsed=run_batch(db,job,settings,resources,cuda.paths,now,batch_limit=limit,
                                          particle_guard=cpu_guard)
                    if gpu_work:
                        if not elapsed:
                            limits[mode]=max(BATCH,limit//2)
                        elif job['kind']=='thermal_fit' or job['total']-job['done']>=limit:
                            limits[mode]=next_batch_size(mode,limit,elapsed)
                        next_batch=time.time()+gpu_batch_pause(mode,elapsed)
            monotonic_now=time.monotonic()
            if monotonic_now>=watchdog_after:
                notify_watchdog()
                watchdog_after=monotonic_now+20
            ready=job is not None and not settings['paused'] and mode!='STANDBY' and not blocked
            time.sleep(worker_delay(gpu_work,ready,next_batch-time.time()))


def energy(db,now,start):
    intervals=[]
    last=None
    for row in db.execute('SELECT at,data FROM telemetry WHERE at>=? ORDER BY at',(start,)):
        watts=json.loads(row['data']).get('gpu',{}).get('power_w')
        if last and watts is not None and last[1] is not None and 0<row['at']-last[0]<=40:
            intervals.append(((watts+last[1])/2,row['at']-last[0]))
        last=(row['at'],watts)
    seconds=sum(t for _,t in intervals)
    watt_seconds=sum(w*t for w,t in intervals)
    return {'estimated_kwh':watt_seconds/3_600_000 if seconds else None,
            'sampled_hours':seconds/3600,'avg_w':watt_seconds/seconds if seconds else None}


def gpu_work_accounting(db,now):
    """Use committed checkpoint event timings, separate from device utilization."""
    result={}
    for span in (1800,3600,86400):
        row=db.execute("""SELECT count(1),COALESCE(sum(c.seconds),0),COALESCE(sum(c.kernel),0),
                 count(DISTINCT c.job),count(DISTINCT CAST(c.at/60 AS INTEGER))
          FROM (SELECT seconds,job,at,json_extract(data,'$.execution.kernel_seconds') AS kernel
                FROM batches WHERE at>=? AND at<=?) c
          WHERE typeof(c.kernel) IN ('real','integer') AND c.kernel>0""",(now-span,now)).fetchone()
        finished=db.execute("""SELECT COALESCE(sum(total),0) FROM jobs
          WHERE kind='thermal_fit' AND backend='CUDA' AND state='completed' AND finished BETWEEN ? AND ?""",
          (now-span,now)).fetchone()[0]
        result[str(span)]={'cuda_checkpoints':row[0],'checkpoint_wall_seconds':row[1],
                           'kernel_seconds':row[2],'thermal_candidates_in_finished_searches':finished,
                           'distinct_jobs':row[3],'minutes_with_checkpoint_starts':row[4]}
    return result


def display_state(db,now):
    settings=config(db)
    stamp=db.execute('SELECT * FROM heartbeat').fetchone()
    hardware=db.execute('SELECT at,data FROM telemetry ORDER BY at DESC LIMIT 144').fetchall()
    jobs=[]
    for row in db.execute("""SELECT * FROM jobs WHERE kind NOT IN ('thermal_fit','particle','discovery') ORDER BY
            CASE state WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,created DESC LIMIT 70"""):
        item=dict(row)
        for key in ('config','result'):
            item[key]=json.loads(item[key]) if item[key] else None
        if item['kind']=='replay' and 'ids' in item['config']:
            manifest=item['config'].pop('ids')
            item['config'].update(partition_sizes=[len(part) for part in manifest],partition_digest=identity(manifest))
        if item['kind']=='simulation':
            rates=item['config'].pop('inertia_rate',[])
            item['config']['measured_rate_count']=len(rates)
            if rates:
                item['config']['retention_rate_per_hr']=[min(rates),statistics.median(rates),max(rates)]
            if item['result']:
                item['result']['parameters']=item['config']
        jobs.append(item)
    samples={}
    for scope in SCOPES:
        job=db.execute("""SELECT * FROM jobs WHERE kind='simulation' AND scope=? AND done>0
                          ORDER BY created DESC LIMIT 1""",(scope,)).fetchone()
        if job:
            batches=[json.loads(row[0]) for row in db.execute('SELECT data FROM batches WHERE job=? ORDER BY offset',(job['id'],))]
            samples[scope]={**envelope(batches),'job':job['id'],'completed':job['done'],
                            'total':job['total'],'config':json.loads(job['config']),
                            'backend':job['backend'],'horizon_hours':12}
    counts=dict(db.execute("""SELECT state,count(*) FROM jobs WHERE kind NOT IN ('thermal_fit','particle','discovery') GROUP BY state""").fetchall())
    searches=[]
    for row in db.execute("""SELECT * FROM jobs WHERE kind='thermal_fit' ORDER BY
            CASE state WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,created DESC LIMIT 32"""):
        item=dict(row)
        item['config']=json.loads(item['config'])
        item['result']=json.loads(item['result']) if item['result'] else None
        searches.append(item)
    sums=db.execute("""SELECT COALESCE(sum(paths),0),COALESCE(sum(seconds),0)
                    FROM batches b JOIN jobs j ON b.job=j.id WHERE j.kind NOT IN ('thermal_fit','particle','discovery')""").fetchone()
    start_today=int(now//DAY)*DAY
    # Month and day are both reported in UTC.
    import calendar
    start_month=calendar.timegm(time.strptime(time.strftime('%Y-%m-01',time.gmtime(now)),'%Y-%m-%d'))
    today=db.execute("""SELECT COALESCE(sum(paths),0) FROM batches b JOIN jobs j ON b.job=j.id
                     WHERE b.at>=? AND j.kind NOT IN ('thermal_fit','particle','discovery')""",(start_today,)).fetchone()[0]
    replayed=db.execute("SELECT count(*) FROM jobs WHERE state='completed' AND kind='replay'").fetchone()[0]
    fits=db.execute("SELECT count(*) FROM jobs WHERE state='completed' AND kind='replay' AND json_type(result,'$.residual_f') IN ('integer','real')").fetchone()[0]
    candidates=db.execute("""SELECT count(*) FROM jobs WHERE state='completed' AND kind='replay'
                 AND json_extract(result,'$.decision')='PROSPECTIVE_EVIDENCE_REQUIRED'""").fetchone()[0]
    latest=db.execute('SELECT max(finished) FROM jobs').fetchone()[0]
    last=db.execute("""SELECT b.at,b.paths,b.seconds,b.data FROM batches b JOIN jobs j ON b.job=j.id
                       WHERE j.kind NOT IN ('thermal_fit','particle','discovery') ORDER BY b.at DESC LIMIT 1""").fetchone()
    last_batch=None if not last else {'at':last['at'],'rate':last['paths']/last['seconds'],
                    **json.loads(last['data'])['execution']}
    return {'engine_version':VERSION,'desktop_release':DESKTOP_RELEASE,'worker':dict(stamp) if stamp else {},
            'settings':settings,'targets':MODES[settings['mode']],
            'hardware':[{'at':r['at'],**json.loads(r['data'])} for r in reversed(hardware)],
            'jobs':jobs,'counts':counts,'thermal_searches':searches,
            'paths_total':sums[0],'paths_today':today,
            'runtime_seconds':db.execute('SELECT COALESCE(sum(runtime),0) FROM jobs').fetchone()[0],
            'gpu_work':gpu_work_accounting(db,now),
            'simulation_runtime_seconds':sums[1],'replays':replayed,'model_fits':fits,'candidates':candidates,
            'particle':particle_jobs.dashboard(db), 'discovery':discovery.summary(db),
            'archive_protocol':1, 'live_protocol':1, 'trace_protocol':1,
            'inference_lease_protocol':1,
            'inference_lease':bool(db.execute('SELECT 1 FROM inference_leases WHERE expires>? LIMIT 1',(now,)).fetchone()),
            'archive_ids':[row[0] for row in db.execute('''SELECT a.id FROM archive_datasets a WHERE a.id=(
                SELECT b.id FROM archive_datasets b WHERE b.scope=a.scope AND b.label=a.label
                ORDER BY b.last_end DESC,b.id LIMIT 1) ORDER BY a.scope,a.label''')],
            'latest_success':latest,'last_batch':last_batch,'simulations':samples,
            'energy':{'today':energy(db,now,start_today),'month':energy(db,now,start_month)},
            'prospective_reviews':prospective_reviews(db,now),
            'events':[dict(row) for row in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 35')]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('work','benchmark','benchmark-coupled','cancel'))
    parser.add_argument('--job-id')
    parser.add_argument('--db',type=Path,default=Path('/var/lib/ghost-research-lab/lab.sqlite3'))
    args=parser.parse_args()
    if args.action=='cancel':
        if not args.job_id or not args.db.is_file():
            parser.error('cancel requires an existing research database and --job-id')
        try:
            with closing(connect(args.db)) as db:
                print(encode(cancel_job(db,args.job_id,time.time())))
        except ValueError as error:
            parser.error(str(error))
    elif args.action=='work':
        work(args.db)
    elif args.action=='benchmark-coupled':
        if not args.db.is_file():
            parser.error('benchmark-coupled requires the enrolled Research Lab database')
        benchmark_coupled(args.db)
    else:
        import hardware
        gpu=hardware.snapshot()
        reason=hardware.admission(gpu,DEFAULT,MODES['CONTINUOUS'])
        if reason:
            raise SystemExit(reason)
        benchmark(hardware,gpu)


def benchmark(hardware,gpu):
    job={'id':'deadbeefcafebabe','scope':'stopped','config':encode({'seed':1051,'inertia_rate':[]})}
    for count in (1024,4096,16384):
        at=time.perf_counter()
        rows,_=parameters(job,0,count)
        parameter_seconds=time.perf_counter()-at
        at=time.perf_counter()
        cpu=reference_paths(rows)
        cpu_seconds=time.perf_counter()-at
        at=time.perf_counter()
        cpu_hist=summarize_paths(cpu)
        cpu_summary_seconds=time.perf_counter()-at
        with closing(hardware.CUDAPaths()) as cuda:
            cold,cold_metrics=cuda.paths(rows,gpu['gpu'],DEFAULT['vram_mb'])
            warm,warm_metrics=cuda.paths(rows,gpu['gpu'],DEFAULT['vram_mb'])
            closing_at=time.perf_counter()
        teardown_seconds=time.perf_counter()-closing_at
        error=max(abs(a-b) for paths in (cold,warm) for p,q in zip(cpu,paths) for a,b in zip(p,q))
        at=time.perf_counter()
        histogram=summarize_paths(warm)
        summary_seconds=time.perf_counter()-at
        if not math.isfinite(error) or error>1e-9 or histogram!=cpu_hist:
            raise SystemExit('CUDA output disagrees with CPU reference')
        cpu_total=parameter_seconds+cpu_seconds+cpu_summary_seconds
        warm_total=parameter_seconds+warm_metrics['cuda_wall_seconds']+summary_seconds
        cold_total=parameter_seconds+cold_metrics['cuda_wall_seconds']+summary_seconds+teardown_seconds
        print(encode({'paths':count,'hardware':public_hardware(gpu),'cpu_seconds':cpu_seconds,
                      'parameter_seconds':parameter_seconds,'cpu_paths_per_second':count/cpu_total,
                      'warm_cuda_paths_per_second':count/warm_total,'cold_cuda_paths_per_second':count/cold_total,
                      'teardown_seconds':teardown_seconds,'summary_seconds':summary_seconds,
                      'maximum_error_f':error,'warm':warm_metrics,**cold_metrics}),flush=True)


def benchmark_coupled(path):
    """Measure synthetic batch scaling under the same admission and lease rules."""
    import numpy as np
    import gpu_lease
    import hardware
    import live_forecast
    from coupled_cuda import BOUNDS, CUDACoupled, cpu_paths, encode_modes

    forcing=np.column_stack((np.full(72,1/12),np.linspace(32.,22.,72),
                             np.r_[np.full(48,1.4),np.zeros(24)]))
    low,high=np.asarray(BOUNDS['rc3']).T
    cooling,memory=hardware.ResearchCooling(),hardware.ResearchMemory()
    with closing(connect(path)) as db, closing(CUDACoupled()) as cuda:
        settings=config(db)
        if settings['mode']=='STANDBY' or settings.get('paused'):
            raise SystemExit('Research Lab is paused')
        resources=hardware.snapshot()
        reason=hardware.admission(resources,settings,MODES[settings['mode']])
        if reason:
            raise SystemExit(reason)
        rng=np.random.default_rng(671)
        for population in (1024,16384,65536):
            timings={key:0. for key in ('cpu_seconds','kernel_seconds','upload_seconds',
                                      'download_seconds','setup_seconds','cuda_wall_seconds')}
            complete,delta,bytes_used=0,0.,0
            while complete<population:
                try:
                    with gpu_lease.slot(path):
                        if gpu_lease.active(db,time.time()) or live_forecast.pending(db,time.time()) is not None:
                            raise SystemExit('Yielding benchmark to an enrolled inference lease')
                        resources=hardware.snapshot()
                        reason=hardware.inflight_reason(resources,settings,cooling,memory)
                        if reason:
                            raise SystemExit(reason)
                        budget=hardware.particle_budget_mib(resources,settings['vram_mb'],cuda.capacity)
                        available=(budget*1048576-forcing.nbytes)//(96+8*len(forcing))
                        count=min(8192,available,population-complete)
                        if count<1:
                            raise SystemExit('Reserving VRAM for the desktop')
                        modes=encode_modes(rng.uniform(low,high,size=(count,len(low))),55.,'rc3')
                        started=time.perf_counter()
                        accelerated,usage=cuda.paths(modes,forcing,gpu=resources['gpu'],budget_mib=budget)
                        wall=time.perf_counter()-started
                except BlockingIOError:
                    raise SystemExit('The Research Lab worker owns the CUDA slot') from None
                started=time.perf_counter()
                expected=cpu_paths(modes,forcing)
                timings['cpu_seconds']+=time.perf_counter()-started
                delta=max(delta,float(np.max(np.abs(expected-accelerated))))
                if not np.isfinite(accelerated).all() or delta>particle.CUDA_TOLERANCE:
                    raise SystemExit('Coupled CUDA output disagrees with the CPU reference')
                timings['cuda_wall_seconds']+=wall
                for key in ('kernel_seconds','upload_seconds','download_seconds','setup_seconds'):
                    timings[key]+=usage[key]
                bytes_used=max(bytes_used,usage['allocated_bytes'])
                complete+=count
                time.sleep(gpu_batch_pause(settings['mode'],wall))
            print(encode({'kind':'synthetic-coupled-rc-benchmark','backend':'CUDA','paths':complete,
                          'timesteps':len(forcing),'model':'rc3','max_disagreement_f':delta,
                          'allocated_bytes':bytes_used,**timings}),flush=True)


if __name__=='__main__':
    main()
