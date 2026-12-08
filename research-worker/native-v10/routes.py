"""Research Lab routes allow trusted LAN and enrolled Tailnet peers."""
from contextlib import closing
from hmac import compare_digest
from functools import lru_cache
import json
import subprocess
from ipaddress import ip_address, ip_network
from pathlib import Path
import re
import secrets
import sqlite3
import time

from flask import Blueprint, abort, jsonify, request, send_from_directory

from . import sync
from .engine import encode, validate_command

bp=Blueprint('ghost_research_lab',__name__)
ASSETS=Path(__file__).with_name('assets')
ADMIN_KEY=Path('/etc/ghost-research-lab/operator.key')
NETWORKS=(ip_network('100.64.0.0/10'),ip_network('fd7a:115c:a1e0::/48'))
FRESH=100
NAV='''<a class="tab" href="/research-lab" style="display:inline-flex;align-items:center;text-decoration:none">Research Lab</a>'''
CLIENT='<script src="/research-lab/assets/badge.js" defer></script>'


@lru_cache(maxsize=256)
def enrolled_peer(address, _minute):
    # Resolve membership via the local daemon. The source CIDR alone can
    # also appear on non-Tailscale interfaces.
    try:
        answer=subprocess.run(['/usr/bin/tailscale','whois','--json',address],capture_output=True,
                              check=True,text=True,timeout=.75)
        identity=json.loads(answer.stdout).get('Node') or {}
        return bool(identity.get('ID')) and not identity.get('Expired',False)
    except (OSError,ValueError,subprocess.SubprocessError):
        return False


def private_peer():
    if request.headers.get('X-GHOST-Funnel-Authenticated') or request.headers.get('X-Forwarded-For'):
        return False
    try:
        address=ip_address(request.remote_addr)
    except (TypeError,ValueError):
        return False
    if address in ip_network('192.168.1.0/24'):
        return True
    return any(address in network for network in NETWORKS) and enrolled_peer(str(address),int(time.time()//60))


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
    response=send_from_directory(ASSETS,'index.html')
    response.headers['Content-Security-Policy']="default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    return response


@bp.get('/research-lab/assets/<name>')
def asset(name):
    if name not in {'lab.css','lab.js','badge.js'}:
        abort(404)
    return send_from_directory(ASSETS,name)


@bp.get('/api/research-lab')
def snapshot():
    data=state()
    try:
        with closing(sync.control_db()) as con:
            data['commands']=[dict(row) for row in con.execute(
                'SELECT id,at,action,ack FROM commands ORDER BY at DESC LIMIT 12')]
    except (OSError,sqlite3.Error):
        data['commands']=[]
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
