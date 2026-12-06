"""Bounded thermal parameter and identifiability study using a sealed Pi development archive."""
import argparse
from contextlib import closing, contextmanager, nullcontext
from collections import Counter
from pathlib import Path
import hashlib
import json
import math
import queue
import statistics
import sqlite3
import sys
import subprocess
import threading
import time

import numpy as np

from native_driver import Workspace, build_ptx

DAY=86400
LADDER=(8192,32768,65536,131072,262144)
MAX_CHUNK=131072
THERMAL_LIMIT_C=68


def partition(visits):
    days=sorted({int(visit['rows'][0][0]//DAY) for visit in visits})
    hold=max(3,len(days)//4)
    if len(days)<hold+15:
        raise ValueError('Need six fit days, nine calibration days and three internal evaluation days')
    test_cut=days[-hold]*DAY
    earlier_days=days[:-hold]
    cal_cut=earlier_days[-9]*DAY
    fit=[v for v in visits if v['rows'][-1][0]<cal_cut]
    cal=[v for v in visits if v['rows'][0][0]>=cal_cut and v['rows'][-1][0]<test_cut]
    test=[v for v in visits if v['rows'][0][0]>=test_cut]
    if any(len(utc_days(g))<minimum for g,minimum in zip((fit,cal,test),(6,9,3))):
        raise ValueError('Chronological partition missing qualified days')
    return fit,cal,test


def utc_days(visits):
    return {int(v['rows'][0][0]//DAY) for v in visits}


def make_data(visits):
    days=Counter(int(v['rows'][0][0]//DAY) for v in visits)
    packed=[]
    for visit in visits:
        rows=visit['rows']
        if len(rows)<2:
            raise ValueError('Thermal visit has no measured steps')
        day=int(rows[0][0]//DAY)
        weight=1/(len(days)*days[day]*(len(rows)-1))
        for i,(previous,current) in enumerate(zip(rows,rows[1:])):
            dt=(current[0]-previous[0])/3600
            if not 0<dt<=1/12:
                raise ValueError('Instrument time delta outside native step bounds')
            packed.append([dt,previous[2],previous[3],current[1],weight,rows[0][1],int(i==0)])
    matrix=np.ascontiguousarray(packed,dtype=np.float64)
    if not np.isfinite(matrix).all() or abs(matrix[:,4].sum()-1)>1e-10:
        raise ValueError('Invalid day-weighted archive matrix')
    return matrix


def candidates(offset, count):
    """Fixed, non-repeating Halton coverage with four physically bounded parameters."""
    draws=np.arange(offset+1,offset+count+1,dtype=np.int64)
    values=np.zeros((count,4),np.float64)
    for i,base in enumerate((2,3,5,7)):
        digit=draws.copy()
        place=1/base
        while np.any(digit):
            values[:,i]+=(digit%base)*place
            digit//=base
            place/=base
    return values*np.asarray((.292,4.,1.18,.64))+np.asarray((.008,0.,.32,.03))


def cpu_objective(dataset, params, dual):
    """Independent libm reference; it does not reuse the CUDA polynomial."""
    rate,heat,fast,mix=params
    slow=quick=total=robust=0.
    for dt,ambient,power,actual,weight,initial,reset in dataset:
        if reset:
            slow=quick=initial
        slow+=-math.expm1(-rate*dt)*(ambient+heat/rate*power-slow)
        prediction=slow
        if dual:
            quick+=-math.expm1(-fast*dt)*(ambient+heat/fast*power-quick)
            prediction=slow+(quick-slow)*mix
        off=abs(actual-prediction)
        total+=weight*off
        robust+=weight*(off**2/4 if off<=2 else off-1)
    return np.asarray([total,robust])


def forecast(visit, params, hours, dual):
    """Freeze the issue snapshot; only the label lookup can touch future rows."""
    point=next(row for row in visit['rows'] if row[0]==visit['issue'])
    target=next(row for row in visit['rows'] if row[0]>=point[0]+hours*3600)
    rate,heat,fast,mix=params
    def predict(r):
        z=math.exp(-r*hours)
        return point[1]*z+(point[2]+heat*point[3]/r)*(1-z)
    model=predict(rate)
    if dual:
        model+=mix*(predict(fast)-model)
    return target[1]-model,target[1]-point[1]


def metrics(errors):
    return {'mae_f':statistics.mean(map(abs,errors)), 'rmse_f':math.sqrt(statistics.mean(e*e for e in errors)),
            'bias_actual_minus_prediction_f':statistics.mean(errors),
            'median_absolute_error_f':statistics.median(map(abs,errors)),
            'max_absolute_error_f':max(map(abs,errors))}


def replay(cal,test,winner,dual):
    result={}
    for horizon in (1,3,6):
        radii={}
        for visit in cal:
            day=int(visit['rows'][0][0]//DAY)
            error=abs(forecast(visit,winner,horizon,dual)[0])
            radii[day]=max(error,radii.get(day,0.))
        rank=math.ceil((len(radii)+1)*.9)
        radius=sorted(radii.values())[rank-1] if rank<=len(radii) else None
        compared=[forecast(visit,winner,horizon,dual) for visit in test]
        errors=[row[0] for row in compared]
        result[str(horizon)]={'candidate':metrics(errors),'persistence':metrics([row[1] for row in compared]),
            'development_visits':len(test),'development_days':len(utc_days(test)),
            'calibration_days':len(radii),'interval_radius_f':radius,
            'observed_interval_coverage':statistics.mean(abs(e)<=radius for e in errors) if radius is not None else None}
    return result


class Samples:
    """Collect observed device measurements locally at a nominal 200 ms cadence."""
    FIELDS=('utilization.gpu','memory.used','memory.free','power.draw','temperature.gpu','clocks.sm')
    def __init__(self):
        self.records=[]
        self.inbox=queue.Queue(maxsize=900)
        self.process=None

    def __enter__(self):
        self.process=subprocess.Popen(['nvidia-smi','-i','0','--query-gpu='+','.join(self.FIELDS),
            '--format=csv,noheader,nounits','-lms','200'],stdout=subprocess.PIPE,text=True,
            stderr=subprocess.DEVNULL,bufsize=1)
        def read():
            for line in self.process.stdout:
                try:
                    values=[float(x) for x in line.split(',')]
                    if len(values)==len(self.FIELDS):
                        self.inbox.put_nowait({'at':time.time(),**dict(zip(self.FIELDS,values))})
                except (ValueError,queue.Full):
                    continue
        self.thread=threading.Thread(target=read,daemon=True)
        self.thread.start()
        return self

    def collect(self):
        while not self.inbox.empty():
            self.records.append(self.inbox.get_nowait())
        return self.records[-1] if self.records else None

    def __exit__(self,*_):
        self.process.terminate()
        self.process.wait(timeout=4)
        self.thread.join(timeout=2)
        self.collect()


def check_resource(sample, thermal_limit):
    if not sample:
        raise RuntimeError('GPU hardware sample unavailable')
    if sample['temperature.gpu']>=thermal_limit or sample['memory.free']<1024:
        raise RuntimeError('GPU thermal or memory ceiling reached')


def tune(workspace,data,samples,dual,deadline,checkpoint,thermal_limit,resume=None,admit=nullcontext):
    resume=resume or {}
    stages=list(resume.get('stages',[]))
    start_index=resume.get('candidates',0)
    retained=start_index
    chunk=stages[-1]['next_chunk'] if stages else 8192
    best=(resume['training_robust_objective_f'],resume['parameters'],resume['training_mae_f']) if retained else None
    initial_index=start_index
    parameters=[]
    objective=[]
    offset=0
    for rung,count in enumerate(LADDER):
        offset+=count
        if start_index>=offset:
            continue
        telemetry=samples.collect()
        if not telemetry or telemetry['temperature.gpu']>=thermal_limit or time.monotonic()>deadline:
            break
        partial=stages.pop() if len(stages)>rung else None
        current=[]
        end=offset
        totals=Counter(partial['timing'] if partial else {})
        timing_start=time.perf_counter()
        while start_index<end:
            sample=samples.collect()
            if not sample or sample['temperature.gpu']>=thermal_limit or sample['memory.free']<1024 or time.monotonic()>deadline:
                break
            width=min(chunk,end-start_index)
            blocks=[candidates(start_index,width)]
            if end-start_index>width:
                blocks.append(candidates(start_index+width,min(chunk,end-start_index-width)))
            try:
                with admit():
                    outputs,timing=workspace.evaluate(blocks,dual)
            except BlockingIOError:
                time.sleep(.3)
                continue
            totals.update(timing)
            for block,output in zip(blocks,outputs):
                if not np.isfinite(output).all():
                    raise RuntimeError('Non-finite CUDA objective')
                arg=int(np.argmin(output[:,1]))
                indices=sorted({0,len(block)//2,len(block)-1,arg})
                check=max(float(np.abs(cpu_objective(data,block[i],dual)-output[i]).max()) for i in indices)
                if check>=1e-8:
                    raise RuntimeError(f'Maxwell-targeted objective differs from CPU by {check:g}')
                if best is None or output[arg,1]<best[0]:
                    best=(float(output[arg,1]),block[arg].tolist(),float(output[arg,0]))
                current.append({'n':len(block),'max_error':check})
                parameters.append(block);objective.append(output)
            start_index+=sum(map(len,blocks))
            if timing['wall_s']<.11:
                chunk=min(workspace.capacity,chunk*2)
            elif timing['wall_s']>.35:
                chunk=max(4096,chunk//2)
        completed=sum(x['n'] for x in current)
        if completed:
            elapsed=time.perf_counter()-timing_start+(partial['stage_wall_s'] if partial else 0.)
            evaluated=completed+(partial['evaluated'] if partial else 0)
            stages.append({'requested':count,'evaluated':evaluated,'state_updates':evaluated*len(data)*(2 if dual else 1),
                'stage_wall_s':elapsed,'timing':dict(totals),'next_chunk':chunk,
                'candidate_per_second':evaluated/elapsed,'best_robust_so_far':best[0],
                'max_cpu_objective_difference_f':max(max(x['max_error'] for x in current),
                    partial['max_cpu_objective_difference_f'] if partial else 0.)})
            checkpoint({'stages':stages,'candidates':start_index,'parameters':best[1],
                        'training_robust_objective_f':best[0],'training_mae_f':best[2]})
        elif partial:
            stages.append(partial)
        if start_index<offset:
            break
    if best is None:
        raise RuntimeError('No candidate passed resource admission')
    if parameters:
        x=np.concatenate(parameters)
        y=np.concatenate(objective)
        plausible=x[y[:,1]<=best[0]+.05]
    else:
        plausible=np.empty((0,4))
    if not len(plausible) and start_index==initial_index and resume:
        return resume
    width={'near_optimal_count':len(plausible),'near_optimal_scope':'candidate indices evaluated in this run',
           'near_optimal_parameter_min':plausible.min(axis=0).tolist() if len(plausible) else None,
           'near_optimal_parameter_max':plausible.max(axis=0).tolist() if len(plausible) else None}
    return {'candidates':start_index,'stages':stages,'parameters':best[1],
            'training_robust_objective_f':best[0],'training_mae_f':best[2],**width}


def open_output(path, data):
    temp=path.with_suffix('.next')
    temp.write_text(json.dumps(data,indent=2,allow_nan=False),encoding='utf-8')
    temp.replace(path)


@contextmanager
def desktop_slot():
    # The installed service remains authoritative for CUDA admission. Do not create a second worker.
    desktop=Path('/opt/ghost-research-v5/thermal-lab')
    sys.path.insert(0,str(desktop))
    try:
        import gpu_lease
    finally:
        sys.path.pop(0)
    db_path=Path('/var/lib/ghost-research-lab/lab.sqlite3')
    with gpu_lease.slot(db_path), closing(sqlite3.connect(db_path.as_uri()+'?mode=ro',uri=True,timeout=.4)) as db:
        if gpu_lease.active(db,time.time()):
            raise BlockingIOError('An enrolled inference lease owns the device')
        yield


def run(input_path, output, budget, local_rtx=False, resume=False, ptx_path=None):
    thermal_limit=81 if local_rtx else THERMAL_LIMIT_C
    raw=input_path.read_bytes()
    seed=json.loads(raw)
    fit,cal,test=partition(seed['visits'])
    data=make_data(fit)
    if not local_rtx:
        # A standalone CUDA context is a second compute client. The native
        # maintenance probe requires an operator-owned desktop maintenance window.
        worker=subprocess.run(['systemctl','show','ghost-research-lab.service','--property=ActiveState','--value'],
                              capture_output=True,text=True,timeout=3,check=True)
        if worker.stdout.strip()!='inactive':
            raise RuntimeError('Standalone TITAN validation requires the research worker to be inactive')
    ptx=(ptx_path.read_bytes().rstrip(b'\0')+b'\0' if ptx_path else
         build_ptx(Path(__file__).with_name('native_search.cu').read_bytes()))
    if b'.target sm_52' not in ptx:
        raise RuntimeError('Compiler did not target Maxwell 5.2')
    now=time.time()
    fingerprint=hashlib.sha256(raw).hexdigest()
    if output.exists() and not resume:
        raise ValueError('Output exists; use --resume to preserve verified candidate checkpoints')
    prior=json.loads(output.read_text()) if resume else {}
    if prior and (prior.get('archive_sha256')!=fingerprint or prior.get('method')!='native-robust-level1-search-v1'):
        raise ValueError('Checkpoint archive or run policy differs')
    result={'archive_sha256':fingerprint,'status':'running','at':now,
            'method':'native-robust-level1-search-v1','ptx_target':'sm_52','fit_visits':len(fit),
            'train_days':len(utc_days(fit)),'calibration_days':len(utc_days(cal)),'development_days':len(utc_days(test)),
            'scored_training_steps':len(data),'fits':{},'governance':'DEVELOPMENT_ONLY'}
    if prior:
        result.update(at=prior['at'],fits=prior['fits'])
    with Samples() as samples:
        for _ in range(12):
            if samples.collect():
                break
            time.sleep(.25)
        check_resource(samples.collect(),thermal_limit)
        with Workspace(ptx,data,MAX_CHUNK) as workspace:
            if local_rtx and 'RTX 3070 Laptop' not in workspace.device:
                raise RuntimeError('Local RTX mode requires the enrolled development laptop GPU')
            if not local_rtx and 'TITAN X' not in workspace.device:
                raise RuntimeError('Desktop mode requires TITAN X and its enrolled CUDA lease')
            if prior and prior.get('device')!=workspace.device:
                raise ValueError('Checkpoint originated on a different GPU')
            result.update(device=workspace.device,thermal_ceiling_c=thermal_limit,buffer_allocation_bytes=workspace.bytes,
                   context_startup_s=workspace.startup_s,resident_upload_s=workspace.dataset_upload_s,
                   resident_dataset_bytes=data.nbytes)
            deadline=time.monotonic()+budget
            for family in ('single','dual'):
                fit=result['fits'].get(family)
                saved=prior.get('checkpoint') or {}
                if saved.get('family')==family and saved.get('candidates',0)>(fit or {}).get('candidates',0):
                    fit=saved
                if fit and fit['candidates']==sum(LADDER):
                    if 'retrospective' not in fit:
                        fit['retrospective']=replay(cal,test,fit['parameters'],family=='dual')
                    result['fits'][family]=fit
                    continue
                try:
                    check_resource(samples.collect(),thermal_limit)
                except RuntimeError:
                    break
                def checkpoint(partial):
                    result['checkpoint']={'family':family,**partial}
                    open_output(output,result)
                # Reserve half of the overall wall budget for each family.
                expires=min(deadline,time.monotonic()+budget/2) if family=='single' else deadline
                trial=tune(workspace,data,samples,family=='dual',expires,checkpoint,thermal_limit,
                           fit,nullcontext if local_rtx else desktop_slot)
                trial['retrospective']=replay(cal,test,trial['parameters'],family=='dual')
                result['fits'][family]=trial
                result.pop('checkpoint',None)
                open_output(output,result)
        result['hardware']=(prior.get('hardware',[])+samples.records)[-900:]
    result['status']='complete' if all(result['fits'].get(k,{}).get('candidates')==sum(LADDER)
                                      for k in ('single','dual')) else 'bounded_partial'
    result['elapsed_s']=prior.get('elapsed_s',0.)+time.time()-now
    open_output(output,result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--budget',type=int,default=80)
    parser.add_argument('--local-rtx',action='store_true')
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--ptx',type=Path,help='Validated Maxwell-targeted PTX instead of compiling locally')
    args=parser.parse_args()
    if not 10<=args.budget<=300:
        parser.error('budget must be 10..300 seconds')
    outcome=run(args.archive,args.output,args.budget,args.local_rtx,args.resume,args.ptx)
    print(outcome['device'],outcome['elapsed_s'],{k:v['candidates'] for k,v in outcome['fits'].items()})
