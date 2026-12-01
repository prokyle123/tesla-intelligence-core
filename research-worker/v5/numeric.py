"""Optional sklearn worker protocol with locally evaluated JSON models."""
from concurrent.futures import ProcessPoolExecutor
import importlib.util
import multiprocessing
import os
from pathlib import Path
import resource
import statistics
import time

import advanced
import worker

VERSION='thermal-numeric-1'
CONFIGS={
    'robust-all':('huber',0,2,0),
    'ridge-ambient':('ridge',0,1,0),
    'rf-depth2':('forest',2,2,12),
    'rf-depth3':('forest',3,2,12),
    'extra-depth2':('extra',2,2,12),
    'boost-depth2':('boost',2,2,8),
    'boost-recent':('boost',2,2,8),
    'quantile-median':('quantile',0,2,0),
}
SEED=48291


def admission():
    mem=next((int(line.split()[1])//1024 for line in Path('/proc/meminfo').read_text().splitlines()
              if line.startswith('MemAvailable:')),0)
    load=os.getloadavg()[0]
    cpu=os.cpu_count() or 1
    temperatures=[]
    for sensor in Path('/sys/class/hwmon').glob('hwmon*'):
        try:
            if (sensor/'name').read_text().strip()!='coretemp':
                continue
            for field in sensor.glob('temp*_input'):
                temperatures.append(int(field.read_text())/1000)
        except (OSError,ValueError):
            continue
    maximum=max(temperatures,default=None)
    limit=0
    if mem>=2400 and load<cpu*.8 and (maximum is None or maximum<78):
        limit=1 if maximum is None else (4 if mem>=9000 and load<cpu*.4 and cpu>=8 else
                                          2 if mem>=4500 and load<cpu*.65 else 1)
    return {'parallel_limit':limit,'memory_available_mib':mem,'load_1m':round(load,2),
            'cpu_temperature_c':maximum}


def available():
    return all(importlib.util.find_spec(name) is not None for name in ('numpy','scipy','sklearn'))


def partitions(rows):
    return list(worker.folds(rows))[-12:]


def validate(request):
    if set(request)!={'version','configs','rows','parallel'} or request.get('version')!=VERSION:
        raise ValueError('unsupported numeric job')
    configs=request['configs']
    if not isinstance(configs,list) or not 1<=len(configs)<=4 or len(set(configs))!=len(configs) or (
            any(config not in CONFIGS for config in configs)):
        raise ValueError('unsupported numeric configurations')
    if type(request['parallel']) is not int or not 1<=request['parallel']<=4:
        raise ValueError('invalid numeric parallel limit')
    rows=request['rows']
    if not 85<=len(rows)<=600 or len(partitions(rows))<7:
        raise ValueError('insufficient independent tuning evidence')
    worker.validate({'version':worker.VERSION,'method':'combined','rows':rows})


def vector(row, config):
    x=advanced.inputs(row)
    return (0,x[1],0) if config=='ridge-ambient' else x


def tree_export(model):
    return [[int(feature),float(threshold),int(left),int(right),float(val[0,0])]
            for feature,threshold,left,right,val in zip(model.tree_.feature,model.tree_.threshold,
                     model.tree_.children_left,model.tree_.children_right,model.tree_.value)]


def fit(rows, config):
    import numpy as np
    from sklearn.ensemble import ExtraTreesRegressor, GradientBoostingRegressor, RandomForestRegressor
    from sklearn.linear_model import HuberRegressor, QuantileRegressor, Ridge

    family,depth,_,count=CONFIGS[config]
    if config=='boost-recent':
        current=[row for row in rows if row[0]>=rows[-1][0]-21*worker.DAY]
        if len(current)>=15:
            rows=current
    x=np.asarray([vector(row,config) for row in rows])
    y=np.clip([row[5]-row[3] for row in rows],-15,15)
    if family in ('ridge','huber','quantile'):
        model={'ridge':lambda:Ridge(alpha=2),
               'huber':lambda:HuberRegressor(alpha=.1,epsilon=1.4,max_iter=600),
               'quantile':lambda:QuantileRegressor(alpha=.02,quantile=.5)}[family]().fit(x,y)
        return {'linear':[float(model.intercept_),*[float(v) for v in model.coef_]],'trees':[],'weight':0}
    if family=='boost':
        model=GradientBoostingRegressor(n_estimators=count,max_depth=depth,min_samples_leaf=6,
                     learning_rate=.15,random_state=SEED).fit(x,y)
        return {'linear':[float(model.init_.constant_[0,0]),0,0,0],
                'trees':[tree_export(tree) for tree in model.estimators_[:,0]],'weight':.15}
    constructor=RandomForestRegressor if family=='forest' else ExtraTreesRegressor
    model=constructor(n_estimators=count,max_depth=depth,min_samples_leaf=6,max_features=2,
                      n_jobs=1,random_state=SEED).fit(x,y)
    return {'linear':[0,0,0,0],'trees':[tree_export(tree) for tree in model.estimators_],'weight':1/count}


def validate_model(model,config):
    def number(value,limit):
        return type(value) in (int,float) and -limit<=value<=limit
    _,depth,_,count=CONFIGS[config]
    if (set(model)!={'linear','trees','weight'} or len(model['linear'])!=4
            or not all(number(value,100) for value in model['linear'])
            or not number(model['weight'],1) or not 0<=model['weight']<=1 or len(model['trees'])!=count):
        raise ValueError('invalid numeric model')
    for tree in model['trees']:
        if not 1<=len(tree)<=2**(depth+1)-1:
            raise ValueError('invalid numeric tree size')
        levels={0:0}
        for i,node in enumerate(tree):
            if i not in levels:
                raise ValueError('unreachable numeric node')
            feature,threshold,left,right,value=node
            if not (type(feature) is type(left) is type(right) is int and
                    number(threshold,20) and number(value,50)):
                raise ValueError('invalid numeric node')
            if left==right==-1 and feature==-2:
                continue
            if not (0<=feature<3 and i<left<len(tree) and i<right<len(tree) and left!=right):
                raise ValueError('invalid numeric branch')
            if left in levels or right in levels or levels[i]>=depth:
                raise ValueError('invalid numeric tree topology')
            levels[left]=levels[right]=levels[i]+1


def predict(row, model, config):
    x=vector(row,config)
    correction=sum(a*b for a,b in zip(model['linear'],(1,*x)))
    for tree in model['trees']:
        node=tree[0]
        while node[2]!=-1:
            node=tree[node[2] if x[node[0]]<=node[1] else node[3]]
        correction+=node[4]*model['weight']
    return row[3]+advanced.clip(correction)


def run_config(config, rows):
    return [config,[[day,fit(train,config)] for day,train,_ in partitions(rows)]]


def execute(job, allowance=None):
    validate(job)
    if not available():
        raise ValueError('numeric dependencies unavailable')
    slot=admission()['parallel_limit'] if allowance is None else allowance
    if slot<1:
        raise ValueError('desktop resource admission declined')
    parallel=min(slot,job['parallel'],len(job['configs']))
    start=time.monotonic()
    before=[resource.getrusage(i) for i in (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)]
    if parallel>1:
        # Fork before importing any numerical runtime. BLAS threads are clamped by the launcher.
        with ProcessPoolExecutor(max_workers=parallel,mp_context=multiprocessing.get_context('fork')) as pool:
            results=list(pool.map(run_config,job['configs'],[job['rows']]*len(job['configs'])))
    else:
        results=[run_config(config,job['rows']) for config in job['configs']]
    after=[resource.getrusage(i) for i in (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)]
    cpu=sum(b.ru_utime+b.ru_stime-a.ru_utime-a.ru_stime for a,b in zip(before,after))
    return {'job':worker.digest(job),'results':results,'usage':{'cpu_seconds':round(cpu,5),
            'wall_seconds':round(time.monotonic()-start,5),'workers':parallel,
            'peak_process_kib':max(info.ru_maxrss for info in after)}}


def score(job,result):
    validate(job)
    folds=partitions(job['rows'])
    if set(result)!={'job','results','usage'} or result['job']!=worker.digest(job) or (
            [item[0] for item in result['results']]!=job['configs']):
        raise ValueError('numeric job identity mismatch')
    limits={'cpu_seconds':200,'wall_seconds':60,'workers':4,'peak_process_kib':1_500_000}
    if set(result['usage'])!=set(limits) or any(type(result['usage'][key]) not in (int,float)
            or not 0<=result['usage'][key]<=limit for key,limit in limits.items()):
        raise ValueError('invalid numeric resource data')
    workers=result['usage']['workers']
    if type(workers) is not int or not 1<=workers<=min(job['parallel'],len(job['configs'])):
        raise ValueError('worker concurrency does not match request')
    scores={}
    for config,models in result['results']:
        if len(models)!=len(folds):
            raise ValueError('numeric fold shape mismatch')
        errors=[]
        champion=[]
        for (day,_,test),(returned, model) in zip(folds,models):
            validate_model(model,config)
            if day!=returned:
                raise ValueError('numeric chronological boundary mismatch')
            errors.append(worker.metrics([predict(row,model,config)-row[5] for row in test]))
            champion.append(worker.metrics([row[3]-row[5] for row in test]))
        scores[config]={'baseline':{metric:statistics.mean(item[metric] for item in champion)
                                    for metric in ('mae','rmse','bias')},
                        'challenger':{metric:statistics.mean(item[metric] for item in errors)
                                      for metric in ('mae','rmse','bias')},
                        'windows':sum(len(test) for _,_,test in folds),'days':len(folds),
                        'tuning_through':folds[-1][0]*worker.DAY+worker.DAY}
    return scores
