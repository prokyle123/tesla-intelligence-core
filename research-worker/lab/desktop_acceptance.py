"""Read-only preflight and worker diagnostics for the installed desktop."""
import argparse
from contextlib import closing
import ctypes
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

DB=Path('/var/lib/ghost-research-lab/lab.sqlite3')


def preflight():
    if sys.version_info < (3,10):
        raise RuntimeError('Python 3.10 or newer is required')
    for name in ('nvidia-smi','systemctl','timeout','ssh'):
        if shutil.which(name) is None:
            raise RuntimeError(f'Missing executable {name}')
    ctypes.CDLL('libcuda.so.1')
    completed=subprocess.run(['nvidia-smi','--query-gpu=name,compute_cap,driver_version,memory.total,memory.used,temperature.gpu,power.draw',
                              '--format=csv,noheader'],capture_output=True,text=True,check=True,timeout=8)
    if not any('TITAN X' in row.upper() and row.split(',')[1].strip() in ('5.2','6.1')
               for row in completed.stdout.splitlines()):
        raise RuntimeError('Compatible TITAN X not reported by NVIDIA')
    return {'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,
            'gpu':[' '.join(row.split()) for row in completed.stdout.splitlines()]}


def status():
    with closing(sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True,timeout=4)) as db:
        db.row_factory=sqlite3.Row
        heartbeat=db.execute('SELECT * FROM heartbeat').fetchone()
        jobs=[]
        for row in db.execute("""SELECT id,scope,state,done,total,runtime,backend,error,result
                                FROM jobs WHERE kind='thermal_fit' ORDER BY created DESC LIMIT 16"""):
            item=dict(row)
            item['result']=json.loads(item['result']) if item['result'] else None
            item['checkpointed_batches']=db.execute('SELECT count(*) FROM batches WHERE job=?',(row['id'],)).fetchone()[0]
            jobs.append(item)
        return {'heartbeat':dict(heartbeat) if heartbeat else None,
                'queue':dict(db.execute('SELECT state,count(*) FROM jobs GROUP BY state')),
                'thermal_searches':jobs}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('preflight','status'))
    args=parser.parse_args()
    result=preflight() if args.action=='preflight' else status()
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__=='__main__':
    main()
