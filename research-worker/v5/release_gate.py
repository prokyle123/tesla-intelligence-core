"""Isolated rehearsal harness for qualified thermal artifact activation."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import time

import advanced
import thermal_governance
import worker

POLICY = 'thermal-overlay-rehearsal-1'
SCOPES = {'charging_passive/h3','charging_passive/h6',
          'charge_complete_passive/h3','charge_complete_passive/h6',
          'unplugged_passive/h3','unplugged_passive/h6','stopped_passive/h3','stopped_passive/h6'}


def check_artifact(candidate):
    if set(candidate) != {'policy','domain','config','model','sha256'} or candidate['policy'] != POLICY:
        raise ValueError('unsupported artifact policy')
    if candidate['domain'] not in SCOPES or candidate['config'] not in advanced.CONFIGS:
        raise ValueError('unsupported artifact scope')
    if candidate['sha256'] != worker.digest({key:value for key,value in candidate.items() if key!='sha256'}):
        raise ValueError('artifact digest mismatch')
    if not advanced.bounded(candidate['model'],candidate['config']):
        raise ValueError('unbounded artifact')
    start=time.monotonic()
    for _ in range(500):
        prediction=advanced.predict((0,0,0,35.,25.,0),candidate['model'])
        if not 20 <= prediction <= 50:
            raise ValueError('invalid local inference')
    if time.monotonic()-start>.25:
        raise ValueError('local inference budget exceeded')


def check_evidence(candidate, trained_through, historical, live):
    check_artifact(candidate)
    assess=thermal_governance.existing_assessor().assess
    historical=sorted(historical,key=lambda row:row['issued_at'])
    live=sorted(live,key=lambda row:row['issued_at'])
    if not historical or not live or trained_through>=historical[0]['issued_at'] or (
            max(row['target_at'] for row in historical)>=live[0]['issued_at']):
        raise ValueError('training, historical validation and live validation overlap')
    cohorts=[]
    for rows in (historical,live):
        if any(row['artifact_sha256']!=candidate['sha256'] or
               not row['issued_at']<=row['frozen_at']<row['target_at']<=row['learned_at']
               for row in rows):
            raise ValueError('mismatched or non-prospective candidate evidence')
        if len({row['forecast_id'] for row in rows})!=len(rows):
            raise ValueError('duplicate evaluation windows')
        cohorts.append({(row['car_id'],row['session_start']) for row in rows})
        if assess(rows)['state']!='qualified_shadow':
            raise ValueError('existing thermal qualifications unmet')
    if cohorts[0]&cohorts[1]:
        raise ValueError('shared historical and live sessions')


class RehearsalRegistry:
    def __init__(self, root):
        self.root=Path(root).resolve()
        # The serving path should be integrated only with real qualified evidence.
        if not self.root.is_relative_to(Path('/tmp')) or self.root == Path('/tmp'):
            raise ValueError('rehearsal registry must be isolated under /tmp')
        self.root.mkdir(mode=0o700,parents=False,exist_ok=True)

    @contextmanager
    def locked(self):
        with (self.root/'lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    def atomic(self, name, value):
        temporary=self.root/f'.{name}.next'
        with temporary.open('wb') as stream:
            stream.write(worker.canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary,self.root/name)
        fd=os.open(self.root,os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def active(self):
        pointer=self.root/'active.json'
        return json.loads(pointer.read_text()) if pointer.exists() else {'active':None,'previous':None}

    def activate(self, candidate, trained_through, history, live, smoke):
        check_evidence(candidate,trained_through,history,live)
        with self.locked():
            current=self.active()
            digest=candidate['sha256']
            if current['active']==digest:
                return
            self.atomic(f'{digest}.json',candidate)
            # Persist the fallback pointer before making the new version visible.
            self.atomic('active.json',{'active':digest,'previous':current['active']})
            try:
                if not smoke():
                    raise RuntimeError('post-activation health failed')
            except Exception:
                self.atomic('active.json',current)
                raise

    def monitor(self, health):
        with self.locked():
            current=self.active()
            if not current['active']:
                return False
            try:
                healthy=health()
            except Exception:
                healthy=False
            if not healthy:
                self.atomic('active.json',{'active':current['previous'],'previous':None})
                return True
        return False
