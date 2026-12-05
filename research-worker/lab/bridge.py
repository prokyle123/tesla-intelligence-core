"""Allowlisted messages over the enrolled SSH forced command."""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import gpu_lease
import particle_jobs
import live_forecast
import discovery

from engine import apply_command, capture_prospective, connect, display_state, encode, ingest, ingest_archive, plan_archive

ROOT=Path(__file__).resolve().parents[1]
DB=Path('/var/lib/ghost-research-lab/lab.sqlite3')
LIMIT=1_000_000
OP='research-lab-v1'
GPU_OP='gpu-retention-v1'


def exchange(db,request,now):
    required={'operation','rows','pending','commands'}
    if (type(request) is not dict or not required<=request.keys()<=required|{'archive','particle','discovery'}
            or request['operation']!=OP):
        raise ValueError('invalid lab exchange')
    commands=request['commands']
    if type(commands) is not list or len(commands)>12:
        raise ValueError('control batch too large')
    with db:
        received=ingest(db,request['rows'],now)
        ingest_archive(db,request.get('archive',[]),now)
        if request.get('particle'):
            particle_jobs.ingest(db,request['particle'],now)
            particle_jobs.plan(db,now)
        if request.get('archive'):
            plan_archive(db,now)
        if 'discovery' in request:
            discovery.ingest(db,request['discovery'])
        prospective=capture_prospective(db,request['pending'],now)
        for item in commands:
            apply_command(db,item,now)
    return {'operation':OP,'received':received,'prospective':prospective,'accepted':[item['id'] for item in commands],
            'snapshot':display_state(db,now)}


def retention_exchange(request):
    """Keep verification outside the experiment queue and accounting."""
    try:
        from thermal_v51_gpu import DeploymentError, gpu_exchange, validate_gpu_job
    except ImportError:
        return {'operation': GPU_OP, 'error': 'retention_gpu_backend_unavailable'}
    if set(request)!={'operation','job'}:
        return {'operation':GPU_OP,'error':'invalid_request'}
    try:
        validate_gpu_job(request['job'])
    except DeploymentError:
        return {'operation':GPU_OP,'error':'invalid_job'}
    try:
        with gpu_lease.slot(DB), closing(connect(DB)) as db:
            if gpu_lease.active(db,time.time()):
                return {'operation':GPU_OP,'error':'worker_busy'}
            return gpu_exchange(request)
    except BlockingIOError:
        return {'operation':GPU_OP,'error':'worker_busy'}


def main():
    if os.environ.get('SSH_ORIGINAL_COMMAND')!='ghost-research-lab':
        raise SystemExit('Unexpected forced command')
    raw=sys.stdin.buffer.read(LIMIT+1)
    if len(raw)>LIMIT:
        raise SystemExit('Input exceeds protocol budget')
    request=json.loads(raw)
    if type(request) is dict and request.get('operation') == gpu_lease.OP:
        with closing(connect(DB)) as db:
            response = gpu_lease.exchange(db,DB,request)
        sys.stdout.buffer.write(encode(response).encode() + b'\n')
        return 0
    if type(request) is dict and request.get('operation') == live_forecast.OP:
        with closing(connect(DB)) as db:
            response = encode(live_forecast.exchange(db,request,time.time())).encode()
        if len(response)>LIMIT:
            raise SystemExit('Live forecast exceeds protocol budget')
        sys.stdout.buffer.write(response+b'\n')
        return 0
    if type(request) is dict and request.get('operation') == GPU_OP:
        sys.stdout.buffer.write(encode(retention_exchange(request)).encode() + b'\n')
        return 0
    if type(request) is not dict or request.get('operation')!=OP:
        if type(request) is not dict or request.get('operation') not in {
                'capabilities','inventory','replay','replay-advanced','replay-numeric'}:
            raise SystemExit('Unsupported research operation')
        return subprocess.run([sys.executable, '-B', str(ROOT/'v5/worker.py')],
                              input=raw, timeout=59).returncode
    with closing(connect(DB)) as db:
        response=encode(exchange(db,request,time.time())).encode()
    if len(response)>LIMIT:
        raise SystemExit('Research snapshot exceeds protocol budget')
    sys.stdout.buffer.write(response+b'\n')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
