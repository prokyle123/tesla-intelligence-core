"""Pi-authoritative development agenda over the existing enrolled desktop bridge."""
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import tempfile
import time

from ghost_tesla_ai import telemetry_registry, thermal_trajectory
from ghost_tesla_ai.research_lab import archive, sync

HOME = Path('/var/lib/ghost-research-lab-pi')
SEED = 'discovery-v7.json'
STATE = 'titan-discovery-agenda.json'
POLICY = 'paired-gradient-training-v1'
BRIDGE = 'ghost-research-v5'
KINDS = {
    'small-gradient': 'Fit on six smaller issue-time pack-to-ambient gradients.',
    'large-gradient': 'Fit on six larger issue-time pack-to-ambient gradients.',
}
CAL_DAYS = 9
TEST_DAYS = 5
FIT_DAYS = 6
TERMINAL = {'completed','failed','cancelled'}
EXPLORATION_REVISION = 5


def compute_backlog(arms):
    def design(job):
        cfg=job['config']
        return tuple(cfg.get(key) for key in ('family','ensemble','execution','calibration'))

    measured={}
    for arm in arms:
        for job in arm['jobs'].values():
            elapsed=(job.get('timing') or {}).get('iteration_seconds')
            if job['state']=='completed' and isinstance(elapsed,(int,float)) and elapsed>0:
                measured.setdefault(design(job),[]).append(elapsed)
    rates={key:statistics.median(values) for key,values in measured.items()}
    remaining=0.
    unmeasured=0
    for arm in arms:
        if arm['status'] in TERMINAL:
            continue
        if not arm['jobs']:
            remaining+=sum(rates.values())*6
            unmeasured+=max(0,7-len(rates))
        for job in arm['jobs'].values():
            if job['state'] in TERMINAL:
                continue
            rate=rates.get(design(job))
            if rate is None:
                unmeasured+=1
            else:
                remaining+=rate*max(0,job['total']-job['done'])
    try:
        goal=min(7200,max(1800,int(os.environ.get('GHOST_TITAN_BACKLOG_S','1800'))))
    except ValueError:
        goal=1800
    return {'target_compute_s':goal,'estimated_pending_checkpoint_s':remaining,
            'unmeasured_designs':unmeasured,'sampled_designs':len(rates),
            'basis':'Reported desktop checkpoint wall time, excluding queue wait'}


def load(path, fallback=None):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return fallback


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as output:
        temp = Path(output.name)
        try:
            json.dump(data, output, separators=(',', ':'), allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def anchor(visit):
    return next(r for r in visit['rows'] if r[0] == visit['issue'])


def plan(seed, split):
    """Freeze both arms before either result exists. Use identical later endpoints."""
    grouped = {}
    for visit in seed['visits']:
        grouped.setdefault(int(visit['rows'][0][0]//86400), []).append(visit)
    days = sorted(grouped)
    last = CAL_DAYS+TEST_DAYS
    if len(days) < last+FIT_DAYS+2:
        raise ValueError('Need enough measured development days for a controlled comparison')
    dev = [v for day in days[-last:] for v in grouped[day]]
    possible = [grouped[day][0] for day in days[:-last]]
    ranked = sorted(possible, key=lambda v: (abs(anchor(v)[1]-anchor(v)[2]), v['issue']))
    choices = {'small-gradient':ranked[:FIT_DAYS], 'large-gradient':ranked[-FIT_DAYS:]}
    test_signature = None
    arms = []
    for key, visits in choices.items():
        item = {**seed, 'visits': sorted(visits+dev, key=lambda v:v['issue'])}
        fit, cal, test = split(item, {'calibration':True})
        if {v['issue'] for v in fit} != {v['issue'] for v in visits}:
            raise ValueError('Desktop chronological split changed the predeclared fit cohort')
        signature = ([v['issue'] for v in cal], [v['issue'] for v in test])
        if test_signature is not None and signature != test_signature:
            raise ValueError('Candidate arms do not share the same evaluation visits')
        test_signature = signature
        arms.append({'key':key,'purpose':KINDS[key],'dataset':archive.digest(item),'manifest':item,
                     'fit_visits':len(fit),'calibration_days':len({int(v['rows'][0][0]//86400) for v in cal}),
                     'evaluation_days':len({int(v['rows'][0][0]//86400) for v in test}),
                     'mean_fit_gradient_f':statistics.mean(abs(anchor(v)[1]-anchor(v)[2]) for v in fit),
                     'status':'queued','jobs':{},'attempts':0})
    return arms


def exploratory_pairs(seed, split, failures=()):
    """Predeclare two equal-size evidence arms and one shared development replay."""
    days = {}
    for visit in seed['visits']:
        days.setdefault(int(visit['rows'][0][0]//86400), []).append(visit)
    ordered = sorted(days)
    reserve = CAL_DAYS+TEST_DAYS
    if len(ordered) < reserve+FIT_DAYS+4:
        return {}, {'independent development days':len(ordered)}
    development = [visit for day in ordered[-reserve:] for visit in days[day]]
    earlier = [days[day][0] for day in ordered[:-reserve]]
    pairs, diagnostics = {}, {}
    median = statistics.median(anchor(visit)[1]-anchor(visit)[2] for visit in earlier)
    representative=sorted(earlier,key=lambda v:(abs(anchor(v)[1]-anchor(v)[2]-median),v['issue']))
    # Compare adding two measured training days with identical calibration
    # and replay days. Keep the enrolled policy and numerical kernels intact.
    size_arms=[]
    for count in (FIT_DAYS,FIT_DAYS+2):
        intended=representative[:count]
        manifest={**seed,'visits':sorted(intended+development,key=lambda v:v['issue'])}
        try:
            fit,cal,test=split(manifest,{'calibration':True})
        except ValueError:
            size_arms=[]
            break
        if ({v['issue'] for v in fit}!={v['issue'] for v in intended}
                or {int(v['rows'][0][0]//86400) for v in cal}!={*ordered[-reserve:-TEST_DAYS]}
                or {int(v['rows'][0][0]//86400) for v in test}!={*ordered[-TEST_DAYS:]}):
            size_arms=[]
            break
        size_arms.append({'key':f'training-size-{count}','purpose':'Does adding two measured Level 1 training days improve matched forecast transfer?',
                          'manifest':manifest,'dataset':archive.digest(manifest),'tier':'A',
                          'fit_visits':len(fit),'calibration_days':CAL_DAYS,'evaluation_days':TEST_DAYS,
                          'status':'queued','attempts':0,'jobs':{}})
    if size_arms:
        for arm in size_arms:
            arm['comparison_datasets']=[a['dataset'] for a in size_arms]
        pairs['training-size']=size_arms
        diagnostics['training-size']={'training_sizes':[FIT_DAYS,FIT_DAYS+2],'shared_evaluation_days':TEST_DAYS}
    def observed_slope(visit):
        first, issue = visit['rows'][0], anchor(visit)
        return 3600*(issue[1]-first[1])/(issue[0]-first[0])

    def gradient_slope(visit):
        first, issue = visit['rows'][0], anchor(visit)
        return 3600*((issue[1]-issue[2])-(first[1]-first[2]))/(issue[0]-first[0])

    def power_variation(visit):
        return statistics.pstdev(row[3] for row in visit['rows'] if row[0]<=visit['issue'])

    def issue_history_curvature(visit):
        prefix = [row for row in visit['rows'] if row[0] <= visit['issue']]
        first, last = prefix[0], prefix[-1]
        if len(prefix) < 4 or last[0] <= first[0]:
            return 0.
        last_delta = (last[1]-last[2])-(first[1]-first[2])
        deviations = [(row[1]-row[2])-(first[1]-first[2])
                      - last_delta*(row[0]-first[0])/(last[0]-first[0])
                      for row in prefix[1:-1]]
        return statistics.fmean(abs(delta) for delta in deviations)

    designs = (
        ('pre-issue-thermal-curvature', issue_history_curvature, .12,
         'Does nonlinear pre-issue Level 1 thermal history favor a two-rate CUDA model on matched later visits?'),
        ('starting-pack-temperature', lambda v:anchor(v)[1], 5.,
         'Does training on a warmer or cooler starting pack improve transfer at the same verified Level 1 checkpoints?'),
        ('ambient', lambda v:anchor(v)[2], 5., 'Does cooler or warmer ambient training transfer better to the same later Level 1 dates?'),
        ('thermal-history', observed_slope, .6, 'Does the pre-issue measured pack trend change transfer to later Level 1 dates?'),
        ('power', lambda v:anchor(v)[3], .15, 'Does lower or higher measured Level 1 input power improve transfer to the same later dates?'),
        ('gradient-trend', gradient_slope, .30, 'Does the observed change in the pack-to-ambient gradient before issue affect later charging forecasts?'),
        ('input-steadiness', power_variation, .10, 'Does pre-issue variation in measured Level 1 input power affect later thermal transfer?'),
    )
    failure_designs={}
    for failure in failures:
        hours=int(failure['horizon'][1:])
        def observed_drift(visit, hours=hours):
            issue=anchor(visit)
            target=next(r for r in visit['rows'] if r[0]>=issue[0]+hours*3600)
            return abs(issue[1]-target[1])
        failure_designs[f'persistence-drift-{hours}h']=(observed_drift,1.5,
           f'Does training on larger observed {hours}h persistence errors transfer to matched later Level 1 visits?',failure)
    # GHOST_CONTINUOUS_RESEARCH_V1: extra pre-issue contrasts only.
    designs += (
        ('training-recency', lambda v: v['issue']/86400, 2.,
         'Does using more recent measured fit days improve matched development replay?'),
        ('gradient-magnitude', lambda v: abs(anchor(v)[1]-anchor(v)[2]), 3.,
         'Does the magnitude of the issue-time thermal gradient affect transfer?'),
        ('pre-issue-mean-power',
         lambda v: statistics.mean(r[3] for r in v['rows'] if r[0]<=v['issue']), .12,
         'Does the mean measured pre-issue charging power change thermal transfer?'),
    )
    designs=tuple((key,*entry[:3]) for key,entry in failure_designs.items())+designs
    for key, feature, threshold, question in designs:
        ranked = sorted(earlier, key=lambda visit: (feature(visit),visit['issue']))
        exclusive = min(FIT_DAYS,len(ranked)-FIT_DAYS)
        common_fit = ranked[exclusive:FIT_DAYS]
        low, high = [*ranked[:exclusive],*common_fit], [*ranked[-exclusive:],*common_fit]
        centers = [statistics.mean(map(feature,group)) for group in (low,high)]
        diagnostics[key] = {'observed_mean_contrast':centers[1]-centers[0], 'minimum_contrast':threshold,
                            'shared_training_days':len(common_fit)}
        if centers[1]-centers[0] < threshold:
            continue
        arms = []
        signature = None
        for side, group in (('low',low),('high',high)):
            manifest = {**seed, 'visits':sorted(group+development,key=lambda visit:visit['issue'])}
            fit, cal, test = split(manifest, {'calibration':True})
            common = ([v['issue'] for v in cal],[v['issue'] for v in test])
            if ({v['issue'] for v in fit}!={v['issue'] for v in group}
                    or signature is not None and signature != common):
                raise ValueError('Exploratory comparison changed the matched date partitions')
            signature = common
            arms.append({'key':f'{side}-{key}', 'purpose':question, 'tier':'A',
                         'dataset':archive.digest(manifest), 'manifest':manifest, 'status':'queued',
                         'fit_visits':len(fit),'calibration_days':CAL_DAYS,'evaluation_days':TEST_DAYS,
                         'fit_feature_mean':centers[side=='high'], 'jobs':{},'attempts':0,
                         'verification_method':'Pi fixed-issue numerical replay and CUDA trajectory parity',
                         'stopping_rule':'Complete each predeclared registered design once',
                         'comparison_metric':'Matched forward MAE, RMSE and bias at 1, 3 and 6 hours'})
            if key in failure_designs:
                arms[-1]['failure_evidence']=failure_designs[key][3]
        for arm in arms:
            arm['comparison_datasets'] = [entry['dataset'] for entry in arms]
        pairs[key] = arms
    # GHOST_CONTINUOUS_RESEARCH_V1: bounded matched fit-cohort sensitivity.
    # The original calibration/replay days and enrolled manifest remain intact.
    # New cohorts are defined by chronological fit-day position, never labels.
    available = len(earlier)-FIT_DAYS
    offsets = sorted({0, available//3, (2*available)//3, available})
    for left, right in zip(offsets, offsets[1:]):
        if left == right:
            continue
        key = f'fit-cohort-sensitivity-{left}-{right}'
        arms, signature = [], None
        for side, offset in (('early',left),('late',right)):
            group = earlier[offset:offset+FIT_DAYS]
            manifest = {**seed, 'visits': sorted(group+development,key=lambda v:v['issue'])}
            try:
                fit, cal, test = split(manifest, {'calibration': True})
            except ValueError:
                arms = []
                break
            common = ([v['issue'] for v in cal],[v['issue'] for v in test])
            if ({v['issue'] for v in fit}!={v['issue'] for v in group}
                    or {int(v['rows'][0][0]//86400) for v in cal}!=set(ordered[-reserve:-TEST_DAYS])
                    or {int(v['rows'][0][0]//86400) for v in test}!=set(ordered[-TEST_DAYS:])
                    or signature is not None and signature!=common):
                arms = []
                break
            signature = common
            arms.append({'key':f'{side}-{key}',
                         'purpose':'Does fit-cohort composition change matched thermal replay error?',
                         'tier':'A', 'dataset':archive.digest(manifest), 'manifest':manifest,
                         'status':'queued', 'fit_visits':len(fit),
                         'calibration_days':CAL_DAYS, 'evaluation_days':TEST_DAYS,
                         'attempts':0, 'jobs':{},
                         'verification_method':'Pi fixed-issue numerical replay and CUDA trajectory parity',
                         'stopping_rule':'Complete each predeclared registered design once',
                         'comparison_metric':'Matched forward MAE, RMSE and bias at 1, 3 and 6 hours'})
        if len(arms)==2 and arms[0]['dataset']!=arms[1]['dataset']:
            for arm in arms:
                arm['comparison_datasets']=[entry['dataset'] for entry in arms]
            pairs[key]=arms
            diagnostics[key]={'fit_day_offsets':[left,right],
                              'shared_evaluation_days':TEST_DAYS,
                              'interpretation':'Development cohort sensitivity, not new independent evidence'}
    return pairs, diagnostics


def extend_exploration(root, agenda, desktop, discovery, particle):
    enrolled = set(desktop.get('discovery',{}).get('datasets',[]))
    previous = {arm['dataset'] for arm in agenda['arms']}
    failures=[]
    try:
        with sync.ro(root/'edge.sqlite3') as edge_db:
            row=edge_db.execute("SELECT value FROM edge_science_state WHERE key='failure_questions'").fetchone()
        if row:
            evidence=json.loads(row[0])['long_charging']
            failures=[evidence[label]['question'] for label in ('h6','h3') if evidence.get(label,{}).get('question')]
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        pass
    # Use only fields that affect the design, excluding refreshed errors and timestamps.
    signature=archive.digest([EXPLORATION_REVISION,agenda['parent'],sorted(previous),
                              sorted(item['horizon'] for item in failures)])
    if agenda.get('exhausted_exploration') == signature:
        return False, agenda.get('exploration',{})
    with sync.ro(root/'particle.sqlite3') as db:
        seed = load(root/SEED)
        if seed is None or seed['parent'] != agenda['parent']:
            parent = db.execute('SELECT id,data FROM particle_datasets WHERE id=?',(agenda['parent'],)).fetchone()
            if parent is None:
                return False, {'reason':'Development parent unavailable'}
            seed = frozen_seed(parent,particle)
        pairs, diagnostics = exploratory_pairs(seed,discovery.study_partitions,failures)
        for key, arms in pairs.items():
            distinct = [arm for arm in arms if arm['dataset'] not in previous|enrolled]
            if not distinct:
                diagnostics[key]['status'] = 'already assigned'
                continue
            for arm in distinct:
                discovery.validate(db,arm['manifest'])
            agenda['arms'].extend(distinct)
            diagnostics[key]['status'] = 'queued'
            return True, diagnostics
    agenda['exhausted_exploration']=signature
    return False, diagnostics


def summarize_errors(values):
    return {'visits':len(values),'mae_f':statistics.mean(map(abs,values)),
            'rmse_f':math.sqrt(statistics.mean(x*x for x in values)),
            'bias_f':statistics.mean(values),'median_absolute_error_f':statistics.median(map(abs,values)),
            'max_absolute_error_f':max(map(abs,values))}


def fixed_point(anchor_row, params, family, hours):
    _, pack, ambient, power = anchor_row
    if family in ('rc2','rc3'):
        import numpy as np
        from ghost_tesla_ai.thermal_twin import Network
        network = Network((1.,*params[2::2]),tuple(params[3::2]),params[0],params[1],0.)
        initial = np.full(int(family[-1]),pack)
        return float(network.propagate(initial,hours,ambient,power)[0])
    def propagate(rate):
        z = math.exp(-rate*hours)
        return pack*z+(ambient+params[1]*power/rate)*(1-z)
    slow = propagate(params[0])
    if family == 'single':
        return slow
    if family == 'dual':
        return slow*(1-params[3])+propagate(params[2])*params[3]
    raise ValueError('No independent analytic reference for this family')


def screened(job, manifest, split, bounds, reference, tolerance):
    result = job.get('result') or {}
    cfg = job.get('config') or {}
    if (job.get('state')!='completed' or job.get('backend') not in ('CUDA','CPU + CUDA') or
        result.get('decision')!='DEVELOPMENT_ONLY' or cfg.get('replay_clock')!='fixed-issue-v1'):
        return None
    family = cfg.get('family')
    params = result.get('point_parameters') or []
    limits = bounds(family)
    if len(params)!=len(limits) or any(type(v) not in (int,float) or not lo<=v<=hi
                                       for v,(lo,hi) in zip(params,limits)):
        return None
    benchmark = result.get('paired_benchmark')
    if not benchmark or benchmark.get('backend')!='CUDA' or not 0 <= benchmark.get('full_trajectory_max_delta_f', math.inf) <= tolerance:
        return None
    if family in ('rc2','rc3') and (cfg.get('execution')!='coupled-rc-v1'
            or benchmark.get('calls',0)<1 or benchmark.get('kernel_seconds',0)<=0):
        return None
    fit, cal, test = split(manifest,cfg)
    if len(fit)!=result.get('fit_visits') or len(test)!=result.get('evaluation_visits'):
        return None
    if not test or max(v['rows'][-1][0] for v in fit)>=min(v['rows'][0][0] for v in test):
        return None
    comparison = {}
    for hours in (1,3,6):
        if family not in ('single','dual','rc2','rc3'):
            continue
        errs, persistence, deltas = [], [], []
        for visit in test:
            point = anchor(visit)
            actual = next(r[1] for r in visit['rows'] if r[0]>=point[0]+hours*3600)
            estimate = fixed_point(point,params,family,hours)
            legacy = reference(point,params,family,hours)
            deltas.append(abs(estimate-legacy))
            errs.append(actual-estimate)
            persistence.append(actual-point[1])
        if max(deltas)>tolerance:
            return None
        comparison[str(hours)] = {'median_parameter_cpu':summarize_errors(errs),
             'persistence':summarize_errors(persistence),'max_reference_difference_f':max(deltas)}
    return {'benchmark':benchmark,'scores':result.get('scores'),'parameters':params,
            'cpu_reference':comparison,'candidate_id':result.get('candidate_id'),
            'evaluation_days':len({int(v['rows'][0][0]//86400) for v in test}),
            'calibration_days':len({int(v['rows'][0][0]//86400) for v in cal}),
            'selection_only':True}


def point_reference(discovery, point, params, family, hours):
    import numpy as np
    sample = discovery.nominal_forcing(point)
    values = discovery.forward(sample, np.asarray([params]), family, frozen=True)
    return float(values[0, hours*12-1])


def blend_weight(pairs):
    """Minimize mean absolute error with equal weight for each calibration day."""
    counts = {}
    for day, *_ in pairs:
        counts[day] = counts.get(day, 0)+1
    breaks = []
    for day, first, second, actual in pairs:
        slope = second-first
        if abs(slope)>1e-12:
            breaks.append(((actual-first)/slope, abs(slope)/counts[day]))
    if not breaks:
        return .5
    half = sum(weight for _,weight in breaks)/2
    running = 0
    for point,weight in sorted(breaks):
        running+=weight
        if running>=half:
            return max(0,min(1,point))
    return .5


def research_blend(agenda, split):
    """A predeclared CPU ensemble of the two calibrated single-node candidate arms."""
    arms=agenda['arms']
    candidates=[]
    for arm in arms:
        candidate=next((j for j in arm['jobs'].values() if j.get('verification')
            and j['config'].get('family')=='single' and j['config'].get('calibration')),None)
        if not candidate:
            return None
        candidates.append(candidate)
    _, cal, test=split(arms[0]['manifest'],candidates[0]['config'])
    _, other_cal, other_test=split(arms[1]['manifest'],candidates[1]['config'])
    if cal!=other_cal or test!=other_test:
        raise ValueError('Incompatible ensemble evaluation windows')
    params=[j['verification']['parameters'] for j in candidates]
    def table(visits, hours):
        output=[]
        for visit in visits:
            point=anchor(visit)
            actual=next(row[1] for row in visit['rows'] if row[0]>=point[0]+hours*3600)
            output.append((int(visit['rows'][0][0]//86400),
                fixed_point(point,params[0],'single',hours),fixed_point(point,params[1],'single',hours),actual))
        return output
    estimates={}
    for hours in (1,3,6):
        calibration=table(cal,hours)
        internal=table(test,hours)
        weight=blend_weight(calibration)
        resampled=[blend_weight([r for r in calibration if r[0]!=day]) for day in sorted({r[0] for r in calibration})]
        estimates[str(hours)]={'large_gradient_weight':weight,
             'calibration_leave_one_day_weight_range':[min(resampled),max(resampled)],
             'blend':summarize_errors([actual-(first*(1-weight)+second*weight) for _,first,second,actual in internal]),
             'small_gradient':summarize_errors([actual-first for _,first,_,actual in internal]),
             'large_gradient':summarize_errors([actual-second for _,_,second,actual in internal])}
    return {'policy':'day-balanced-absolute-error-blend-v1','backend':'Pi CPU','decision':'DEVELOPMENT_ONLY',
            'calibration_days':len({int(v['rows'][0][0]//86400) for v in cal}),
            'evaluation_days':len({int(v['rows'][0][0]//86400) for v in test}),
            'candidates':[j['verification']['candidate_id'] for j in candidates], 'horizons':estimates}


def registry_coverage(seed):
    """Count causally available inputs without filling unavailable archive signals."""
    if not telemetry_registry.STORE.is_file():
        return {}
    result = {k:0 for k in telemetry_registry.MODEL_FEATURES}
    vehicles = telemetry_registry.latest_vehicle()
    with closing(telemetry_registry.readonly(telemetry_registry.STORE)) as db:
        for visit in seed['visits']:
            stamp=visit['issue']
            vals=telemetry_registry.sample_features(db,vehicles,stamp,stamp)
            for key,value in zip(result,vals):
                result[key] += value is not None
    return {'schema':telemetry_registry.VERSION,'mode':'registry availability at original issue',
            'eligible_values_by_feature':result,'development_visits':len(seed['visits']),
            'desktop_consumed_features':['pack_temp_f','ambient_f','charge_input_kw']}


def collect(agenda, desktop, now, discovery, tolerance, receipt_path=None):
    research = desktop.get('discovery') or {}
    enrolled = set(research.get('datasets', []))
    reports_by_dataset={}
    for row in research.get('jobs', []):
        reports_by_dataset.setdefault(row.get('dataset'),[]).append(row)
    for arm in agenda['arms']:
        reports = list(reports_by_dataset.get(arm['dataset'],()))
        online = {row['id'] for row in reports}
        missing = [row['id'] for row in arm['jobs'].values() if row['id'] not in online and
                   (row['state'] not in TERMINAL or not row.get('verification')) and row.get('backend')!='CPU']
        if missing and receipt_path and receipt_path.is_file():
            try:
                with sync.ro(receipt_path) as archive_db:
                    for job_id in missing:
                        record=archive_db.execute('SELECT data FROM discovery_receipts WHERE job=? ORDER BY steps DESC LIMIT 1',
                                                  (job_id,)).fetchone()
                        if record:
                            report=json.loads(record[0])
                            if report.get('dataset')==arm['dataset'] and report.get('state')=='completed':
                                reports.append(report)
            except sqlite3.Error:
                pass
        # The backward-compatible bridge lists only eight dataset IDs. Recent
        # job reports are also positive admission evidence for later datasets.
        if (arm['dataset'] in enrolled or reports) and arm['status'] not in TERMINAL:
            arm['status']='running'
            arm.setdefault('enrolled_at', now)
        for row in reports:
            job = {k:row[k] for k in ('id','config','state','done','total','backend','error','timing','iteration') if k in row}
            previous = arm['jobs'].get(row['id'])
            if previous and previous['state'] in TERMINAL and job['state'] not in TERMINAL:
                continue
            if row.get('state')=='completed':
                check = previous.get('verification') if previous else None
                if not check:
                    try:
                        check = screened(row, arm['manifest'], discovery.study_partitions, discovery.bounds,
                                         lambda *x: point_reference(discovery,*x), tolerance)
                    except (ValueError, TypeError, KeyError, StopIteration):
                        check = None
                job['verification']=check
                job['internal_scores']=(row.get('result') or {}).get('scores')
                job['completed_at']=previous.get('completed_at', now) if previous else now
            arm['jobs'][row['id']]=job
        seen=list(arm['jobs'].values())
        if len(seen)>=7 and all(j['state'] in TERMINAL for j in seen) and arm['status'] not in TERMINAL:
            arm['status']='completed' if any(j.get('verification') for j in seen) else 'failed'
            arm['resolved_at']=now
    hardware=desktop.get('hardware') or []
    for reading in hardware[-30:] if isinstance(hardware,list) else []:
        gpu=reading.get('gpu') or {}
        stamp=reading.get('at')
        if not isinstance(stamp,(int,float)) or stamp<agenda['created']:
            continue
        agenda['samples'][str(stamp)]={k:gpu[k] for k in ('temperature_c','power_w','used_mib','utilization_pct',
            'free_mib','clock_mhz','memory_clock_mhz') if k in gpu}
    agenda['samples'] = dict(sorted(agenda['samples'].items(), key=lambda x:float(x[0]))[-720:])
    agenda['last_gpu_work']=desktop.get('gpu_work',{})
    by_id={arm['dataset']:arm for arm in agenda['arms']}
    comparisons=agenda.setdefault('paired_comparisons',{})
    for arm in agenda['arms']:
        pair=arm.get('comparison_datasets',[])
        if arm['key']!='training-size-8' or len(pair)!=2 or pair[-1] in comparisons:
            continue
        first,second=(by_id.get(key) for key in pair)
        if not first or not second or any(a['status']!='completed' for a in (first,second)):
            continue
        def verified_jobs(candidate):
            return {archive.encode(job['config']):job['verification']['scores'] for job in candidate['jobs'].values()
                    if job.get('verification') and job['verification'].get('scores')}
        left,right=map(verified_jobs,(first,second))
        differences={h:[right[key][h]['eki']['mae_f']-left[key][h]['eki']['mae_f']
                        for key in sorted(left.keys()&right.keys()) if h in left[key] and h in right[key]]
                     for h in ('1','3','6')}
        if any(differences.values()):
            comparisons[pair[-1]]={'matched_configurations':max(map(len,differences.values())),
                                    'evaluation_days':second['evaluation_days'],
                                    'decision':'DEVELOPMENT_ONLY',
                                    'median_mae_change_f':{h:statistics.median(values)
                                                           for h,values in differences.items() if values}}
    if not agenda.get('ensemble') and all(arm['status']=='completed' for arm in agenda['arms']):
        result=research_blend(agenda, discovery.study_partitions)
        if result:
            agenda['ensemble']={**result,'at':now}



def frozen_seed(parent_row, particle_module):
    """Materialize measured timelines solely from the enrolled archive training partition."""
    parent=json.loads(parent_row['data'])
    train,_=particle_module.split(parent,'historical')
    visits=[]
    with sync.ro(sync.PRIMARY) as source:
        fields=','.join((*thermal_trajectory.FIELDS,'raw_json'))
        for visit in train:
            prefix=visit['observations']
            start,issue=prefix[0][0],prefix[-1][0]
            target=visit['targets']['6']
            cars=source.execute("SELECT DISTINCT car_id FROM telemetry WHERE source='tessie_api' AND ts=?",
                                (issue,)).fetchall()
            if len(cars)!=1:
                continue
            rows=source.execute(f"""SELECT {fields} FROM telemetry WHERE car_id=? AND source='tessie_api'
                AND ts BETWEEN ? AND ? ORDER BY ts,id LIMIT 451""", (cars[0][0],start,target[0])).fetchall()
            material=[]
            for row in rows:
                pack,ambient=(thermal_trajectory.fahrenheit(thermal_trajectory.number(row[name]))
                              for name in ('battery_temp_c','outside_temp_c'))
                power=thermal_trajectory.number(row['charge_input_kw'])
                if (not thermal_trajectory.timestamp_verified(row) or thermal_trajectory.classify(row)!='passive_level1'
                        or None in (pack,ambient,power) or not .15<=power<=2
                        or material and not 0<row['ts']-material[-1][0]<=300):
                    break
                material.append([row['ts'],pack,ambient,power])
            if (30<=len(material)<=450 and len(material)==len(rows) and material[-1][:2]==target[:2]
                    and material[:len(prefix)]==[r[:4] for r in prefix]):
                visits.append({'issue':issue,'rows':material})
    return {'parent':parent_row['id'],'policy':'eki-trajectory-development-v1','visits':visits}


def reprovision(root, agenda, desktop, discovery, particle, now):
    """Advance only on a newly enrolled parent and genuinely new sealed development days."""
    known=set(desktop.get('particle',{}).get('datasets',[]))
    if not known:
        return None, 'Waiting for a new enrolled particle archive'
    if known == {agenda['parent']}:
        return None, 'Waiting for a new independent archive generation'
    with sync.ro(root/'particle.sqlite3') as db:
        rows=db.execute("""SELECT id FROM particle_datasets WHERE scope='level1' AND hours=6
            ORDER BY received DESC LIMIT 8""").fetchall()
        received=next((row for row in rows if row['id'] in known),None)
        if received is None or received['id']==agenda['parent']:
            return None, 'Waiting for a new independent archive generation'
        if agenda.get('last_checked_parent')==received['id']:
            return None, agenda.get('generation_reason','Awaiting a new independent archive')
        received=db.execute("SELECT id,data FROM particle_datasets WHERE id=?",(received['id'],)).fetchone()
        source=frozen_seed(received,particle)
        past={int(v['rows'][0][0]//86400) for a in agenda['arms'] for v in a['manifest']['visits']}
        current={int(v['rows'][0][0]//86400) for v in source['visits']}
        if len(current-past)<4:
            agenda['last_checked_parent']=received['id']
            raise ValueError('New archive has fewer than four additional complete development days')
        arms=plan(source,discovery.study_partitions)
        for arm in arms:
            discovery.validate(db,arm['manifest'])
    previous=root/('titan-discovery-'+agenda['parent']+'.json')
    if not previous.exists():
        save(previous,agenda)
    return {'policy':POLICY,'created':now,'parent':source['parent'],'arms':arms,
            'coverage':registry_coverage(source),'samples':{},'promotion':'development research only'}, 'New eligible development agenda'


def admit_coupled(root, agenda, desktop, now):
    research = desktop.get('discovery') or {}
    if research.get('coupled_rc_protocol')!='coupled-rc-v1':
        return None
    candidates = [arm for arm in agenda['arms'] if arm['status']=='completed'
                  and 'pre-issue-thermal-curvature' in arm['key']]
    if len(candidates)!=2:
        return None
    enrolled = set(research.get('coupled_rc_datasets',()))
    for arm in candidates:
        if any((job.get('config') or {}).get('execution')=='coupled-rc-v1' for job in arm['jobs'].values()):
            enrolled.add(arm['dataset'])
    pending = next((arm for arm in candidates if arm['dataset'] not in enrolled),None)
    if pending is None:
        return None
    attempts=agenda.setdefault('coupled_admission_attempts',{})
    if now-attempts.get(pending['dataset'],0)<120:
        return 'Waiting for coupled RC enrollment'
    with (root/'sync.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return 'Waiting for the enrolled exchange lock'
        command=archive.digest(['coupled-rc-admission',pending['dataset']])[:32]
        request={'operation':sync.OP,'rows':[],'pending':[],
                 'commands':[{'id':command,'action':'cycle','value':None}],
                 'discovery_rc':pending['dataset']}
        attempts[pending['dataset']]=now
        save(root/STATE,agenda)
        try:
            receipt=sync.remote(BRIDGE,request)
        except (OSError,ValueError) as error:
            return 'Coupled RC admission deferred: '+type(error).__name__
        snapshot=receipt.get('snapshot',{}).get('discovery',{})
        if pending['dataset'] in snapshot.get('coupled_rc_datasets',()):
            agenda['coupled_admitted_at']=now
            return 'Admitted coupled RC replay for '+pending['key']
        return 'Coupled RC enrollment acknowledgement pending'


def cycle(root=HOME):
    import discovery
    import particle
    now=time.time()
    state_file=root/STATE
    agenda=load(state_file)
    if agenda is None:
        source=load(root/SEED)
        with sync.ro(root/'particle.sqlite3') as cache:
            arms=plan(source,discovery.study_partitions)
            for a in arms:
                discovery.validate(cache,a['manifest'])
        agenda={'policy':POLICY,'created':now,'parent':source['parent'],'arms':arms,
                'coverage':registry_coverage(source),'samples':{},'promotion':'development research only'}
    snapshot=load(root/'snapshot.json',{})
    desktop=snapshot.get('desktop',{})
    collect(agenda,desktop,now,discovery,particle.CUDA_TOLERANCE,root/'discovery-platform.sqlite3')
    agenda['compute_backlog']=compute_backlog(agenda['arms'])
    agenda['updated_at']=now
    agenda['desktop_seen']=snapshot.get('connected_at')
    def finish(reason):
        if agenda.get('scheduler_reason')!=reason or now-(agenda.get('persisted_at') or 0)>=120:
            agenda.update(scheduler_reason=reason,persisted_at=now)
            save(state_file,agenda)
        return reason
    if snapshot.get('transport_error') or not 0<=now-(snapshot.get('connected_at') or 0)<=120:
        return finish('Awaiting enrolled desktop')
    if desktop.get('settings',{}).get('paused') or desktop.get('settings',{}).get('mode')=='STANDBY':
        return finish('Desktop operator has suspended research')
    if desktop.get('discovery',{}).get('protocol')!=1:
        return finish('Waiting for compatible development protocol')
    if any(arm['status']=='running' for arm in agenda['arms']):
        return finish('Existing development campaign running')
    candidate=next((a for a in agenda['arms'] if a['status'] in ('queued','submitted')),None)
    if candidate is None:
        coupled=admit_coupled(root,agenda,desktop,now)
        if coupled:
            return finish(coupled)
        try:
            expanded, detail = extend_exploration(root,agenda,desktop,discovery,particle)
        except (ValueError, sqlite3.Error, KeyError, TypeError) as error:
            expanded, detail = False, {'reason':str(error)[:150]}
        agenda['exploration'] = detail
        if expanded:
            save(state_file,agenda)
            return 'Queued new development-only matched cohort research'
        try:
            next_agenda, detail = reprovision(root,agenda,desktop,discovery,particle,now)
        except (ValueError, sqlite3.Error, KeyError, TypeError) as error:
            detail = str(error)[:200]
            # No change to the active evidence-driven queue or its data.
            agenda['generation_reason']=detail
            save(state_file,agenda)
            return detail
        if next_agenda:
            save(state_file,next_agenda)
            return detail
        agenda['generation_reason']=detail
        return finish(detail)
    if candidate['attempts']>=4 and not candidate.get('transient_failure'):
        candidate['status']='failed'
        candidate['failure']='Protocol admission retry budget exhausted'
        save(state_file,agenda)
        return candidate['failure']
    if now-candidate.get('last_attempt',0)<120:
        return 'Waiting for enrolled bridge receipt'
    with (root/'sync.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return finish('Pi synchronization is in progress')
        # No shell command or config change. The installed bridge validates the development manifest.
        command=archive.digest(['titan-discovery-cycle',candidate['dataset']])[:32]
        request={'operation':sync.OP,'rows':[],'pending':[],'commands':[
                 {'id':command,'action':'cycle','value':None}], 'discovery':candidate['manifest']}
        candidate['last_attempt']=now
        save(state_file,agenda)
        try:
            receipt=sync.remote(BRIDGE,request)
        except OSError as error:
            candidate['transient_failure']=True
            candidate['failure']=type(error).__name__
            save(state_file,agenda)
            return 'Desktop admission deferred: '+type(error).__name__
        except ValueError as error:
            candidate.pop('transient_failure',None)
            candidate['attempts']+=1
            candidate['failure']=type(error).__name__
            save(state_file,agenda)
            return 'Desktop admission deferred: '+type(error).__name__
        if receipt.get('accepted')==[command]:
            candidate.pop('transient_failure',None)
            candidate.pop('failure',None)
            candidate['status']='submitted'
            candidate['submitted_at']=now
            collect(agenda,receipt.get('snapshot',{}),now,discovery,particle.CUDA_TOLERANCE,root/'discovery-platform.sqlite3')
            save(state_file,agenda)
            return 'Submitted '+candidate['key']
        candidate.pop('transient_failure',None)
        candidate['attempts']+=1
        candidate['failure']='Missing admission acknowledgement'
        save(state_file,agenda)
        return candidate['failure']


if __name__=='__main__':
    print(cycle(), flush=True)

