"""Bounded development-only mobile optimizer backlog. No new labels or promotion.

Use previously admitted chronological measured panels. Frozen development scores
are research scores, never a new independent validation. Recheck sealed days.
"""
import hashlib,json,math,statistics
from collections import defaultdict
import live_mobile as live

TRAIN='adaptive-measured-fit-v1'
REPLAY='adaptive-measured-search-v1'
GENESIS='genesis-neural-search-v1'
POLICY='adaptive-mobile-backlog-v1'
BACKENDS={'cpu':'ARM CPU','gpu':'OpenGL ES GPU','htp':'Qualcomm HTP'}
TARGET_SECONDS={'cpu':20.,'gpu':8.,'htp':12.}
DEFAULT_SECONDS={'cpu':2.,'gpu':.25,'htp':1.}
MAX_PER_LANE=8
MAX_PENDING=18
MAX_NEW=6
DAILY_LIMIT=384
LIVE_ROW_LIMIT=3_000_000
MAX_FITS=24 # per chronological cohort, not per parent/seed
MAX_VARIANTS=96 # per frozen measured panel/model, shared across accelerators
SCHEMA='''CREATE TABLE IF NOT EXISTS edge_adaptive_jobs (
 job TEXT PRIMARY KEY REFERENCES jobs(id), lane TEXT NOT NULL,
 cohort TEXT NOT NULL, variant TEXT NOT NULL, created REAL NOT NULL,
 UNIQUE(cohort,variant));
CREATE INDEX IF NOT EXISTS edge_adaptive_created ON edge_adaptive_jobs(created);
CREATE INDEX IF NOT EXISTS edge_adaptive_lane ON edge_adaptive_jobs(lane);'''

def halton(i,b):
    x=0.; f=1.
    while i:
        f/=b; i,r=divmod(i,b); x+=r*f
    return x


def live_targets(db,now):
    """Adapt to reported compute, bounded by existing Android/HTTP limits."""
    usage=db.execute('SELECT coalesce(sum(rows),0) FROM edge_live_mobile_row_usage WHERE day=?',(int(now//86400),)).fetchone()[0]
    if usage+6*8192>LIVE_ROW_LIMIT:return {} # original bounded live batches continue
    targets={}; defaults={'cpu':1024,'gpu':4096,'htp':2048}
    seconds={'cpu':.08,'gpu':.2,'htp':2.}
    for lane in BACKENDS:
        recent=db.execute('''SELECT j.receipt FROM edge_live_mobile_jobs l JOIN jobs j ON j.id=l.job
            WHERE j.state='finished' AND json_extract(j.receipt,'$.lane')=?
            AND j.submitted>=? ORDER BY j.submitted DESC LIMIT 12''',(lane,now-86400)).fetchall()
        rates=[]
        for raw, in recent:
            r=json.loads(raw); n=r.get('inferences',0); ns=r.get('compute_ns',0)
            if r.get('backend')==BACKENDS[lane] and r.get('stale_at_submission') is False and type(ns) is int and ns>0 and type(n) is int and n>0:
                rates.append(n/(ns/1e9))
        n=round(statistics.median(rates)*seconds[lane]) if rates else defaults[lane]
        targets[lane]=max(defaults[lane],min(8192,n))
    return targets


def pending(db,now,lanes):
    counts=dict(db.execute('''SELECT a.lane,count(*) FROM edge_adaptive_jobs a JOIN jobs j ON j.id=a.job
        WHERE j.state IN ('queued','leased') GROUP BY a.lane'''))
    daily=db.execute('SELECT count(*) FROM edge_adaptive_jobs WHERE created>=?',(now//86400*86400,)).fetchone()[0]
    deficits={}; estimates={}; target={}
    for lane in lanes:
        rows=db.execute('''SELECT j.receipt FROM edge_adaptive_jobs a JOIN jobs j ON j.id=a.job
            WHERE a.lane=? AND j.state='finished' ORDER BY j.submitted DESC LIMIT 12''',(lane,)).fetchall()
        times=[]
        for raw, in rows:
            r=json.loads(raw)
            if r.get('backend')==BACKENDS[lane]:
                t=r.get('compute_ns',0)/1e9
                if 0<t<=60:times.append(t)
        estimate=statistics.median(times) if times else DEFAULT_SECONDS[lane]
        wanted=min(MAX_PER_LANE,max(2,math.ceil(TARGET_SECONDS[lane]/max(.02,estimate))))
        estimates[lane]=estimate;target[lane]=wanted
        deficits[lane]=max(0,wanted-counts.get(lane,0))
    room=max(0,min(MAX_NEW,MAX_PENDING-sum(counts.values()),DAILY_LIMIT-daily))
    return deficits,room,{'pending':counts,'target_jobs':target,'estimated_compute_seconds':{l:round(counts.get(l,0)*v,3) for l,v in estimates.items()},'daily_admitted':daily,'daily_limit':DAILY_LIMIT,'refill_room':room}


def numbers(rows,width,minimum=5,maximum=8192):
    return isinstance(rows,list) and minimum<=len(rows)<=maximum and all(isinstance(r,list) and len(r)==width and all(live.finite(x) for x in r) for r in rows)


def raw_days(rows):
    days=set()
    for r in rows:
        if not 0<r[0]<=r[1] or r[1]-r[0]>7*3600:raise ValueError('Invalid measured window')
        days.update(range(int(r[0]//86400),int(r[1]//86400)+1))
    return days


def used(db,cohort):
    return {r[0] for r in db.execute('SELECT variant FROM edge_adaptive_jobs WHERE cohort=?',(cohort,))}


def train_cases(db,reserved,now,version,schema):
    # Original measured train/evaluation split, exact same chronological physics.
    # No reuse of a prospective or sealed evaluation arm. Dedup across original seeds.
    query='''SELECT j.id,s.horizon,s.spec,s.calibration,s.physical,s.train_end,s.cutoff,d.training,d.evaluation
        FROM edge_studies s JOIN jobs j USING(id) JOIN edge_development_inputs d ON d.job=j.id
        WHERE j.state='finished' AND j.kind='train' AND s.scope='level1' AND s.horizon IN ('h1','h3','h6')
        AND json_extract(s.spec,'$.model.campaign')='dense-trajectory-neural'
        AND json_extract(j.receipt,'$.prospective_eligible')=0 AND s.train_end>0 AND s.cutoff<=?
        ORDER BY s.train_end DESC,j.id LIMIT 32'''
    seen=set()
    for parent,h,raw,cal,physics,train_end,cutoff,raw_train,raw_eval in db.execute(query,(now,)):
        try:
            s=json.loads(raw); a=s['rows']; b=json.loads(cal); rt=json.loads(raw_train); re=json.loads(raw_eval); m=s['model']; fit=json.loads(physics)
            if not numbers(a,5,5,768) or not numbers(b,5,5,768) or not numbers(rt,6,5,768) or not numbers(re,6,5,768):continue
            if len(a)!=len(rt) or len(b)!=len(re) or max(r[1] for r in rt)>=min(r[0] for r in re):continue
            if raw_days(rt+re)&reserved or not 0<train_end<cutoff<=now:continue
            if any(abs(x[4]-r[5])>1e-7 for x,r in zip(a+b,rt+re)):continue
            # Existing scorer requires equal per-visit blocks and exactly four eval days.
            if type(m.get('evaluation_days')) is not int or not 1<=m['evaluation_days']<=4 or len(b)%m['evaluation_days']:continue
            if type(m.get('train_days')) is not int or m['train_days']<5:continue
            if not all(live.finite(fit[k]) for k in ('rate','heat','residual')):continue
            cohort=live.digest([TRAIN,h,a,b,fit])
            if cohort in seen:continue
            seen.add(cohort);done=used(db,cohort)
            for i in range(1,MAX_FITS+1):
                # Finite low-discrepancy regularization and learning-rate search.
                epochs=400 if i%3 else 320 # Android checkpoint protocol max=400
                rate=round(.006+.022*halton(i,2),6); penalty=round(.003*40**halton(i,3),6)
                variant=live.digest([epochs,rate,penalty,i%4]); key=live.digest([cohort,variant]);
                if variant in done:continue
                model={'version':version,'width':6,'epochs':epochs,'learning_rate':rate,'regularization':penalty,
                       'seed':int(key[:7],16),'tier':'A','purpose':'exploratory','policy':'measured-trajectory-residual-v1',
                       'campaign':TRAIN,'parent':None,'design':'adaptive-regularization-search',
                       'question':'Fit actual measured residuals; compare on frozen later development visits, not prospective evidence.',
                       'train_days':m['train_days'],'evaluation_days':m['evaluation_days'],
                       'adaptive_research':{'policy':POLICY,'source':parent,'cohort':cohort,'variant':variant,'lane':'cpu','development_only':True}}
                spec={'schema':schema,'dataset':key,'kind':'train','scope':'level1','horizon':h,'model':model,'rows':a}
                yield (key,'cpu',cohort,variant,h,live.encode(spec),cal,physics,train_end,cutoff)
        except (ValueError,KeyError,TypeError,OverflowError):continue


def replay_cases(db,reserved,now,version,schema,lane):
    query='''SELECT j.id,s.horizon,s.spec,s.calibration FROM edge_studies s JOIN jobs j USING(id)
        WHERE j.kind='replay' AND j.state='finished' AND s.scope='level1'
        AND json_extract(s.spec,'$.model.campaign')='trajectory-model-disagreement'
        AND json_extract(j.receipt,'$.prospective_eligible')=0 ORDER BY s.created DESC,j.id LIMIT 12'''
    seen=set()
    for parent,h,raw,cal in db.execute(query):
        try:
            s=json.loads(raw); c=json.loads(cal); rows=s['rows']; w0=s['model']['weights']; actual=c['actual'];days=c['days']
            if not numbers(rows,4,256) or len(actual)!=len(rows) or len(days)!=len(rows) or len(set(days))<4:continue
            if not all(type(d) is int and d>=0 and (d+2)*86400<now for d in days):continue
            # Visit windows may cross midnight; reject adjacent sealed days as well.
            if reserved.intersection({d+offset for d in days for offset in (0,1)}):continue
            if len(w0)!=31 or not all(live.finite(v) and abs(v)<=40 for v in w0) or not all(map(live.finite,actual)):continue
            cohort=live.digest([REPLAY,h,rows,actual,days,w0])
            if cohort in seen:continue
            seen.add(cohort);done=used(db,cohort)
            # Fixed predeclared search; each lane has a disjoint design index.
            # Different gains, biases, input sensitivities and regularized hidden units.
            # Measured labels stay server-side and evaluate every distinct candidate.
            base_groups=defaultdict(list)
            for row,y,d in zip(rows,actual,days):
                p=row[3]+w0[-1]+sum(w0[24+j]*max(0,w0[4*j+3]+sum(w0[4*j+k]*row[k] for k in range(3))) for j in range(6))
                base_groups[d].append(abs(y-p))
            baseline=statistics.mean(map(statistics.mean,base_groups.values()))
            for i in range(1 if lane=='gpu' else 2,MAX_VARIANTS+1,2):
                scale=[.65+.7*halton(i,b) for b in (2,3,5)]; gain=.5+halton(i,7);bias=-.35+.7*halton(i,11)
                w=list(w0)
                for unit in range(6):
                    for k in range(3):w[4*unit+k]*=scale[k]
                    w[24+unit]*=gain*(.5+.8*halton(i,13+2*unit))
                w[-1]=w0[-1]*gain+bias
                w=[round(v,12) for v in w]
                if w==w0 or not all(abs(v)<=40 for v in w):continue
                variant=live.digest(w);key=live.digest([cohort,variant]);
                if variant in done:continue
                model={'version':version,'protocol':live.PROTOCOL,'weights':w,'tier':'A','purpose':'exploratory','campaign':REPLAY,
                       'question':'Evaluate distinct neural response parameters on previously admitted measured development windows.',
                       'development_days':len(set(days)),'train_source':parent,
                       'genesis':{'policy':GENESIS,'parent':parent,'variant':{'gain':gain,'bias_f':bias,'feature_scales':scale,'index':i,'experiment':POLICY},'weights_sha256':variant,'parent_mae_f':baseline},
                       # Existing installed worker's lane selector; no fake live anchor.
                       'live_mobile':{'lane':lane},
                       'adaptive_research':{'policy':POLICY,'source':parent,'cohort':cohort,'variant':variant,'lane':lane,'development_only':True}}
                spec={'schema':schema,'dataset':key,'kind':'replay','scope':'level1','horizon':h,'model':model,'rows':rows}
                wire=live.encode(spec)
                if len(wire.encode())>700*1024:continue
                yield (key,lane,cohort,variant,h,wire,cal,'{}',0,0)
        except (ValueError,KeyError,TypeError,OverflowError):continue


def prepare(db,reserved,now,version,schema):
    lanes=worker_lanes(db,now)
    deficits,room,status=pending(db,now,lanes)
    if not room or not any(deficits.values()):return [],status
    gens={l:iter(train_cases(db,reserved,now,version,schema) if l=='cpu' else replay_cases(db,reserved,now,version,schema,l)) for l,n in deficits.items() if n}
    cases=[];keys=set(); exhausted=[]
    # Round-robin bounded supply, never monopolize live or legacy research.
    while gens and len(cases)<room:
        for lane in list(gens):
            if len(cases)>=room:break
            case=next(gens[lane],None)
            if case is None:
                exhausted.append(lane);del gens[lane];continue
            if case[0] in keys:continue
            cases.append(case);keys.add(case[0]);deficits[lane]-=1
            if deficits[lane]<=0:del gens[lane]
    status.update(prepared=len(cases),exhausted_lanes=exhausted,eligible_lanes=lanes)
    return cases,status


def admit(db,cases,now):
    # Current eligibility and budget rechecked inside writer, not while constructing panels.
    deficits,room,_=pending(db,now,worker_lanes(db,now));added=0
    for key,lane,cohort,variant,h,spec,cal,physics,train_end,cutoff in cases:
        if added>=room:break
        if not deficits.get(lane) or db.execute('SELECT 1 FROM jobs WHERE id=?',(key,)).fetchone():continue
        if db.execute('SELECT 1 FROM edge_adaptive_jobs WHERE cohort=? AND variant=?',(cohort,variant)).fetchone():continue
        kind='train' if lane=='cpu' else 'replay'
        # Live assignments 300+, this stays below the live lane, above old exploratory replays.
        db.execute('INSERT INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,?,0,180)',(key,key,kind))
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',(key,'level1',h,now,train_end,cutoff,key,spec,cal,'[]',physics))
        db.execute('INSERT INTO edge_adaptive_jobs VALUES(?,?,?,?,?)',(key,lane,cohort,variant,now))
        deficits[lane]-=1;added+=1
    return added


def annotate(model,receipt):
    meta=model['adaptive_research']; lane=meta['lane']
    if meta['policy']!=POLICY or receipt.get('backend') not in (BACKENDS[lane],'ARM CPU'):raise ValueError('Adaptive backend mismatch')
    if receipt.get('backend')=='OpenGL ES GPU' and not 0<(receipt.get('accelerator_timing') or {}).get('dispatch_readback_ns',0)<=receipt.get('compute_ns',0):raise ValueError('Missing GPU execution timing')
    return {**receipt,'adaptive_research':meta,'lane':lane,'backend_matched':receipt.get('backend')==BACKENDS[lane],
            'research_only':True,'validation_eligible':False,'prospective_eligible':False,'development_only':True}


def eligible_lanes(caps):
    lanes=set(live.capability_lanes(caps))
    if caps.get('tier',0)<2:lanes.discard('cpu')
    # Battery HTP permission was specifically for live work, not background search.
    if not str(caps.get('monitoring',{}).get('charging','')).startswith(('Connected','Charging','Full')):
        lanes.difference_update(('gpu','htp'))
    return sorted(lanes)


def worker_lanes(db,now):
    result=set()
    for raw, in db.execute('SELECT capabilities FROM workers WHERE seen>=?',(now-120,)):
        result.update(eligible_lanes(json.loads(raw)))
    return sorted(result)


def runtime_metrics(db,now):
    """Rolling 15-minute evidence; distinguish work from silicon utilization."""
    result={l:{'jobs':0,'compute_s':0.,'live_jobs':0,'training_jobs':0,'development_jobs':0,'inferences':0,'gradient_row_updates':0,'fallback':0,'last_submission_age_s':None} for l in BACKENDS}
    first=db.execute('SELECT min(created) FROM edge_adaptive_jobs').fetchone()[0]
    window_start=max(now-900,first or now-900)
    elapsed=max(1.,now-window_start)
    for raw,submitted in db.execute('''SELECT j.receipt,j.submitted FROM jobs j WHERE j.state='finished' AND j.worker='s25-edge' AND j.submitted>=? AND
         (EXISTS(SELECT 1 FROM edge_adaptive_jobs a WHERE a.job=j.id) OR EXISTS(SELECT 1 FROM edge_live_mobile_jobs l WHERE l.job=j.id))''',(window_start,)):
        r=json.loads(raw); lane=r.get('lane')
        if lane not in result:continue
        v=result[lane];v['jobs']+=1
        if r.get('backend')!=BACKENDS[lane]:v['fallback']+=1;continue
        if r.get('stale_at_submission') is True:continue
        v['compute_s']+=max(0,r.get('compute_ns',0))/1e9
        v['inferences']+=r.get('inferences',0);v['gradient_row_updates']+=r.get('row_gradient_updates',0)
        key='live_jobs' if r.get('campaign')==live.POLICY else 'training_jobs' if r.get('campaign')==TRAIN else 'development_jobs'
        v[key]+=1;age=now-submitted
        v['last_submission_age_s']=round(min(age,v['last_submission_age_s'] if v['last_submission_age_s'] is not None else age),2)
    for v in result.values():
        v['compute_s']=round(v['compute_s'],3);v['reported_compute_share_pct']=round(100*v['compute_s']/elapsed,3)
    return {'window_s':round(elapsed,1),'lanes':result,'note':'Reported accepted job compute time / elapsed wall time; not hardware utilization. Training and development scores are not prospective validation.'}
