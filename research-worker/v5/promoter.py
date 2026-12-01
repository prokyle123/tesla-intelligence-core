"""Root-held activation transaction for exact approved Pi-local thermal manifests."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

import promotion_adapter as adapter

ACTIVE=Path('/etc/ghost-tesla-ai/v5-approved-thermal.json')
APPROVAL=Path('/etc/ghost-tesla-ai/v5-promotion-approvals.json')
STORE=Path('/var/lib/ghost-tesla-governance-v5')
POLICY='ghost-v5-promotion-approvals-1'
MAX=16384


def read(path):
    try:
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not adapter.root_authorized(info) or info.st_size>MAX:
                raise ValueError('untrusted governance file')
            return json.loads(stream.read(MAX+1))
    except FileNotFoundError:
        return None


def write(path, data, mode=0o600):
    if data is None:
        path.unlink(missing_ok=True)
    else:
        fd,name=tempfile.mkstemp(prefix='.v5-governance-',dir=path.parent)
        try:
            with os.fdopen(fd,'w') as stream:
                json.dump(data,stream,sort_keys=True,allow_nan=False,separators=(',',':'))
                stream.flush()
                os.fchmod(stream.fileno(),mode)
                os.fsync(stream.fileno())
            os.replace(name,path)
        finally:
            Path(name).unlink(missing_ok=True)
    directory=os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def identity(manifest):
    if (set(manifest)!={'policy','records','sha256'} or manifest['policy']!=adapter.POLICY or
            not 1<=len(manifest['records'])<=12 or
            adapter.digest({key:value for key,value in manifest.items() if key!='sha256'})!=manifest['sha256']):
        raise ValueError('invalid manifest')
    records=manifest['records']
    if any(not adapter.valid(record) for record in records):
        raise ValueError('candidate failed existing adapter validation')
    scopes=[tuple(record[k] for k in ('vehicle_key','scenario','hours','source','band')) for record in records]
    if len(set(scopes))!=len(scopes):
        raise ValueError('ambiguous target scopes')
    stable=[{k:v for k,v in record.items() if k!='approved_at'} for record in records]
    return adapter.digest({'policy':adapter.POLICY,'records':stable})


def approved(path):
    payload=read(path)
    if payload is None:
        return set()
    if set(payload)!={'policy','approved'} or payload['policy']!=POLICY or not isinstance(payload['approved'],list) or (
            len(payload['approved'])>20 or any(not isinstance(value,str) or
            not re.fullmatch(r'[a-f0-9]{64}',value) for value in payload['approved'])):
        raise ValueError('invalid operator approval')
    return set(payload['approved'])


def runtime(manifest):
    start=time.monotonic()
    for record in manifest['records']:
        card={'hours':record['hours'],'range_calibrated':True,'pack_f':40,'outside_f':35,
              'source':record['source']}
        a,b,c=record['coefficients']
        for _ in range(500):
            correction=max(-15,min(15,a+b*(card['pack_f']-50)/30+c*(card['outside_f']-50)/30))
            if not 25<=card['pack_f']+correction<=55:
                raise ValueError('local candidate output invalid')
    if time.monotonic()-start>.25:
        raise ValueError('local model runtime limit exceeded')


def evidence(action, data=None):
    path=Path(__file__).with_name('promotion_evidence.py')
    request=json.dumps(data,allow_nan=False) if data is not None else ''
    result=subprocess.run(['/usr/bin/python3','-I','-B','-c',
        'import runpy,sys; p=sys.argv.pop(1); sys.path.insert(0,p.rsplit("/",1)[0]); runpy.run_path(p,run_name="__main__")',
        str(path),action],input=request,text=True,capture_output=True,timeout=30,check=True,
        user='ghost',group='ghost',extra_groups=[])
    if len(result.stdout)>MAX:
        raise ValueError('excessive evidence response')
    return json.loads(result.stdout)


class Governor:
    def __init__(self, store, active, approvals):
        self.store,self.active,self.approvals=store,active,approvals
        if not adapter.root_authorized(store.stat()) or not adapter.root_authorized(active.parent.stat()):
            raise ValueError('untrusted governance path')
        self.state=store/'state.json'

    @contextmanager
    def lock(self):
        with (self.store/'lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    def manifest(self,key):
        if key is None:
            return None
        if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{64}',key):
            raise ValueError('invalid local version key')
        found=read(self.store/f'{key}.json')
        if identity(found)!=key:
            raise ValueError('version identity mismatch')
        return found

    def revert(self,state, approvals, reason, now):
        bad=state.get('active')
        previous=state.get('previous')
        if previous not in approvals:
            previous=None
        write(self.active,self.manifest(previous),0o644)
        rejected=list(dict.fromkeys([*state.get('rejected',[]),bad]))[-20:]
        state.update(active=previous,previous=None,pending=False,rejected=rejected,last_result=reason,activated=now)
        write(self.state,state)
        return reason

    def cycle(self, proposal, health, monitor, now):
        with self.lock():
            state=read(self.state) or {'active':None,'previous':None,'pending':False,'rejected':[]}
            approvals=approved(self.approvals)
            if state['pending']:
                return self.revert(state,approvals,'recovered interrupted activation',now)
            existing=read(self.active)
            live_key=identity(existing) if existing else None
            if live_key!=state['active']:
                return 'existing manifest managed by another authority'
            if live_key:
                if live_key not in approvals:
                    return self.revert(state,approvals,'operator approval revoked',now)
                if not call_health(health):
                    return self.revert(state,approvals,'forecast health regression',now)
                try:
                    measured=monitor(existing,state['activated'])
                except (OSError,ValueError,subprocess.SubprocessError):
                    measured=[]
                if any(row.get('state')=='review_degradation' for row in measured):
                    return self.revert(state,approvals,'verified live degradation',now)
            if not approvals:
                return 'awaiting exact operator approval'
            candidate=proposal()
            if not candidate.get('records'):
                return 'awaiting independent qualification and range approval'
            key=identity(candidate)
            if key==live_key or key not in approvals or key in state.get('rejected',[]):
                return 'no newly approved qualified version'
            runtime(candidate)
            if not call_health(health):
                return 'incumbent forecast health unavailable'
            write(self.store/f'{key}.json',candidate)
            state.update(active=key,previous=live_key,pending=True,activated=now)
            write(self.state,state)
            write(self.active,candidate,0o644)
            if not call_health(health):
                return self.revert(state,approvals,'activation health regression',now)
            state.update(pending=False,last_result='activated')
            write(self.state,state)
            return 'activated'


def call_health(check):
    try:
        return check() is True
    except (OSError,ValueError,subprocess.SubprocessError):
        return False


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='proposal':
        candidate=evidence('proposal')
        if not candidate['records']:
            print('No qualified scope with a current existing range approval.')
        else:
            print(json.dumps({'candidate_identity':identity(candidate),'candidate':candidate},indent=2))
    elif len(sys.argv)==3 and sys.argv[1]=='approve':
        if os.geteuid()!=0:
            raise SystemExit('Approving a production candidate requires root.')
        governor=Governor(STORE,ACTIVE,APPROVAL)
        with governor.lock():
            candidate=evidence('proposal')
            if not candidate['records'] or identity(candidate)!=sys.argv[2]:
                raise SystemExit('The reviewed proposal is unavailable or has changed.')
            consent=approved(APPROVAL)|{sys.argv[2]}
            if len(consent)>20:
                raise SystemExit('Review the existing approval list before adding another version.')
            write(APPROVAL,{'policy':POLICY,'approved':sorted(consent)})
        print('Approved exact qualified version '+sys.argv[2])
    elif len(sys.argv)==1:
        print(Governor(STORE,ACTIVE,APPROVAL).cycle(
            lambda:evidence('proposal'),lambda:evidence('health'),
            lambda manifest,activated:evidence('monitor',dict(records=manifest['records'],activated=activated)),
            int(time.time())))
