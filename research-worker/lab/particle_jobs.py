"""Persistent visit checkpoints and compact publication for the Research Lab queue."""
import json
import sqlite3

if __package__:
    from . import archive, archive_models, particle
else:
    import archive
    import archive_models
    import particle

SCHEMA = '''CREATE TABLE IF NOT EXISTS particle_datasets(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, hours INTEGER NOT NULL,
    received REAL NOT NULL, data TEXT NOT NULL);
'''
OBJECTIVES = {
    'historical':'Score the frozen particle filter against physical and residual baselines',
    'convergence':'Measure posterior convergence and throughput as particle count increases',
    'prior':'Test a training-only effective retention and charging heat prior',
    'sensitivity':'Measure development sensitivity to noise and resampling thresholds',
}


def ingest(db, items, now):
    if type(items) is not list or len(items)>1:
        raise ValueError('Invalid particle transfer batch')
    for item in items:
        particle.validate(item)
        db.execute('INSERT OR IGNORE INTO particle_datasets VALUES(?,?,?,?,?)',
                   (archive.digest(item),item['scope'],item['hours'],now,archive.encode(item)))


def plan(db, now, *, cpu=False):
    for row in db.execute('''SELECT a.id,a.data FROM particle_datasets a WHERE a.id=(
            SELECT b.id FROM particle_datasets b WHERE b.scope=a.scope
            ORDER BY b.hours DESC,b.received DESC,b.id LIMIT 1)'''):
        item=json.loads(row['data'])
        populations=particle.POPULATIONS if cpu else particle.GPU_POPULATIONS
        for cfg in particle.configurations(populations):
            study=cfg['study']
            if cpu and study!='historical':
                continue
            # The first study of each scope needs the anchor cases. New exports
            # advance historical evaluation without reheating the old benchmark.
            if item['previous_end'] and study!='historical':
                continue
            train, visits=particle.split(item,study)
            if not visits or (study=='prior' and len(train)<4):
                continue
            key=archive.digest([particle.POLICY,row['id'],cfg])
            bonus={'historical':20,'convergence':10,'prior':17,'sensitivity':0}[study]
            priority=165+bonus+item['hours']+(30 if item['scope']=='level1' else 0)
            # Run inexpensive population checks before the largest populations.
            priority-=populations.index(cfg['population'])
            detail={**cfg,'hours':item['hours']}
            db.execute('''INSERT OR IGNORE INTO jobs(id,kind,scope,objective,priority,dataset,config,created,total)
                       VALUES(?,'particle',?,?,?,?,?,?,?)''',
                       (key,item['scope'],OBJECTIVES[study],priority,row['id'],archive.encode(detail),now,len(visits)))


def batch(db, job, step, *, guard=None):
    cfg=json.loads(job['config'])
    item=json.loads(db.execute('SELECT data FROM particle_datasets WHERE id=?',
                               (job['dataset'],)).fetchone()[0])
    train,visits=particle.split(item,cfg['study'])
    models={str(hour):archive_models.fit([particle.baseline_row(v,hour,True) for v in train],
                                        item['scope']=='level1')
            for hour in particle.HOURS if hour<=item['hours'] and train}
    if cfg['study']=='prior':
        cfg['learned_prior']=models[str(item['hours'])]['single']
    # Capture one representative full landscape per historical cohort. Each
    # development configuration runs a paired, full CPU check on one visit.
    visualize = job['done']==0
    data=particle.score(visits[job['done']],item,cfg,models,step=step,visualize=visualize,guard=guard)
    if cfg['study']!='historical':
        data['visualization']=None
    return data


def dashboard(db, *, local=False):
    ids=[row[0] for row in db.execute('''SELECT a.id FROM particle_datasets a WHERE a.id=(
            SELECT b.id FROM particle_datasets b WHERE b.scope=a.scope
            ORDER BY b.hours DESC,b.received DESC,b.id LIMIT 1)''')]
    counts=dict(db.execute("SELECT state,count(*) FROM jobs WHERE kind='particle' GROUP BY state").fetchall())
    def serialize(row):
        data=dict(row)
        data['config']=json.loads(data['config'])
        data['result']=json.loads(data['result']) if data['result'] else None
        return data
    fields='id,scope,objective,dataset,config,state,done,total,backend,result,error,runtime,started,finished'
    recent=[serialize(row) for row in db.execute(f"""SELECT {fields} FROM jobs WHERE kind='particle'
        ORDER BY CASE state WHEN 'running' THEN 0 WHEN 'queued' THEN 1 WHEN 'failed' THEN 2 ELSE 3 END,
        priority DESC,created DESC LIMIT 30""")]
    studies={}
    for row in db.execute(f"""SELECT {fields} FROM jobs WHERE kind='particle'
            AND json_extract(config,'$.study')='historical' AND done>0
            ORDER BY finished DESC,created DESC"""):
        if row['scope'] in studies:
            continue
        job=serialize(row)
        first=db.execute('SELECT data,at FROM batches WHERE job=? ORDER BY offset LIMIT 1',(job['id'],)).fetchone()
        if not first:
            continue
        batch=json.loads(first['data'])
        job['diagnostics']=batch['diagnostics']
        job['visualization']=batch['visualization']
        if job['result'] and 'endpoints' not in job['result']:
            records=[json.loads(record[0]) for record in db.execute(
                'SELECT data FROM batches WHERE job=? ORDER BY offset',(job['id'],))]
            job['result']['endpoints']=particle.report(records)['endpoints']
        studies[job['scope']]=job
    latest=db.execute('''SELECT b.at,b.seconds,b.data,j.id,j.scope,j.config FROM batches b
                         JOIN jobs j ON j.id=b.job WHERE j.kind='particle' ORDER BY b.at DESC LIMIT 1''').fetchone()
    last_batch=None
    if latest:
        data=json.loads(latest['data'])
        last_batch={'at':latest['at'],'job':latest['id'],'scope':latest['scope'],
                    'config':json.loads(latest['config']),'diagnostics':data['diagnostics'],
                    'execution':data['execution'],'checkpoint_seconds':latest['seconds']}
    # Each transfer carries only the Level 1 landscape; parked scores remain selectable.
    if not local and 'level1' in studies:
        for scope, job in studies.items():
            if scope!='level1':
                job.pop('visualization',None)
    events=[dict(row) for row in db.execute('SELECT at,kind,detail FROM events ORDER BY id DESC LIMIT 12')] if local else []
    sizing={}
    # Identity includes the dataset so results from different visit sets cannot mix.
    for scope, study in studies.items():
        runs={job['config']['population']:job['result'] for job in recent
              if job['dataset']==study['dataset'] and job['config']['study']=='convergence' and job['result']}
        sizing[scope]={str(h):recommended_population(runs,str(h)) for h in particle.HOURS if h<=study['config']['hours']}
    return {'protocol':1,'datasets':ids,'counts':counts,'jobs':recent,'studies':studies,
            'last_batch':last_batch,'events':events,'sizing':sizing}


def pi_dashboard(path):
    if not path.exists():
        return {}
    from contextlib import closing
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.4)) as db:
        db.row_factory=sqlite3.Row
        return dashboard(db,local=True)


def independent_verification(local, remote):
    """Compare complete historical scores with the same-identity Pi replay."""
    results={}
    for scope, desktop in remote.get('studies',{}).items():
        reference=local.get('studies',{}).get(scope,{})
        if reference.get('id')!=desktop.get('id') or desktop.get('backend')!='CUDA':
            continue
        a,b=reference.get('result'),desktop.get('result')
        if not a or not b:
            continue
        differences=[]
        def compare(left,right):
            if isinstance(left,dict):
                if not isinstance(right,dict) or left.keys()!=right.keys():
                    raise ValueError('Score schema differs')
                for key in left:
                    compare(left[key],right[key])
            elif isinstance(left,list):
                if not isinstance(right,list) or len(left)!=len(right):
                    raise ValueError('Visit series differs')
                for a,b in zip(left,right):
                    compare(a,b)
            elif type(left) in (int,float) and type(right) in (int,float):
                differences.append(abs(left-right))
            elif left!=right:
                raise ValueError('Score differs')
        try:
            compare(a['scores'],b['scores'])
            compare(a['convergence'],b['convergence'])
            compare(a['endpoints'],b['endpoints'])
            compare(a['days'],b['days'])
            compare(a['visits'],b['visits'])
            execution=b['execution']
            verified=(max(differences)<=particle.CUDA_TOLERANCE and
                      0<execution['kernel_seconds'] and 'TITAN X' in execution['device'].upper())
            results[scope]={'job':desktop['id'],'status':'VERIFIED_CUDA' if verified else 'DISAGREEMENT',
                            'max_score_delta':max(differences),
                            'visits':a['visits']}
        except (KeyError,TypeError,ValueError):
            results[scope]={'job':desktop['id'],'status':'DISAGREEMENT'}
    return results


def idle_reason(db):
    if db.execute("SELECT 1 FROM jobs WHERE kind='particle' AND state='queued' LIMIT 1").fetchone():
        return 'Waiting for the next particle checkpoint retry'
    if db.execute("SELECT 1 FROM jobs WHERE kind='particle' AND state='failed' LIMIT 1").fetchone():
        return 'A particle study reached its retry limit. See the research activity log.'
    if db.execute('SELECT 1 FROM particle_datasets LIMIT 1').fetchone():
        return 'Cached particle studies complete. Waiting for four new verified visit-days.'
    return 'Waiting for a qualifying measured sequence manifest from the Pi'


def recommended_population(studies, hour):
    """Select the smallest tested population within development-only tolerances."""
    reference_population=max((n for n,r in studies.items() if n>=particle.POPULATIONS[-1] and
                              r.get('endpoints',{}).get(hour)), default=particle.POPULATIONS[-1])
    reference=studies.get(reference_population,{}).get('endpoints',{}).get(hour)
    if not reference:
        return None
    for n in sorted(studies):
        endpoints=studies[n].get('endpoints',{}).get(hour)
        if not endpoints or [row[0] for row in endpoints]!=[row[0] for row in reference]:
            continue
        median=max(abs(a[1]-b[1]) for a,b in zip(endpoints,reference))
        width=max(abs(a[2]-b[2]) for a,b in zip(endpoints,reference))
        if median<=.25 and width<=.5:
            return {'population':n,'max_median_delta_f':median,'max_width_delta_f':width,
                    'reference_population':reference_population}
    return None
