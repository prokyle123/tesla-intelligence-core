"""Bounded native jackknife research on the enrolled Level 1 development archive."""
import hashlib
import json
import os
from pathlib import Path
import time

import numpy as np

from native_driver import Workspace
from native_search import cpu_objective, make_data, partition, replay
import native_profiles as profiles

POLICY = 'native-level1-day-jackknife-v1'
KIND = 'native_jackknife'
# Each rung adds distinct candidates. The reference validation covered all sizes
# through 262,144; the next two rungs map weakly identified parameter ranges.
RUNGS = (8192, 32768, 65536, 131072, 262144, 524288, 1048576)
TOTAL = sum(RUNGS)
SHAPE = 1 << 22
MULTIPLIERS = np.asarray([2508793, 1919875, 3336981, 1190407], dtype=np.uint64)
LOW = np.asarray([.008, 0., .32, .03])
WIDTH = np.asarray([.292, 4., 1.18, .64])
STATE = Path('/var/lib/ghost-research-lab')
ARCHIVE_NAME = 'native-development.json'
CANDIDATE_WIDTH = 12


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True, allow_nan=False)


def load(state):
    source = state / ARCHIVE_NAME
    if not source.is_file() or source.stat().st_size > 900_000:
        return None
    raw = source.read_bytes()
    item = json.loads(raw)
    if item.get('policy') != 'eki-trajectory-development-v1':
        return None
    fit, calibration, evaluation = partition(item['visits'])
    return hashlib.sha256(raw).hexdigest(), fit, calibration, evaluation


def utc_day(visit):
    return int(visit['rows'][0][0] // 86400)


def plan(db, now, state=STATE):
    # Do not expand a repeat generation unless Pi has supplied a different
    # sealed archive. Persist a single version and never replenish its folds.
    evidence = load(state)
    if evidence is None:
        return
    dataset, fit, _, _ = evidence

    # Do not supersede an unfinished native campaign.
    if db.execute(
        "SELECT 1 FROM jobs WHERE kind=? AND state IN ('queued','running') LIMIT 1",
        (KIND,)
    ).fetchone():
        return
    if not db.execute("SELECT 1 FROM discovery_datasets WHERE id=?", (dataset,)).fetchone():
        return
    days = sorted({utc_day(v) for v in fit})
    if not 7 <= len(days) <= 10:
        raise ValueError('Native sensitivity campaign requires 7 to 10 fit days')
    if db.execute("SELECT 1 FROM jobs WHERE kind=? AND dataset=? LIMIT 1",(KIND,dataset)).fetchone():
        profiles.plan(db,KIND,dataset,now,days)
        return
    for day in days:
        for family in ('single','dual'):
            config = {'policy':POLICY, 'family':family, 'withheld_day':day, 'rungs':RUNGS}
            key = hashlib.sha256(encode([dataset, config]).encode()).hexdigest()
            db.execute("""INSERT OR IGNORE INTO jobs(id,kind,scope,objective,priority,dataset,config,created,total)
                VALUES(?,?,'level1',?,125,?,?,?,?)""",
                (key,KIND,'Native CUDA · '+family+' thermal jackknife',dataset,encode(config),now,TOTAL))


def parameters(offset, count):
    """Deterministic lattice, one vectorized integer pass per checkpoint."""
    if offset < 0 or count < 1 or offset+count > SHAPE:
        raise ValueError('Invalid lattice range')
    index=(np.arange(offset,offset+count,dtype=np.uint64)+1)[:,None]
    u=((index*MULTIPLIERS) & (SHAPE-1)).astype(np.float64)/SHAPE
    return LOW+u*WIDTH


def boundary(offset):
    end=0
    for n in RUNGS:
        end+=n
        if end>offset:
            return end
    return TOTAL


def aggregate(previous, rows):
    return sorted([*previous, *rows], key=lambda entry:(entry[0],entry[2]))[:CANDIDATE_WIDTH]


def elite_indices(losses):
    count=min(CANDIDATE_WIDTH,len(losses))
    cutoff=np.partition(losses,count-1)[count-1]
    lower=np.flatnonzero(losses<cutoff)
    tied=np.flatnonzero(losses==cutoff)[:count-len(lower)]
    indices=np.concatenate((lower,tied))
    return indices[np.lexsort((indices,losses[indices]))]


def open_workspace(ptx,data,capacity):
    while True:
        try:
            return Workspace(ptx,data,capacity)
        except RuntimeError as error:
            # CUDA_ERROR_OUT_OF_MEMORY. The adapter closes partial allocations.
            if capacity<=8192 or not str(error).endswith(' returned 2'):
                raise
            capacity=max(8192,capacity//2)


class Worker:
    """Used only inside the lab's existing CUDA admission and inference lease."""
    def __init__(self, state=STATE):
        self.state=state
        self.workspace=None
        self.job_id=None
        self.thermal_data=None
        self.calibration=None
        self.evaluation=None
        self.fit_days=0
        self.tuning=8192
        self.learned_width={}
        self.ptx=None

    def close(self):
        if self.workspace:
            self.workspace.close()
            self.workspace=None
        self.job_id=None

    def prepare(self, job, cfg, budget_mib):
        if self.workspace and self.job_id==job['id'] and self.workspace.bytes<=budget_mib*1048576:
            return False
        self.close()
        evidence=load(self.state)
        if evidence is None:
            raise ValueError("Native sealed archive unavailable")
        fingerprint,fit,calibration,evaluation=evidence
        if fingerprint!=job['dataset'] or cfg.get('policy') not in (POLICY,profiles.POLICY):
            raise ValueError('Native sealed archive or policy changed')
        selected=[v for v in fit if utc_day(v)!=cfg.get('withheld_day')]
        if len({utc_day(v) for v in selected})<6:
            raise ValueError('Native fold beneath its independent fit day count')
        data=profiles.matrix(selected,cfg,make_data) if cfg['policy']==profiles.POLICY else make_data(selected)
        headroom=max(0,int(budget_mib*1048576)-data.nbytes)
        capacity=min(262144,headroom//(2*(4+2)*8))
        if capacity<8192:
            raise RuntimeError('Native workspace below the admitted buffer budget')
        if self.ptx is None:
            self.ptx=Path(__file__).with_name('native-sm52.ptx').read_bytes().rstrip(b'\0')+b'\0'
        self.workspace=open_workspace(self.ptx,data,capacity)
        if 'TITAN X' not in self.workspace.device.upper():
            self.close()
            raise RuntimeError('Native research requires the admitted TITAN X')
        self.job_id=job['id']
        self.thermal_data=data
        self.calibration=calibration
        self.evaluation=evaluation
        days=sorted({utc_day(v) for v in selected})
        self.fit_days=len(profiles.day_counts(cfg,days)) if cfg.get('stage')=='bootstrap' else len(days)
        self.tuning=min(self.workspace.capacity,self.learned_width.get((cfg['family'],len(data)),8192))
        return True

    def batch(self,db,job,budget_mib,guard):
        cfg=json.loads(job['config'])
        dual=cfg['family']=='dual'
        overall=time.perf_counter()
        guard()
        cold=self.prepare(job,cfg,budget_mib)
        offset=job['done']
        adaptive=cfg['policy']==profiles.POLICY
        prepare_start=time.perf_counter()
        cap=(job['total'] if adaptive else min(boundary(offset),job['total']))-offset
        width=min(cap,self.tuning,self.workspace.capacity)
        def candidates(start,count):
            return profiles.parameters(cfg,start,count) if adaptive else parameters(start,count)
        chunks=[candidates(offset,width)]
        if cap>width:
            chunks.append(candidates(offset+width,min(width,cap-width)))
        preparation_s=time.perf_counter()-prepare_start
        guard()
        outputs,timing=self.workspace.evaluate(chunks,dual)
        summary=[]
        position=offset
        max_error=0.
        reference_start=time.perf_counter()
        previous=db.execute('SELECT data FROM batches WHERE job=? ORDER BY offset DESC LIMIT 1',
                            (job['id'],)).fetchone()
        checkpoint=json.loads(previous[0]) if previous else {}
        bins=checkpoint.get('profile_minima',{})
        for block,result in zip(chunks,outputs):
            if not np.isfinite(result).all():
                raise RuntimeError('Native objective contains a non-finite value')
            # Select the cutoff in linear time, then order only the elite and
            # resolve boundary ties by the deterministic candidate index.
            order=elite_indices(result[:,1])
            for i in {0,len(block)//2,len(block)-1,int(order[0])}:
                expected=cpu_objective(self.thermal_data,block[i],dual)
                max_error=max(max_error,float(np.max(np.abs(expected-result[i]))))
            summary.extend((float(result[i,1]),float(result[i,0]),position+int(i),block[i].tolist()) for i in order)
            if adaptive and cfg['stage']=='profile':
                bins=profiles.profile_minima(cfg,position,result,block,bins)
            position+=len(block)
        if max_error>1e-8:
            raise ValueError('Native objective failed independent CPU parity')
        reference_s=time.perf_counter()-reference_start
        if timing['wall_s']<.075:
            self.tuning=min(self.workspace.capacity,self.tuning*2)
        elif timing['wall_s']>.30:
            self.tuning=max(4096,self.tuning//2)
        if len(chunks)==2 and len(chunks[0])==len(chunks[1]):
            self.learned_width[(cfg['family'],len(self.thermal_data))]=self.tuning
        best=aggregate(checkpoint.get('best',[]),summary)
        wall=max(1e-9,time.perf_counter()-overall)
        data={'best':best,'evaluation_count':position-offset,'state_updates':
              (position-offset)*len(self.thermal_data)*(2 if dual else 1),
              'execution':{'backend':'CUDA','device':self.workspace.device,'kernel_seconds':timing['kernel_s'],
                'upload_seconds':timing['upload_s'],'download_seconds':timing['download_s'],
                'cuda_wall_seconds':timing['wall_s'],'reference_seconds':reference_s,
                'setup_seconds':self.workspace.startup_s if cold else 0.,
                'allocated_bytes':self.workspace.bytes,'resident_bytes':self.thermal_data.nbytes,
                'context_reused':not cold,'streams':len(chunks),'largest_launch':max(map(len,chunks)),
                'next_chunk':self.tuning,'max_cpu_disagreement_f':max_error,'candidate_preparation_seconds':preparation_s,
                'dispatch_submission_seconds':timing.get('submission_s',0.),
                'host_wait_seconds':timing.get('host_wait_s',0.),
                'theoretical_occupancy':getattr(self.workspace,'occupancy',None),
                'rate':(position-offset)/wall}}
        if bins:
            data['profile_minima']=bins
        result=None
        if position==job['total']:
            winner=best[0]
            result={'decision':'DEVELOPMENT_ONLY','finding':job['objective'],
                    'family':cfg['family'],'withheld_day':cfg.get('withheld_day'),
                    'fit_days':self.fit_days,'objective_f':winner[0],'training_mae_f':winner[1],
                    'parameters':winner[3],'elite_parameter_spread':np.ptp(np.asarray([x[3] for x in best]),axis=0).tolist(),
                    'development':replay(self.calibration,self.evaluation,winner[3],dual)}
            if adaptive:
                result['stage']=cfg['stage']
                result['evaluations']=position
                result['winner_index']=winner[2]
                if bins:
                    result.update(profile=profiles.profile_stats(bins,cfg['axis']),profile_minima=bins)
        return position,data,result


def snapshot(db, now):
    campaigns=[]
    resamples={}
    sums=dict(evaluations=0, state_updates=0,kernel_seconds=0.,wall_seconds=0.,cuda_wall_seconds=0.,
              upload_seconds=0.,download_seconds=0.,reference_seconds=0.,setup_seconds=0.,
              candidate_preparation_seconds=0.,dispatch_submission_seconds=0.,host_wait_seconds=0.,
              reused=0,checkpoints=0,largest_launch=0,max_cpu_disagreement_f=0.)
    for row in db.execute('SELECT id,dataset,objective,config,state,total,done,started,finished,backend,result,error FROM jobs WHERE kind=? ORDER BY created,id',(KIND,)):
        item=dict(row)
        item['config']=json.loads(item['config'])
        item['result']=json.loads(item['result']) if item['result'] else None
        if item['result'] and item['result'].get('stage')=='bootstrap':
            group=(item['dataset'],item['config']['family'])
            resamples.setdefault(group,[]).append(item['result']['parameters'])
        item['latest']=None
        item['convergence']=[]
        for record in db.execute('SELECT offset,paths,at,seconds,data FROM batches WHERE job=? ORDER BY offset',(row['id'],)):
            data=json.loads(record['data'])
            e=data['execution']
            sums['checkpoints']+=1
            sums['evaluations']+=record['paths']
            sums['state_updates']+=data['state_updates']
            sums['wall_seconds']+=record['seconds']
            for name in ('kernel_seconds','cuda_wall_seconds','upload_seconds','download_seconds','reference_seconds','setup_seconds'):
                sums[name]+=e[name]
            for name in ('candidate_preparation_seconds','dispatch_submission_seconds','host_wait_seconds'):
                sums[name]+=e.get(name,0.)
            sums['reused']+=int(e['context_reused'])
            sums['largest_launch']=max(sums['largest_launch'],e['largest_launch'])
            sums['max_cpu_disagreement_f']=max(sums['max_cpu_disagreement_f'],e['max_cpu_disagreement_f'])
            item['latest']={'at':record['at'],'evaluations':record['paths'],'best_f':data['best'][0][0],**e}
            position=record['offset']+record['paths']
            if position==item['total'] or (item['config']['policy']==POLICY and position==boundary(position-1)):
                item['convergence'].append({'at':position,'best_f':data['best'][0][0]})
        campaigns.append(item)
    bootstrap=[]
    for (dataset,family),results in resamples.items():
        points=np.asarray(results)[:,:2 if family=='single' else 4]
        row={'dataset':dataset,'family':family,'resamples':len(points),
             'empirical_parameter_quantiles':np.quantile(points,[.05,.5,.95],axis=0).tolist()}
        if len(points)>1:
            row['parameter_covariance']=np.cov(points,rowvar=False).tolist()
        bootstrap.append(row)
    return {'protocol':1,'policy':POLICY,'at':now,'rungs':RUNGS,'totals':sums,'campaigns':campaigns[-20:],
            'exploratory_day_bootstrap':bootstrap}
