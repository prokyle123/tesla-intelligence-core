"""Development search, conditional profiles and day-block sensitivity."""
import hashlib
import json
import random
from collections import Counter

import numpy as np

POLICY = 'native-conditional-profiles-v1'
BASE_BUDGET = 1 << 17
PROFILE_BUDGET = 1 << 17
LOCAL_BUDGET = 1 << 16
BINS = 32
SHAPE = 1 << 22
LOW = np.array([.008,0.,.32,.03])
WIDTH = np.array([.292,4.,1.18,.64])
MULTIPLIERS = np.array([2508793,1919875,3336981,1190407],dtype=np.int64)
NAMES = ('slow_rate','heat','fast_rate','mix')
PROFILE_DELTA = .05
LOCAL_DELTA = .005


def identity(dataset, config):
    return hashlib.sha256(json.dumps([dataset,config],sort_keys=True,separators=(',',':'),
                                     allow_nan=False).encode()).hexdigest()


def parameters(config, offset, count):
    if offset<0 or count<1 or offset+count>config['budget']:
        raise ValueError('Candidate range outside sealed search budget')
    indices = np.arange(offset+1,offset+count+1,dtype=np.int64)[:,None]
    shift = int(config.get('sequence_shift',0))
    lattice = (((indices+shift)*MULTIPLIERS) & (SHAPE-1)).astype(np.float64)/SHAPE
    axis = config.get('axis')
    if axis is not None:
        lattice[:,axis] = ((indices[:,0]-1)%BINS+.5)/BINS
    if config['stage']=='local':
        middle = (np.array(config['center'])-LOW)/WIDTH
        radius = config['radius']
        lower = np.maximum(0,middle-radius)
        upper = np.minimum(1,middle+radius)
        lattice = lower+lattice*(upper-lower)
    generated = LOW+lattice*WIDTH
    if config['family']=='single':
        # These coordinates do not enter the single-node objective.
        generated[:,2:] = LOW[2:]
    return generated


def profile_minima(config, offset, outputs, block, previous):
    result = dict(previous)
    for bin_number in range(BINS):
        start = (bin_number-offset)%BINS
        if start>=len(block):
            continue
        i = start+BINS*int(np.argmin(outputs[start::BINS,1]))
        row = [float(outputs[i,1]),float(outputs[i,0]),offset+i,block[i].tolist()]
        key = str(bin_number)
        if key not in result or (row[0],row[2])<(result[key][0],result[key][2]):
            result[key]=row
    return result


def profile_stats(profile, axis):
    losses = [profile[str(i)][0] for i in range(BINS)]
    best = min(losses)
    accepted = [i for i,loss in enumerate(losses) if loss<=best+PROFILE_DELTA]
    return {'parameter':NAMES[axis],'grid_bins':BINS,'objective_tolerance_f':PROFILE_DELTA,
            'near_optimal_bins':len(accepted),'near_optimal_fraction':len(accepted)/BINS,
            'near_optimal_bounds':[float(LOW[axis]+WIDTH[axis]*(min(accepted)+.5)/BINS),
                                   float(LOW[axis]+WIDTH[axis]*(max(accepted)+.5)/BINS)]}


def weighted_days(data, visit_days, multiplicity):
    """Resample intact UTC days while preserving all sequential trajectory resets."""
    weights = np.asarray([multiplicity.get(int(day),0) for day in visit_days])
    selected=weights>0
    sampled=np.ascontiguousarray(data[selected])
    sampled[:,4] *= weights[selected]
    sampled[:,4] /= sampled[:,4].sum()
    return sampled


def day_counts(config, days):
    generator = random.Random(config['resample'])
    return dict(Counter(days[int(generator.random()*len(days))] for _ in days))


def matrix(fit, config, make_data):
    data = make_data(fit)
    if config['stage']!='bootstrap':
        return data
    labels = [int(v['rows'][0][0]//86400) for v in fit for _ in v['rows'][1:]]
    return weighted_days(data,labels,day_counts(config,sorted(set(labels))))


def plan(db, kind, dataset, now, days):
    """Run one depth stage at a time and leave the established queue untouched."""
    for family, axes in (('single',2),('dual',4)):
        def config(stage, budget, **settings):
            return {'policy':POLICY,'family':family,'stage':stage,'budget':budget,**settings}

        def lookup(spec):
            return db.execute('SELECT state,result FROM jobs WHERE id=?',(identity(dataset,spec),)).fetchone()

        def submit(spec):
            db.execute("""INSERT OR IGNORE INTO jobs(id,kind,scope,objective,priority,dataset,config,created,total)
                VALUES(?,?,'level1',?,126,?,?,?,?)""",
                (identity(dataset,spec),kind,'Native CUDA '+family+' '+spec['stage'],dataset,
                 json.dumps(spec,sort_keys=True,separators=(',',':')),now,spec['budget']))

        global_spec = config('global',BASE_BUDGET,sequence_shift=1<<21)
        initial = lookup(global_spec)
        if initial is None:
            submit(global_spec)
            return
        if initial[0]!='completed':
            continue
        seed = json.loads(initial[1])
        center = seed['parameters']
        anchor = seed['objective_f']
        for rung,radius in enumerate((.18,.055,.018)):
            local = config('local',LOCAL_BUDGET,center=center,parent_objective=anchor,
                           radius=radius,sequence_shift=(rung+3)<<17)
            found = lookup(local)
            if found is None:
                submit(local)
                return
            if found[0]!='completed':
                if found[0] in ('queued','running'):
                    return
                break
            local_result=json.loads(found[1])
            gain=anchor-local_result['objective_f']
            if gain<LOCAL_DELTA:
                break
            center,anchor=local_result['parameters'],local_result['objective_f']
        profiles = [config('profile',PROFILE_BUDGET,axis=i,sequence_shift=(i+8)<<17) for i in range(axes)]
        reports = []
        for spec in profiles:
            row=lookup(spec)
            if row is None:
                submit(spec)
                return
            if row[0] in ('queued','running'):
                return
            if row[0]=='completed':
                reports.append(json.loads(row[1]))
        if not any(r['profile']['near_optimal_fraction']>=.25 for r in reports):
            continue
        # A pilot of independent resamples measures day sensitivity. Refit
        # nuisance parameters on each sample over the same physical bounds.
        seen = set()
        samples = []
        for idx in range(32):
            boot = config('bootstrap',LOCAL_BUDGET,resample=1813+idx,
                          sequence_shift=(idx+16)<<17)
            signature = tuple(sorted(day_counts(boot,days).items()))
            if signature in seen or len(signature)<4:
                continue
            seen.add(signature)
            row=lookup(boot)
            if row is None:
                submit(boot)
                return
            if row[0] in ('queued','running'):
                return
            if row[0]!='completed':
                continue
            samples.append(json.loads(row[1])['parameters'][:axes])
            if len(samples)==12:
                break
            if len(samples)>=8:
                earlier = np.ptp(np.array(samples[:-2]),axis=0)/WIDTH[:axes]
                now_spread = np.ptp(np.array(samples),axis=0)/WIDTH[:axes]
                if np.max(now_spread-earlier)<.02:
                    break
