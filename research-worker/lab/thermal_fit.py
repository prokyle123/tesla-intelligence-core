"""Checkpointable Maxwell trajectory search on independent archived days."""
from collections import defaultdict
import math
import random
import statistics

if __package__:
    from . import archive
else:
    import archive

POLICY='day-blocked-thermal-grid-1'
CANDIDATES=1024
DAY=86400
FAMILIES=('single','dual','gradient')


def partitions(item):
    rows=item['rows']
    days=sorted({int(row[0]//DAY) for row in rows})
    cut, test=len(days)//2, 3*len(days)//4
    if min(cut, test-cut, len(days)-test)<5:
        return None
    # The earlier observation must also resolve before the next partition starts.
    first, second=days[cut]*DAY, days[test]*DAY
    return ([r for r in rows if r[1]<first],
            [r for r in rows if first<=r[0] and r[1]<second],
            [r for r in rows if r[0]>=second])


def radical_inverse(index, base):
    value, scale=0., 1.
    while index:
        index, digit=divmod(index,base)
        scale/=base
        value+=scale*digit
    return value


def proposal(index, charging):
    if type(index) is not int or not 0<=index<CANDIDATES:
        raise ValueError('thermal candidate out of range')
    family=FAMILIES[min(2,index*3//CANDIDATES)]
    u,v,w,x,y=(radical_inverse(index+1,base) for base in (2,3,5,7,11))
    return (family, .01*30**u, .32+1.18*v, .15+.7*w if family!='single' else 0.,
            5*x if charging else 0., 1.2*(y-.5) if family=='gradient' else 0.)


def nodes(row, candidate):
    _, slow, fast, share, heat, gradient=candidate
    pack, ambient, power=row[2:5]
    factor=1+gradient*math.tanh((pack-ambient)/24)
    return [(math.exp(-rate*factor/4), weight, heat*power/4)
            for rate,weight in ((slow,1-share),(fast,share)) if weight>0]


def weights(row, label):
    return archive.HORIZONS[label]*4, (row[1]-row[0]-archive.HORIZONS[label]*3600)/900


def cpu_prediction(row, candidate, label):
    step, fraction=weights(row,label)
    pack, ambient=row[2:4]
    def value(decay, heat, count):
        drop=decay**count
        return ambient+(pack-ambient)*drop+heat*(1-drop)/(1-decay)
    return math.fsum(weight*((1-fraction)*value(decay,heat,step)+fraction*value(decay,heat,step+1))
                     for decay,weight,heat in nodes(row,candidate))


def day_mae(rows, predictions):
    days=defaultdict(list)
    for row,predicted in zip(rows,predictions):
        days[int(row[0]//DAY)].append(abs(row[-1]-predicted))
    return statistics.mean(map(statistics.mean,days.values()))


def batch(item, start, end, gpu, memory, runner, reference):
    train, _, _=partitions(item)
    label=item['label']
    inputs, plans=[],[]
    for index in range(start,end):
        candidate=proposal(index,item['scope']=='level1')
        pieces=[]
        for row in train:
            components=nodes(row,candidate)
            pieces.append((weights(row,label),[node[1] for node in components]))
            for decay,_,heat in components:
                inputs.append([row[2],decay,*([row[3]]*48),*([heat*4]*48)])
        plans.append((index,candidate[0],pieces))
    paths, timing=runner(inputs,gpu,memory)
    if timing.get('backend')!='CUDA' or not (0<timing.get('kernel_seconds',0)<60) or len(paths)!=len(inputs):
        raise RuntimeError('invalid CUDA optimization response')
    sample=min(16,len(inputs))
    gap=max(abs(a-b) for expected,observed in zip(reference(inputs[:sample]),paths[:sample])
            for a,b in zip(expected,observed))
    best={}
    path_iterator=iter(paths)
    for index,family,pieces in plans:
        predicted=[]
        for (step,fraction),shares in pieces:
            components=[next(path_iterator) for _ in shares]
            endpoint=math.fsum(share*((1-fraction)*path[step-1]+fraction*path[step])
                               for share,path in zip(shares,components))
            predicted.append(endpoint)
        score=day_mae(train,predicted)
        if not math.isfinite(score):
            raise ValueError('nonfinite CUDA loss')
        best[family]=min(best.get(family,(math.inf,index)),(score,index))
    if not math.isfinite(gap) or gap>1e-9:
        raise ValueError('CUDA and CPU trajectories disagree')
    return {'best':best,'execution':{**timing,'max_cpu_disagreement_f':gap}},len(inputs)


def report(item, finalists):
    train, calibration, test=partitions(item)
    label, charging=item['label'],item['scope']=='level1'
    candidates={'persistence':lambda row:row[2]}
    bias=statistics.median(row[-1]-row[2] for row in train)
    candidates['bias_correction']=lambda row:row[2]+bias
    physical=archive.fit(train,charging)
    candidates['archive_physical_residual']=lambda row:(
        archive.predict(row,physical['rate'],physical['heat'])+physical['residual'])
    for family,index in finalists.items():
        candidate=proposal(index,charging)
        if candidate[0]!=family:
            raise ValueError('thermal candidate family mismatch')
        candidates[family]=lambda row, params=candidate:cpu_prediction(row,params,label)
    metrics={}
    for key, predict in candidates.items():
        errors=sorted(abs(row[-1]-predict(row)) for row in calibration)
        rank=math.ceil(.9*(len(errors)+1))
        width=errors[rank-1] if rank<=len(errors) else None
        outcomes=[abs(row[-1]-predict(row)) for row in test]
        metrics[key]={'train_mae_f':day_mae(train,map(predict,train)),
                      'calibration_mae_f':day_mae(calibration,map(predict,calibration)),
                      'evaluation_mae_f':day_mae(test,map(predict,test)),
                      'nominal_coverage':.9,'width_f':width,
                      'evaluation_coverage':statistics.mean(e<=width for e in outcomes) if width is not None else None}
    selected=min(metrics,key=lambda name:(metrics[name]['calibration_mae_f'],name))
    days=defaultdict(list)
    for row in test:
        days[int(row[0]//DAY)].append(abs(row[-1]-candidates[selected](row))-abs(row[-1]-row[2]))
    interval=None
    if len(days)>=7:
        rng=random.Random(20261202)
        paired=[statistics.mean(days[day]) for day in sorted(days)]
        draws=sorted(statistics.mean(rng.choices(paired,k=len(paired))) for _ in range(1024))
        interval=[draws[25],draws[998]]
    return {'policy':POLICY,'selected_on_calibration':selected,'finalists':finalists,
            'partitions':[len(train),len(calibration),len(test)],'metrics':metrics,
            'paired_day_bootstrap_95pct_delta_vs_persistence_f':interval,
            'decision':'SHADOW_ONLY','evidence':'retrospective day-separated archive, previously inspected dates',
            'finding':'Compare single-node, coupled-response and initial-gradient models with simple baselines'}
