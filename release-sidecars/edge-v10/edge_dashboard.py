"""Bounded read models for the Tailnet-only EDGE dashboard."""
from collections import Counter
from contextlib import closing
from functools import lru_cache
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

from ghost_tesla_ai import telemetry_registry as registry
import intelligence_research as intelligence
import edge_scheduling as scheduling

RANGES = {'5m': 300, '15m': 900, '1h': 3600, '6h': 21600, '24h': 86400, '7d': 604800, '30d': 2592000, 'all': None}
MOBILE_FIELDS = {
    'battery_pct': (0, 100), 'battery_f': (-22, 176), 'current_ma': (-30000, 30000),
    'power_w': (-180, 180), 'cpu_pct': (0, 6400), 'ram_available_mib': (0, 262144),
    'pss_mib': (0, 262144), 'thermal': (0, 6), 'latency_ms': (0, 30000),
    'gpu_temp_c': (0,120), 'gpu_power_w': (0,350), 'gpu_memory_mib': (0,65536),
    'gpu_utilization_pct': (0,100), 'npu_utilization_pct': (0,100),
}
TEXT_FIELDS = ('profile', 'reason', 'charging', 'soc', 'phase', 'active_backend')
SCHEMA = """
CREATE INDEX IF NOT EXISTS edge_dashboard_submitted ON jobs(submitted);
CREATE INDEX IF NOT EXISTS edge_dashboard_study_time ON edge_studies(created);
CREATE TABLE IF NOT EXISTS edge_dashboard_device(
    worker TEXT NOT NULL, at INTEGER NOT NULL, metrics TEXT NOT NULL,
    PRIMARY KEY(worker, at)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS edge_dashboard_device_time ON edge_dashboard_device(at);
CREATE TABLE IF NOT EXISTS edge_dashboard_samples(
    at INTEGER PRIMARY KEY, queued INTEGER NOT NULL, running INTEGER NOT NULL,
    observations INTEGER, fleet INTEGER, stored_bytes INTEGER
);
CREATE TABLE IF NOT EXISTS edge_dashboard_recovery(
    at REAL NOT NULL, job TEXT NOT NULL, attempt INTEGER NOT NULL, outcome TEXT NOT NULL,
    PRIMARY KEY(job, attempt)
);
CREATE INDEX IF NOT EXISTS edge_dashboard_recovery_time ON edge_dashboard_recovery(at);
""" + scheduling.SCHEMA
CAMPAIGNS = {
    'state-ablation': ('Feature ablation', 'Compare matched fits with individual telemetry features removed.'),
    'thermal-history': ('Thermal history', 'Test gradients, earlier thermal slope and time-of-day inputs.'),
    'rolling-origin': ('Rolling-origin evaluation', 'Move the training cutoff earlier and compare subsequent visits.'),
    'charging-response': ('Charging response', 'Compare electrical and battery signals during Level 1 charging.'),
    'regularization-sensitivity': ('Regularization sensitivity', 'Compare four penalties on original and expanded features.'),
    'mild-regime': ('Mild-temperature regime', 'Evaluate the matched mild ambient-temperature cohort.'),
    'cold-regime': ('Cold-temperature regime', 'Evaluate the matched cold ambient-temperature cohort.'),
    'paired-study': ('Physics-informed and residual fits', 'Compare residual families against the matched physical forecast.'),
    'neural-training': ('Neural residual learning', 'Fit the existing six-unit ReLU residual model.'),
    'ghost-live-mobile-v1': ('Live sensitivity', 'Fresh Level 1 forecast sensitivity; no measured outcome or production eligibility.'),
    'independent-replay': ('Independent validation', 'Replay mobile outputs against the Pi reference.'),
}
WORK_FEATURES = {
    'soc_pct': 'Centered SOC', 'module_min_c': 'Module spread and thermal slope',
    'module_max_c': 'Module spread', 'cabin_c': 'Cabin gradient',
    'ambient_c': 'Cabin gradient and ambient slope', 'charger_power_kw': 'Charging input',
}
PRODUCTION_INPUTS = frozenset(('module_min_c', 'module_max_c', 'ambient_c', 'charger_power_kw'))
BENCHMARKS = [
    {'device': 'SM-S938U1', 'workload': 'Retained ReLU replay · timing repetitions', 'date': '2026-12-05',
     'cpu': cpu, 'backend': 'OpenGL ES GPU', 'renderer': 'Adreno 830', 'rows': rows,
     'dispatch': dispatch, 'total': total, 'gap': .000004039150852, 'tolerance': .0005,
     'result': 'Hardware verified · current run below dispatch margin'}
    for rows, cpu, dispatch, total in [(256, 4.383229, 7.240885, 26.131406),
       (1024, 2.621510, 1.529895, 5.834219), (8192, 15.796407, 3.630833, 14.840000)]
] + [
    {'device': 'SM-S938U1', 'workload': workload, 'date': '2026-12-05', 'cpu': cpu,
     'backend': 'Qualcomm HTP', 'renderer': 'QNN / LiteRT · 3 of 3 nodes delegated',
     'rows': 1024, 'warm_batch': duration, 'gap': gap, 'tolerance': .005, 'result': result}
    for workload, cpu, duration, gap, result in [
      ('QNN full graph', 2.088783, 4.067242, .015598297, 'Numerical tolerance exceeded'),
      ('QNN residual graph · baseline added on CPU', 1.991218, 5.013885,
       .000019073486, 'Numerically verified · slower than CPU')]
]


def parse(raw, default=None):
    try:
        return json.loads(raw) if raw is not None else default
    except (ValueError, TypeError):
        return default


def safe_metrics(value):
    if not isinstance(value, dict):
        return {}
    filtered = {key: value[key] for key, (lo, hi) in MOBILE_FIELDS.items()
                if type(value.get(key)) in (float, int) and lo <= value[key] <= hi}
    for key in TEXT_FIELDS:
        item = value.get(key)
        if isinstance(item, str) and 0 < len(item) <= 80 and item.isprintable():
            filtered[key] = item
    if type(value.get('gpu_dispatch')) is bool:
        filtered['gpu_dispatch'] = value['gpu_dispatch']
    return filtered


def record_device(db, worker, now, metrics):
    if metrics:
        db.execute('INSERT OR IGNORE INTO edge_dashboard_device VALUES(?,?,?)',
                   (worker, int(now // 120) * 120, json.dumps(metrics)))


def recover_events(db, now, max_attempts):
    db.execute("""INSERT OR IGNORE INTO edge_dashboard_recovery
        SELECT ?,id,attempts,CASE WHEN attempts>=? THEN 'Retry budget exhausted' ELSE 'Returned to queue' END
        FROM jobs WHERE state='leased' AND expires<=?""", (now, max_attempts, now))


def prepare_sample(db, path, now):
    bucket = int(now // 300)*300
    if db.execute('SELECT 1 FROM edge_dashboard_samples WHERE at=?', (bucket,)).fetchone():
        return None
    snapshot = registry.status(path) if path else {}
    coverage = snapshot.get('coverage', {})
    fleet = None
    if path and snapshot.get('fleet'):
        try:
            with closing(registry.readonly(path)) as con:
                fleet = con.execute("SELECT count(*) FROM observations WHERE vehicle=? AND source='tessie_fleet'",
                                    (registry.latest_vehicle(),)).fetchone()[0]
        except sqlite3.Error:
            pass
    return (bucket, sum(r['records'] for r in coverage.values()) if coverage else None, fleet,
            path.stat().st_size if path and path.exists() else None)


def record_prepared_sample(db, sample, now):
    if sample is None:return
    bucket, observations, fleet, stored_bytes = sample
    if db.execute('SELECT 1 FROM edge_dashboard_samples WHERE at=?', (bucket,)).fetchone():return
    counts = dict(db.execute("SELECT state,count(*) FROM jobs WHERE state IN ('queued','leased') GROUP BY state"))
    db.execute('INSERT INTO edge_dashboard_samples VALUES(?,?,?,?,?,?)',
               (bucket, counts.get('queued', 0), counts.get('leased', 0), observations, fleet, stored_bytes))
    cutoff = now - 32*86400
    db.execute('DELETE FROM edge_dashboard_device WHERE at<?', (cutoff,))
    db.execute('DELETE FROM edge_dashboard_samples WHERE at<?', (cutoff,))


def record_sample(db, path, now):
    # Compatibility for existing callers; production uses the two-phase form.
    record_prepared_sample(db, prepare_sample(db,path,now),now)


def desktop_status(path, now, *, snapshot=None):
    try:
        if snapshot is None:
            snapshot = json.loads(path.read_text(encoding='utf-8'))
        desktop = snapshot.get('desktop') or {}
        worker = desktop.get('worker') or {}
        history = desktop.get('hardware') or []
        latest = history[-1] if isinstance(history, list) and history else (
            history.get('latest', {}) if isinstance(history, dict) else {})
        gpu = latest.get('gpu') or {}
        seen = snapshot.get('connected_at') or 0
        transport_error = snapshot.get('transport_error')
        fresh = 0 <= now-seen <= 120 and not transport_error
        raw_state=worker.get('state','unknown')
        jobs=(desktop.get('discovery') or {}).get('jobs',[])
        current=next((j for j in [*jobs,*desktop.get('jobs',[])] if j.get('state')=='running'),None)
        pending=next((j for j in [*jobs,*desktop.get('jobs',[])] if j.get('state')=='queued'),None)
        if not fresh:
            state='disconnected'
        elif raw_state in ('failed','error'):
            state='failed'
        elif raw_state in ('throttled','paused','standby','blocked'):
            state='throttled'
        elif current or raw_state in ('working','running','computing','simulating'):
            state='computing'
        else:
            state='idle' if raw_state in ('idle','waiting') else 'connected'
        batch = desktop.get('last_batch') or {}
        reason=worker.get('reason') if fresh else 'Waiting for a verified Pi bridge heartbeat'
        if state=='computing' and current:
            reason=current.get('objective') or 'An enrolled historical development campaign is running'
        return {'device': 'TITAN X', 'seen': seen or None, 'stale': not fresh, 'state': state,
                'reason':reason,
                'backend': 'CUDA', 'worker_seen': worker.get('at'), 'current_job':public_compute(current),
                'next_eligible':public_compute(pending) if fresh and state!='throttled' else None,
                'next_when_available':public_compute(pending) if not fresh or state=='throttled' else None,
                'last_successful_result':desktop.get('latest_success'),
                'hardware_at': latest.get('at'), 'gpu': gpu.get('model'), 'driver': gpu.get('driver'),
                'cpu_pct':latest.get('cpu_pct'),'gpu_utilization_pct':gpu.get('utilization_pct'),
                'npu_utilization_pct':None,'last_cuda_at': batch.get('at')}
    except (OSError, ValueError, TypeError, AttributeError):
        return {'device': 'TITAN X', 'stale': True, 'state': 'unavailable', 'backend': 'CUDA'}


def public_compute(job):
    if job is None:
        return None
    return {k:job.get(k) for k in ('id','kind','objective','state','done','total','backend')}


def worker_status(db,worker,now):
    capabilities=worker.get('monitoring',{})
    latest=db.execute("""SELECT id,submitted,receipt FROM jobs WHERE worker=? AND state='finished'
                         ORDER BY submitted DESC LIMIT 1""",(worker['id'],)).fetchone()
    active=db.execute("""SELECT j.*,s.spec,a.accepted_at FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id
         LEFT JOIN edge_job_attempts a ON a.job=j.id AND a.attempt=j.attempts
         WHERE j.worker=? AND j.state='leased' AND j.expires>? LIMIT 1""",(worker['id'],now)).fetchone()
    candidate=None if worker.get('stale') else scheduling.next_job(db,worker['id'],worker)
    if worker.get('stale'):
        state, reason = 'disconnected','No authenticated heartbeat in the last two minutes'
    elif worker['tier']==0 or (active and not scheduling.tier_allows(active,worker['tier'])):
        state, reason = 'throttled',capabilities.get('reason') or 'Device policy restricts this workload'
    elif active and active['accepted_at'] is not None:
        state, reason = 'computing',None
    elif active or candidate:
        state, reason = 'connected','Awaiting assignment acceptance' if active else 'Compatible work is ready to claim'
    else:
        failed=db.execute("""SELECT at FROM edge_dashboard_recovery r JOIN edge_job_attempts a
                             USING(job,attempt) WHERE outcome='Retry budget exhausted' AND a.worker=?
                             ORDER BY at DESC LIMIT 1""",(worker['id'],)).fetchone()
        if failed and (not latest or failed[0]>latest['submitted']) and now-failed[0]<=3600:
            state,reason='failed','The last assignment exhausted its lease retry budget'
        else:
            state='idle'
            reason=('Queued work requires a different protocol or power tier' if db.execute(
                    "SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone()
                    else 'No new compatible study meets the historical evidence and novelty gates')
    def assignment(row):
        if row is None:
            return None
        model=parse(row['spec'],{}).get('model',{})
        return {'id':row['id'],'kind':row['kind'],'purpose':model.get('question'),
                'campaign':model.get('campaign'),'checkpoint':row['checkpoint'],
                'progress_total':len(model.get('families',{})) or None}
    last=None
    if latest:
        receipt=parse(latest['receipt'],{})
        candidates=receipt.get('development_candidates') or {}
        baseline=(receipt.get('development_baselines') or {}).get('production',{}).get('day_balanced_mae')
        values=[m.get('day_balanced_mae') for m in candidates.values() if m.get('day_balanced_mae') is not None]
        last={'id':latest['id'],'at':latest['submitted'],'backend':receipt.get('backend'),
              'validation':receipt.get('validation'),'decision':receipt.get('decision'),
              'paired_mae_gain':baseline-min(values) if baseline is not None and values else None,
              'comparison_units':receipt.get('units'),'reference_baseline':receipt.get('reference_baseline'),
              'campaign':receipt.get('campaign')}
    deferred=(scheduling.next_job(db,worker['id'],worker,include_throttled=True) if candidate is None else None)
    return {'state':state,'idle_reason':reason,'current_job':assignment(active),'next_eligible':assignment(candidate),
            'next_when_available':assignment(deferred),'last_successful_result':last}


JOB_COLUMNS = """j.id,j.dataset,j.kind,j.state,j.profile,j.priority,j.worker,j.expires,j.attempts,
 j.checkpoint,j.submitted,j.receipt,j.result,s.created,s.scope,s.horizon,s.spec"""


def job_record(row, include_families=False):
    result = {k: row[k] for k in row.keys() if k not in ('receipt', 'spec', 'result')}
    spec = parse(row['spec'], {})
    receipt = parse(row['receipt'], {})
    model = spec.get('model', {})
    result.update(campaign=model.get('campaign') or {'study':'paired-study', 'train':'neural-training',
                  'replay':'independent-replay'}.get(row['kind']),
                  scope=spec.get('scope') or receipt.get('scope') or row['scope'],
                  horizon=spec.get('horizon') or receipt.get('horizon') or row['horizon'],
                  schema=model.get('feature_schema') or receipt.get('feature_schema'),
                  batch_rows=len(spec.get('rows', [])) or receipt.get('train_rows') or receipt.get('inferences') or None,
                  families=model.get('families', {}) if include_families else list(model.get('families', {})),
                  purpose=model.get('purpose'), tier=model.get('tier'), question=model.get('question'),
                  partitions=model.get('partitions'), required=model.get('required', []),
                  progress_total=len(model.get('families', {})) or receipt.get('steps') or None,
                  backend=receipt.get('backend') or ('ARM CPU' if row['kind'] in ('study','train') else None),
                  validation=receipt.get('validation'), duration_ms=receipt.get('duration_ms'),
                  verification_ms=receipt.get('verification_ms'), compute_ns=receipt.get('compute_ns'),
                  inferences=receipt.get('inferences'), backend_reason=receipt.get('backend_reason'))
    return result, receipt


def live(db, root, feature_path, now, started):
    counts = dict(db.execute("""SELECT CASE WHEN state='leased' AND expires<=? THEN 'expired' ELSE state END,count(*)
        FROM jobs GROUP BY 1""", (now,)))
    for state in ('queued', 'leased', 'finished',
                  'failed', 'cancelled', 'expired',
                  'superseded'):
        counts.setdefault(state, 0)
    pipeline = dict(db.execute("""SELECT key,value FROM edge_science_state
        WHERE key NOT IN ('v9_accelerator_acceptance','intelligence_accelerator_acceptance')"""))
    workers = []
    for r in db.execute('SELECT * FROM workers ORDER BY seen DESC LIMIT 32'):
        info = parse(r['capabilities'], {})
        worker={'id':r['id'],'seen':r['seen'],'stale':not 0 <= now-r['seen'] <= 120,**info}
        worker.update(worker_status(db,worker,now))
        workers.append(worker)
    jobs = []
    for row in db.execute(f"""SELECT {JOB_COLUMNS} FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id
        WHERE j.state IN ('queued','leased','failed','cancelled') ORDER BY j.priority DESC LIMIT 48"""):
        job, _ = job_record(row)
        if job['state'] == 'leased' and job['expires'] <= now:
            job['state'] = 'expired'
        jobs.append(job)
    shadow = Counter()
    for table in ('edge_shadow_issues','edge_feature_shadow_issues'):
        shadow.update(dict(db.execute(f'SELECT status,count(*) FROM {table} GROUP BY status')))
    receipts = [dict(row) for row in db.execute("""SELECT id,worker,kind,submitted,
        json_extract(receipt,'$.validation') validation,json_extract(receipt,'$.backend') backend
        FROM jobs WHERE submitted IS NOT NULL ORDER BY submitted DESC LIMIT 10""")]
    queue_campaigns = sorted({job['campaign'] for job in jobs if job['state'] in ('queued','leased') and job['campaign']})
    unified = []
    budget = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='intelligence_opportunities'").fetchone():
        unified = [{'domain':r[0],'model':r[1],'horizon_minutes':r[2],'state':r[3],**parse(r[4],{})}
                   for r in db.execute("""SELECT domain,model_name,horizon,state,evidence
                                          FROM intelligence_opportunities ORDER BY domain,model_name LIMIT 64""")]
        budget = intelligence.backlog(db,now)
    supply = parse(pipeline.get('v4_supply_status'), {}) or {}
    if (not isinstance(supply,dict) or type(supply.get('at')) not in (float,int)
            or not 0 <= now-supply['at'] <= 180):
        supply = {'state':'unknown_or_stale'}
    return {'at': now, 'started_at': started, 'counts': counts, 'workers': workers, 'jobs': jobs,
            'research_supply':supply,
            'activity': receipts, 'desktop': desktop_status(root/'snapshot.json', now), 'shadow': dict(shadow),
            'telemetry': registry.status(feature_path) if feature_path else {}, 'pipeline': pipeline,
            'active_campaigns': queue_campaigns, 'health': health(root, now),
            'intelligence_opportunities':unified,'intelligence_backlog':budget}


@lru_cache(maxsize=4)
def system_probe(_minute):
    try:
        uptime = float(Path('/proc/uptime').read_text().split()[0])
        rss = next(int(line.split()[1]) for line in Path('/proc/self/status').read_text().splitlines()
                   if line.startswith('VmRSS:'))
        return {'host_uptime_s': uptime, 'edge_rss_kib': rss}
    except (ValueError, OSError, StopIteration):
        return {}


@lru_cache(maxsize=3)
def units(_minute):
    values = {}
    groups = [
       (['--user'], {'edge':'ghost-edge.service', 'registry':'ghost-telemetry-registry.timer',
                    'fleet':'ghost-tessie-fleet.service'}),
       ([], {'reconcile':'ghost-tessie-history.service','history_timer':'ghost-tessie-history.timer'}),
    ]
    for flags, names in groups:
        try:
            result = subprocess.run(['systemctl',*flags,'show','-p','Id','-p','ActiveState',
                '-p','SubState','-p','Result',*names.values()], capture_output=True,text=True,timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            continue
        reverse={v:k for k,v in names.items()}
        for block in result.stdout.split('\n\n'):
            fields=dict(line.split('=',1) for line in block.splitlines() if '=' in line)
            if fields.get('Id') not in reverse:
                continue
            status = fields.get('ActiveState','Unknown')
            if fields.get('Result') and fields['Id']=='ghost-tessie-history.service':
                status='Last run '+fields['Result']
            elif fields.get('SubState'):
                status+=' \u00b7 '+fields['SubState']
            values[reverse[fields['Id']]]=status
    return values


def health(root, now):
    integrity=None
    try:
        integrity=parse((root/'edge-dashboard-integrity.json').read_text(encoding='utf-8'),{})
    except OSError:
        pass
    return {**system_probe(int(now//60)), 'free_bytes': shutil.disk_usage(root).free,
            'units': units(int(now//60)), 'integrity': integrity,
            'edge_database_bytes': (root/'edge.sqlite3').stat().st_size}


def science_view(db, feature_path, now):
    records = []
    for row in db.execute(f"""SELECT {JOB_COLUMNS} FROM jobs j LEFT JOIN edge_studies s ON s.id=j.id
        ORDER BY COALESCE(j.submitted,s.created,0) DESC LIMIT 160"""):
        job, receipt = job_record(row, True)
        coefficients = []
        selection = receipt.get('selected_family')
        definition = job['families'].get(selection) if isinstance(job['families'], dict) else None
        if isinstance(definition, dict) and selection:
            weights = (parse(row['result'], {}).get('solutions') or {}).get(selection, [])
            columns = parse(row['spec'], {}).get('model', {}).get('columns', [])
            for index, weight in zip(definition.get('indices', []), weights):
                if 0 <= index < len(columns):
                    coefficients.append({'family': selection, 'feature': columns[index], 'weight': weight})
        records.append({'job': job, 'receipt': receipt, 'coefficients': coefficients})
    fits, predictions = db.execute("""SELECT
        coalesce(sum(CASE WHEN kind='study' AND json_extract(receipt,'$.validation')='PI_RIDGE_CERTIFIED'
             THEN json_extract(receipt,'$.candidate_count') ELSE 0 END),0),
        coalesce(sum(CASE WHEN kind='replay' AND json_extract(receipt,'$.validation') IN ('PI_REPLAY_VERIFIED','PI_TRAJECTORY_REPLAY_VERIFIED')
             THEN json_extract(receipt,'$.inferences') ELSE 0 END),0)
        FROM jobs WHERE state='finished'""").fetchone()
    models = [dict(r) for r in db.execute("""SELECT id,scope,horizon,family,registered,source_job,origin,width,
        json_extract(selection,'$.feature_schema') feature_schema FROM edge_shadow_models
        ORDER BY registered DESC LIMIT 64""")]
    issues = []
    for table in ('edge_shadow_issues','edge_feature_shadow_issues'):
        issues.extend(dict(r) for r in db.execute(f"""SELECT issue_id,model,scope,horizon,regime,issued,target,
            production_model,production,prediction,width,status,reason,actual,actual_at,resolved
            FROM {table} ORDER BY issued DESC LIMIT 90"""))
    issues.sort(key=lambda x:x['issued'], reverse=True)
    recovery = [dict(row) for row in db.execute('SELECT * FROM edge_dashboard_recovery ORDER BY at DESC LIMIT 40')]
    acceptance = db.execute("SELECT value FROM edge_science_state WHERE key='v9_accelerator_acceptance'").fetchone()
    intelligence_accelerators = db.execute("""SELECT value FROM edge_science_state
        WHERE key='intelligence_accelerator_acceptance'""").fetchone()
    return {'at': now, 'records': records, 'campaign_labels': CAMPAIGNS, 'models': models, 'issues': issues,
            'benchmarks': BENCHMARKS, 'fits': fits, 'predictions': predictions, 'recovery': recovery,
            'accelerator_acceptance': parse(acceptance[0], {}) if acceptance else None,
            'intelligence_accelerator_acceptance': parse(intelligence_accelerators[0], {}) if intelligence_accelerators else None,
            'candidate_jobs': db.execute("SELECT count(*) FROM jobs WHERE json_extract(receipt,'$.prospective_eligible')=1").fetchone()[0],
            'registered': db.execute('SELECT count(*) FROM edge_shadow_models').fetchone()[0]}


def history(db, now, period):
    seconds = RANGES[period]
    start = now-seconds if seconds else 0
    if seconds is None:
        earliest = [db.execute(sql).fetchone()[0] for sql in (
            'SELECT min(submitted) FROM jobs','SELECT min(at) FROM edge_dashboard_samples',
            'SELECT min(registered) FROM edge_shadow_models')]
        start = min((n for n in earliest if n is not None), default=now-3600)
    step = max(60, math.ceil((now-start)/100/60)*60)
    series = [dict(row) for row in db.execute("""SELECT (CAST(submitted/? AS INTEGER)*?) at,count(*) jobs,
        sum(CASE WHEN json_extract(receipt,'$.validation')='PI_RIDGE_CERTIFIED'
            THEN coalesce(json_extract(receipt,'$.candidate_count'),0) ELSE 0 END) fits,
        sum(CASE WHEN json_extract(receipt,'$.validation')
            IN ('PI_REPLAY_VERIFIED',
                'PI_TRAJECTORY_REPLAY_VERIFIED')
            THEN coalesce(json_extract(receipt,'$.inferences'),0) ELSE 0 END) predictions,
        sum(json_extract(receipt,'$.backend')='ARM CPU') cpu,
        sum(json_extract(receipt,'$.backend') IN ('OpenGL ES GPU','NVIDIA CUDA')) gpu,
        avg(json_extract(receipt,'$.duration_ms')) compute_ms FROM jobs WHERE submitted>=? GROUP BY 1 ORDER BY 1""",
        (step,step,start))]
    for name, query in [('candidates','SELECT registered at FROM edge_shadow_models'),
                         ('campaigns','SELECT created at FROM edge_studies'),
                         ('scored',"""SELECT resolved at FROM edge_shadow_issues WHERE status='SCORED'
                         UNION ALL SELECT resolved at FROM edge_feature_shadow_issues WHERE status='SCORED'""")]:
        points = db.execute(f'SELECT CAST(at/? AS INTEGER)*?,count(*) FROM ({query}) WHERE at>=? GROUP BY 1',
                            (step,step,start))
        by_time = {r['at']:r for r in series}
        for at,count in points:
            if at not in by_time:
                by_time[at] = {'at': at}
                series.append(by_time[at])
            by_time[at][name] = count
    samples = [dict(r) for r in db.execute("""SELECT at,queued,running,observations,fleet,stored_bytes
        FROM edge_dashboard_samples WHERE at IN (SELECT max(at) FROM edge_dashboard_samples WHERE at>=?
          GROUP BY CAST(at/? AS INTEGER)) ORDER BY at""",(start,step))]
    devices = {}
    for row in db.execute("""SELECT s.worker,s.at,s.metrics FROM edge_dashboard_device s JOIN (
        SELECT worker,max(at) at FROM edge_dashboard_device WHERE at>=? GROUP BY worker,CAST(at/? AS INTEGER)
        ) grouped ON grouped.at=s.at AND grouped.worker=s.worker ORDER BY s.at DESC LIMIT 1200""",(start,step)):
        devices.setdefault(row['worker'],[]).append({'at':row['at'], **parse(row['metrics'],{})})
    return {'at': now, 'start': start, 'step': step, 'events': sorted(series,key=lambda r:r['at']),
            'samples': samples, 'devices': devices}


@lru_cache(maxsize=8)
def historical_sample(path, vehicle, source, revision):
    with closing(registry.readonly(path)) as db:
        counts = Counter()
        number = 0
        for payload, in db.execute("""SELECT signals FROM observations
            WHERE vehicle=? AND source=? ORDER BY measured DESC LIMIT 96""", (vehicle, source)):
            counts.update(registry.decode_signals(payload).keys())
            number += 1
        return number, counts


@lru_cache(maxsize=3)
def telemetry_view(path, minute):
    if not path or not path.exists():
        return {'signals': [], 'coverage': {}}
    status = registry.status(path)
    coverage = status.get('coverage', {})
    with closing(registry.readonly(path)) as db:
        vehicle = registry.latest_vehicle()
        sources = tuple(sorted(set(coverage)|{'tessie_fleet'}))
        bins = {}
        fields = {}
        last = {}
        for source in sources:
            if source in ('tessie_history', 'tessie_reconciled'):
                marker = coverage.get(source, {})
                bins[source], fields[source] = historical_sample(
                    path, vehicle, source, (marker.get('records'), marker.get('last')))
                continue
            selected = db.execute("""SELECT measured,available,signals FROM observations
                WHERE vehicle=? AND source=? ORDER BY measured DESC LIMIT 40""",(vehicle,source)).fetchall()
            bins[source] = len(selected)
            counts = Counter()
            for measured, available, payload in selected:
                values = registry.decode_signals(payload)
                counts.update(values.keys())
                for name, (value, key, stamp) in values.items():
                    if source not in ('tessie_history','tessie_reconciled') and stamp <= time.time():
                        point = last.get(name)
                        if point is None or stamp > point['at']:
                            last[name] = {'value': value,'at':stamp,'ingested':available,'source':source,'field':key}
            fields[source] = counts
        fleet = db.execute('SELECT count(*) FROM observations WHERE vehicle=? AND source=?',
                           (vehicle,'tessie_fleet')).fetchone()[0]
    signals = [{'id':name,'unit':unit,'wire_field':key,'current':last.get(name),
                'samples':{source:fields[source][name] for source in sources},
                'research':WORK_FEATURES.get(name), 'production':name in PRODUCTION_INPUTS}
               for name,(_,key,unit,_) in registry.FIELDS.items()]
    return {'status':status, 'coverage':coverage, 'signals':signals, 'sources':bins, 'fleet_count':fleet,
            'storage_bytes':path.stat().st_size, 'feature_schema':registry.VERSION}


def desktop_research_view(root, now):
    """Expose campaign receipts but keep private archive observation rows on the Pi."""
    live={}
    try:
        path=root/'snapshot.json'
        if path.stat().st_size <= 2*1024*1024:
            snapshot=json.loads(path.read_text(encoding='utf-8'))
            desktop=snapshot.get('desktop') or {}
            payload=desktop.get('native_research')
            if payload and payload.get('protocol')==1:
                hardware=desktop.get('hardware') or []
                recent=hardware[-1] if isinstance(hardware,list) and hardware else (
                    hardware.get('latest') or {} if isinstance(hardware,dict) else {})
                gpu=recent.get('gpu') or {}
                fields=('temperature_c','power_w','used_mib','total_mib','utilization_pct')
                live={'native_live':{**payload,'worker':desktop_status(path,now,snapshot=snapshot),
                                     'gpu':{'at':recent.get('at'),**{k:gpu.get(k) for k in fields}}}}
    except (OSError,ValueError,AttributeError):
        pass
    if live:
        receipt=root/'titan-native-pi-verification.json'
        try:
            if receipt.stat().st_size <= 64*1024:
                live['native_live']['pi_verification']=json.loads(receipt.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            pass
    path=root/'titan-discovery-agenda.json'
    try:
        agenda=json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'at':now, 'available':False, **live}
    result={k:agenda.get(k) for k in ('policy','created','updated_at','parent','coverage',
        'promotion','ensemble','generation_reason','last_gpu_work','desktop_seen','exploration','compute_backlog','paired_comparisons')}
    result.update(live)
    result['available']=True
    result['at']=now
    result['arms']=[{k:v for k,v in arm.items() if k!='manifest'} for arm in agenda['arms']]
    samples=sorted((float(at),gpu) for at,gpu in agenda['samples'].items())
    stride=max(1, len(samples)//140)
    selected=samples[::stride]
    if samples and selected[-1]!=samples[-1]:
        selected.append(samples[-1])
    result['samples']=[{'at':at,**values} for at,values in selected]
    for key, name in (('retention_probe','titan-retention-profile.json'),
                      ('native_validation','titan-native-validation.json')):
        try:
            evidence = root/name
            if evidence.stat().st_size > 384*1024:
                continue
            receipt = json.loads(evidence.read_text(encoding='utf-8'))
            if receipt.get('status') in ('complete','bounded_partial'):
                result[key] = receipt
        except (OSError, ValueError, AttributeError):
            continue
    return result
