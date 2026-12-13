"""Live, unlabelled Level 1 sensitivity studies on frozen measured-residual models.
Coverage probes are separate diagnostic residual stress tests, never forecasts.
No prospective scores, production candidates, invented outcomes, or private car IDs.
The planner uses the Pi's own qualified observation, not a connected desktop.
"""
import base64
import hashlib
import itertools
import json
import math
import os
import tempfile
import sqlite3
import statistics
import struct

POLICY = 'ghost-live-mobile-v1'
PROTOCOL = 'edge-trajectory-replay-v1'
MAX_AGE = 180
REFRESH = 60
MIN_INTERVAL = 60
# Explicit diagnostic-only maximum excursion beyond marginal training ranges.
# Features are (pack-ambient)/40, power/2, (pack-50)/40.
PROBE_MARGIN = (.6, .05, .6)  # 24 F, 0.10 kW, 24 F
PROBE_MIN_PACK, PROBE_MAX_PACK = 0., 120.
PROBE_MIN_AMBIENT, PROBE_MAX_AMBIENT = -40., 110.
SCHEMA = '''CREATE TABLE IF NOT EXISTS edge_live_mobile_state (
 id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edge_live_mobile_jobs (
 job TEXT PRIMARY KEY REFERENCES jobs(id), anchor REAL NOT NULL, expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS edge_live_mobile_expiry ON edge_live_mobile_jobs(expires_at);
CREATE INDEX IF NOT EXISTS edge_live_mobile_anchor ON edge_live_mobile_jobs(anchor);
CREATE TABLE IF NOT EXISTS edge_live_mobile_row_usage(job TEXT PRIMARY KEY, day INTEGER NOT NULL, rows INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS edge_live_mobile_usage_day ON edge_live_mobile_row_usage(day);'''


def encode(v):
    return json.dumps(v, separators=(',', ':'), allow_nan=False)


def digest(v):
    return hashlib.sha256(encode(v).encode()).hexdigest()


def finite(v):
    return type(v) in (int, float) and math.isfinite(v)


def observation(payload, quality, now):
    if not payload or payload.get('scope') != 'level1' or quality.get('qualified') is not True:
        return None
    stamp, pack, ambient, power, source = payload['rows'][-1]
    if (source != 'tessie_api' or quality.get('at') != stamp or
            not all(map(finite, (stamp, pack, ambient, power))) or
            not 0 <= now-stamp <= MAX_AGE or not -100<=pack<=150 or
            not -100<=ambient<=150 or not .15<=power<=2):
        return None
    return {'anchor':stamp,'pack_f':pack,'ambient_f':ambient,'power_kw':power,
            'post_drive':bool(quality.get('post_drive'))}


def capability_lanes(c):
    if c.get('live_mobile_protocol')!=POLICY or c.get('replay_protocol')!=PROTOCOL or c.get('intelligence_class')!='mobile':
        return []
    tier=c.get('tier',0)
    if tier<1:return []
    lanes={'cpu'}
    if tier>=3 and str(c.get('monitoring',{}).get('charging','')).startswith(('Connected','Charging','Full')):
        if c.get('live_gpu') is True:lanes.add('gpu')
        if c.get('live_htp') is True:lanes.add('htp')
    if tier>=2 and c.get('live_htp') is True and c.get('live_battery_htp') is True:lanes.add('htp')
    return sorted(lanes)


def worker_lanes(db, now):
    lanes=set()
    for raw, in db.execute('SELECT capabilities FROM workers WHERE seen>=?',(now-120,)):
        lanes.update(capability_lanes(json.loads(raw)))
    return sorted(lanes)


def existing_slots(db, anchor):
    # A lane/horizon is a distinct research question. Never repeat it on the
    # same observation just because a job finished or a model was replaced.
    return set(tuple(r) for r in db.execute("""SELECT s.horizon,json_extract(s.spec,'$.model.live_mobile.lane')
        FROM edge_live_mobile_jobs l JOIN edge_studies s ON s.id=l.job WHERE l.anchor=?""",(anchor,)))


def candidate_models(db, anchor):
    # Same measured residual family and feature normalization as v9_replay.inputs.
    for horizon in ('h3','h6'):
        rows=db.execute('''SELECT j.id,j.result,s.physical,s.spec,s.train_end,s.cutoff
          FROM edge_studies s JOIN jobs j USING(id)
          WHERE s.scope='level1' AND s.horizon=? AND j.kind='train' AND j.state='finished'
          AND s.train_end>0 AND s.cutoff>0 AND s.train_end<=s.cutoff AND s.cutoff<?
          AND json_extract(s.spec,'$.model.policy')='measured-trajectory-residual-v1'
          AND (json_extract(s.spec,'$.model.failure_evidence.policy') IS NOT NULL OR
            (json_extract(s.spec,'$.model.campaign')='adaptive-measured-fit-v1'
             AND json_extract(j.receipt,'$.validation')='PI_HISTORICAL_SCORED'
             AND json_extract(j.receipt,'$.research_only')=1
             AND json_extract(j.receipt,'$.metrics.calibration.candidate.mae_f')<=json_extract(j.receipt,'$.metrics.calibration.physical_baseline.mae_f')))
          AND json_extract(j.receipt,'$.prospective_eligible')=0
          ORDER BY s.train_end DESC,s.created DESC,j.id LIMIT 64''',(horizon,anchor)).fetchall()
        for parent, result, physics, raw, train_end, cutoff in rows:
            try:
                w=json.loads(result)['weights']; fit=json.loads(physics); train=json.loads(raw)['rows']
                if len(w)!=31 or not all(finite(x) and abs(x)<=40 for x in w):continue
                if not all(finite(fit[k]) for k in ('rate','heat','residual')) or not 0<fit['rate']<=1 or not 0<=fit['heat']<=5:continue
                if len(train)<5 or not all(len(r)==5 and all(map(finite,r)) for r in train):continue
                bounds=[(min(r[i] for r in train),max(r[i] for r in train)) for i in range(3)]
                yield horizon,parent,w,fit,bounds,train_end,cutoff
            except (ValueError,TypeError,KeyError,OverflowError):continue


def grid(lo,hi,n):
    return [lo+(hi-lo)*i/(n-1) for i in range(n)] if n>1 else [0.]


def features(obs):
    p,a,k=obs['pack_f'],obs['ambient_f'],obs['power_kw']
    return ((p-a)/40,k/2,(p-50)/40)


def feature_gaps(obs,bounds):
    return tuple(max(lo-v,v-hi,0.) for v,(lo,hi) in zip(features(obs),bounds))


def scenario_rows(obs, horizon, fit, bounds, lane, predict, *, coverage_probe=False, target=None):
    # Always include the nominal anchor. Each lane studies a different uncertainty axis.
    # These are deterministic sensitivity assumptions, NOT probability distributions.
    if lane=='cpu': axes=(grid(-.5,.5,5),grid(-.5,.5,3),grid(-.03,.03,3))
    elif lane=='gpu': axes=(grid(-.75,.75,16),grid(-3,3,24),grid(-.03,.03,3))
    elif lane=='htp': axes=(grid(-.75,.75,16),grid(-.5,.5,4),grid(-.15,.15,16))
    else: raise ValueError('unknown lane')
    if coverage_probe:
        gaps=feature_gaps(obs,bounds)
        if not any(g>1e-7 for g in gaps) or any(g>m+1e-7 for g,m in zip(gaps,PROBE_MARGIN)):
            return []
        bounds=[(lo-m,hi+m) for (lo,hi),m in zip(bounds,PROBE_MARGIN)]
    def row(dp,da,dw):
        p,a,k=obs['pack_f']+dp,obs['ambient_f']+da,obs['power_kw']+dw
        if not (-100<=p<=150 and -100<=a<=150 and .15<=k<=2):return None
        if coverage_probe and not (PROBE_MIN_PACK<=p<=PROBE_MAX_PACK and PROBE_MIN_AMBIENT<=a<=PROBE_MAX_AMBIENT):return None
        x=[round((p-a)/40,7),round(k/2,7),round((p-50)/40,7)]
        # Normal sensitivity never extrapolates. Probe-only bounds are explicitly expanded above.
        if any(not lo-1e-7<=v<=hi+1e-7 for v,(lo,hi) in zip(x,bounds)):return None
        t=obs['anchor']; hours=int(horizon[1:])
        baseline=predict([t,t+hours*3600,p,a,k,None],fit['rate'],fit['heat'],horizon=hours)+fit['residual']
        if not finite(baseline) or not -150<=baseline<=200:return None
        return x+[round(baseline,7)]
    central=row(0,0,0)
    if central is None:return []
    rows=[central]; seen={tuple(central)}
    for delta in itertools.product(*axes):
        r=row(*delta)
        if r is not None and tuple(r) not in seen:
            seen.add(tuple(r));rows.append(r)
    # Distinct low-discrepancy points within the same physical uncertainty box.
    # No repeated rows, no enlarged extrapolation margin, no fabricated outcomes.
    if target is not None and len(rows)<target:
        def halton(index,base):
            result=0.; factor=1.
            while index:
                factor/=base; index,remainder=divmod(index,base); result+=factor*remainder
            return result
        target=min(8192,max(5,int(target)))
        # Bound the search even when the admissible intersection is tiny.
        for i in range(1,target*3+1):
            if len(rows)>=target:break
            delta=[axis[0]+(axis[-1]-axis[0])*halton(i,b) for axis,b in zip(axes,(2,3,5))]
            r=row(*delta)
            if r is not None and tuple(r) not in seen:
                seen.add(tuple(r)); rows.append(r)
    return rows if len(rows)>= (256 if lane=='htp' else 5) else []


def prepare(db, obs, now, version, schema, predict, *, targets=None):
    if obs is None:return None,[], 'No fresh qualified Level 1 observation'
    lanes=worker_lanes(db,now)
    if not lanes:return obs,[], 'No compatible enabled mobile worker'
    row=db.execute('SELECT data FROM edge_live_mobile_state WHERE id=1').fetchone()
    previous=json.loads(row[0]) if row else {}
    old=previous.get('observation') or {}
    if old:
        age=obs['anchor']-old['anchor']
        if age<0:return obs,[], 'Ignoring older observation'
        if 0<age<REFRESH and not set(lanes)-set(previous.get('lanes',[])):
            return obs,[], 'Awaiting next minute of fresh telemetry'
    slots=existing_slots(db,obs['anchor'])
    missing={(h,lane) for h in ('h3','h6') for lane in lanes}-slots
    if not missing:return obs,[], 'Current observation already fully assigned; awaiting fresh telemetry'
    cases=[]
    models=list(candidate_models(db,obs['anchor']))
    for horizon in ('h3','h6'):
        candidates=[m for m in models if m[0]==horizon]
        # The query is newest-first. For diagnostics rank by normalized distance to
        # the fitted domain, then newest. Never choose a probe over a valid forecast.
        closest=sorted(candidates,key=lambda m:sum(g/limit for g,limit in zip(feature_gaps(obs,m[4]),PROBE_MARGIN)))
        for lane in lanes:
            if (horizon,lane) not in missing:continue
            chosen=None
            for probe, pool in ((False,candidates),(True,closest)):
                for h,parent,w,fit,bounds,train_end,cutoff in pool:
                    rows=scenario_rows(obs,h,fit,bounds,lane,predict,coverage_probe=probe)
                    if rows:
                        chosen=(h,parent,w,fit,bounds,train_end,cutoff,rows,probe)
                        break
                if chosen:break
            if not chosen:continue
            h,parent,w,fit,bounds,train_end,cutoff,rows,probe=chosen
            if targets:
                rows=scenario_rows(obs,h,fit,bounds,lane,predict,coverage_probe=probe,target=targets.get(lane)) or rows
            mode='coverage_probe' if probe else 'in_range'
            key=digest([POLICY,mode,obs['anchor'],parent,h,lane,rows,w] if probe else [POLICY,obs['anchor'],parent,h,lane,rows,w])
            model={'version':version,'protocol':PROTOCOL,'weights':w,'tier':'A',
                   'campaign':POLICY,'purpose':('coverage_probe' if probe else 'live_sensitivity'),
                   'question':('How does the frozen residual behave near this unfamiliar live condition? Diagnostic only, not a forecast.' if probe else 'How sensitive is the frozen residual forecast to current Level 1 inputs?'),
                   'live_mobile':{'policy':POLICY,'anchor':obs['anchor'],'expires_at':obs['anchor']+MAX_AGE,
                     'lane':lane,'observation':obs,'parent':parent,'train_end':train_end,'cutoff':cutoff,
                     'research_only':True,'validation_eligible':False,'provisional':True,'mode':mode,
                     'training_bounds':bounds,'feature_gaps':feature_gaps(obs,bounds)}}
            spec={'schema':schema,'dataset':key,'kind':'replay','scope':'level1','horizon':h,'model':model,'rows':rows}
            cases.append((key,h,lane,encode(spec),train_end,cutoff))
    if not cases:return obs,[], 'No in-range model or bounded coverage diagnostic available'
    probes=sum(json.loads(c[3])['model']['live_mobile']['mode']=='coverage_probe' for c in cases)
    return obs,cases,f'Prepared {len(cases)-probes} in-range sensitivity and {probes} coverage diagnostic assignments'


def admit(db, obs, cases, reason, now):
    # No lengthy calculations in this transaction. Never revoke a valid leased job.
    db.execute("UPDATE jobs SET state='superseded' WHERE state='queued' AND id IN (SELECT job FROM edge_live_mobile_jobs WHERE expires_at<=?)",(now,))
    if obs is None:
        db.execute("UPDATE jobs SET state='superseded' WHERE state='queued' AND id IN (SELECT job FROM edge_live_mobile_jobs)")
    if not cases:return 0
    if not 0<=now-obs['anchor']<MAX_AGE:return 0
    newest=db.execute('SELECT max(anchor) FROM edge_live_mobile_jobs').fetchone()[0]
    if newest is not None and newest>obs['anchor']:return 0
    slots=existing_slots(db,obs['anchor'])
    db.execute("UPDATE jobs SET state='superseded' WHERE state='queued' AND id IN (SELECT job FROM edge_live_mobile_jobs WHERE anchor<?)",(obs['anchor'],))
    pending=db.execute("SELECT count(*) FROM jobs j JOIN edge_live_mobile_jobs l ON l.job=j.id WHERE j.state IN ('queued','leased')").fetchone()[0]
    added=0; lanes=[]
    for key,h,lane,spec,train_end,cutoff in sorted(cases,key=lambda x:({'cpu':0,'htp':1,'gpu':2}[x[2]],x[1])):
        if pending+added>=6:break
        if (h,lane) in slots or db.execute('SELECT 1 FROM jobs WHERE id=?',(key,)).fetchone():continue
        db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,'replay',0,?)",(key,key,{'cpu':310,'htp':305,'gpu':300}[lane]))
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',(key,'level1',h,now,train_end,cutoff,key,spec,'{}','[]','{}'))
        db.execute('INSERT INTO edge_live_mobile_jobs VALUES(?,?,?)',(key,obs['anchor'],obs['anchor']+MAX_AGE))
        db.execute("INSERT INTO edge_live_mobile_row_usage VALUES(?,?,json_array_length(?,'$.rows'))",(key,int(now//86400),spec))
        added+=1;lanes.append(lane);slots.add((h,lane))
    if added:
        db.execute('INSERT OR REPLACE INTO edge_live_mobile_state VALUES(1,?)',(encode({'observation':obs,'lanes':sorted({lane for _,lane in slots}),'admitted':added,'at':now}),))
    return added


def verify(spec, data, predict, now):
    m=spec['model']['live_mobile']; rows=spec['rows']; weights=spec['model']['weights']
    backend=data.get('backend'); lane=m['lane']; allowed={'cpu':('ARM CPU',),'gpu':('ARM CPU','OpenGL ES GPU'),'htp':('ARM CPU','Qualcomm HTP')}
    if m['policy']!=POLICY or backend not in allowed[lane] or type(data.get('steps')) is not int or data['steps']!=0 or type(data.get('inferences')) is not int or data['inferences']!=len(rows):
        raise ValueError('Live assignment backend or shape mismatch')
    raw=base64.b64decode(data['predictions_f32'],validate=True)
    if len(raw)!=4*len(rows):raise ValueError('Live result byte count mismatch')
    out=struct.unpack('<'+'f'*len(rows),raw)
    if not all(map(math.isfinite,out)):raise ValueError('Nonfinite prediction')
    gap=max(abs(a-predict(r,weights)) for a,r in zip(out,rows,strict=True))
    if gap>(.002 if backend=='Qualcomm HTP' else .005):raise ValueError('Live numerical parity failed')
    duration=data.get('duration_ms');compute=data.get('replay_compute_ns'); timing=data.get('accelerator_timing') or {}
    if type(duration) is not int or not 1<=duration<=60000 or type(compute) is not int or not 0<compute<=60_000_000_000 or type(timing) is not dict:raise ValueError('Invalid timing')
    if backend=='Qualcomm HTP' and (timing.get('precision')!='FP16' or timing.get('hardware_evidence')!='delegate_requested' or type(timing.get('invoke_ns')) is not int or not 0<timing['invoke_ns']<=compute):raise ValueError('Invalid HTP evidence')
    if backend=='OpenGL ES GPU' and (type(timing.get('dispatch_readback_ns')) is not int or not 0<timing['dispatch_readback_ns']<=compute):raise ValueError('Invalid GPU evidence')
    safe={k:v for k,v in timing.items() if k in ('setup_ns','upload_ns','dispatch_readback_ns','invoke_ns','prepare_ns','output_ns','init_ns','compile_ns','remote_ns') and type(v) is int and 0<=v<=compute}
    if backend=='Qualcomm HTP':safe.update(precision='FP16',hardware_evidence='delegate_requested')
    receipt={'validation':'PI_LIVE_SENSITIVITY_VERIFIED','campaign':POLICY,'prospective_eligible':False,'validation_eligible':False,
            'tier':'A','purpose':'live_sensitivity','research_only':True,'provisional':True,'live_anchor':m['anchor'],'live_expires_at':m['expires_at'],
            'stale_at_submission':now>=m['expires_at'],'post_drive':m['observation']['post_drive'],'parent':m['parent'],
            'lane':lane,'backend':backend,'backend_reason':str(data.get('backend_reason',''))[:160],
            'backend_evidence':'device-reported; Pi checked all numerical outputs','steps':0,'inferences':len(rows),
            'duration_ms':duration,'compute_ns':compute,'accelerator_timing':safe,'max_pi_disagreement_f':gap,
            'live_sensitivity':{'nominal_f':out[0],'min_f':min(out),'max_f':max(out),'median_f':statistics.median(out),
                                'scenario_count':len(out),'interpretation':'bounded sensitivity range, not a calibrated probability interval'},
            'development_observations':0}

    if m.get('mode')=='coverage_probe':
        # Do not expose extrapolated absolute outputs as nominal forecasts. The
        # old phone UI displays absolute ranges only if nominal/min/max are set.
        # A residual stress test can characterize model behavior, not accuracy.
        residual=[y-r[3] for y,r in zip(out,rows,strict=True)]
        receipt.update(validation='PI_COVERAGE_PROBE_VERIFIED',purpose='coverage_probe',
            coverage_probe=True,live_sensitivity={
                'nominal_residual_f':residual[0], 'min_residual_f':min(residual),
                'max_residual_f':max(residual), 'max_abs_residual_f':max(map(abs,residual)),
                'scenario_count':len(out), 'training_bounds':m['training_bounds'],
                'feature_gaps':m['feature_gaps'],
                'interpretation':'Out-of-domain residual stress diagnostic; not a forecast, accuracy score, or training label'})
    return receipt


def runtime_status(root, data):
    # Tiny atomic local status file, never a writer transaction or public route.
    fd,path=tempfile.mkstemp(prefix='.live-mobile-status-',dir=root)
    try:
        with os.fdopen(fd,'w') as stream:stream.write(encode(data))
        os.replace(path,root/'live-mobile-runtime.json')
    finally:
        if os.path.exists(path):os.unlink(path)
