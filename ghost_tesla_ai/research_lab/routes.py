"""Local Research Lab routes with separately authenticated controls."""
from contextlib import closing
from hmac import compare_digest
import json
from ipaddress import ip_address
from pathlib import Path
import re
import secrets
import sqlite3
import time

from flask import Blueprint, abort, jsonify, request, send_from_directory

from . import sync, science_center, live_pi, platform
from .engine import encode, validate_command

bp=Blueprint('ghost_research_lab',__name__)
ASSETS=Path(__file__).with_name('assets')
from .. import config

ADMIN_KEY=Path(config.get('GHOST_RESEARCH_OPERATOR_KEY','/etc/ghost-tesla-ai/research-operator.key'))
FRESH=100
NAV='''<a class="tab" href="/research-lab" style="display:inline-flex;align-items:center;text-decoration:none">Research Lab</a>'''
CLIENT='<script src="/research-lab/assets/badge.js" defer></script>'


def private_peer():
    if any(request.headers.get(name) for name in (
            'X-GHOST-Funnel-Authenticated', 'X-Forwarded-For', 'Forwarded')):
        return False
    try:
        return ip_address(request.remote_addr).is_loopback
    except (TypeError, ValueError):
        return False


@bp.before_request
def restrict():
    if not private_peer():
        abort(404)


@bp.after_request
def no_cache(response):
    response.headers['Cache-Control']='private, no-store'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='no-referrer'
    return response


@bp.after_app_request
def add_navigation(response):
    if (request.path=='/' and request.method=='GET' and response.status_code==200
            and response.mimetype=='text/html' and private_peer() and not response.direct_passthrough):
        source=response.get_data(as_text=True)
        if 'href="/research-lab"' not in source and '<div class="tabs">' in source:
            response.set_data(source.replace('<div class="tabs">','<div class="tabs">'+NAV,1)
                                    .replace('</body>',CLIENT+'</body>',1))
            response.headers['Cache-Control']='private, no-store'
    return response


def state():
    payload=sync.cache()
    now=time.time()
    desktop=payload.get('desktop') or {}
    worker=desktop.get('worker') or {}
    connected=payload.get('connected_at') or 0
    payload['stale']=not (0<=now-connected<=FRESH and 0<=now-(worker.get('at') or 0)<=FRESH)
    return payload


@bp.get('/research-lab')
def page():
    return platform_page()


@bp.get('/research-lab/theater')
def legacy_theater():
    response=send_from_directory(ASSETS,'index.html')
    response.headers['Content-Security-Policy']="default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    return response


@bp.get('/research-lab/network')
def network():
    html=(ASSETS/'index.html').read_text().replace(
        '</head>', '<link rel="stylesheet" href="/research-lab/assets/network.css?v=64">\n'
        '<script src="/research-lab/assets/network.js?v=64" defer></script>\n</head>',1,
    ).replace('<title>GHOST V6.3 · Live Inference Theater</title>',
              '<title>GHOST V6.4 · Living Intelligence Network</title>',1)
    return html,200,{'Content-Security-Policy':
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"}


@bp.get('/research-lab/platform')
def platform_page():
    html=(ASSETS/'index.html').read_text().replace(
        '</head>', '<link rel="stylesheet" href="/research-lab/assets/network.css?v=64">\n'
        '<link rel="stylesheet" href="/research-lab/assets/platform.css?v=71">\n'
        '<script src="/research-lab/assets/platform.js?v=71" defer></script>\n</head>',1,
    ).replace('<title>GHOST V6.3 · Live Inference Theater</title>',
              '<title>GHOST V7.1 · Computational Intelligence Platform</title>',1)
    return html,200,{'Content-Security-Policy':
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"}


@bp.get('/api/research-lab/platform')
def platform_data():
    job=request.args.get('job')
    after=request.args.get('after',0,type=int)
    if job is not None and not re.fullmatch(r'[a-f0-9]{64}',job) or not 0 <= after < 2**63:
        abort(400)
    return jsonify(platform.read(job,after))


@bp.get('/research-lab/assets/<name>')
def asset(name):
    if name not in {'lab.css','lab.js','badge.js','center.css','center.js','live.css','live.js','theater.css','theater.js','network.css','network.js','platform.css','platform.js'}:
        abort(404)
    return send_from_directory(ASSETS,name)


def workstation(data, scope, known):
    """Project the cached snapshot for the live UI. Checkpoints are immutable."""
    desktop = data.get('desktop') or {}
    pi = data.get('particle_pi') or {}
    particle = desktop.get('particle') or {}
    receipt = (data.get('particle_verification') or {}).get(scope)
    local = pi.get('studies', {}).get(scope)
    remote = particle.get('studies', {}).get(scope)
    verified = receipt and receipt.get('status') == 'VERIFIED_CUDA'
    study = (remote if verified and remote and remote.get('result') else local or remote) or {}
    visual_study = study if study.get('visualization') else local or {}
    visual = visual_study.get('visualization')

    def study_summary(job):
        result = job.get('result')
        return {
            **{key: job.get(key) for key in ('id', 'backend', 'config', 'dataset', 'diagnostics',
                                             'done', 'error', 'finished', 'objective', 'state', 'total', 'runtime', 'started')},
            'result': {key: result.get(key) for key in ('days', 'prospective', 'scores', 'visits', 'decision', 'finding')} if result else None,
        } if job else None

    def convergence(result):
        return {key: result.get(key) for key in ('convergence', 'execution')}

    jobs = []
    for job in particle.get('jobs', []):
        config = job['config']
        result = job.get('result')
        jobs.append({
            **{key: job.get(key) for key in ('id', 'scope', 'state', 'backend', 'objective',
                                             'dataset', 'done', 'total', 'error', 'finished', 'runtime', 'started')},
            'config': config,
            'finding': result.get('finding') if result else None,
            'decision': result.get('decision') if result else None,
            'result': convergence(result) if result and job['scope'] == scope and
                config['study'] == 'convergence' and remote and job['dataset'] == remote['dataset'] else None,
        })
    bench = pi.get('benchmark') or {}
    bench = {
        'runs': {population: convergence(result) for population, result in bench['runs'].items()},
        'sizing': bench['sizing'],
    } if scope == 'level1' and local and bench.get('dataset') == local['dataset'] else None

    hardware = desktop.get('hardware') or []
    fields = ('utilization_pct', 'used_mib', 'total_mib', 'temperature_c', 'power_w', 'clock_mhz', 'other_compute')
    traces = [
        [sample['at'], *[(sample.get('gpu') or {}).get(key) for key in fields]]
        for sample in hardware[-144:]
    ]
    pi_evidence = data.get('pi') or {}
    now = time.time()
    output = {
        **{key: data.get(key) for key in ('checked_at', 'connected_at', 'stale', 'transport_error')},
        'server_at': now,
        'vehicle': science_center.vehicle(int(now // 30)) or pi_evidence.get('telemetry'),
        'scope': scope,
        'study': study_summary(study),
        'visual_backend': visual_study.get('backend') if visual else None,
        'verification': receipt,
        'desktop': {
            **{key: desktop.get(key) for key in ('worker', 'inference_lease', 'settings', 'desktop_release')},
            'hardware': {'latest': hardware[-1] if hardware else None, 'traces': traces},
            'particle': {**{key: particle.get(key) for key in ('protocol', 'counts', 'last_batch')}, 'jobs': jobs},
            'events': (desktop.get('events') or [])[:32],
            'runtime_seconds': desktop.get('runtime_seconds'),
            'discovery': desktop.get('discovery'),
            'paths_total': desktop.get('paths_total'),
            'other_cuda_batch': desktop.get('last_batch'),
        },
        'pi': {
            'events': [{**event, 'source': 'Pi particle replay'} for event in (pi.get('events') or [])[:10]],
            'forecast_events': (pi_evidence.get('forecast_events') or [])[:12],
            'domains': (pi_evidence.get('domains') or [])[:24],
            'governance': (pi_evidence.get('governance') or [])[:16],
            'timeseries': (pi_evidence.get('timeseries') or [])[-60:],
            'coverage': ((pi_evidence.get('archive') or {}).get('coverage') or [])[:20],
        },
        'sizing': (particle.get('sizing') or {}).get(scope) if remote else None,
        'benchmark': bench,
        'visual_revision': None,
    }
    if visual:
        revision = f"{scope}/{visual_study['id']}/{visual_study.get('backend')}/{visual['issue']}"
        output['visual_revision'] = revision
        if revision != known:
            paths = visual['paths']
            count = min(144, len(paths))
            # Evenly spaced draws preserve the existing systematic sample across its full range.
            sample = [paths[(2 * i + 1) * len(paths) // (2 * count)] for i in range(count)]
            output['visualization'] = {**visual, 'paths': sample, 'available_paths': len(paths)}
    return output


@bp.get('/api/research-lab')
def snapshot():
    data = state()
    if request.args.get('view') == 'workstation':
        scope = request.args.get('scope', 'level1')
        if scope not in {'level1', 'parked', 'stopped'}:
            abort(400)
        return jsonify(workstation(data, scope, request.args.get('known')))
    try:
        with closing(sync.control_db()) as con:
            data['commands']=[dict(row) for row in con.execute(
                'SELECT id,at,action,ack FROM commands ORDER BY at DESC LIMIT 12')]
    except (OSError,sqlite3.Error):
        data['commands']=[]
    return jsonify(data)


@bp.get('/api/research-lab/live')
def live():
    return jsonify(live_pi.published(request.args.get('known',type=float)))


@bp.get('/api/research-lab/discovery')
def discovery():
    data=state()
    desktop=data.get('desktop') or {}
    return jsonify({'release':desktop.get('desktop_release'),'stale':data['stale'],
                    'research':desktop.get('discovery')})


@bp.get('/api/research-lab/trace')
def computation_trace():
    issue=request.args.get('issue',type=float)
    after=request.args.get('after',0,type=int)
    if not 0 <= after < 2**63 or 'issue' in request.args and (issue is None or not 0 < issue < 5e9):
        abort(400)
    return jsonify(live_pi.trace_events(after,issue))


@bp.get('/api/research-lab/explorer')
def explorer():
    if request.args.get('view') == 'telemetry':
        bucket = int(time.time() // 300)
        if 'day' in request.args:
            day = request.args.get('day', type=int)
            today = bucket * 300 // 86400 * 86400
            if day is None or day % 86400 or not today - 29 * 86400 <= day <= today:
                abort(400)
            return jsonify(science_center.daily_evidence(day, bucket if day == today else None))
        return jsonify(science_center.evidence(bucket))
    job = request.args.get('job', '')
    done = request.args.get('done', type=int)
    if not re.fullmatch(r'[a-f0-9]{64}', job) or done is None or not 1 <= done <= 96:
        abort(400)
    data = science_center.cohort(job, done)
    if data is None:
        abort(404)
    return jsonify(data)


@bp.get('/api/research-lab/badge')
def badge():
    data=state()
    desktop=data.get('desktop',{})
    worker=desktop.get('worker',{})
    hardware=desktop.get('hardware') or [{}]
    return jsonify({'stale':data['stale'],'worker':worker.get('state'),
                    'task':worker.get('reason'),'mode':desktop.get('settings',{}).get('mode'),
                    'gpu_pct':hardware[-1].get('gpu',{}).get('utilization_pct'),
                    'connected_at':data.get('connected_at')})


@bp.post('/api/research-lab/control')
def control():
    if request.headers.get('Origin')!=request.host_url.rstrip('/') or not request.is_json:
        abort(403)
    if request.content_length is None or not 0<request.content_length<=2048:
        abort(413)
    try:
        configured=ADMIN_KEY.read_text().strip()
    except OSError:
        abort(503)
    supplied=request.headers.get('X-GHOST-Research-Key','')
    if not (re.fullmatch(r'[a-f0-9]{64}',configured) and re.fullmatch(r'[a-f0-9]{64}',supplied)
            and compare_digest(configured,supplied)):
        abort(403)
    data=request.get_json(silent=True)
    if type(data) is not dict or set(data)!={'action','value'} or type(data['action']) is not str:
        abort(400)
    try:
        validate_command(data['action'],data['value'])
    except ValueError:
        abort(400)
    identifier=secrets.token_hex(16)
    try:
        with closing(sync.control_db()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT count(*) FROM commands WHERE ack IS NULL').fetchone()[0]>=64:
                abort(429)
            db.execute('INSERT INTO commands VALUES(?,?,?,?,NULL)',
                       (identifier,time.time(),data['action'],encode(data['value'])))
    except (OSError,sqlite3.Error):
        abort(503)
    return jsonify({'id':identifier,'status':'QUEUED'}),202
