"""Portable, validated residual challengers and bounded desktop execution."""
from concurrent.futures import ProcessPoolExecutor
import importlib.util
import multiprocessing
import os
import random
import resource
import shutil
import statistics
import subprocess
import time

import worker

VERSION = 'thermal-cpu-1'
CONFIGS = {
    'ridge-all': ('ridge', 0, 2),
    'ridge-ambient-recent': ('ridge_ambient', 21, 8),
    'boost-shallow': ('boost', 0, 5),
    'boost-recent': ('boost', 21, 8),
    'bagged-stumps': ('bag', 0, 8),
    'ridge-boost-blend': ('blend', 0, 5),
}


def inputs(row):
    return ((row[3]-50)/30, (row[4]-50)/30, (row[3]-row[4])/30)


def clip(delta):
    return max(-15, min(15, delta))


def ridge(samples, penalty, ambient=False):
    coefficients = [statistics.mean(y for _, y in samples), 0.0, 0.0, 0.0]
    vectors = [((1.0, 0.0, x[1], 0.0) if ambient else (1.0, *x), y) for x, y in samples]
    for _ in range(12):
        for j in range(4):
            numerator = sum(x[j]*(y-sum(x[k]*coefficients[k] for k in range(4) if k != j))
                            for x,y in vectors)
            denominator = (1 if j == 0 else penalty) + sum(x[j]**2 for x,_ in vectors)
            coefficients[j] = clip(numerator/denominator)
    return coefficients


def split(samples, indexes):
    best = (float('inf'), [0, 0.0, 0.0, 0.0])
    for feature in indexes:
        ordered = sorted((x[feature], y) for x, y in samples)
        total = sum(y for _, y in ordered)
        left = 0.0
        for i, (value, y) in enumerate(ordered[:-1], 1):
            left += y
            right_n = len(ordered)-i
            if i < 5 or right_n < 5 or value == ordered[i][0]:
                continue
            gain = -(left**2/i+(total-left)**2/right_n)
            if gain < best[0]:
                best = (gain, [feature, (value+ordered[i][0])/2,
                               clip(left/i), clip((total-left)/right_n)])
    return best[1]


def leaf(stump, vector):
    feature, threshold, lower, upper = stump
    return lower if vector[feature] <= threshold else upper


def fit(rows, config):
    family, recent, count = CONFIGS[config]
    if recent:
        filtered = [row for row in rows if row[0] >= rows[-1][0]-recent*worker.DAY]
        if len(filtered) >= 12:
            rows = filtered
    samples = [(inputs(row), clip(row[5]-row[3])) for row in rows]
    if family.startswith('ridge'):
        return {'linear':ridge(samples,count,family=='ridge_ambient'), 'trees':[], 'weight':0}
    if family == 'bag':
        rng = random.Random(1729)
        trees = [split(rng.choices(samples,k=len(samples)),[rng.randrange(3)])
                 for _ in range(count)]
        return {'linear':[0,0,0,0], 'trees':trees, 'weight':1/count}
    base = [statistics.mean(y for _, y in samples),0,0,0]
    if family == 'blend':
        base = ridge(samples,4)
    residual = [(x,y-sum(a*b for a,b in zip(base,(1,*x)))) for x,y in samples]
    weight = .25 if family == 'boost' else .125
    trees = []
    for _ in range(count):
        stump = split(residual,range(3))
        trees.append(stump)
        residual = [(x,y-weight*leaf(stump,x)) for x,y in residual]
    return {'linear':base, 'trees':trees, 'weight':weight}


def bounded(model, config):
    def number(x, low, high):
        return type(x) in (int,float) and low <= x <= high
    return (set(model) == {'linear','trees','weight'} and len(model['linear']) == 4
            and all(number(x,-15,15) for x in model['linear'])
            and number(model['weight'],0,1) and len(model['trees']) <= CONFIGS[config][2]
            and all(len(tree)==4 and type(tree[0]) is int and 0<=tree[0]<=2
                    and number(tree[1],-11,11) and all(number(x,-15,15) for x in tree[2:])
                    for tree in model['trees']))


def predict(row, model):
    x = inputs(row)
    delta = sum(a*b for a,b in zip(model['linear'],(1,*x))) + model['weight']*sum(
        leaf(stump,x) for stump in model['trees'])
    return row[3]+clip(delta)


def partitions(rows):
    result = list(worker.folds(rows))
    # Use contiguous maturity-correct training sets. Bound research at 24 test days.
    return result[-24:]


def validate(job):
    if set(job) != {'version','configs','rows'} or job['version'] != VERSION:
        raise ValueError('unknown numerical protocol')
    configs = job['configs']
    if not 1 <= len(configs) <= 2 or len(set(configs)) != len(configs) or any(
            config not in CONFIGS for config in configs):
        raise ValueError('unsupported numerical batch')
    if len(job['rows']) > 600:
        raise ValueError('advanced dataset exceeds bound')
    worker.validate({'version':worker.VERSION,'method':'combined','rows':job['rows']})


def fit_config(config, rows):
    return [config, [[day, fit(train, config)] for day,train,_ in partitions(rows)]]


def execute(job, parallel=False):
    validate(job)
    start=time.monotonic()
    before=resource.getrusage(resource.RUSAGE_SELF)
    children_before=resource.getrusage(resource.RUSAGE_CHILDREN)
    configs=job['configs']
    parallel = parallel and len(configs) == 2 and (os.cpu_count() or 1) >= 2
    if parallel:
        with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context('fork')) as pool:
            results=list(pool.map(fit_config,configs,[job['rows']]*len(configs)))
    else:
        results=[fit_config(config,job['rows']) for config in configs]
    usage=resource.getrusage(resource.RUSAGE_SELF)
    children=resource.getrusage(resource.RUSAGE_CHILDREN)
    return {'job':worker.digest(job), 'results':results, 'usage':{
            'cpu_seconds':round(usage.ru_utime+usage.ru_stime-before.ru_utime-before.ru_stime+
                           children.ru_utime+children.ru_stime-children_before.ru_utime-children_before.ru_stime,6),
            'wall_seconds':round(time.monotonic()-start,6),
            'peak_process_kib':max(usage.ru_maxrss,children.ru_maxrss),
            'workers':2 if parallel else 1}}


def score(job, result):
    if set(result) != {'job','results','usage'} or result['job'] != worker.digest(job):
        raise ValueError('job digest mismatch')
    if [item[0] for item in result['results']] != job['configs']:
        raise ValueError('unexpected configurations')
    usage=result['usage']
    limits={'cpu_seconds':120, 'wall_seconds':120,'peak_process_kib':262144,'workers':2}
    if set(usage) != set(limits) or any(
            type(usage[key]) not in (int,float) or not 0<=usage[key]<=value for key,value in limits.items()):
        raise ValueError('invalid worker resource data')
    folds=partitions(job['rows'])
    verified={}
    for config, models in result['results']:
        if len(models)!=len(folds):
            raise ValueError('unexpected fold count')
        evaluations=[]
        sampled={0,len(folds)-1,int(worker.digest(job)[:8],16)%len(folds)}
        for i, ((day,train,test),(remote_day, model)) in enumerate(zip(folds,models)):
            if remote_day!=day or not bounded(model,config):
                raise ValueError('invalid candidate artifact')
            if i in sampled and model!=fit(train, config):
                raise ValueError('sample fit verification failed')
            evaluations.append((worker.metrics([row[3]-row[5] for row in test]),
                                worker.metrics([predict(row,model)-row[5] for row in test])))
        verified[config]={'days':len(folds),'windows':sum(len(test) for _,_,test in folds),
            **{label:{key:statistics.mean(pair[k][key] for pair in evaluations)
              for key in ('mae','rmse','bias')} for k,label in enumerate(('baseline','challenger'))}}
    return verified


def inventory():
    payload={'logical_cpu':os.cpu_count(), 'optional_packages':{
        name:importlib.util.find_spec(name) is not None for name in ('numpy','sklearn','torch','cupy','numba')},
        'gpu_probe_available':bool(shutil.which('nvidia-smi'))}
    if payload['gpu_probe_available']:
        try:
            output=subprocess.run(['nvidia-smi','--query-gpu=name,compute_cap,driver_version,memory.total,memory.free',
                                   '--format=csv,noheader,nounits'],
                                  capture_output=True,text=True,timeout=3,check=True).stdout
            payload['gpu_inventory']=output[:1024].strip()
        except (OSError,subprocess.SubprocessError):
            payload['gpu_inventory']='unavailable'
    return payload
