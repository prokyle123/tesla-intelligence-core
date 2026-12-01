"""Reviewed passive thermal intervals; never trains a model or rewrites evidence."""
from pathlib import Path
import argparse, contextlib, datetime as dt, hashlib, importlib.util, json, math, os, pwd, sqlite3, tempfile, time

RECORDER = Path(__file__).resolve().parent.parent/'release-sidecars'/'thermal_recorder.py'
DATABASE = Path(os.environ.get('GHOST_CALIBRATION_DIR', '/var/lib/ghost-tesla-ai/calibration'))/'forecast_observations.sqlite3'
REPORT = DATABASE.with_name('calibration-status.json')
APPROVALS = Path('/etc/ghost-tesla-ai/thermal-range-approvals.json')
SCENARIOS = ('charging_passive', 'unplugged_passive', 'charge_complete_passive', 'stopped_passive')
LABELS = ('h1', 'h3', 'h6', 'coldest12')
POLICY = {'samples':100, 'days':20, 'train_samples':60, 'test_samples':25, 'test_days':5, 'minimum_coverage':.8, 'training_quantile':.9}

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def code_hash():
    checksum = hashlib.sha256()
    for name in ('winter_board.py', 'thermal_trajectory.py', 'thermal_outcomes.py', 'approved_thermal_v5.py'):
        checksum.update(Path(__file__).with_name(name).read_bytes())
    return checksum.hexdigest()

def atomic_json(path, value, mode=0o640):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.calibration-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(value,f,indent=2,allow_nan=False);f.write('\n');f.flush();os.fsync(f.fileno())
        if path==REPORT and os.geteuid()==0:
            owner=DATABASE.parent.stat();os.chown(tmp,owner.st_uid,owner.st_gid)
        os.chmod(tmp,mode);os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def load_approvals(path=APPROVALS):
    try:
        st=path.stat()
        if st.st_uid!=0 or st.st_mode & 0o022:return {}
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}

def key(car,scenario,label):return digest([str(car),scenario,label])

def evaluate_rows(rows, engine):
    """Use the original recorder's gate, with inspectable prerequisites."""
    rows=sorted(rows,key=lambda r:(r['issued_at'],r['id']))
    days=sorted({dt.datetime.fromtimestamp(r['issued_at']).date().isoformat() for r in rows})
    split=max(1,int(len(days)*.75));train_days=set(days[:split]);test_days=set(days[split:])
    train=[r for r in rows if dt.datetime.fromtimestamp(r['issued_at']).date().isoformat() in train_days]
    test=[r for r in rows if dt.datetime.fromtimestamp(r['issued_at']).date().isoformat() in test_days]
    state,width,reason=engine(rows)
    q=sorted(abs(r['signed_error_f']) for r in train)
    q90=q[max(0,math.ceil(.9*len(q))-1)] if q else None
    coverage=sum(abs(r['signed_error_f'])<=q90 for r in test)/len(test) if test and q90 is not None else None
    blockers=[]
    for value,required,label in [(len(rows),100,'scored forecasts'),(len(days),20,'qualifying days'),(len(train),60,'training forecasts'),(len(test),25,'holdout forecasts'),(len(test_days),5,'holdout days')]:
        if value<required:blockers.append(f'{label}: {value}/{required}')
    if not blockers and coverage is not None and coverage<.8:blockers.append(f'holdout coverage: {coverage:.1%}, requires 80%')
    return {'scored':len(rows),'required_samples':100,'days':len(days),'required_days':20,
            'train_samples':len(train),'holdout_samples':len(test),'holdout_days':len(test_days),
            'holdout_coverage':coverage,'holdout_status':'PASSED' if state=='REVIEW_READY' else 'FAILED' if state=='NEEDS_REVIEW' else 'PENDING',
            'eligibility':state,'candidate_width_f':width,'blockers':blockers,'reason':reason,
            'rows_digest':digest(rows),'through_id':max((r['id'] for r in rows),default=0),
            'sources':sorted({r['forecast_source'] for r in rows})}

def recorder_engine():
    spec=importlib.util.spec_from_file_location('passive_recorder_gate',RECORDER)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.calibration

def evaluate(database=DATABASE, car=None, approvals=None, now=None):
    now=time.time() if now is None else now; engine=recorder_engine();approvals=load_approvals() if approvals is None else approvals
    with contextlib.closing(sqlite3.connect(Path(database).as_uri()+'?mode=ro',uri=True,timeout=5)) as con:
        con.row_factory=sqlite3.Row;con.execute('PRAGMA query_only=ON')
        if car is None:
            r=con.execute('SELECT car_id FROM observations ORDER BY issued_at DESC,id DESC LIMIT 1').fetchone();car=r[0] if r else ''
        allrows=[dict(r) for r in con.execute('SELECT * FROM observations WHERE car_id=? ORDER BY issued_at,id',(str(car),))]
    result={'version':1,'evaluated_at':now,'vehicle_key':digest(str(car)),'policy':POLICY,'groups':[]}
    for scenario in SCENARIOS:
        for label in LABELS:
            selected=[r for r in allrows if r['scenario']==scenario and r['label']==label]
            scored=[r for r in selected if r['status']=='SCORED' and r['signed_error_f'] is not None and math.isfinite(r['signed_error_f'])]
            # Candidate intervals are bound to the latest matching forecast source.
            # A new estimator or generation starts its own evidence cohort.
            active_source = next((r['forecast_source'] for r in reversed(selected)
                                  if r['forecast_source'] and 'approved V5 thermal correction' not in r['forecast_source']), None)
            scored = [r for r in scored if r['forecast_source'] == active_source]
            item=evaluate_rows(scored,engine);item.update(scenario=scenario,label=label,evaluated_at=now,
                pending=sum(r['status']=='PENDING' for r in selected),rejected=sum(r['status']=='REJECTED' for r in selected),status='ELIGIBLE' if item['eligibility']=='REVIEW_READY' else 'COLLECTING' if item['eligibility']=='COLLECTING' else 'NEEDS_REVIEW')
            item['candidate_id']=digest({'vehicle':str(car),'scenario':scenario,'label':label,'rows':item['rows_digest'],'code':code_hash(),'policy':POLICY})
            approval=approvals.get(key(car,scenario,label))
            if approval:
                frozen=[r for r in scored if r['id']<=approval.get('through_id',-1)]
                check=evaluate_rows(frozen,engine)
                valid=(item['eligibility']=='REVIEW_READY' and approval.get('vehicle_key')==digest(str(car)) and approval.get('code_hash')==code_hash() and approval.get('policy')==POLICY and approval.get('rows_digest')==check['rows_digest'] and check['eligibility']=='REVIEW_READY' and approval.get('width_f')==check['candidate_width_f'] and approval.get('sources')==check['sources'])
                if valid:item.update(status='CALIBRATED',approved=approval)
                else:item['blockers'].append('approval invalidated by evidence, policy or forecast-code change')
            if item['status']=='ELIGIBLE':item['status']='UNDER_REVIEW';item['blockers'].append('explicit operator approval required')
            result['groups'].append(item)
    return result

def approved_width(report, car, scenario, label, source, now=None):
    """Fail closed on stale status, missing approval, wrong vehicle/source or edits."""
    now=time.time() if now is None else now
    stamp = report.get('evaluated_at') if isinstance(report, dict) else None
    if not isinstance(stamp, (int, float)) or not 0 <= now-stamp <= 7200 or report.get('vehicle_key')!=digest(str(car)):
        return None
    approval=load_approvals().get(key(car,scenario,label))
    for item in report.get('groups',[]):
        if item.get('scenario')==scenario and item.get('label')==label and item.get('status')=='CALIBRATED' and approval and item.get('approved')==approval and approval.get('code_hash')==code_hash() and source in approval.get('sources',[]):
            width=approval.get('width_f')
            if isinstance(width,(int,float)) and math.isfinite(width) and width>=0:return width,{'status':'CALIBRATED','basis':'reviewed day-blocked passive forecast errors','scored':approval['scored'],'days':approval['days'],'holdout_coverage':approval['holdout_coverage'],'approved_at':approval['approved_at'],'candidate_id':approval['candidate_id'],'note':'Validated against later-day holdout; conditional on the same passive scenario.'}
    return None

def read_status(now=None):
    now=time.time() if now is None else now
    try:
        result=json.loads(REPORT.read_text())
        if not isinstance(result,dict) or not isinstance(result.get('groups'),list) or len(result['groups'])!=len(SCENARIOS)*len(LABELS):raise ValueError()
        expected={(s,l) for s in SCENARIOS for l in LABELS}
        if {(g['scenario'],g['label']) for g in result['groups']}!=expected:raise ValueError()
        for g in result['groups']:
            if g['status'] not in ('COLLECTING','UNDER_REVIEW','NEEDS_REVIEW','CALIBRATED'):raise ValueError()
            for field in ('scored','days','required_samples','required_days'):
                if not isinstance(g[field],int) or g[field]<0:raise ValueError()
        result['freshness']='RECENT' if 0<=now-result['evaluated_at']<=7200 else 'STALE';return result
    except (OSError,ValueError,KeyError,TypeError):return {'freshness':'UNAVAILABLE','groups':[],'evaluated_at':None}

def vehicle_status(car,now=None):
    report=read_status(now)
    if report.get('vehicle_key')!=digest(str(car)):
        return {'freshness':'UNAVAILABLE','groups':[],'evaluated_at':report.get('evaluated_at'),'reason':'Evaluation for the current vehicle is unavailable'}
    return report

def apply_ranges(cards,coldest,report,car,scenario,passive,now):
    """Only uncertainty fields change. Never interpolate an approved horizon."""
    if not passive:return
    for label,card in [*[(f'h{card["hours"]}',card) for card in cards],('coldest12',coldest)]:
        approved=approved_width(report,car,scenario,label,card.get('source'),now)
        if label=='coldest12' and (card.get('range_evidence') or {}).get('status')=='CALIBRATED':
            card.update(range_f=None,range_evidence=None,range_calibrated=False)
        if approved and card.get('pack_f') is not None:
            width,evidence=approved
            # Outward rounding preserves coverage; nearest rounding could narrow the approved interval.
            low=math.floor((card['pack_f']-width)*10+1e-9)/10
            high=math.ceil((card['pack_f']+width)*10-1e-9)/10
            card.update(range_f=[low,high],range_evidence=evidence,range_calibrated=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['evaluate','approve']);p.add_argument('--car');p.add_argument('--scenario',choices=SCENARIOS);p.add_argument('--label',choices=LABELS);p.add_argument('--candidate');p.add_argument('--reviewer');a=p.parse_args()
    if a.action=='evaluate':
        from . import thermal_outcomes
        thermal_outcomes.resolve_scheduled()
        # Never guess the vehicle from older recorder rows when telemetry exists.
        with sqlite3.connect('file:/var/lib/ghost-tesla-ai/ghost_ai.sqlite3?mode=ro',uri=True) as con:
            row=con.execute('SELECT car_id FROM telemetry ORDER BY ts DESC LIMIT 1').fetchone()
        if not row:raise SystemExit('Current vehicle unavailable')
        result=evaluate(car=row[0]);atomic_json(REPORT,result);print(json.dumps({'evaluated_at':result['evaluated_at'],'groups':len(result['groups']),'calibrated':sum(g['status']=='CALIBRATED' for g in result['groups'])}))
    else:
        if os.geteuid()!=0 or not all((a.car,a.scenario,a.label,a.candidate,a.reviewer)):raise SystemExit('Root approval requires --car --scenario --label --candidate --reviewer')
        report=evaluate(car=a.car,approvals={});item=next(g for g in report['groups'] if g['scenario']==a.scenario and g['label']==a.label)
        if item['eligibility']!='REVIEW_READY' or item['candidate_id']!=a.candidate:raise SystemExit('Candidate changed or did not pass the original validation gate; review again')
        approval={k:item[k] for k in ('candidate_id','rows_digest','through_id','sources','scored','days','holdout_coverage')}
        approval.update(width_f=item['candidate_width_f'],vehicle_key=digest(a.car),code_hash=code_hash(),policy=POLICY,approved_at=time.time(),reviewer=a.reviewer)
        approvals=load_approvals();approvals[key(a.car,a.scenario,a.label)]=approval;atomic_json(APPROVALS,approvals,0o644)
        atomic_json(REPORT,evaluate(car=a.car));print('Approved reviewed candidate '+a.candidate)

if __name__=='__main__':main()
