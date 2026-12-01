"""Collect public-safe desktop status outside dashboard request handlers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import urllib.request

import coordinator
import worker

ROOT = Path('/var/lib/ghost-tesla-research-v5')
BRIDGE = 'http://127.0.0.1:8895/health'
STALE = 480


def fetch_ollama():
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(BRIDGE, timeout=3) as response:
        return worker.read_message(response)


def read_cache(path):
    try:
        with path.open('rb') as stream:
            return worker.read_message(stream)
    except (OSError, ValueError):
        return {}


def recent_work(path):
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.3)) as database:
            result=database.execute("""SELECT at,kind FROM remote_work WHERE phase='completed'
                                     ORDER BY at DESC LIMIT 1""").fetchone()
            active=database.execute("""SELECT at,kind FROM remote_work WHERE phase='accepted'
                                      AND at>=? ORDER BY at DESC LIMIT 1""",(time.time()-35,)).fetchone()
            return result, active
    except sqlite3.Error:
        return None,None


def assemble(now, previous, capability, bridge, work, active=None):
    if not isinstance(bridge, dict):
        bridge = {}
    worker_online = isinstance(capability, dict) and capability.get('version') == worker.VERSION
    accepting = worker_online and capability.get('accepting') is True
    inference = bridge.get('remote_reachable') if type(bridge.get('remote_reachable')) is bool else None
    inference_completed = previous.get('last_inference')
    if bridge.get('last_success_backend') == 'ghost-ai':
        value = bridge.get('last_success_at')
        if type(value) in (float,int) and 0<value<=now+2:
            inference_completed = max(value,inference_completed or 0)
    connection = now if worker_online else previous.get('last_worker_connection')
    verified = now if worker_online or inference is True else previous.get('last_available')
    misses = 0 if worker_online or inference is True else min(10,previous.get('misses',0)+1)
    fallback = inference is False and bridge.get('local_files_ready') is True
    if active:
        state = 'research'
    elif accepting and inference is True:
        state = 'ready'
    elif worker_online and not accepting:
        state = 'paused'
    elif accepting:
        state = 'worker-only'
    elif inference is True:
        state = 'reasoning-only'
    elif misses == 1 and verified:
        state = 'reconnecting'
    elif fallback:
        state = 'local'
    elif capability is None and inference is None:
        state = 'unknown'
    else:
        state = 'unavailable'
    return {
        'state':state, 'checked_at':now, 'valid_until':now+STALE, 'misses':misses,
        'worker_available':worker_online, 'inference_available':inference,
        'worker_ready':accepting, 'local_fallback_ready':fallback,
        'local_inference_observed': fallback and (
            bridge.get('local_process_running') is True or bridge.get('last_success_backend')=='pi-local'),
        'last_worker_connection':connection, 'last_worker_health':connection,
        'last_available':verified, 'last_inference':inference_completed,
        'last_research':work[0] if work else previous.get('last_research'),
        'last_activity':max(work[0] if work else previous.get('last_research') or 0,
                            inference_completed or 0) or None,
        'research_observed_at':active[0] if active else previous.get('research_observed_at'),
    }


def write_cache(path, payload):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(worker.canonical(payload))
        staged=Path(handle.name)
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def main():
    target=os.environ.get('GHOST_RESEARCH_SSH','')
    now=int(time.time())
    cache=ROOT/'ghost-ai-status.json'
    with ThreadPoolExecutor(max_workers=2) as workers:
        requests=(workers.submit(coordinator.execute_remote,target,{'operation':'capabilities'},8)
                  if target else None,workers.submit(fetch_ollama))
        results=[]
        for request in requests:
            try:
                results.append(request.result() if request else None)
            except (OSError, ValueError, TypeError, KeyError):
                results.append(None)
    work,active=recent_work(ROOT/'research.sqlite3')
    write_cache(cache, assemble(now,read_cache(cache),*results,work,active))


if __name__=='__main__':
    main()
