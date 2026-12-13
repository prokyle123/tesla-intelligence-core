"""Bounded, predeclared neural candidate discovery using existing Tier A replay jobs."""
import hashlib
import json
import math
import sqlite3
import statistics
import logging
import time
from collections import defaultdict

POLICY = 'genesis-neural-search-v1'
BACKEND = 'Qualcomm HTP'
TOLERANCE = .002
LOW_WATER = 16
HIGH_WATER = 48
MAX_PARENTS = 12


def encoded(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def variants(weights):
    """Fixed shrinkage, bias and hidden-unit ablation grid; no label-driven tuning."""
    if len(weights) != 31 or not all(math.isfinite(w) and abs(w) <= 40 for w in weights):
        return
    seen = {digest(weights)}
    arms = [(gain, bias, None) for gain in (0., .25, .5, .75, 1., 1.25, 1.5) for bias in (-.25, -.10, 0., .10, .25)]
    arms += [(gain, 0., i) for gain in (.5, .75, 1., 1.25, 1.5) for i in range(6)]
    # GHOST_CONTINUOUS_RESEARCH_V1: predeclared joint perturbations.
    # Same wire fields, numeric ranges and frozen development panels.
    # Existing arms remain first; their identities and receipts are unchanged.
    arms += [(gain, bias, i)
             for gain in (.25, .5, .75, 1., 1.25, 1.5)
             for bias in (-.25, -.10, .10, .25)
             for i in range(6)]
    arms += [(.25, 0., i) for i in range(6)]
    # GENESIS accelerator expansion: fixed development grid, no new labels.
    arms += [(gain, bias, None) for gain in (.125,.375,.625,.875,1.125,1.375,1.625,1.75,2.)
             for bias in (-.375,-.1875,-.05,0.,.05,.1875,.375)]
    arms += [(gain, bias, unit) for gain in (.375,.875,1.125,1.625)
             for bias in (-.1875,-.05,.05,.1875) for unit in range(6)]
    for gain, bias, ablate in arms:
        w = list(weights)
        for i in range(24, 31):
            w[i] *= gain
        w[-1] += bias
        if ablate is not None:
            w[24+ablate] = 0.
        w = [0. if x == 0 else x for x in w]
        key = digest(w)
        if key in seen or not all(abs(x) <= 40 for x in w):
            continue
        seen.add(key)
        yield key, w, {'gain':gain,'bias_f':bias,'ablated_unit':ablate}



# GHOST_FEATURE_SENSITIVITY_V1
_original_variants = variants

def variants(weights):
    """Preserve existing search; add fixed input-response sensitivity."""
    if len(weights) != 31 or not all(
        math.isfinite(w) and abs(w) <= 40 for w in weights
    ):
        return

    seen = {digest(weights)}

    for key, w, arm in _original_variants(weights):
        seen.add(key)
        yield key, w, arm

    experiments = []

    # Independent input sensitivity and complete feature ablation.
    for feature in range(3):
        for scale in (0., .5, .75, .9, 1.1, 1.25, 1.5):
            for gain in (.75, 1., 1.25):
                scales = [1., 1., 1.]
                scales[feature] = scale
                experiments.append((scales, gain))

    # Interaction between pairs of physical inputs.
    for a, b in ((0,1), (0,2), (1,2)):
        for sa in (.75, 1.25):
            for sb in (.75, 1.25):
                scales = [1., 1., 1.]
                scales[a] = sa
                scales[b] = sb
                experiments.append((scales, 1.))

    for scales, gain in experiments:
        w = list(weights)

        for unit in range(6):
            for feature in range(3):
                w[4*unit+feature] *= scales[feature]

        for i in range(24,31):
            w[i] *= gain

        w = [0. if x == 0 else x for x in w]
        key = digest(w)

        if key in seen or not all(
            math.isfinite(x) and abs(x)<=40 for x in w
        ):
            continue

        seen.add(key)
        yield key, w, {
            'gain': gain,
            'bias_f': 0.,
            'ablated_unit': None,
            'feature_scales': scales,
            'experiment': 'physical-input-sensitivity-v1'
        }


    # Fixed paired hidden-unit ablation and antagonistic gain tests. Existing
    # variants retain their exact order, hashes and verification contract.
    for i in range(6):
        for j in range(i+1,6):
            for gi,gj in ((0.,0.),(.5,.5),(.5,1.5),(1.5,.5),(1.5,1.5)):
                for bias in (0.,-.10,.10):
                    w=list(weights)
                    w[24+i]*=gi; w[24+j]*=gj; w[-1]+=bias
                    w=[0. if x==0 else x for x in w]
                    key=digest(w)
                    if key in seen or not all(abs(x)<=40 for x in w):continue
                    seen.add(key)
                    yield key,w,{'gain':1.,'bias_f':bias,'ablated_unit':None,
                                 'experiment':'paired-hidden-unit-robustness-v1',
                                 'units':[i,j],'unit_gains':[gi,gj]}


def prepare(db):
    exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='genesis_neural_candidates'").fetchone()
    pending=db.execute("SELECT count(*) FROM genesis_neural_candidates c JOIN jobs j ON j.id=c.job WHERE j.state IN ('queued','leased')").fetchone()[0] if exists else 0
    if pending>=LOW_WATER:return []
    # Only previously admitted chronological development panels. Never expand the
    # five-row thermal-twin benchmark or reuse sealed prospective/holdout labels.
    parents = db.execute('''SELECT j.id,s.spec,s.calibration FROM edge_studies s JOIN jobs j USING(id)
        WHERE j.kind='replay' AND j.state IN ('queued','leased','finished')
        AND json_extract(s.spec,'$.model.protocol')='edge-trajectory-replay-v1'
        AND json_extract(s.spec,'$.model.campaign')='trajectory-model-disagreement'
        ORDER BY s.created DESC,j.id LIMIT ?''',(MAX_PARENTS,)).fetchall()
    prepared = []
    for parent, raw, calibration in parents:
        spec, cal = json.loads(raw), json.loads(calibration)
        rows, actual, days = spec['rows'],cal['actual'],cal['days']
        if not (256 <= len(rows) <= 8192 and len(rows)==len(actual)==len(days) and len(set(days))>=4):
            continue
        done = {r[0] for r in db.execute('SELECT variant FROM genesis_neural_candidates WHERE parent=?',(parent,))} if exists else set()
        arms = [(key,w,arm) for key,w,arm in variants(spec['model']['weights']) if key not in done]
        if not arms:
            continue
        # The original frozen neural residual is the matched reference, not just physics.
        w0=spec['model']['weights']
        error_days=defaultdict(list)
        for row,y,day in zip(rows,actual,days,strict=True):
            prediction=row[3]+w0[-1]+sum(w0[24+j]*max(0.,w0[4*j+3]+sum(w0[4*j+i]*row[i] for i in range(3))) for j in range(6))
            error_days[day].append(abs(y-prediction))
        parent_mae=statistics.mean(map(statistics.mean,error_days.values()))
        prepared.append((parent,spec,cal,parent_mae,arms))
    return prepared


def plan(db, now, version, schema, add, prepared=None, max_new=HIGH_WATER):
    db.execute('''CREATE TABLE IF NOT EXISTS genesis_neural_candidates(
        job TEXT PRIMARY KEY, parent TEXT NOT NULL, variant TEXT NOT NULL,
        created REAL NOT NULL, UNIQUE(parent,variant))''')
    pending=db.execute("SELECT count(*) FROM genesis_neural_candidates c JOIN jobs j ON j.id=c.job WHERE j.state IN ('queued','leased')").fetchone()[0]
    if pending>=LOW_WATER:return 0
    if prepared is None:prepared=prepare(db)
    # Recheck parent state and candidate identity inside the write transaction.
    ready=[]
    for parent,spec,cal,parent_mae,arms in prepared:
        if not db.execute("SELECT 1 FROM jobs WHERE id=? AND state IN ('queued','leased','finished')",(parent,)).fetchone():continue
        done={r[0] for r in db.execute('SELECT variant FROM genesis_neural_candidates WHERE parent=?',(parent,))}
        remaining=[arm for arm in arms if arm[0] not in done]
        if remaining:ready.append((parent,spec,cal,parent_mae,iter(remaining)))
    prepared=ready
    created=0
    # Fairly interleave horizons and source models.
    while prepared and pending+created < HIGH_WATER and created < max_new:
        remaining=[]
        for parent,spec,cal,parent_mae,arms in prepared:
            if pending+created >= HIGH_WATER or created >= max_new:
                break
            arm=next(arms,None)
            if arm is None:
                continue
            key,w,definition=arm
            source=digest([POLICY,parent,key])
            case={'source':source,'horizon':spec['horizon'],'scope':spec['scope'],'rows':spec['rows'],
                  'weights':w,'labels':cal['actual'],'days':cal['days'],'day_count':len(set(cal['days'])),
                  'campaign':POLICY,'question':'Predeclared residual shrinkage, bias and hidden-unit ablation on a frozen development cohort',
                  'genesis':{'policy':POLICY,'parent':parent,'variant':definition,'weights_sha256':key,'parent_mae_f':parent_mae}}
            job=digest(['edge-trajectory-replay-v1',source,case['rows']])
            created += add(db,[case],version,schema,now)
            if db.execute('SELECT 1 FROM jobs WHERE id=?',(job,)).fetchone():
                db.execute('INSERT OR IGNORE INTO genesis_neural_candidates VALUES(?,?,?,?)',(job,parent,key,now))
                db.execute("UPDATE jobs SET priority=175 WHERE id=? AND state='queued'",(job,))
            remaining.append((parent,spec,cal,parent_mae,arms))
        prepared=remaining
    return created


def snapshot(db, now=None):
    now=time.time() if now is None else now
    result={'policy':POLICY,'state':'waiting for admitted historical replays','counts':{},'backends':{},'history':[], 'leaders':[]}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='genesis_neural_candidates'").fetchone():
        return result
    result['counts']=dict(db.execute('SELECT j.state,count(*) FROM genesis_neural_candidates c JOIN jobs j ON j.id=c.job GROUP BY j.state').fetchall())
    result['state']='development-only candidate search' if result['counts'] else result['state']
    history=defaultdict(lambda: {'at':0,'cpu':0,'gpu':0,'npu':0})
    leaders={}
    for parent, raw in db.execute('''SELECT c.parent,j.receipt FROM genesis_neural_candidates c JOIN jobs j ON j.id=c.job
                                    WHERE j.state='finished' AND j.receipt IS NOT NULL'''):
        r=json.loads(raw)
        backend=r.get('backend','Unknown')
        b=result['backends'].setdefault(backend,{'jobs':0,'inferences':0,'compute_ns':0,'invoke_ns':0})
        b['jobs']+=1; b['inferences']+=r.get('inferences',0); b['compute_ns']+=r.get('compute_ns',0)
        b['invoke_ns']+=(r.get('accelerator_timing') or {}).get('invoke_ns',0)
        if now-86400 <= r.get('at',0) <= now:
            hour=int(r['at']//3600)*3600
            bucket=history[hour]; bucket['at']=hour
            k={'Qualcomm HTP':'npu','OpenGL ES GPU':'gpu','ARM CPU':'cpu'}.get(backend)
            if k: bucket[k]+=r.get('inferences',0)
        score=r.get('day_balanced_mae_f')
        if not isinstance(score,(int,float)) or not math.isfinite(score): continue
        item={'parent':parent[:12],'horizon':r.get('horizon'),'scope':r.get('scope'), 'backend':backend,
              'variant':r.get('genesis_variant'),'mae_f':score,'baseline_mae_f':r.get('day_balanced_baseline_f'),
              'observations':r.get('development_observations'),'days':r.get('development_days'),'parent_mae_f':r.get('genesis_parent_mae_f')}
        if parent not in leaders or score<leaders[parent]['mae_f']:
            leaders[parent]=item
    # One best candidate per matched cohort; never rank unrelated horizons together.
    result['leaders']=sorted(leaders.values(),key=lambda x:(str(x['horizon']),x['parent']))
    start=int((now-86400)//3600)*3600
    result['history']=[history[t] if t in history else {'at':t,'cpu':0,'gpu':0,'npu':0} for t in range(start,int(now//3600)*3600+1,3600)]
    return result


def safe_snapshot(db, now=None):
    try:
        return snapshot(db,now)
    except (sqlite3.Error,ValueError,TypeError,KeyError,OverflowError):
        logging.warning('GENESIS neural evidence temporarily unavailable',exc_info=True)
        return {'policy':POLICY,'state':'evidence temporarily unavailable','counts':{},'backends':{},'history':[],'leaders':[]}
