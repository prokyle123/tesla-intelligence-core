"""Incrementally reconcile Tessie's archived observations behind the live feed."""
from __future__ import annotations

from contextlib import closing
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import time
from urllib.error import HTTPError, URLError

from . import config, db
from .backfill import history_lock
from .tessie_source import TessieClient, TessieError, parse_state

KEY = 'tessie_history_sync'
INTERVAL = 300
GAP = 900
SETTLE = 1800
DAY = 86400
CHUNK = 6 * 3600
LOOKBACK = 2 * DAY
NIGHT_HOUR_UTC = 8
HISTORY_TABLE = 'tessie_history_reconciled'
REQUEST_LOG_LIMIT = 32
REVISIT_LIMIT = 32
REVISIT_MAX_AGE = 7 * DAY
REVISIT_DELAYS = (6 * 3600, DAY)


def note_request(state, record):
    state['recent_requests'] = [*state.get('recent_requests', []), record][-REQUEST_LOG_LIMIT:]


def queue_slice(state, start, end, now, attempt=0):
    if attempt >= len(REVISIT_DELAYS):
        return
    pending = state.setdefault('unresolved_slices', [])
    if any(entry['start'] <= start and end <= entry['end'] for entry in pending):
        return
    pending.append({'start': start, 'end': end, 'attempt': attempt,
                    'due': now + REVISIT_DELAYS[attempt]})
    del pending[:-REVISIT_LIMIT]


def gaps(con, car, start, end):
    """Find missing spans, including gaps crossing a checkpoint boundary."""
    criteria = "car_id=? AND source='tessie_api' AND (battery_level IS NOT NULL OR battery_temp_c IS NOT NULL)"
    before = con.execute(f'SELECT max(ts) FROM telemetry WHERE {criteria} AND ts<=?',
                         (car, start)).fetchone()[0]
    after = con.execute(f'SELECT min(ts) FROM telemetry WHERE {criteria} AND ts>=?',
                        (car, end)).fetchone()[0]
    stamps = [row[0] for row in con.execute(
        f'SELECT DISTINCT ts FROM telemetry WHERE {criteria} AND ts>? AND ts<? ORDER BY ts',
        (car, start, end))]
    points = [before if before is not None else start, *stamps, after if after is not None else end]
    return [(max(start, math.floor(left)), min(end, math.ceil(right)))
            for left, right in zip(points, points[1:]) if right - left > GAP
            and max(start, left) < min(end, right)]


def unfilled(con, car, missing):
    """Retry only spans that archived measurements have not already covered."""
    if not missing:
        return []
    has_archive = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                              (HISTORY_TABLE,)).fetchone()
    uncovered = []
    for left, right in missing:
        stamps = [row[0] for row in con.execute(
            """SELECT ts FROM telemetry WHERE car_id=? AND source='tessie_history'
            AND ts>? AND ts<? AND battery_temp_c IS NOT NULL ORDER BY ts""", (car, left, right))]
        if has_archive:
            stamps.extend(row[0] for row in con.execute(
                """SELECT measured_at FROM tessie_history_reconciled
                WHERE car_id=? AND measured_at>? AND measured_at<?
                AND json_extract(observation,'$.battery_temp_c') IS NOT NULL""", (car, left, right)))
        points = [left, *sorted(set(stamps)), right]
        if any(b - a > INTERVAL + 1 for a, b in zip(points, points[1:])):
            uncovered.append((left, right))
    return uncovered


def history_rows(payload):
    while isinstance(payload, dict):
        found = [payload[key] for key in ('results', 'states', 'data', 'response') if key in payload]
        if len(found) != 1:
            raise TessieError('Unexpected historical response shape')
        payload = found[0]
    if not isinstance(payload, list) or len(payload) > 128:
        raise TessieError('Unexpected historical response size')
    return payload


def save(con, state, now):
    con.execute("""INSERT INTO system_state(key,value,updated_at) VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (KEY, json.dumps(state, separators=(',', ':')), now))


def retry_time(error, now, failures):
    delay = min(6 * 3600, 900 * 2 ** min(failures - 1, 5))
    cause = error.__cause__
    if isinstance(cause, HTTPError):
        if cause.code in (401, 403):
            delay = max(delay, 6 * 3600)
        header = cause.headers.get('Retry-After') if cause.headers else None
        if header:
            try:
                seconds = int(header)
            except ValueError:
                try:
                    seconds = parsedate_to_datetime(header).timestamp() - now
                except (TypeError, ValueError, OverflowError):
                    seconds = 0
            delay = max(delay, seconds)
    return now + delay


def error_category(error):
    cause = error.__cause__
    if isinstance(cause, HTTPError):
        return f'http_{cause.code}'
    if isinstance(cause, URLError) or isinstance(error, OSError):
        return 'network_or_io'
    return 'response_or_configuration'


def record(con, car, samples, start, end, retrieved):
    """Keep observations immutable and store arrival time outside the vehicle payload."""
    inserted = overlaps = 0
    for sample in samples:
        ts = sample['ts']
        exists = con.execute("""SELECT source FROM telemetry WHERE car_id=? AND ts>? AND ts<?
            ORDER BY source='tessie_history', id LIMIT 1""", (car, ts - .5, ts + .5)).fetchone()
        if exists:
            overlaps += exists[0] != 'tessie_history'
        # Exact live overlaps remain auditable in the independent archive.
        # Previously imported history already preserves that measurement.
        if exists and exists[0] == 'tessie_history':
            continue
        row = db.enrich_sample(sample)
        result = con.execute("""INSERT INTO tessie_history_reconciled
            (car_id, measured_at, retrieved_at, from_ts, to_ts, observation)
            VALUES(?,?,?,?,?,?) ON CONFLICT(car_id,measured_at) DO NOTHING""",
            (car, ts, retrieved, start, end, json.dumps(row, separators=(',', ':'))))
        inserted += result.rowcount
    return inserted, overlaps


def reconcile(client_factory=TessieClient, clock=time.time):
    now = clock()
    with history_lock(), closing(db.connect()) as con:
        source = con.execute("SELECT value FROM system_state WHERE key='source'").fetchone()
        if config.SOURCE_MODE not in ('tessie', 'auto') or not source or json.loads(source[0]).get('active') != 'tessie_api':
            return {'status': 'inactive_source'}

        # Scope automatic reconciliation to intervals with a live upper anchor.
        live = con.execute("""SELECT car_id,ts FROM telemetry WHERE source='tessie_api'
            AND ts<=? AND (battery_level IS NOT NULL OR battery_temp_c IS NOT NULL)
            ORDER BY ts DESC,id DESC LIMIT 1""", (now,)).fetchone()
        if not live or not live['car_id']:
            return {'status': 'awaiting_live_anchor'}
        car = live['car_id']
        identity = hashlib.sha256(car.encode()).hexdigest()
        stored = con.execute('SELECT value FROM system_state WHERE key=?', (KEY,)).fetchone()
        state = json.loads(stored[0]) if stored else {}
        upper = min(int(now - SETTLE), int(live['ts'] - 1))
        if state.get('vehicle') != identity:
            state = {'vehicle': identity, 'cursor': upper - LOOKBACK,
                     'inserted_total': 0, 'requests_total': 0, 'empty_requests_total': 0}
        if now < state.get('retry_at', 0):
            return state

        night = int(now) // DAY * DAY + NIGHT_HOUR_UTC * 3600
        if now < night:
            night -= DAY
        if state.get('night') != night and upper >= night - SETTLE:
            state.update(night=night, night_cursor=night - DAY)
        if 'unresolved_slices' not in state:
            state['unresolved_slices'] = []
            # Seed uncovered slices once when upgrading an existing forward cursor.
            if state['requests_total']:
                for left, right in unfilled(con, car, gaps(con, car, upper-3*DAY, upper)):
                    for start in range(left, right, CHUNK):
                        queue_slice(state, start, min(right, start+CHUNK), now)
        state['unresolved_slices'] = [entry for entry in state['unresolved_slices']
                                      if entry['end'] >= now-REVISIT_MAX_AGE]
        revisit = min((entry for entry in state['unresolved_slices'] if entry['due'] <= now
                       and entry['end'] <= upper), key=lambda entry: entry['due'], default=None)
        client = None
        requests = 0
        lanes = [(key, state.get(key, ceiling), min(ceiling, state.get(key, ceiling)+CHUNK))
                 for key, ceiling in (('cursor', upper), ('night_cursor', night-SETTLE))]
        if revisit is not None:
            lanes.append(('revisit', revisit['start'], revisit['end']))
        for cursor, start, end in lanes:
            if requests >= 2:
                break
            if end <= start:
                continue
            missing = unfilled(con, car, gaps(con, car, start, end))
            seen = inserted = overlaps = 0
            if missing:
                first, last = missing[0][0], missing[-1][1]
                try:
                    if client is None:
                        client = client_factory()
                        if client.vin and client.vin.upper() != car.upper():
                            raise TessieError('Configured vehicle differs from live vehicle')
                        client.vin = car
                    state['attempts_total'] = state.get('attempts_total', state['requests_total']) + 1
                    requests += 1
                    payload = client.history(first, last, INTERVAL)
                    retrieved = clock()
                    rows = history_rows(payload)
                    samples = []
                    boundary_rows = 0
                    for item in rows:
                        sample = parse_state(item, None, car, require_timestamp=True)
                        # Tessie can return the preceding interval bucket when
                        # the request does not start on a sampling boundary.
                        if not first - INTERVAL <= sample['ts'] < last + INTERVAL:
                            raise TessieError('Historical timestamp outside requested interval')
                        if not first <= sample['ts'] < last:
                            boundary_rows += 1
                            continue
                        if (sample['battery_level'] is not None or sample['battery_temp_c'] is not None) and any(
                                left <= sample['ts'] < right for left, right in missing):
                            sample['source'] = 'tessie_history'
                            samples.append(sample)
                    seen = len(samples)
                except (TessieError, OSError, ValueError, TypeError, KeyError) as error:
                    failures = state.get('failures', 0) + 1
                    state.update(status='retrying', failures=failures, error=type(error).__name__,
                                 error_category=error_category(error),
                                 retry_at=retry_time(error, clock(), failures), failed_lane=cursor)
                    note_request(state, dict(lane=cursor, start=first, end=last,
                                             checked_at=clock(), error=state['error_category']))
                    with con:
                        save(con, state, clock())
                    return state

            with con:
                con.execute('BEGIN IMMEDIATE')
                if missing:
                    con.execute("""CREATE TABLE IF NOT EXISTS tessie_history_reconciled (
                        car_id TEXT NOT NULL, measured_at REAL NOT NULL, retrieved_at REAL NOT NULL,
                        from_ts INTEGER NOT NULL, to_ts INTEGER NOT NULL, observation TEXT NOT NULL,
                        PRIMARY KEY(car_id,measured_at)) WITHOUT ROWID""")
                    inserted, overlaps = record(con, car, samples, first, last, retrieved)
                    state['requests_total'] += 1
                    state['empty_requests_total'] += seen == 0
                    state['inserted_total'] += inserted
                    state['last_request'] = dict(lane=cursor, start=first, end=last,
                                                 returned=len(rows), boundary_rows=boundary_rows,
                                                 seen=seen, inserted=inserted, live_overlap=overlaps,
                                                 retrieved_at=retrieved, gaps=len(missing))
                    note_request(state, state['last_request'])
                if cursor == 'revisit':
                    state['unresolved_slices'].remove(revisit)
                else:
                    state[cursor] = end
                for left, right in unfilled(con, car, missing):
                    queue_slice(state, left, right, now, revisit['attempt']+1 if cursor=='revisit' else 0)
                state.update(status='ok', checked_at=clock())
                if missing or state.get('failed_lane') == cursor:
                    for key in ('retry_at', 'failures', 'error', 'error_category', 'failed_lane'):
                        state.pop(key, None)
                save(con, state, clock())
        return state


def main():
    try:
        state = reconcile()
    except BlockingIOError:
        state = {'status': 'import_locked'}
    print(json.dumps({key: value for key, value in state.items()
                      if key not in ('vehicle', 'recent_requests', 'unresolved_slices')} |
                     {'queued_revisits': len(state.get('unresolved_slices', []))}), flush=True)


if __name__ == '__main__':
    main()
