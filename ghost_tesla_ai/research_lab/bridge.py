"""Allowlisted messages over the enrolled SSH forced command."""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .engine import apply_command, capture_prospective, connect, display_state, encode, ingest, ingest_archive, plan_archive

LEGACY_OPERATIONS={'capabilities','inventory','replay','replay-advanced','replay-numeric'}
ROOT=Path(os.environ.get('GHOST_WORKER_ROOT', '/opt/ghost-tesla-ai'))
DB=Path(os.environ.get('GHOST_WORKER_DB', '/var/lib/ghost-research-lab/lab.sqlite3'))
LIMIT=1_000_000
OP='research-lab-v1'


def exchange(db,request,now):
    if type(request) is not dict or set(request) not in ({'operation','rows','pending','commands'}, {'operation','rows','pending','commands','archive'}) or request['operation']!=OP:
        raise ValueError('invalid lab exchange')
    commands=request['commands']
    if type(commands) is not list or len(commands)>12:
        raise ValueError('control batch too large')
    with db:
        received=ingest(db,request['rows'],now)
        ingest_archive(db,request.get('archive',[]),now)
        if request.get('archive'):
            plan_archive(db,now)
        prospective=capture_prospective(db,request['pending'],now)
        for item in commands:
            apply_command(db,item,now)
    return {'operation':OP,'received':received,'prospective':prospective,'accepted':[item['id'] for item in commands],
            'snapshot':display_state(db,now)}


def main():
    if os.environ.get('SSH_ORIGINAL_COMMAND')!=os.environ.get('GHOST_WORKER_SSH_COMMAND', 'ghost-research-lab'):
        raise SystemExit('Unexpected forced command')
    raw=sys.stdin.buffer.read(LIMIT+1)
    if len(raw)>LIMIT:
        raise SystemExit('Input exceeds protocol budget')
    request=json.loads(raw)
    if type(request) is not dict:
        raise SystemExit('Unsupported research operation')
    if request.get('operation')!=OP:
        if request.get('operation') not in LEGACY_OPERATIONS:
            raise SystemExit('Unsupported research operation')
        return subprocess.run([sys.executable,'-B',str(ROOT/'research-worker/v5/worker.py')],
                              input=raw,timeout=59).returncode
    with closing(connect(DB)) as db:
        response=encode(exchange(db,request,time.time())).encode()
    if len(response)>LIMIT:
        raise SystemExit('Research snapshot exceeds protocol budget')
    sys.stdout.buffer.write(response+b'\n')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
