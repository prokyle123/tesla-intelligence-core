"""Development-only ensemble Kalman inversion on chronological Tessie trajectories."""
import json
import math
import time

if __package__:
    from . import archive, archive_models, particle
else:
    import archive
    import archive_models
    import particle

POLICY = 'eki-trajectory-development-v1'
ITERATIONS = 5
DESIGNS = (('single',32,32),('single',96,48),('gradient',96,48),('dual',96,96))
SCHEMA = """CREATE TABLE IF NOT EXISTS discovery_datasets(
    id TEXT PRIMARY KEY, data TEXT NOT NULL
);"""


def validate(db, item):
    """Admit only complete trajectories anchored in the frozen training partition."""
    if type(item) is not dict or set(item) != {'parent','visits','policy'} or item['policy'] != POLICY:
        raise ValueError('Invalid discovery manifest')
    parent = db.execute('SELECT data FROM particle_datasets WHERE id=? AND scope=? AND hours=6',
                        (item['parent'],'level1')).fetchone()
    if not parent:
        raise ValueError('Parent particle manifest not yet enrolled')
    train,_ = particle.split(json.loads(parent[0]),'historical')
    eligible={v['observations'][-1][0]:v for v in train}
    visits=item['visits']
    if not isinstance(visits,list) or not 8<=len(visits)<=40:
        raise ValueError('Insufficient or oversized discovery cohort')
    preceding=0
    for visit in visits:
        if type(visit) is not dict or set(visit)!={'issue','rows'}:
            raise ValueError('Invalid discovery visit')
        issue=visit['issue']
        anchor=eligible.get(issue)
        rows=visit['rows']
        if not anchor or not isinstance(rows,list) or not 30<=len(rows)<=450:
            raise ValueError('Unknown training visit')
        prefix=anchor['observations']
        if rows[:len(prefix)]!=[r[:4] for r in prefix] or rows[-1][:2]!=anchor['targets']['6'][:2]:
            raise ValueError('Training visit does not match original measured anchors')
        t=preceding
        for row in rows:
            if (type(row) is not list or len(row)!=4 or not particle.finite(row[0],1,5e9)
                    or row[0]<=t or (t!=preceding and row[0]-t>300)
                    or not all(particle.finite(v,-100,150) for v in row[1:3])
                    or not particle.finite(row[3],.15,2)):
                raise ValueError('Invalid training trajectory sample')
            t=row[0]
        preceding=t
    split(visits)


def split(visits):
    days=sorted({int(v['rows'][0][0]//86400) for v in visits})
    hold=max(3,len(days)//4)
    if len(days)-hold<5:
        raise ValueError('Need five training and three internal development UTC days')
    cut=days[-hold]*86400
    return ([v for v in visits if v['rows'][-1][0]<cut],
            [v for v in visits if v['rows'][0][0]>=cut])


def ingest(db,item):
    validate(db,item)
    key=archive.digest(item)
    db.execute('INSERT OR IGNORE INTO discovery_datasets VALUES(?,?)',(key,archive.encode(item)))


def bounds(family):
    values=[(.008,.30),(0.,4.)]
    if family=='gradient':
        values.append((-.7,.7))
    if family=='dual':
        values.extend(((.32,1.50),(.03,.67)))
    return values


def forward(visit, params, family, step=None, block=96, guard=None, timing=None, frozen=False):
    import numpy as np
    started=time.perf_counter()
    rows=visit['rows']
    n=len(params)
    initial=rows[0][1]
    pack=np.full(n,initial)
    fast=pack.copy() if family=='dual' else None
    result=np.empty((n,len(rows)-1))
    innovation=np.zeros(block)
    updates=0
    for i,(prior,current) in enumerate(zip(rows,rows[1:])):
        if guard:
            guard()
        dt=(current[0]-prior[0])/3600
        ambient,power=prior[2:4] if not frozen else rows[0][2:4]
        rate=params[:,0]
        if family=='gradient':
            # Hold the local coefficient fixed within the observed timestep.
            rate=rate*(1+params[:,2]*np.tanh((pack-ambient)/24))
        for target, rates in [(pack,rate)]+([(fast,params[:,2])] if fast is not None else []):
            substeps=max(1,math.ceil(dt*float(rates.max())/.075))
            updates+=n*substeps
            for _ in range(substeps):
                for start in range(0,n,block):
                    if guard:
                        guard()
                    stop=min(n,start+block)
                    span=slice(start,stop)
                    x=np.column_stack((target[span],rates[span],params[span,1]))
                    args=(x,innovation[:len(x)],dt/substeps,ambient,power,0.,0.)
                    if step:
                        # Existing Maxwell kernel supports dt*rate <= .075.
                        tick=time.perf_counter()
                        observed,_,m=step(*args)
                        timing['dispatch_seconds']+=time.perf_counter()-tick
                        timing['kernel_seconds']+=m['kernel_seconds']
                        for key in ('setup_seconds','host_pack_seconds','upload_seconds','download_seconds'):
                            timing[key]+=m.get(key,0.)
                        timing['calls']+=1
                        timing['device_bytes']=max(timing['device_bytes'],m['allocated_bytes'])
                        check=slice(None,None,max(1,len(x)//8))
                        reference=particle.cpu_step(x[check],args[1][check],*args[2:])[0]
                        delta=float(np.max(np.abs(reference-observed[check])))
                        if not math.isfinite(delta) or delta>particle.CUDA_TOLERANCE:
                            raise ValueError('Inversion CUDA/CPU trajectory disagreement')
                        timing['max_cpu_disagreement_f']=max(timing['max_cpu_disagreement_f'],delta)
                        target[span]=observed
                    else:
                        target[span]=particle.cpu_step(*args)[0]
        result[:,i]=pack if fast is None else pack*(1-params[:,3])+fast*params[:,3]
    if timing is not None:
        timing['forward_seconds']+=time.perf_counter()-started
        timing['state_updates']+=updates
    return result


def new_timing(step):
    return {'backend':'CUDA' if step else 'CPU','calls':0,'kernel_seconds':0.,'dispatch_seconds':0.,
            'forward_seconds':0.,'setup_seconds':0.,'host_pack_seconds':0.,'upload_seconds':0.,'download_seconds':0.,'state_updates':0,'device_bytes':0,'max_cpu_disagreement_f':0.}


def system(ensemble, visits, family, step, block, guard, timing):
    import numpy as np
    predicted, truth=[],[]
    for visit in visits:
        scale=math.sqrt(len(visit['rows'])-1)
        predicted.append(forward(visit,ensemble,family,step,block,guard,timing)/scale)
        truth.extend(r[1]/scale for r in visit['rows'][1:])
    return np.concatenate(predicted,axis=1),np.asarray(truth)


def iteration(data, cfg, previous, step=None, guard=None):
    """Deterministic EKI using an ensemble-space solve and a Gaussian prior penalty."""
    import numpy as np
    start=time.perf_counter()
    train,_=split(data['visits'])
    family,n,block=cfg['family'],cfg['ensemble'],cfg['block']
    low,high=np.asarray(bounds(family)).T
    offset=(high+low)/2
    scale=(high-low)/3
    ensemble=np.asarray(previous['ensemble']) if previous else np.random.default_rng(707).uniform(low,high,(n,len(low)))
    timing=new_timing(step)
    def augmented(values):
        predictions,observed=system(values,train,family,step,block,guard,timing)
        penalty=.18
        return np.column_stack((predictions,penalty*(values-offset)/scale)),np.r_[observed,np.zeros(len(offset))]
    def objective(Y,y):
        return float(np.sum((Y-y)**2)/(len(Y)*len(train)))
    Y,y=augmented(ensemble)
    loss=objective(Y,y)
    Xc=(ensemble-ensemble.mean(axis=0))/math.sqrt(n-1)
    Yc=(Y-Y.mean(axis=0))/math.sqrt(n-1)
    # Woodbury reduction of C_xy (C_yy + alpha I)^-1 innovation.
    solve_started=time.perf_counter()
    gram=Yc@Yc.T
    alpha=max(.12,float(np.trace(gram))/n)
    direction=np.linalg.solve(gram+alpha*np.eye(n),Yc@(y-Y).T).T@Xc
    timing['inversion_solve_seconds']=time.perf_counter()-solve_started
    accepted=False
    for gain in (1.,.5,.25):
        candidate=np.clip(ensemble+gain*direction,low,high)
        out,_=augmented(candidate)
        value=objective(out,y)
        if value<loss-1e-10:
            ensemble=candidate
            accepted=True
            break
    posterior=np.quantile(ensemble,[.05,.5,.95],axis=0)
    spread=ensemble.std(axis=0)
    corr=(ensemble-ensemble.mean(axis=0)).T@(ensemble-ensemble.mean(axis=0))
    denom=np.sqrt(np.outer(np.diag(corr),np.diag(corr)))
    corr=np.divide(corr,denom,out=np.zeros_like(corr),where=denom>0)
    timing['iteration_seconds']=time.perf_counter()-start
    return {'ensemble':ensemble.tolist(),'metrics':{'before':loss,'after':value if accepted else loss,
            'accepted':accepted,'parameter_quantiles':posterior.tolist(),'parameter_correlation':corr.tolist(),
            'parameter_spread':spread.tolist(),'ensemble_size':n,'regularization_alpha':alpha},'execution':timing}


def evaluate(data,cfg,final,guard=None,step=None):
    """Frozen-issue comparison on internal development dates only."""
    import numpy as np
    train,test=split(data['visits'])
    hset={1:3600,3:10800,6:21600}
    ensemble=np.asarray(final['ensemble'])
    family=cfg['family']

    def forecast_window(v):
        rows=v['rows']
        i=next(i for i,r in enumerate(rows) if r[0]==v['issue'])
        anchor=rows[i]
        targets={str(h):next(r for r in rows[i:] if r[0]>=anchor[0]+offset) for h,offset in hset.items()}
        return anchor,rows[:i+1],rows[i:],targets

    # Fit existing baseline families using earlier days from the same development manifest.
    training=[forecast_window(v) for v in train]
    models={str(h):archive_models.fit([[a[0],t[str(h)][0],*a[1:],t[str(h)][1]]
                                      for a,_,_,t in training],True) for h in hset}
    errors={str(h):{} for h in hset}
    intervals={str(h):[] for h in hset}
    consistency=[]
    dev_days=set()
    for v in test:
        if guard:
            guard()
        anchor,prefix,rows,targets=forecast_window(v)
        dev_days.add(int(anchor[0]//86400))
        return_path=forward({'rows':rows},ensemble,family,guard=guard,frozen=True)
        observed_path=forward({'rows':rows},ensemble,family,guard=guard)
        baseline_item={'scope':'level1','hours':6}
        visit={'observations':[[*r,'tessie_api'] for r in prefix],
               'targets':{h:[r[0],r[1],'tessie_api'] for h,r in targets.items()}}
        filt=particle.score(visit,baseline_item,next(particle.configurations()),models,guard=guard)
        for horizon,r in targets.items():
            i=next(i for i,row in enumerate(rows[1:]) if row[0]==r[0])
            draws=np.sort(return_path[:,i])
            point=float(np.median(draws))
            lo,hi=np.quantile(draws,[.025,.975])
            crps=float(np.mean(abs(draws-r[1]))-np.dot(2*np.arange(len(draws))+1-len(draws),draws)/len(draws)**2)
            for key,error in {**filt['errors'][horizon],'eki':r[1]-point}.items():
                errors[horizon].setdefault(key,[]).append(error)
            intervals[horizon].append((lo<=r[1]<=hi,hi-lo,crps))
            if horizon=='6':
                comparison=float(np.median(observed_path[:,i]))
                consistency.append((r[1]-point,r[1]-comparison,anchor[3],float(np.mean([x[3] for x in rows[:-1]]))))
    scores={h:{name:archive.metrics(error) for name,error in values.items()} for h,values in errors.items()}
    for h,outcomes in intervals.items():
        scores[h]['eki'].update(ensemble_95_coverage=float(np.mean([r[0] for r in outcomes])),
            ensemble_95_width_f=float(np.mean([r[1] for r in outcomes])),empirical_crps_f=float(np.mean([r[2] for r in outcomes])))
    six=scores['6']
    winner=min(six,key=lambda name:six[name]['mae_f'])
    coefficients=np.median(ensemble,axis=0).tolist()
    benchmark=None
    if step is not None:
        timings=new_timing(step)
        start=time.perf_counter()
        actual=forward(train[0],ensemble,family,step,cfg['block'],guard,timings)
        cuda_seconds=time.perf_counter()-start
        start=time.perf_counter()
        expected=forward(train[0],ensemble,family,guard=guard,block=cfg['block'])
        cpu_seconds=time.perf_counter()-start
        delta=float(np.max(np.abs(expected-actual)))
        if delta>particle.CUDA_TOLERANCE:
            raise ValueError('Paired whole-trajectory comparison exceeded numerical tolerance')
        benchmark={**timings,'backend':'CUDA','cpu_seconds':cpu_seconds,'cuda_seconds':cuda_seconds,
                   'full_trajectory_max_delta_f':delta,'speedup_vs_cpu':cpu_seconds/cuda_seconds,
                   'updates_per_second':timings['state_updates']/cuda_seconds}
    return {'decision':'DEVELOPMENT_ONLY','finding':f'{family} inversion; lowest internal +6h MAE: {winner}',
            'protocol':POLICY,'family':family,'fit_visits':len(train),'evaluation_visits':len(test),
            'evaluation_utc_days':len(dev_days),'candidate_id':archive.digest([POLICY,archive.digest(data),cfg,coefficients]),
            'point_parameters':coefficients,'parameter_correlation':final['metrics']['parameter_correlation'],
            'scores':scores,'paired_benchmark':benchmark,'forecast_intervals':'Ensemble spread only; no process or measurement calibration',
            'continued_input_diagnostic':{'forecast_bias_f':float(np.mean([r[0] for r in consistency])),
                'oracle_bias_f':float(np.mean([r[1] for r in consistency])),
                'mean_issue_power_kw':float(np.mean([r[2] for r in consistency])),
                'mean_observed_future_power_kw':float(np.mean([r[3] for r in consistency])),
                'oracle_uses_realized_future_inputs':True}}


def summary(db):
    """Compact research results for the existing workstation snapshot."""
    jobs=[]
    for row in db.execute("""SELECT id,dataset,objective,state,backend,done,total,error,config,result
                            FROM jobs WHERE kind='discovery' ORDER BY created DESC,id LIMIT 6"""):
        info=dict(row)
        info['config']=json.loads(info['config'])
        info['result']=json.loads(info['result']) if info['result'] else None
        last=db.execute("SELECT data FROM batches WHERE job=? ORDER BY offset DESC LIMIT 1",(row['id'],)).fetchone()
        if last:
            checkpoint=json.loads(last[0])
            info['iteration']=checkpoint['metrics']
            info['timing']=checkpoint['execution']
        jobs.append(info)
    return {'protocol':1,'datasets':[r[0] for r in db.execute('SELECT id FROM discovery_datasets LIMIT 8')],'jobs':jobs}
