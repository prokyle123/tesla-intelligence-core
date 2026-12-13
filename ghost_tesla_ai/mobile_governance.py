"""Scoped automatic mobile model qualification. Standard library only.
Production adapter and isolated governor share one deterministic predictor.
"""
import hashlib,json,math,os,re,sqlite3,statistics,stat,tempfile,time
from pathlib import Path
from contextlib import closing

ROOT=Path('/var/lib/ghost-mobile-governance')
STATE=ROOT/'state.json'
EDGE=Path('/var/lib/ghost-research-lab-pi/edge.sqlite3')
LEDGER=Path('/var/lib/ghost-tesla-ai/thermal-v5.1-outcomes.sqlite3')
PRIMARY=Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
POLICY='mobile-level1-auto-v1'
DAY=86400
HORIZONS=('h3','h6')

def encode(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(x):return hashlib.sha256(encode(x).encode()).hexdigest()
def finite(x,lo=-1e12,hi=1e12):return type(x) in (int,float) and math.isfinite(x) and lo<=x<=hi
def band(x):return 'below_20f' if x<20 else '20_to_32f' if x<32 else 'above_freezing'
def trusted(s):return s.st_uid==0 and not s.st_mode&0o022

def read_state(path=STATE,now=None,*,fresh=True):
    now=time.time() if now is None else now
    try:
        if not trusted(path.parent.stat(follow_symlinks=False)):return None
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or not trusted(s) or s.st_size>2_000_000:return None
            v=json.load(f)
        if v['policy']!=POLICY or v['sha256']!=digest(v['data']):return None
        d=v['data']
        if not finite(d['updated'],0,now) or (fresh and now-d['updated']>900):return None
        if not isinstance(d['slots'],dict) or len(d['slots'])>24:return None
        return d
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return None

def write_state(d,path=STATE):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.state-')
    try:
        with os.fdopen(fd,'w') as f:
            json.dump({'policy':POLICY,'data':d,'sha256':digest(d)},f,allow_nan=False)
            f.flush();os.fsync(f.fileno())
        os.chmod(tmp,0o644);os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def features(pack,ambient,power):return [(pack-ambient)/40,power/2,(pack-50)/40]

def model_valid(m):
    try:
        return (m['horizon'] in HORIZONS and re.fullmatch(r'[0-9a-f]{64}',m['job']) and
                len(m['weights'])==31 and all(finite(v,-40,40) for v in m['weights']) and
                finite(m['fit']['rate'],1e-7,1) and finite(m['fit']['heat'],0,5) and finite(m['fit']['residual'],-30,30) and
                len(m['bounds'])==3 and all(len(b)==2 and finite(b[0],-10,10) and finite(b[1],b[0],10) for b in m['bounds']) and
                finite(m['submitted'],0) and finite(m['frozen'],m['submitted']) and
                m['identity']==digest({k:m[k] for k in ('job','horizon','weights','fit','bounds','submitted')}))
    except (ValueError,KeyError,TypeError,AttributeError):return False

def predict(m,pack,ambient,power,baseline):
    if not model_valid(m) or not (finite(pack,-100,150) and finite(ambient,-100,150) and finite(power,.15,2) and finite(baseline,-100,150)):return None
    x=features(pack,ambient,power)
    if any(not lo-1e-7<=v<=hi+1e-7 for v,(lo,hi) in zip(x,m['bounds'])):return None
    fit=m['fit'];w=m['weights'];h=int(m['horizon'][1:]);rate=fit['rate']
    p=pack+(ambient-pack+fit['heat']*power/rate)*(-math.expm1(-rate*h))+fit['residual']
    p+=w[-1]+sum(w[24+j]*max(0,w[4*j+3]+sum(w[4*j+i]*x[i] for i in range(3))) for j in range(6))
    # Narrow bounded first release, never apply a large correction or unsafe extrapolation.
    return round(p,1) if finite(p,-100,150) and abs(p-baseline)<=5 and abs(p-pack)<=30 else None

def slot_key(car,h,b,base):return digest([car,h,b,base])

def decorate(cards,curve,row,now,coldest=None,*,state=None):
    """Exact horizon card integration, no change to trajectory/departure curve."""
    if curve.scenario!='charging_passive' or curve.observed_state!='passive_level1' or curve.recovery_context is not None:return
    try:
        if row['source']!='tessie_api' or not 0<=now-row['ts']<=180:return
        pack,ambient,power=curve.pack_f,curve.ambient_f,float(row['charge_input_kw'])
        if not (finite(pack,-100,150) and finite(ambient,-100,150) and finite(power,.15,2)):return
        remaining=row['minutes_to_full_charge']
        if remaining is None or not finite(remaining,0,100000):return
        s=read_state(now=now) if state is None else state
        if not s:return
        car=digest(str(row['car_id']))
        for h in HORIZONS:
            c=cards.get(h)
            if not c or row['ts']+remaining*60<=now+int(h[1:])*3600 or not finite(c.get('pack_f'),-100,150) or not finite(c.get('outside_f'),-100,150):continue
            base=c['generation'];p0=c['pack_f'];b=band(c['outside_f']);key=slot_key(car,h,b,base)
            slot=s['slots'].get(key)
            if not slot or (slot['car'],slot['horizon'],slot['band'],slot['base'])!=(car,h,b,base):continue
            evidence={'mobile_reference':[base,p0]};active=slot.get('active');shadow=slot.get('challenger')
            if active and model_valid(active) and active.get('qualification',{}).get('qualified') is True and active['frozen']<=now and active.get('promoted',now+1)<=now:
                value=predict(active,pack,ambient,power,p0)
                if value is not None and (coldest is None or value>=coldest):
                    g='mobile-'+active['identity'][:20]
                    evidence['mobile_active']=[g,value]
                    c.update(pack_f=value,margin_f=round(value-c['outside_f'],1),delta_from_now_f=round(value-pack,1),generation=g,model='mobile_level1',source='Auto-qualified mobile Level 1 ('+g+')',range_calibrated=False,range_evidence=None,range_f=None,weather_used=False)
            if shadow and model_valid(shadow) and shadow['frozen']<=now:
                value=predict(shadow,pack,ambient,power,p0)
                if value is not None and (coldest is None or value>=coldest):
                    evidence['mobile_challenger']=['mobile-'+shadow['identity'][:20],value]
            if len(evidence)>1:c['mobile_governance_benchmarks']=evidence
    except (ValueError,TypeError,KeyError,AttributeError,IndexError):return


def ro(path):
    c=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3);c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');return c

def train_model(row,now):
    try:
        spec=json.loads(row['spec']);r=json.loads(row['receipt']);fit=json.loads(row['physical']);w=json.loads(row['result'])['weights'];rows=spec['rows']
        if spec['model']['policy']!='measured-trajectory-residual-v1' or r['validation']!='PI_HISTORICAL_SCORED' or r['prospective_eligible'] is not False or not 0<row['train_end']<=row['cutoff']<row['submitted']<=now:return None
        if r.get('weights_sha256')!=hashlib.sha256(json.dumps(w,separators=(',',':'),allow_nan=False).encode()).hexdigest():return None
        if len(rows)<5 or not all(len(a)==5 and all(finite(v) for v in a) for a in rows):return None
        m={'job':row['id'],'horizon':row['horizon'],'weights':w,'fit':{k:fit[k] for k in ('rate','heat','residual')},'bounds':[[min(a[i] for a in rows),max(a[i] for a in rows)] for i in range(3)],'submitted':row['submitted']}
        m.update(identity=digest(m),frozen=now)
        return m if model_valid(m) else None
    except (KeyError,TypeError,ValueError,OverflowError):return None


def candidates(edge,h,now):
    # Actual adaptive training jobs only; historical coverage probes never enter.
    query="""SELECT j.id,j.result,j.receipt,j.submitted,s.horizon,s.spec,s.physical,s.train_end,s.cutoff
        FROM edge_adaptive_jobs a JOIN jobs j ON j.id=a.job JOIN edge_studies s ON s.id=j.id
        WHERE j.state='finished' AND j.kind='train' AND s.scope='level1' AND s.horizon=?
        AND json_extract(s.spec,'$.model.campaign')='adaptive-measured-fit-v1'
        AND json_extract(j.receipt,'$.validation')='PI_HISTORICAL_SCORED'
        AND json_extract(j.receipt,'$.research_only')=1
        AND json_extract(j.receipt,'$.backend')='ARM CPU'
        AND json_extract(j.receipt,'$.metrics.calibration.candidate.mae_f')<json_extract(j.receipt,'$.metrics.calibration.physical_baseline.mae_f')
        ORDER BY json_extract(j.receipt,'$.metrics.calibration.candidate.mae_f'),j.id LIMIT 128"""
    for r in edge.execute(query,(h,)):
        m=train_model(r,now)
        if m:yield m


    # GPU/HTP development variants are frozen weights evaluated on measured
    # windows. Resolve the original training parent to inherit its real input
    # domain and physical fit; never infer them from the evaluation panel.
    replay_query="""SELECT j.id,j.receipt,j.submitted,s.spec FROM edge_adaptive_jobs a
        JOIN jobs j ON j.id=a.job JOIN edge_studies s ON s.id=j.id
        WHERE j.state='finished' AND j.kind='replay' AND s.scope='level1' AND s.horizon=?
        AND json_extract(s.spec,'$.model.campaign')='adaptive-measured-search-v1'
        AND json_extract(j.receipt,'$.validation')='PI_TRAJECTORY_REPLAY_VERIFIED'
        AND json_extract(j.receipt,'$.backend_matched')=1
        AND json_extract(j.receipt,'$.backend') IN ('OpenGL ES GPU','Qualcomm HTP')
        AND json_extract(j.receipt,'$.day_balanced_mae_f')<json_extract(j.receipt,'$.genesis_parent_mae_f')
        ORDER BY json_extract(j.receipt,'$.day_balanced_mae_f'),j.id LIMIT 128"""
    for r in edge.execute(replay_query,(h,)):
        try:
            spec=json.loads(r['spec'])['model'];receipt=json.loads(r['receipt'])
            if receipt.get('prospective_eligible') is not False or receipt.get('research_only') is not True:continue
            parent=edge.execute("""SELECT s.spec FROM edge_studies s JOIN jobs j USING(id)
                WHERE s.id=? AND s.horizon=? AND s.scope='level1' AND j.state='finished' AND j.kind='replay'""",(spec['train_source'],h)).fetchone()
            if parent is None:continue
            pm=json.loads(parent[0])['model']
            if pm['campaign']!='trajectory-model-disagreement':continue
            tr=edge.execute("""SELECT j.id,j.result,j.receipt,j.submitted,s.horizon,s.spec,s.physical,s.train_end,s.cutoff
                FROM edge_studies s JOIN jobs j USING(id) WHERE s.id=? AND s.scope='level1' AND s.horizon=? AND j.kind='train' AND j.state='finished'""",(pm['train_source'],h)).fetchone()
            if tr is None:continue
            m=train_model(tr,now)
            if not m or not m['submitted']<r['submitted']<=now:continue
            weights=spec['weights']
            if hashlib.sha256(json.dumps(weights,separators=(',',':'),allow_nan=False).encode()).hexdigest()!=spec['genesis']['weights_sha256']:continue
            m.update(job=r['id'],weights=weights,submitted=r['submitted'])
            m['identity']=digest({k:m[k] for k in ('job','horizon','weights','fit','bounds','submitted')})
            if model_valid(m):yield m
        except (KeyError,TypeError,ValueError,OverflowError):continue


def paired(rows,m,slot,*,active=False):
    """Only predictions recorded at issue, before their verified outcome."""
    key='mobile_active' if active else 'mobile_challenger';gen='mobile-'+m['identity'][:20];start=m.get('promoted') if active else m['frozen']
    seen=set();end=0;out=[]
    for r in rows:
        try:
            if r['status']!='SCORED' or r['scenario']!='charging_passive' or r['observed_state']!='passive_level1' or r['label']!=slot['horizon'] or r['band']!=slot['band'] or digest(str(r['car']))!=slot['car']:continue
            if not start<=r['issued_at']<r['window_end']<=r['resolved_at'] or abs(r['window_end']-r['issued_at']-3600*int(slot['horizon'][1:]))>1:continue
            if r['session'] in seen or r['session']=='drive-boundary-unverified' or r['issued_at']<end:continue
            if not finite(r['actual_f'],-100,150) or not finite(r['actual_at'],r['window_end']-300,r['window_end']+300):continue
            p=json.loads(r['predictions']);v=p[key];base=p['mobile_reference'];served=p['served']
            if v[0]!=gen or base[0]!=slot['base'] or not all(finite(a,-100,150) for a in (v[1],base[1],served[1])):continue
            if active and served!=v:continue
            # Challenger must beat the actual served model, not an outdated champion.
            incumbent=slot.get('active')
            expected='mobile-'+incumbent['identity'][:20] if incumbent else slot['base']
            if not active and served[0]!=expected:continue
            out.append((r['issued_at'],r['actual_f']-v[1],r['actual_f']-(base[1] if active else served[1]),r['actual_f']-base[1]));seen.add(r['session']);end=r['window_end']+300
        except (KeyError,ValueError,TypeError,IndexError):continue
    return out


def score(rows):
    n=len(rows);days=len({int(r[0]//DAY) for r in rows})
    d={'windows':n,'days':days,'qualified':False}
    if not n:return d
    def mae(a,k):return statistics.mean(abs(r[k]) for r in a)
    d.update(mae_f=mae(rows,1),incumbent_mae_f=mae(rows,2),fallback_mae_f=mae(rows,3),bias_f=statistics.mean(r[1] for r in rows))
    if n>=20 and days>=7:
        half=n//2
        d['qualified']=(abs(d['bias_f'])<=1.5 and all(mae(a,1)<.95*min(mae(a,2),mae(a,3)) for a in (rows[:half],rows[half:])) and max(abs(r[1]) for r in rows)<=max(abs(r[2]) for r in rows)+1)
    return d


def degraded(rows):
    # Fresh post-promotion visits only. Severe single miss or sustained paired loss.
    if any(abs(r[1])>=10 and abs(r[1])-abs(r[2])>=5 for r in rows[-5:]):return True
    a=rows[-8:]
    return len(a)>=5 and statistics.mean(abs(r[1]) for r in a)>1.15*statistics.mean(abs(r[2]) for r in a)+.25


def cycle(state,edge,ledger,car,now):
    slots=state['slots'];events=state['events'];carhash=digest(str(car))
    # Scope derived from the latest genuine issue. Existing slots retain their own evidence.
    recent=ledger.execute("""SELECT * FROM thermal_issues WHERE car=? AND scenario='charging_passive' AND label IN ('h3','h6') AND issued_at>=? ORDER BY issued_at DESC,id DESC LIMIT 24""",(str(car),now-7200)).fetchall()
    for r in recent:
        try:
            p=json.loads(r['predictions']);base=p.get('mobile_reference',p['served'])[0];h=r['label'];b=r['band'];k=slot_key(carhash,h,b,base)
            if b not in ('below_20f','20_to_32f','above_freezing') or len(base)>300 or len(slots)>=24 and k not in slots:continue
            if k not in slots:slots[k]={'car':carhash,'horizon':h,'band':b,'base':base,'active':None,'challenger':None,'retired':[]}
        except (KeyError,TypeError,ValueError,IndexError):continue
    for k,s in slots.items():
        if s['car']!=carhash:continue
        rows=ledger.execute("""SELECT * FROM thermal_issues WHERE car=? AND scenario='charging_passive' AND band=? AND label=? AND issued_at>=? AND status='SCORED' ORDER BY issued_at,id""",(str(car),s['band'],s['horizon'],now-90*DAY)).fetchall()
        def retire(m,event):
            s['retired'].append(m['identity']);events.append({'at':now,'event':event,'horizon':s['horizon'],'band':s['band'],'model':m['identity']})
        a=s.get('active');c=s.get('challenger')
        if a:
            post=paired(rows,a,s,active=True);s['post_promotion']=score(post)
            if degraded(post) or now-max([a['promoted']]+[r[0] for r in post])>30*DAY:
                retire(a,'AUTO_ROLLBACK');s['active']=None
                if c:retire(c,'INCUMBENT_CHANGED');s['challenger']=None
        c=s.get('challenger')
        if c:
            review=score(paired(rows,c,s));s['review']=review
            if review['qualified']:
                old=s.get('active')
                if old:retire(old,'REPLACED')
                s['active']={**c,'promoted':now,'qualification':review};s['challenger']=None;events.append({'at':now,'event':'AUTO_PROMOTE','horizon':s['horizon'],'band':s['band'],'model':c['identity'],'review':review})
            elif now-c['frozen']>45*DAY or review['windows']>=30:
                retire(c,'NOT_QUALIFIED');s['challenger']=None
        if not s.get('challenger') and len(s['retired'])<512:
            active=s.get('active');excluded=set(s['retired'])|({active['identity']} if active else set())
            # Only enroll when a recent actual issue is in the candidate domain.
            for r in recent:
                if r['label']!=s['horizon'] or r['band']!=s['band']:continue
                try:
                    p=json.loads(r['predictions']);base=p.get('mobile_reference',p['served']);t=json.loads(r['telemetry'])
                    if base[0]!=s['base']:continue
                    for m in candidates(edge,s['horizon'],now):
                        if m['identity'] in excluded:continue
                        if predict(m,t['battery_temp_c']*1.8+32,t['outside_temp_c']*1.8+32,t['charge_input_kw'],base[1]) is None:continue
                        s['challenger']=m;s['review']={'windows':0,'days':0,'qualified':False};events.append({'at':now,'event':'FROZEN_CHALLENGER','horizon':s['horizon'],'band':s['band'],'model':m['identity']});break
                    if s.get('challenger'):break
                except (KeyError,TypeError,ValueError,IndexError):continue
    state['events']=events[-256:];state['updated']=now
    return state


def main():
    now=time.time();s=read_state(now=now,fresh=False)
    if s is None:
        if STATE.exists():raise RuntimeError('Existing governance state invalid; fail closed, do not reset history')
        s={'updated':now,'slots':{},'events':[]}
    with closing(ro(PRIMARY)) as p,closing(ro(EDGE)) as e,closing(ro(LEDGER)) as l:
        cars=p.execute('SELECT DISTINCT car_id FROM telemetry LIMIT 2').fetchall()
        if len(cars)!=1:raise RuntimeError('Single vehicle provenance required')
        cycle(s,e,l,cars[0][0],now)
    write_state(s)
    print(encode({'slots':len(s['slots']),'active':sum(bool(x.get('active')) for x in s['slots'].values()),'challengers':sum(bool(x.get('challenger')) for x in s['slots'].values()),'reviews':[{k:x.get(k) for k in ('horizon','band','review','post_promotion')} for x in s['slots'].values()],'last_events':s['events'][-3:]}))

if __name__=='__main__':main()
