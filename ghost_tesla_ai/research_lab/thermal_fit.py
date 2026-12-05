"""Checkpointable Maxwell trajectory search on independent archived days."""
from collections import defaultdict
import math
import random
import statistics

if __package__:
    from . import archive
else:
    import archive

POLICY='day-blocked-fixed-horizon-thermal-grid-2'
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


def cpu_prediction(row, candidate, label):
    steps=archive.HORIZONS[label]*4
    pack,ambient=row[2:4]
    def value(decay,heat):
        drop=decay**steps
        return ambient+(pack-ambient)*drop+heat*(1-drop)/(1-decay)
    return math.fsum(weight*value(decay,heat) for decay,weight,heat in nodes(row,candidate))


def day_mae(rows, predictions):
    days=defaultdict(list)
    for row,predicted in zip(rows,predictions):
        days[int(row[0]//DAY)].append(abs(row[-1]-predicted))
    return statistics.mean(map(statistics.mean,days.values()))


def batch(item, start, end, gpu, memory, runner, reference):
    train, _, _=partitions(item)
    index_at_horizon=archive.HORIZONS[item['label']]*4-1
    endpoints=getattr(runner,'endpoints',None)
    steps=index_at_horizon+1
    inputs, plans=[],[]
    for index in range(start,end):
        candidate=proposal(index,item['scope']=='level1')
        pieces=[]
        for row in train:
            components=nodes(row,candidate)
            pieces.append([node[1] for node in components])
            for decay,_,heat in components:
                if endpoints is None:
                    inputs.append([row[2],decay,*([row[3]]*48),*([heat*4]*48)])
                else:
                    inputs.append([row[2],decay,row[3],heat*4,steps])
        plans.append((index,candidate[0],pieces))
    paths, timing=(runner if endpoints is None else endpoints)(inputs,gpu,memory)
    if timing.get('backend')!='CUDA' or not (0<timing.get('kernel_seconds',0)<60) or len(paths)!=len(inputs):
        raise RuntimeError('invalid CUDA optimization response')
    sample=min(16,len(inputs))
    if endpoints is None:
        gap=max(abs(a-b) for expected,observed in zip(reference(inputs[:sample]),paths[:sample])
                for a,b in zip(expected,observed))
    else:
        companion=[[initial,decay,*([ambient]*48),*([power]*48)]
                   for initial,decay,ambient,power,_ in inputs[:sample]]
        gap=max(abs(expected[index_at_horizon]-observed[0])
                for expected,observed in zip(reference(companion),paths[:sample]))
    rows_by_day=defaultdict(list)
    for offset,row in enumerate(train):
        rows_by_day[int(row[0]//DAY)].append(offset)
    day_members=tuple(rows_by_day.values())
    actual=[row[-1] for row in train]
    best={}
    output_index=index_at_horizon if endpoints is None else 0
    path_iterator=iter(paths)
    for index,family,pieces in plans:
        predicted=[]
        for shares in pieces:
            components=[next(path_iterator) for _ in shares]
            endpoint=math.fsum(share*path[output_index]
                               for share,path in zip(shares,components))
            predicted.append(endpoint)
        score=math.fsum(
            math.fsum(abs(actual[i]-predicted[i]) for i in members)/len(members)
            for members in day_members
        )/len(day_members)
        if not math.isfinite(score):
            raise ValueError('nonfinite CUDA loss')
        best[family]=min(best.get(family,(math.inf,index)),(score,index))
    if not math.isfinite(gap) or gap>1e-9:
        raise ValueError('CUDA and CPU trajectories disagree')
    return {'best':best,'execution':{**timing,'max_cpu_disagreement_f':gap}},len(inputs)


def analytical_batch(item, start, end, guard=None):
    """Evaluate the same constant-forcing grid without acquiring a CUDA lease."""
    train, _, _=partitions(item)
    members=defaultdict(list)
    for offset,row in enumerate(train):
        members[int(row[0]//DAY)].append(offset)
    best={}
    for index in range(start,end):
        if guard and index%32==0:
            guard()
        params=proposal(index,item['scope']=='level1')
        predictions=[cpu_prediction(row,params,item['label']) for row in train]
        score=math.fsum(
            math.fsum(abs(train[i][-1]-predictions[i]) for i in group)/len(group)
            for group in members.values()
        )/len(members)
        if not math.isfinite(score):
            raise ValueError('nonfinite analytical loss')
        best[params[0]]=min(best.get(params[0],(math.inf,index)),(score,index))
    return best


def report(item, finalists):
    train, calibration, test=partitions(item)
    label, charging=item['label'],item['scope']=='level1'
    candidates={'persistence':lambda row:row[2]}
    bias=statistics.median(row[-1]-row[2] for row in train)
    candidates['bias_correction']=lambda row:row[2]+bias
    horizon=archive.HORIZONS[label]
    physical=archive.fit(train,charging,horizon=horizon)
    candidates['archive_physical_residual']=lambda row:(
        archive.predict(row,physical['rate'],physical['heat'],horizon=horizon)+physical['residual'])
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
