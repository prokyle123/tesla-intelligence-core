#!/usr/bin/env python3
"""Revert V6.6 service if new 4B backend remains unhealthy after recovery attempt."""
import json
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

HERE=Path(__file__).resolve().parent
STATE=HERE/'active-backup.json'

def running():
    if subprocess.run(['systemctl','is-active','--quiet','ghost-intelligence-llm.service']).returncode:
        return False
    try:
        with urllib.request.urlopen('http://127.0.0.1:8895/health',timeout=6) as r:
            return r.status==200 and json.load(r).get('status')=='ok'
    except urllib.error.HTTPError as exc:
        # llama-server reports HTTP 503 while all inference slots are occupied.
        # This is NOT model death: do not restart in the middle of a response.
        if exc.code==503:
            try:return json.load(exc).get('status') in ('no slot available','busy')
            except Exception:return False
        return False
    except Exception:return False

def main():
    if not STATE.exists():
        print('No V6.6 active marker; watchdog idle');return
    backup=Path(json.loads(STATE.read_text())['backup'])
    if running():
        print('PASS: Qwen3.5 4B endpoint responding');return
    print('WARNING: 4B health check failed. Trying one controlled restart.',flush=True)
    subprocess.run(['systemctl','restart','ghost-intelligence-llm.service'],timeout=155,check=True)
    for _ in range(45):
        if running():
            print('Recovered 4B server, production remains V6.6');return
        time.sleep(3)
    print('4B did not recover; requesting original 0.6B rollback',flush=True)
    rc=subprocess.run(['/usr/bin/python3',str(HERE/'install.py'),'--rollback',str(backup)],timeout=210)
    if rc.returncode:raise RuntimeError('Rollback FAILED; inspect GHOST and restore manually')
    print('Automatic rollback completed; original model restored')

if __name__=='__main__':
    try:main()
    except Exception as e:print('V6.6 WATCHDOG ERROR:',e,file=sys.stderr);sys.exit(1)
