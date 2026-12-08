"""Serialize bounded research CUDA batches with enrolled inference requests."""
from contextlib import contextmanager
import fcntl
import os
import re
import time

OP = 'inference-lease-v1'
MAX_SECONDS = 55


@contextmanager
def slot(path, *, blocking=False):
    fd = os.open(path.with_name('gpu.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def active(db, now):
    return db.execute('SELECT 1 FROM inference_leases WHERE expires>? LIMIT 1', (now,)).fetchone() is not None


def exchange(db, path, request):
    token = request.get('token')
    action = request.get('action')
    result = {'operation': OP, 'ready': False}
    if (set(request) != {'operation', 'action', 'token'} or action not in ('begin', 'end')
            or not isinstance(token, str) or re.fullmatch(r'[0-9a-f]{32}', token) is None):
        return {**result, 'error': 'invalid_request'}
    started = time.monotonic()
    now = time.time()
    with db:
        db.execute('DELETE FROM inference_leases WHERE expires<=?', (now,))
        if action == 'end':
            db.execute('DELETE FROM inference_leases WHERE token=?', (token,))
            return {**result, 'ready': True}
        if db.execute('SELECT count(*) FROM inference_leases').fetchone()[0] >= 8:
            return {**result, 'error': 'lease_capacity'}
        db.execute('INSERT OR REPLACE INTO inference_leases VALUES(?,?)', (token, now + MAX_SECONDS))
    while time.monotonic() - started < 3:
        try:
            with slot(path):
                queued = db.execute("SELECT 1 FROM jobs WHERE kind IN ('simulation','sensitivity','thermal_fit','particle','discovery') "
                                    "AND state IN ('queued','running') LIMIT 1").fetchone() is not None
                return {**result, 'ready': True, 'research_waiting': queued,
                        'checkpoint_wait_seconds': time.monotonic() - started}
        except BlockingIOError:
            time.sleep(.05)
    with db:
        db.execute('DELETE FROM inference_leases WHERE token=?', (token,))
    return {**result, 'error': 'checkpoint_timeout'}
