"""Persistent visit checkpoints and compact publication for the Research Lab queue."""
import json
import statistics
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


def joint_noise_followup(db, dataset, hour):
    """Spend a larger population only on the strongest paired development result."""
    rows=db.execute("""SELECT config,result FROM jobs WHERE kind='particle' AND dataset=?
        AND state='completed' AND json_extract(config,'$.population')=65536""",(dataset,))
    baseline=None
    candidates=[]
    for row in rows:
        cfg=json.loads(row['config'])
        result=json.loads(row['result'])
        metrics=result.get('scores',{}).get(hour,{}).get('particle')
        endpoints=result.get('endpoints',{}).get(hour,[])
        if not metrics or not endpoints:
            continue
        paired=[point[0] for point in endpoints]
        if cfg['study']=='convergence':
            baseline=(paired,metrics['mae_f'])
        elif cfg.get('design')=='joint-noise-v1':
            candidates.append((metrics['mae_f'],paired,cfg))
    if baseline is None or len(candidates)<2:
        return None
    best=min(candidates,key=lambda candidate:(candidate[0],candidate[2]['measurement_f']))
    if best[1]!=baseline[0] or best[0] >= .95*baseline[1]:
        return None
    return dict(best[2],population=262144,design='joint-noise-confirmation-v1')


def heat_prior_followup(db, dataset, hour):
    """Test around the winning boundary only after a paired development gain."""
    rows=db.execute("""SELECT config,result FROM jobs WHERE kind='particle'
        AND dataset=? AND state='completed'
        AND json_extract(config,'$.design') IN ('joint-noise-v1','heat-prior-interaction-v1')""",
        (dataset,))
    reference=None
    fits={}
    for row in rows:
        cfg=json.loads(row['config'])
        report=json.loads(row['result'])
        metric=report.get('scores',{}).get(hour,{}).get('particle')
        visits=[point[0] for point in report.get('endpoints',{}).get(hour,[])]
        if metric is None or not visits:
            continue
        if cfg['design']=='joint-noise-v1' and cfg['measurement_f']==.8:
            reference=(visits,metric['mae_f'])
        elif cfg['design']=='heat-prior-interaction-v1':
            fits[cfg['heat_limit']]=(visits,metric['mae_f'],cfg)
    if reference is None or set(fits)!={1.5,3.0}:
        return []
    lower,upper=fits[1.5],fits[3.0]
    if lower[0]!=reference[0] or upper[0]!=reference[0] or lower[1]>=min(reference[1]*.95,upper[1]):
        return []
    return [dict(lower[2],heat_limit=cap,design='heat-prior-refinement-v1') for cap in (.75,2.25)]


def interaction_studies(item):
    """Isolate competing explanations on already-frozen development visits."""
    base={'population':65536,'study':'sensitivity','measurement_f':.8,
          'process_f':.35,'ess_fraction':.5}
    if item['scope']=='level1':
        # Holding noise fixed identifies whether the charging-heat prior, rather
        # than measurement certainty, drives the narrow six-hour interval.
        return [dict(base,heat_limit=cap,design='heat-prior-interaction-v1')
                for cap in (1.5,3.0)]
    if item['scope']=='parked':
        # Tighter joint noise undercovered parked development visits. Hold the
        # measurement precision fixed and test two wider process models.
        return [dict(base,process_f=noise,design='parked-process-interaction-v1')
                for noise in (.7,1.25)]
    return []


PARKED_CALIBRATION='parked-chronological-90-v1'


def study_visits(item, cfg):
    if cfg.get('design')!=PARKED_CALIBRATION:
        return particle.split(item,cfg['study'])
    visits=item['visits']
    start=lambda visit:int(visit['observations'][-1][0]//archive.DAY)
    days=sorted({start(visit) for visit in visits})
    if len(days)<18:
        return [],[]
    cal_start,evaluation_start=days[-12],days[-3]
    fit=[v for v in visits if v['targets']['1'][0]<cal_start*archive.DAY]
    calibration=[v for v in visits if cal_start<=start(v)<evaluation_start
                 and v['targets']['1'][0]<evaluation_start*archive.DAY]
    evaluation=[v for v in visits if start(v)>=evaluation_start]
    if (len({start(v) for v in fit})<6 or len({start(v) for v in calibration})!=9
            or len({start(v) for v in evaluation})!=3):
        return [],[]
    return fit,calibration+evaluation


def report(job, records):
    cfg=json.loads(job['config'])
    if cfg.get('design')!=PARKED_CALIBRATION:
        return particle.report(records)
    last_days=sorted({int(row['issue']//archive.DAY) for row in records})[-3:]
    calibration=[row for row in records if int(row['issue']//archive.DAY) not in last_days]
    evaluation=[row for row in records if int(row['issue']//archive.DAY) in last_days]
    if len({int(row['issue']//archive.DAY) for row in calibration})!=9:
        raise ValueError('Need nine chronological calibration day blocks')
    # At nominal 90% the finite-sample rank for nine day blocks is their maximum.
    radius=max(abs(row['errors']['1']['particle']) for row in calibration)
    result=particle.report(evaluation)
    scores=result['scores']['1']['particle']
    excess=[max(0.,abs(row['errors']['1']['particle'])-radius) for row in evaluation]
    scores['intervals']['day_calibrated_90']={
        'coverage':statistics.mean(gap==0 for gap in excess),
        'width_f':2*radius,'interval_score_f':2*radius+20*statistics.mean(excess),
        'calibration_days':9,'evaluation_days':3}
    result['execution']=particle.report(records)['execution']
    return result


def plan(db, now, *, cpu=False):
    for row in db.execute('''SELECT a.id,a.data FROM particle_datasets a WHERE a.id=(
            SELECT b.id FROM particle_datasets b WHERE b.scope=a.scope
            ORDER BY b.hours DESC,b.received DESC,b.id LIMIT 1)'''):
        item=json.loads(row['data'])
        populations=particle.POPULATIONS if cpu else particle.GPU_POPULATIONS
        configurations=list(particle.configurations(populations))
        if not cpu:
            # Cross measurement and process noise on the existing development
            # visits. The original sweep varied each in isolation.
            for measurement, process in ((.8,.35),(1.8,1.25)):
                configurations.append({'population':65536,'study':'sensitivity',
                    'measurement_f':measurement,'process_f':process,'ess_fraction':.5,
                    'design':'joint-noise-v1'})
            configurations.extend(interaction_studies(item))
            if item['scope']=='parked' and item['hours']==1:
                configurations.append({'population':65536,'study':'sensitivity',
                    'measurement_f':.8,'process_f':.7,'ess_fraction':.5,'design':PARKED_CALIBRATION})
            if item['scope']=='level1':
                configurations.extend(heat_prior_followup(db,row['id'],str(item['hours'])))
            followup=joint_noise_followup(db,row['id'],str(item['hours']))
            if followup is not None:
                configurations.append(followup)
        for cfg in configurations:
            study=cfg['study']
            if cpu and study!='historical':
                continue
            # The first study of each scope needs the anchor cases. New exports
            # advance historical evaluation without reheating the old benchmark.
            if item['previous_end'] and study!='historical' and not cfg.get('design'):
                continue
            train, visits=study_visits(item,cfg)
            if not visits or (study=='prior' and len(train)<4):
                continue
            evidence=(archive.digest([item['scope'],item['hours'],visits])
                      if cfg.get('design') else row['id'])
            key=archive.digest([particle.POLICY,evidence,cfg])
            if study!='historical' and db.execute('SELECT 1 FROM jobs WHERE id=?',(key,)).fetchone():
                continue
            cfg={**cfg,'baseline_clock':'fixed-issue-v1'}
            key=archive.digest([particle.POLICY,evidence,cfg])
            bonus={'historical':20,'convergence':10,'prior':17,'sensitivity':0}[study]
            priority=165+bonus+item['hours']+(30 if item['scope']=='level1' else 0)
            # Run inexpensive population checks before the largest populations.
            priority-=populations.index(cfg['population'])
            detail={**cfg,'hours':item['hours']}
            objective={
                'heat-prior-interaction-v1':'Isolate the charging-heat prior at fixed observation noise',
                'heat-prior-refinement-v1':'Locate the useful charging-heat prior range near the best paired fit',
                'parked-process-interaction-v1':'Test parked interval coverage at fixed measurement noise',
                PARKED_CALIBRATION:'Calibrate parked one-hour uncertainty on nine earlier days and score three later days',
            }.get(cfg.get('design'),OBJECTIVES[study])
            db.execute('''INSERT OR IGNORE INTO jobs(id,kind,scope,objective,priority,dataset,config,created,total)
                       VALUES(?,'particle',?,?,?,?,?,?,?)''',
                       (key,item['scope'],objective,priority,row['id'],archive.encode(detail),now,len(visits)))


def batch(db, job, step, *, guard=None):
    cfg=json.loads(job['config'])
    item=json.loads(db.execute('SELECT data FROM particle_datasets WHERE id=?',
                               (job['dataset'],)).fetchone()[0])
    train,visits=study_visits(item,cfg)
    models={str(hour):archive_models.fit([particle.baseline_row(v,hour,not cfg.get('baseline_clock')) for v in train],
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
        CASE WHEN state IN ('running','queued') THEN priority ELSE 0 END DESC,
        COALESCE(finished,created) DESC,id LIMIT 30""")]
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
        return 'Cached development queue exhausted. Independent replay needs four new verified visit-days.'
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
