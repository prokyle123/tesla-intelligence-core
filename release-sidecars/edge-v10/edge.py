"""Private mobile adapter for the Pi Research Lab archive. All outputs are shadow."""
import argparse
from contextlib import ExitStack, closing, contextmanager
from functools import lru_cache
import fcntl
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time

from flask import Flask, abort, jsonify, request, Response
from ghost_tesla_ai.research_lab import archive, thermal_fit
import edge_dashboard as dashboard
import edge_science as science
import edge_campaign as campaign
import edge_sparse as sparse
import edge_dense
import edge_failures
import v9_replay
import genesis_neural
import intelligence_research as intelligence
import edge_exploration
import edge_scheduling as scheduling
from ghost_tesla_ai import telemetry_registry as registry

VERSION = 'edge-thermal-relu-v1'
SCHEMA = 'archive-thermal-features-v1'
WIDTH = 6
WEIGHTS = 5 * WIDTH + 1
LEASE = 1800
MAX_ATTEMPTS = 5
ROOT = Path('/var/lib/ghost-research-lab-pi')
TAILNET = ipaddress.ip_network('100.64.0.0/10')
HEX = re.compile('[0-9a-f]{64}')
DEVICE = re.compile('[a-zA-Z0-9 ._/-]{1,80}')


def encode(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def calculate(row, weights):
    return row[3] + weights[-1] + sum(
        weights[4 * WIDTH + j] * max(0, weights[4 * j + 3] + sum(
            weights[4 * j + i] * row[i] for i in range(3)))
        for j in range(WIDTH))


def reference_fit(rows, model):
    """Reproduce the requested optimizer on the authoritative training split."""
    state = model['seed'] + 1
    weights = []
    for i in range(WEIGHTS):
        state = state * 48271 % 2147483647
        weights.append(0.0 if i == WEIGHTS-1 else .36 * state / 2147483647 - .18)
    initial = weights[:]
    if model.get('policy') == edge_dense.POLICY:
        return initial,edge_dense.reference(rows,model,initial)
    for _ in range(model['epochs']):
        gradient = [0.] * WEIGHTS
        for row in rows:
            hidden = [max(0., sum(weights[4*j+i]*row[i] for i in range(3)) + weights[4*j+3])
                      for j in range(WIDTH)]
            error = weights[-1] + row[3] - row[4]
            for j in range(WIDTH):
                error += weights[4*WIDTH+j] * hidden[j]
            derivative = max(-2., min(2., error))
            gradient[-1] += derivative
            for j, activation in enumerate(hidden):
                out = 4*WIDTH+j
                gradient[out] += derivative * activation
                if activation > 0:
                    slope = derivative * weights[out]
                    for i in range(3):
                        gradient[4*j+i] += slope * row[i]
                    gradient[4*j+3] += slope
        for i, old in enumerate(weights):
            penalty = 0. if i == WEIGHTS-1 else model['regularization']*old
            weights[i] -= model['learning_rate'] * (gradient[i]/len(rows) + penalty)
    return initial, weights


@lru_cache(maxsize=20)
def cohort(manifest):
    item = json.loads(manifest)
    archive.validate(item)
    split = thermal_fit.partitions(item)
    if split is None or min(map(len, split)) < 5:
        raise ValueError('insufficient separated visits')
    horizon = archive.HORIZONS[item['label']]
    fit = archive.fit(split[0], item['scope'] == 'level1', horizon=horizon)

    def features(rows):
        return [[(r[2]-r[3])/40, r[4]/2, (r[2]-50)/40,
                 archive.predict(r, fit['rate'], fit['heat'], horizon=horizon) + fit['residual'],
                 r[-1]] for r in rows]

    return item, tuple(map(features, split)), fit


@lru_cache(maxsize=128)
def time_forward(original, latest, submitted, weights_json):
    """Score later visits using parameters frozen before those visits began."""
    item, _, fit = cohort(original)
    observed = [r for r in json.loads(latest)['rows'] if r[0] >= submitted]
    if len({int(r[0] // 86400) for r in observed}) < 5:
        return {'state': 'awaiting five later archive days'}
    weights = json.loads(weights_json)
    horizon = archive.HORIZONS[item['label']]
    loss, baseline_loss = [], []
    for r in observed:
        baseline = archive.predict(r, fit['rate'], fit['heat'], horizon=horizon) + fit['residual']
        row = ((r[2]-r[3])/40, r[4]/2, (r[2]-50)/40, baseline)
        loss.append(r[-1]-calculate(row, weights))
        baseline_loss.append(r[-1]-baseline)
    return {'state': 'frozen model scored on later archived visits',
            'candidate': archive.metrics(loss), 'physical_baseline': archive.metrics(baseline_loss)}


@lru_cache(maxsize=128)
def enrolled(address, minute):
    try:
        ip = ipaddress.ip_address(address)
        if ip not in TAILNET:
            return False
        result = subprocess.run(['/usr/bin/tailscale', 'whois', '--json', address],
                                capture_output=True, check=True, timeout=2)
        node = json.loads(result.stdout).get('Node') or {}
        return bool(node.get('ID')) and not node.get('Expired', False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


DATABASE = """
CREATE TABLE IF NOT EXISTS workers(
 id TEXT PRIMARY KEY, seen REAL NOT NULL, capabilities TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL, kind TEXT NOT NULL, profile INTEGER NOT NULL,
 priority INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'queued', worker TEXT, lease TEXT,
 expires REAL, attempts INTEGER NOT NULL DEFAULT 0, checkpoint INTEGER NOT NULL DEFAULT 0,
 parent TEXT, result TEXT, submitted REAL, receipt TEXT);
CREATE INDEX IF NOT EXISTS jobs_next ON jobs(state, priority);
CREATE TABLE IF NOT EXISTS edge_job_timing (
 job TEXT PRIMARY KEY REFERENCES jobs(id), first_claim_at REAL NOT NULL);
"""


def create_app(root=ROOT, peer_check=enrolled, clock=time.time, *, continuous=False, ledger_path=science.LEDGER,
               feature_path=None):
    app = Flask(__name__)
    if feature_path is None and root == ROOT:
        feature_path = registry.STORE
    app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
    started_at = clock()

    @app.errorhandler(sqlite3.OperationalError)
    def database_busy(error):
        if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():
            logging.error('EDGE SQLite operation failed: %s',type(error).__name__)
            return jsonify(error='research state unavailable'),500
        return jsonify(error='research state busy'),503,{'Retry-After':'2'}

    @contextmanager
    def connect(write=False):
        with closing(sqlite3.connect(root/'edge.sqlite3', timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db

    with closing(sqlite3.connect(root/'edge.sqlite3')) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(DATABASE + science.SCHEMA + dashboard.SCHEMA + intelligence.SCHEMA)

    @contextmanager
    def archives():
        path = (root/'archive.sqlite3').resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(path, uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            yield db

    def manifest(identifier):
        with archives() as db:
            row = db.execute('SELECT manifest FROM archive_replays WHERE id=?', (identifier,)).fetchone()
        if row is None:
            abort(409)
        return row[0]

    @lru_cache(maxsize=1)
    def available(minute):
        with archives() as db:
            rows = db.execute('''SELECT id,manifest FROM archive_replays a WHERE id=(
                SELECT id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
                ORDER BY b.last_end DESC,b.id LIMIT 1) AND scope IN ('parked','level1')
                ORDER BY label,scope''').fetchall()
        datasets = []
        for identifier, source in rows:
            try:
                item, _, _ = cohort(source)
            except ValueError:
                continue
            priority = 100 if item['label'] == 'h1' else 80
            datasets.append((identifier, priority))
        return datasets

    def plan(db, datasets):
        current = {identifier for identifier, _ in datasets}
        for row in db.execute("SELECT DISTINCT dataset FROM jobs WHERE state IN ('queued','leased')"):
            if row[0] not in current:
                db.execute("UPDATE jobs SET state='superseded' WHERE dataset=? AND state='queued'", (row[0],))
        for dataset, priority in datasets:
            for profile in (0, 1, 2):
                job = digest(encode([VERSION, dataset, 'train', profile]))
                db.execute('INSERT OR IGNORE INTO jobs(id,dataset,kind,profile,priority) VALUES(?,?,?,?,?)',
                           (job, dataset, 'train', profile, priority-profile*4))

    def spec(db, job):
        assignment = db.execute('SELECT spec FROM edge_studies WHERE id=?',(job['id'],)).fetchone()
        if assignment:
            return json.loads(assignment[0])
        item, (train, calibration, _), _ = cohort(manifest(job['dataset']))
        model = {'version': VERSION, 'width': WIDTH}
        if job['kind'] == 'train':
            model.update(epochs=(160, 240, 400)[job['profile']],
                         learning_rate=(.012, .007, .004)[job['profile']],
                         regularization=(.005, .02, .06)[job['profile']],
                         seed=int(job['id'][:7], 16))
            rows = train
        else:
            parent = db.execute('SELECT result FROM jobs WHERE id=?', (job['parent'],)).fetchone()
            model['weights'] = json.loads(parent[0])['weights']
            # Labels stay on the Pi for independent replay.
            rows = [r[:4] for r in calibration]
        return {'schema': SCHEMA, 'dataset': job['dataset'], 'kind': job['kind'],
                'scope': item['scope'], 'horizon': item['label'], 'model': model, 'rows': rows}

    @app.before_request
    def restrict():
        if (request.headers.get('X-Forwarded-For') or request.headers.get('X-GHOST-Funnel-Authenticated')
                or not peer_check(request.remote_addr or '', int(clock() // 60))):
            abort(404)

    @app.after_request
    def private(response):
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        if request.endpoint == 'result' and response.status_code >= 400:
            app.logger.warning('EDGE result submission rejected (HTTP %s)',response.status_code)
        return response

    def auth():
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        if not HEX.fullmatch(supplied):
            abort(403)
        try:
            enrolled_workers = json.loads((root/'edge-workers.json').read_text())
        except OSError:
            abort(503)
        key = digest(supplied.encode())
        for worker, registration in enrolled_workers.items():
            if registration['peer'] == request.remote_addr and hmac.compare_digest(registration['sha256'], key):
                return worker
        abort(403)

    def body():
        value = request.get_json(silent=True)
        if type(value) is not dict:
            abort(400)
        return value

    def leased(db, worker, identifier, proof, now):
        if not isinstance(identifier, str) or not HEX.fullmatch(identifier):
            abort(400)
        job = db.execute('SELECT * FROM jobs WHERE id=?', (identifier,)).fetchone()
        if not job or job['worker'] != worker or not isinstance(proof, str) or not hmac.compare_digest(
                job['lease'] or '', proof):
            abort(409)
        if job['state'] != 'finished' and (job['state'] != 'leased' or job['expires'] <= now):
            abort(409)
        return job

    def renewal_deadline(db,job,now):
        timing=scheduling.attempt(db,job)
        if timing and timing['accepted_at'] is not None and job['kind']=='study' and (
                spec(db,job)['model'].get('protocol')==intelligence.POLICY):
            return min(now+LEASE,timing['accepted_at']+300)
        return now+LEASE

    @app.post('/api/edge/v1/poll')
    def poll():
        worker, data, now = auth(), body(), clock()
        device, tier, progress = data.get('device'), data.get('tier'), data.get('checkpoint', 0)
        if (data.get('version') != VERSION or not isinstance(device, str) or not DEVICE.fullmatch(device)
                or type(tier) is not int or not 0 <= tier <= 4
                or type(progress) is not int or not 0 <= progress <= 400):
            abort(400)
        supports_studies = data.get('study_protocol') == science.PROTOCOL
        expanded = supports_studies and data.get('feature_schema') == registry.VERSION
        trajectory_replay=data.get('replay_protocol')==v9_replay.PROTOCOL
        intelligence_class=('desktop' if worker=='titan-v10' else 'mobile') if (
            data.get('intelligence_protocol')==intelligence.POLICY and (expanded or worker=='titan-v10')) else ''
        def compatible(job):
            model=spec(db,job)['model'] if job['kind']=='study' else {}
            if model.get('protocol')==intelligence.POLICY:
                return model.get('worker_class')==intelligence_class
            if worker=='titan-v10':
                return False
            if job['kind']=='replay' and not trajectory_replay:
                return db.execute("""SELECT 1 FROM edge_studies WHERE id=?
                   AND json_extract(spec,'$.model.protocol')=?""",(job['id'],v9_replay.PROTOCOL)).fetchone() is None
            return job['kind']!='study' or (supports_studies and
                (expanded or model.get('protocol')!=campaign.PROTOCOL))
        capabilities = {'device': device, 'tier': tier, 'version': VERSION, 'training': 'CPU',
                        'study_protocol': science.PROTOCOL if supports_studies else None,
                        'feature_schema': registry.VERSION if expanded else None,
                        'replay_protocol':v9_replay.PROTOCOL if trajectory_replay else None,
                        'intelligence_class':intelligence_class or None}
        metrics = dashboard.safe_metrics(data.get('monitoring'))
        if metrics:
            capabilities['monitoring'] = metrics
        backends = data.get('accelerators', '')
        if isinstance(backends, str) and len(backends) <= 400:
            capabilities['accelerators'] = backends
        datasets = available(int(now // 60)) if tier and not continuous else ()
        with connect(True) as db:
            db.execute('INSERT OR REPLACE INTO workers VALUES(?,?,?)', (worker, now, encode(capabilities)))
            dashboard.record_device(db, worker, now, metrics)
            recycle_leases(db, now)
            if data.get('job'):
                job = leased(db, worker, data['job'], data.get('lease'), now)
                if job['state'] == 'finished':
                    return jsonify(receipt=json.loads(job['receipt']))
                if not compatible(job):
                    abort(409)
                eligible = scheduling.tier_allows(job,tier)
                expires=job['expires']
                if eligible:
                    scheduling.accept(db,job,now)
                    expires=renewal_deadline(db,job,now)
                    db.execute('UPDATE jobs SET expires=?,checkpoint=max(checkpoint,?) WHERE id=?',
                               (expires, progress, job['id']))
                return jsonify(job=job['id'], lease=job['lease'], expires=expires)
            if not tier:
                return jsonify(job=None)
            if not continuous:
                plan(db, datasets)
            active = db.execute("SELECT * FROM jobs WHERE state='leased' AND worker=?", (worker,)).fetchone()
            if active:
                # Recovery after the reply to a claim was lost.
                if not compatible(active) or not scheduling.tier_allows(active,tier):
                    return jsonify(job=None)
                expires=renewal_deadline(db,active,now)
                db.execute('UPDATE jobs SET expires=? WHERE id=?', (expires, active['id']))
                job = active
            else:
                job = scheduling.next_job(db,worker,capabilities)
                if not job:
                    return jsonify(job=None)
                proof = secrets.token_hex(32)
                db.execute("""UPDATE jobs SET state='leased', worker=?,lease=?,expires=?,attempts=attempts+1
                            WHERE id=?""", (worker, proof, now+LEASE, job['id']))
                db.execute('INSERT OR IGNORE INTO edge_job_timing VALUES(?,?)',(job['id'],now))
                job = db.execute('SELECT * FROM jobs WHERE id=?', (job['id'],)).fetchone()
                expires=job['expires']
                db.execute('INSERT INTO edge_job_attempts(job,attempt,worker,offered_at) VALUES(?,?,?,?)',
                           (job['id'],job['attempts'],worker,now))
            payload = encode(spec(db, job))
            return jsonify(job=job['id'], lease=job['lease'], expires=expires, dataset=job['dataset'],
                           kind=job['kind'], scope=json.loads(payload)['scope'], sha256=digest(payload))

    @app.get('/api/edge/v1/dataset/<identifier>')
    def dataset(identifier):
        worker = auth()
        timely = clock()
        with connect(True) as db:
            job = leased(db, worker, identifier, request.headers.get('X-Edge-Lease'), timely)
            payload = encode(spec(db, job))
            if job['state'] == 'leased':
                scheduling.accept(db,job,timely)
        return Response(gzip.compress(payload, mtime=0), mimetype='application/gzip')

    @app.post('/api/edge/v1/result')
    def result():
        worker, data, now = auth(), body(), clock()
        if not isinstance(data.get('job'), str):
            abort(400)
        verified_at = time.perf_counter()
        with connect() as db:
            job = leased(db, worker, data['job'], data.get('lease'), now)
            if job['state'] == 'finished':
                return jsonify(receipt=json.loads(job['receipt']))
            study = spec(db, job)
            if (data.get('dataset') != job['dataset'] or data.get('version') != VERSION
                    or data.get('sha256') != digest(encode(study))):
                abort(409)
            if job['kind']=='study':
                model_count=len(study['model']['families'])
                policy=study['model'].get('protocol')
                backend='Desktop CPU' if policy==intelligence.POLICY and worker=='titan-v10' else 'ARM CPU'
                if (data.get('backend')!=backend or type(data.get('duration_ms')) is not int
                        or not 1<=data['duration_ms']<=60000 or type(data.get('steps')) is not int
                        or data['steps']!=model_count or type(data.get('inferences')) is not int
                        or data['inferences']!=0):
                    abort(400)
                try:
                    if policy==intelligence.POLICY:
                        submitted=intelligence.verify(db,job,study,data,campaign.certify)
                    elif policy==campaign.PROTOCOL:
                        submitted=campaign.evaluate(db,job,study,data,science)
                    else:
                        submitted=science.evaluate(db,job,study,data)
                except ValueError:
                    abort(422)
                submitted.update(backend=backend,duration_ms=data['duration_ms'],steps=data['steps'],inferences=0,
                                 candidate_count=model_count)
                if type(data.get('compute_ns')) is int and 0<data['compute_ns']<=60_000_000_000:
                    submitted['compute_ns'] = data['compute_ns']
            elif study['model'].get('protocol')==v9_replay.PROTOCOL:
                stored=db.execute('SELECT calibration FROM edge_studies WHERE id=?',(job['id'],)).fetchone()
                try:
                    submitted=v9_replay.verify(study,json.loads(stored[0]),data,calculate,archive)
                except (ValueError,TypeError):
                    abort(422)
            elif study['model'].get('tier') == 'A':
                records = db.execute('SELECT calibration FROM edge_studies WHERE id=?',(job['id'],)).fetchone()
                evaluation = json.loads(records[0])
                submitted = validate_result(job,data,study,study['rows'],evaluation,())
                submitted.update(tier='A',purpose='exploratory',prospective_eligible=False,
                                 campaign=study['model']['campaign'],question=study['model']['question'],
                                 parent=study['model']['parent'],train_rows=len(study['rows']))
                if study['model'].get('policy') == edge_dense.POLICY:
                    linear = edge_dense.ridge_errors(study['rows'],evaluation)
                    neural = [row[-1]-calculate(row,data['weights']) for row in evaluation]
                    submitted.update(matched_ridge=archive.metrics(linear.tolist()),
                                     paired_days=edge_dense.grouped_comparison(study['model']['evaluation_days'],neural,linear),
                                     train_days=study['model']['train_days'],
                                     evaluation_days=study['model']['evaluation_days'],
                                     row_gradient_updates=data['steps']*len(study['rows']),
                                     design=study['model']['design'])
                parent = db.execute("SELECT receipt FROM jobs WHERE id=? AND state='finished'",
                                    (study['model']['parent'],)).fetchone()
                if parent:
                    comparison = json.loads(parent[0])
                    winner = comparison['selected_family']
                    submitted['matched_ridge'] = {'family':winner,**comparison['families'][winner]['selection']}
            else:
                _, (train, calibration, holdout), _ = cohort(manifest(job['dataset']))
                submitted = validate_result(job, data, study, train, calibration, holdout)
        with connect(True) as db:
            job = leased(db, worker, data['job'], data.get('lease'), clock())
            if job['state'] == 'finished':
                return jsonify(receipt=json.loads(job['receipt']))
            receipt = {'verification_ms': round((time.perf_counter()-verified_at)*1000, 3),
                       'job': job['id'], 'worker': worker, 'dataset': job['dataset'], 'kind': job['kind'],
                       'model': study['model']['protocol'] if job['kind']=='study' else VERSION,
                       'scope': study['scope'], 'horizon': study['horizon'],
                       'profile': job['profile'], 'decision': 'SHADOW_ONLY', 'prospective': 'not evaluated',
                       'at': now, **submitted}
            if study['model'].get('failure_evidence'):
                receipt['failure_evidence']=study['model']['failure_evidence']
                receipt['design']=study['model'].get('design')
            timing_record=db.execute("""SELECT s.created,t.first_claim_at FROM edge_studies s
                LEFT JOIN edge_job_timing t ON t.job=s.id WHERE s.id=?""",(job['id'],)).fetchone()
            timing = scheduling.attempt(db,job)
            if timing:
                receipt.update(dispatch_at=timing['offered_at'], accepted_at=timing['accepted_at'],
                               lease_attempt=job['attempts'], certified_at=clock())
            if timing_record:
                created,first_claim=timing_record
                receipt['creation_to_submission_s']=max(0,now-created)
                if first_claim is not None:
                    receipt['first_queue_wait_s']=max(0,first_claim-created)
            if type(data.get('execution_timing')) is dict:
                timing = data['execution_timing']
                receipt['execution_timing']={name:timing[name] for name in ('prepared_ns','assignment_fetch_ns')
                    if type(timing.get(name)) is int and 0<=timing[name]<=86_400_000_000_000}
            if job['kind'] == 'train' and study['model'].get('tier') != 'A':
                replay = digest(encode([VERSION, job['id'], 'replay']))
                db.execute('''INSERT OR IGNORE INTO jobs(id,dataset,kind,profile,priority,parent)
                              VALUES(?,?,?,?,?,?)''', (replay, job['dataset'], 'replay', job['profile'], 110, job['id']))
            parameters = {'solutions':data['solutions']} if job['kind']=='study' else {'weights':data.get('weights')}
            db.execute("""UPDATE jobs SET state='finished',result=?,submitted=?,receipt=?,checkpoint=? WHERE id=?""",
                       (encode(parameters), now, encode(receipt), data['steps'], job['id']))
            return jsonify(receipt=receipt)

    @app.get('/api/edge/v1/status')
    def status():
        with connect() as db:
            now = clock()
            workers = [{'id': r['id'], 'seen': r['seen'], 'stale': now-r['seen'] > 120,
                        **json.loads(r['capabilities'])} for r in db.execute('SELECT * FROM workers ORDER BY id')]
            active = [dict(row) for row in db.execute("""SELECT j.id,j.kind,j.dataset,j.worker,j.expires,j.checkpoint,
                           json_extract(s.spec,'$.model.campaign') campaign FROM jobs j
                           LEFT JOIN edge_studies s ON s.id=j.id WHERE j.state='leased' AND expires>?""", (now,))]
            rows = db.execute("SELECT * FROM jobs WHERE state='finished' ORDER BY submitted DESC LIMIT 24").fetchall()
            counts = dict(db.execute("""SELECT CASE WHEN state='leased' AND expires<=? THEN 'expired'
                                          ELSE state END AS phase,count(*) FROM jobs GROUP BY phase""", (now,)))
            research = science.summarize(db)
            for worker in workers:
                worker.update(dashboard.worker_status(db,worker,now))
        results = []
        latest = {}
        with archives() as archive_db:
            for row in rows:
                receipt = json.loads(row['receipt'])
                if row['kind'] == 'train' and receipt.get('tier') != 'A':
                    key = (receipt['scope'], receipt['horizon'])
                    if key not in latest:
                        latest[key] = archive_db.execute("""SELECT manifest FROM archive_replays
                            WHERE scope=? AND label=? ORDER BY last_end DESC,id LIMIT 1""", key).fetchone()
                    if latest[key]:
                        original = manifest(row['dataset'])
                        weights = json.loads(row['result'])['weights']
                        receipt['time_forward_archive'] = time_forward(original, latest[key][0], row['submitted'],
                                                                       encode(weights).decode())
                results.append(receipt)
        return jsonify(workers=workers, active=active, results=results, counts=counts, research=research,
                       desktop=dashboard.desktop_status(root/'snapshot.json', now),telemetry=registry.status(feature_path) if feature_path else {})

    intelligence_day=None
    intelligence_cache=None

    def science_cycle():
        nonlocal intelligence_day, intelligence_cache
        with ExitStack() as resources:
            archive_db = resources.enter_context(archives())
            try:
                ledger = resources.enter_context(science.reader(ledger_path))
            except sqlite3.Error:
                ledger = None
            features=vehicle=None
            if feature_path:
                try:
                    features=resources.enter_context(closing(registry.readonly(feature_path)))
                    vehicle=registry.latest_vehicle()
                except sqlite3.Error:
                    features=vehicle=None
            now=clock()
            evidence=edge_failures.questions(ledger,now)
            intelligence_cases=None
            if root==ROOT and intelligence.SOURCE.is_file():
                with connect() as db:
                    last=db.execute("SELECT value FROM edge_science_state WHERE key='intelligence_planned_at'").fetchone()
                if last is None or now-float(last[0]) >= 45:
                    try:
                        if intelligence_day!=int(now//86400):
                            reserved=set()
                            for scope in ('parked','level1'):
                                for label in ('h1','h3','h6'):
                                    reserved.update(edge_exploration.sealed_days(archive_db,scope,label,86400))
                            groups=intelligence.evidence(intelligence.SOURCE,now,{'battery_thermal':reserved})
                            intelligence_cache=intelligence.prepare(groups+intelligence.trip_evidence(intelligence.TRIPS,now),now)
                            intelligence_day=int(now//86400)
                        intelligence_cases=intelligence_cache
                    except (OSError,ValueError,KeyError,sqlite3.Error):
                        logging.exception('Unable to plan intelligence residual studies')
            replay_cases=None
            if (root/'discovery-v7.json').is_file():
                with connect() as db:
                    last=db.execute("SELECT value FROM edge_science_state WHERE key='v9_replay_planned_at'").fetchone()
                    if last is None or now-float(last[0]) >= 3600:
                        try:
                            replay_cases=list(v9_replay.inputs(root,db))
                        except (OSError,ValueError,KeyError,sqlite3.Error):
                            logging.exception('Unable to plan sealed trajectory replays')
            recovery_cases=intelligence.prepare_recovery(archive_db,now)
            twin_cases=intelligence.prepare_twin(archive_db,now)
            with connect(True) as db:
                recycle_leases(db,now)
                intelligence.plan_recovery(db,recovery_cases,now,VERSION,SCHEMA)
                intelligence.plan_recovery(db,twin_cases,now,VERSION,SCHEMA,twin=True)
                science.cycle(db,archive_db,ledger,now,VERSION,SCHEMA,features=features,vehicle=vehicle,
                              sparse_path=root/sparse.FILENAME,failure_evidence=evidence)
                if replay_cases is not None:
                    v9_replay.add(db,replay_cases,VERSION,SCHEMA,now)
                    db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('v9_replay_planned_at',?)",(str(now),))
                v9_replay.add(db,v9_replay.twin_inputs(archive_db),VERSION,SCHEMA,now)
                if intelligence_cases is not None:
                    intelligence.plan(db,intelligence_cases,now,VERSION,SCHEMA)
                    db.execute("INSERT OR REPLACE INTO edge_science_state VALUES('intelligence_planned_at',?)",(str(now),))
                db.execute('SAVEPOINT genesis_neural_extension')
                try:
                    genesis_neural.plan(db, now, VERSION, SCHEMA, v9_replay.add)
                except (ValueError, TypeError, KeyError, sqlite3.Error, OverflowError):
                    db.execute('ROLLBACK TO genesis_neural_extension')
                    logging.exception('GENESIS neural planning deferred')
                finally:
                    db.execute('RELEASE genesis_neural_extension')
                dashboard.record_sample(db, feature_path, clock())

    app.extensions['edge_science_cycle'] = science_cycle

    @lru_cache(maxsize=16)
    def dashboard_snapshot(view, period, _bucket):
        now = clock()
        if view == 'desktop-research':
            return dashboard.desktop_research_view(root, now)
        if view == 'telemetry':
            return dashboard.telemetry_view(feature_path, int(now//180))
        with connect() as db:
            if view == 'live':
                payload = dashboard.live(db, root, feature_path, now, started_at)
                payload['genesis_neural'] = genesis_neural.safe_snapshot(db, now)
                return payload
            if view == 'history':
                return dashboard.history(db, now, period)
            payload = dashboard.science_view(db, feature_path, now)
            payload['genesis_neural'] = genesis_neural.safe_snapshot(db, now)
            return payload

    @app.get('/api/edge/v2/<view>')
    def lab_data(view):
        intervals = {'live':5, 'history':45, 'science':30, 'telemetry':180, 'desktop-research':20}
        if view not in intervals:
            abort(404)
        period = request.args.get('range', '24h') if view == 'history' else '24h'
        if period not in dashboard.RANGES:
            abort(400)
        try:
            payload = dashboard_snapshot(view, period, int(clock()//intervals[view]))
            response = jsonify(payload)
            if view in ('science','desktop-research') and request.accept_encodings['gzip'] > 0:
                response.set_data(gzip.compress(response.get_data(), compresslevel=2))
                response.headers['Content-Encoding'] = 'gzip'
            response.vary.add('Accept-Encoding')
            return response
        except (OSError, sqlite3.Error):
            abort(503)

    @app.get('/research-lab/edge')
    def mobile_lab():
        return Response(Path(__file__).with_name('edge.html').read_text(), mimetype='text/html',
                        headers={'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'"})

    @app.get('/research-lab/edge.js')
    def mobile_lab_script():
        return Response(Path(__file__).with_name('edge.js').read_text(), mimetype='text/javascript')

    @app.get('/research-lab/edge-icon.svg')
    def mobile_lab_icon():
        return Response(Path(__file__).with_name('edge-icon.svg').read_bytes(), mimetype='image/svg+xml')

    @app.get('/research-lab/edge.css')
    def mobile_lab_css():
        return Response(Path(__file__).with_name('edge.css').read_text(), mimetype='text/css')

    return app


def recycle_leases(db, now):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='edge_dashboard_recovery'").fetchone():
        dashboard.recover_events(db, now, MAX_ATTEMPTS)
    return db.execute("""UPDATE jobs SET state=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,
        worker=NULL,lease=NULL,expires=NULL,checkpoint=0 WHERE state='leased' AND expires<=?""",
        (MAX_ATTEMPTS, now)).rowcount


def numbers(value, size, limit):
    return (type(value) is list and len(value) == size
            and all(type(n) in (int, float) and -limit <= n <= limit for n in value))


def validate_result(job, data, study, train, calibration, holdout):
    backend, duration = data.get('backend'), data.get('duration_ms')
    steps, operations = data.get('steps'), data.get('inferences')
    if (backend not in ('ARM CPU', 'OpenGL ES GPU')
            or type(duration) is not int or not 1 <= duration < 86400000
            or type(steps) is not int or type(operations) is not int):
        abort(400)
    common = {'backend': backend, 'duration_ms': duration, 'steps': steps, 'inferences': operations}
    for field, low, high in (('compute_ns', 1, 86400_000_000_000), ('pss_kib', 1, 2_000_000),
                             ('battery_f', 0, 160), ('loss', 0, 500)):
        value = data.get(field)
        if type(value) in (int, float) and low <= value <= high:
            common[field] = value
    if job['kind'] == 'replay':
        outputs = data.get('predictions')
        if steps != 0 or operations != len(calibration) or not numbers(outputs, operations, 300):
            abort(400)
        weights = study['model']['weights']
        gap = max(abs(a-calculate(row, weights)) for a, row in zip(outputs, calibration))
        if gap > .005:
            abort(422)
        sensitivity = data.get('sensitivity')
        if sensitivity is not None:
            verified = []
            for i in range(3):
                derivatives = []
                for row in calibration:
                    derivatives.append(abs(sum(weights[4*WIDTH+j] * weights[4*j+i] for j in range(WIDTH)
                        if sum(weights[4*j+k]*row[k] for k in range(3)) + weights[4*j+3] > 0)))
                verified.append(statistics.mean(derivatives))
            if not numbers(sensitivity, 3, 10000) or max(abs(a-b) for a, b in zip(sensitivity, verified)) > 1e-8:
                abort(422)
            common['mean_abs_residual_sensitivity'] = dict(zip(('pack_ambient_gradient', 'charge_power', 'initial_pack'), verified))
        bench = data.get('benchmark')
        if type(bench) is dict and (
                bench.get('rows') == 1024 or
                (bench.get('mode') == 'assignment' and bench.get('rows') == operations == 8192)):
            batch_size = bench['rows']
            evidence = {}
            for field in ('cpu_ns', 'qualification_cpu_ns', 'gpu_ns', 'gpu_gap_f', 'gpu_total_ns'):
                value = bench.get(field)
                if type(value) in (int, float) and 0 <= value <= 10_000_000_000:
                    evidence[field] = value
            for field in ('gpu', 'nnapi_devices', 'renderer', 'mode'):
                value = bench.get(field)
                if type(value) is str and len(value) <= 200:
                    evidence[field] = value
            started = time.perf_counter_ns()
            for i in range(min(1024, batch_size)):
                calculate(calibration[i % len(calibration)], weights)
            common['device_benchmark'] = {'rows': batch_size, 'pi_timed_rows': 1024, 'pi_inference_ns': time.perf_counter_ns()-started, **evidence}
        return {**common, 'validation': 'PI_REPLAY_VERIFIED', 'max_pi_disagreement_f': gap}
    weights = data.get('weights')
    if (steps != study['model']['epochs'] or operations != 0 or backend != 'ARM CPU'
            or not numbers(weights, WEIGHTS, 40)):
        abort(400)
    start = time.perf_counter_ns()
    initial, independent = reference_fit(train, study['model'])
    pi_training_ns = time.perf_counter_ns()-start
    gap = max(abs(a-b) for a, b in zip(independent, weights))
    displacement = max(abs(a-b) for a, b in zip(initial, weights))
    if gap > 1e-8 or displacement <= 1e-10:
        abort(422)
    metrics = {}
    for name, rows in (('train', train), ('calibration', calibration), ('historical_holdout', holdout)):
        if not rows:
            continue
        errors = [row[-1] - calculate(row, weights) for row in rows]
        metrics[name] = {'candidate': archive.metrics(errors),
                         'physical_baseline': archive.metrics([row[-1]-row[3] for row in rows])}
    return {**common, 'validation': 'PI_HISTORICAL_SCORED', 'metrics': metrics,
            'pi_training_ns': pi_training_ns, 'max_pi_weight_disagreement': gap,
            'max_trained_weight_change': displacement,
            'weights_sha256': digest(encode(weights))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--bind', type=ipaddress.ip_address)
    parser.add_argument('--port', default=8767, type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--cancel', metavar='JOB_ID')
    mode.add_argument('--enroll', metavar='WORKER_ID')
    parser.add_argument('--peer', type=ipaddress.ip_address)
    parser.add_argument('--key-out', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.enroll:
        if (not re.fullmatch('[a-zA-Z0-9_-]{1,40}', args.enroll) or args.peer is None or args.peer not in TAILNET
                or args.key_out is None or not enrolled(str(args.peer), int(time.time()//60))):
            parser.error('enrollment requires a worker id, an enrolled Tailnet IPv4 peer, and a private output path')
        path = args.root/'edge-workers.json'
        with (args.root/'edge-enrollment.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            registration = json.loads(path.read_text()) if path.exists() else {}
            if args.enroll in registration:
                parser.error('worker id already enrolled')
            secret = secrets.token_hex(32)
            registration[args.enroll] = {'peer': str(args.peer), 'sha256': digest(secret.encode())}
            with args.key_out.open('x', encoding='ascii') as output:
                output.write(secret + '\n')
            with tempfile.NamedTemporaryFile(dir=args.root, mode='w', delete=False) as output:
                json.dump(registration, output)
            Path(output.name).replace(path)
        return
    if args.cancel:
        if not HEX.fullmatch(args.cancel):
            parser.error('invalid job id')
        path = (args.root/'edge.sqlite3').resolve().as_uri() + '?mode=rw'
        with closing(sqlite3.connect(path, uri=True, timeout=3)) as db, db:
            change = db.execute("""UPDATE jobs SET state='cancelled' WHERE id=? AND state IN ('queued','leased')""",
                                (args.cancel,)).rowcount
        if not change:
            parser.error('job missing or already terminal')
        print('Cancelled')
        return
    if args.bind is None or args.bind not in TAILNET:
        parser.error('service must bind to the Pi Tailnet address')
    from waitress import serve
    app = create_app(args.root, continuous=True)
    def research_loop():
        delay = threading.Event()
        while True:
            try:
                app.extensions['edge_science_cycle']()
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as error:
                logging.warning('EDGE science cycle deferred (%s)',type(error).__name__)
            delay.wait(45)
    threading.Thread(target=research_loop,name='edge-science',daemon=True).start()
    serve(app, host=str(args.bind), port=args.port, threads=3,
          max_request_body_size=64 * 1024, channel_timeout=20, clear_untrusted_proxy_headers=False)


if __name__ == '__main__':
    main()
