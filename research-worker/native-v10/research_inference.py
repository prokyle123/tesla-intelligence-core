"""Pi inference coordination over the enrolled research SSH channel."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import subprocess
import time

CACHE=Path('/var/lib/ghost-research-lab-pi/snapshot.json')
OP='inference-lease-v1'


def enrolled():
    try:
        state=json.loads(CACHE.read_text())
        return (time.time()-state['connected_at'] < 90
                and state['desktop'].get('inference_lease_protocol') == 1)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def exchange(action, token):
    result=subprocess.run(
        ['ssh','-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oConnectTimeout=2',
         '-oClearAllForwardings=yes','-oRequestTTY=no','ghost-research-v5','/opt/ghost-research-v5/worker.py'],
        input=json.dumps({'operation':OP,'action':action,'token':token}),
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=5,check=True)
    if len(result.stdout)>4096:
        raise ValueError('invalid inference lease response')
    response=json.loads(result.stdout)
    if response.get('operation')!=OP or response.get('ready') is not True:
        raise RuntimeError('research CUDA checkpoint not available')
    return response


@contextmanager
def lease():
    if not enrolled():
        yield {}, None
        return
    token=secrets.token_hex(16)
    try:
        response=exchange('begin',token)
        options={'keep_alive':'90s'} if response.get('research_waiting') else {}
        yield options, response.get('checkpoint_wait_seconds')
    finally:
        try:
            exchange('end',token)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            # The desktop lease expires independently if the Pi cannot reach it.
            pass
