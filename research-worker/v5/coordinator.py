"""Pi-only scheduler and independent replay scorer."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import subprocess
import time
import threading

import worker
import audit_research
import thermal_governance
import advanced_scheduler
import investigation
import optimization

SOURCE = Path('/var/lib/ghost-tesla-ai/calibration/forecast_observations.sqlite3')
STATE = Path('/var/lib/ghost-tesla-research-v5')
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, dataset TEXT NOT NULL, domain TEXT NOT NULL,
    method TEXT NOT NULL, payload TEXT NOT NULL, created INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', due INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0, error TEXT, result TEXT, metrics TEXT,
    backend TEXT, seconds REAL
);
CREATE TABLE IF NOT EXISTS shadow_models (
    domain TEXT PRIMARY KEY, job_id TEXT NOT NULL, frozen_at INTEGER NOT NULL,
    method TEXT NOT NULL, coefficients TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shadow_closed (
    source_id INTEGER PRIMARY KEY, closed_at INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shadow_issues (
    source_id INTEGER PRIMARY KEY, domain TEXT NOT NULL, issue REAL NOT NULL,
    issued_by_shadow_at INTEGER NOT NULL, window_end REAL NOT NULL,
    baseline REAL NOT NULL, challenger REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shadow_outcomes (
    domain TEXT NOT NULL, issue REAL NOT NULL, window_end REAL NOT NULL,
    baseline REAL NOT NULL, challenger REAL NOT NULL, measured REAL NOT NULL,
    PRIMARY KEY(domain,issue)
);
CREATE TABLE IF NOT EXISTS remote_work (
    phase TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def datasets(source, now, *, mature_delay=worker.DAY, minimum_issue=None):
    # Skip the recent period so overlapping windows can mature before selection.
    sql = """SELECT scenario,label,car_id,issued_at,window_end,scored_at,
                    predicted_f,outside_f,actual_f
             FROM observations
             WHERE status='SCORED' AND reason='verified passive path; measured pack temperature'
               AND outside_f IS NOT NULL AND scored_at <= ?
               AND coalesce(forecast_source,'') NOT LIKE '%approved V5 thermal correction%'
               AND issued_at >= ? AND window_end <= ?
             ORDER BY scenario,label,car_id,issued_at,id LIMIT 10000"""
    groups = {}
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=2)) as con:
        for scenario, label, car, *row in con.execute(
                sql, (now, minimum_issue if minimum_issue is not None else now - 120 * worker.DAY,
                      now - mature_delay)):
            windows = groups.setdefault((scenario, label, car), [])
            if not windows or row[0] > windows[-1][1] + worker.OBSERVATION_MARGIN:
                windows.append(row)
    for (scenario, label, car), rows in groups.items():
        domain = '/'.join((scenario, label, worker.digest(car)[:12]))
        yield domain, rows[-1000:]


def schedule(con, source, now):
    for domain, rows in datasets(source, now):
        dataset = worker.digest([worker.VERSION, rows])
        tried = {row[0] for row in con.execute(
            'SELECT method FROM jobs WHERE domain=? AND dataset=?', (domain, dataset))}
        # Always establish the intercept-only run. Use prior replay results to
        # order subsequent feature ablations for this condition and horizon.
        ranked = [row[0] for row in con.execute("""
            SELECT method, avg(json_extract(metrics,'$.challenger.mae') -
                               json_extract(metrics,'$.baseline.mae')) gain
            FROM jobs WHERE domain=? AND status='done' GROUP BY method ORDER BY gain,method
        """, (domain,))]
        choices = (('bias',) if not tried else (*ranked, *worker.MASKS))
        method = next((item for item in choices if item not in tried), None)
        if method is None or con.execute(
                "SELECT 1 FROM jobs WHERE domain=? AND status='pending'", (domain,)).fetchone():
            continue
        if con.execute("SELECT count(*) FROM jobs WHERE status='pending'").fetchone()[0] >= 32:
            break
        job = {'version': worker.VERSION, 'method': method, 'rows': rows}
        try:
            worker.validate(job)
        except ValueError:
            continue
        con.execute("""INSERT OR IGNORE INTO jobs(id,dataset,domain,method,payload,created)
                       VALUES(?,?,?,?,?,?)""",
                    (worker.digest([domain, job]), dataset, domain, method,
                     worker.canonical(job).decode(), now))


def schedule_window_study(con, source, now):
    # Existing workers can examine distinct recent cohorts without upgrading the protocol.
    previous = con.execute("SELECT max(created) FROM jobs WHERE domain LIKE 'window-study/%'").fetchone()[0]
    if previous and now-previous<1800:
        return
    groups = sorted(datasets(source, now), key=lambda item: (-len(item[1]),item[0]))
    for domain, rows in groups:
        for window in (21, 28):
            recent = [row for row in rows if row[0]>=rows[-1][0]-window*worker.DAY]
            if len(recent)<50 or len(rows)-len(recent)<15:
                continue
            study = f'window-study/{window}d/{domain}'
            latest = con.execute("""SELECT max(json_extract(payload,'$.rows[#-1][1]')) FROM jobs
                                    WHERE domain=? AND payload!=''""",(study,)).fetchone()[0]
            if latest and sum(row[0]>latest for row in recent)<8:
                continue
            method = 'combined'
            dataset = worker.digest([worker.VERSION,recent])
            if con.execute('SELECT 1 FROM jobs WHERE dataset=? AND method=?',(dataset,method)).fetchone():
                continue
            job = {'version':worker.VERSION,'method':method,'rows':recent}
            try:
                worker.validate(job)
            except ValueError:
                continue
            con.execute("""INSERT OR IGNORE INTO jobs(id,dataset,domain,method,payload,created)
                           VALUES(?,?,?,?,?,?)""",
                        (worker.digest([study,job]),dataset,study,method,worker.canonical(job).decode(),now))
            return


def execute_remote(target, request, timeout=20, on_accept=None):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}', target):
        raise ValueError('invalid SSH target')
    options = ['-oBatchMode=yes', '-oStrictHostKeyChecking=yes', '-oConnectTimeout=3',
               '-oClearAllForwardings=yes', '-oRequestTTY=no']
    ssh_config = os.environ.get('GHOST_RESEARCH_SSH_CONFIG')
    if ssh_config:
        options.extend(('-F', ssh_config))
    command = os.environ.get('GHOST_WORKER_SSH_COMMAND', 'ghost-research-lab')
    # Cap disk and heap use even if an enrolled worker sends an invalid response.
    with subprocess.Popen(['ssh', *options, target, command],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        timed_out = threading.Event()
        def terminate():
            timed_out.set()
            try:
                process.kill()
            except ProcessLookupError:
                pass

        timer = threading.Timer(timeout, terminate)
        timer.start()
        try:
            process.stdin.write(worker.canonical(request))
            process.stdin.close()
            if on_accept:
                notice = process.stdout.readline(512)
                if not notice:
                    check_remote_exit(process, timed_out)
                    raise ValueError('remote worker sent no acknowledgement')
                try:
                    acknowledgement = json.loads(notice)
                except (ValueError, UnicodeError):
                    raise ValueError('remote worker sent malformed acknowledgement') from None
                if acknowledgement != {'event':'accepted','job':worker.digest(request['job'])}:
                    raise ValueError('invalid worker acknowledgement')
                on_accept()
            raw = process.stdout.read(worker.LIMIT + 1)
            if len(raw) > worker.LIMIT:
                raise ValueError('remote response exceeds protocol limit')
            check_remote_exit(process, timed_out)
            if not raw:
                raise ValueError('remote worker sent no response')
            try:
                return json.loads(raw)
            except (ValueError, UnicodeError):
                raise ValueError('remote worker sent malformed JSON') from None
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def check_remote_exit(process, timed_out):
    status = process.wait()
    if timed_out.is_set():
        raise TimeoutError('remote worker exceeded its deadline')
    if status:
        raise ValueError(f'remote worker exited with status {status}')


def run_one(con, now, target):
    row = con.execute("""SELECT id,payload,attempts FROM jobs
        WHERE status='pending' AND due<=? ORDER BY attempts,created,json_array_length(payload,'$.rows') DESC,id LIMIT 1""",
                      (now,)).fetchone()
    if not row:
        return False
    job_id, payload, attempts = row
    # Commit the attempt before computation so interrupted jobs retry after a
    # bounded delay. The systemd service is the sole scheduler process.
    con.execute("UPDATE jobs SET attempts=attempts+1,due=? WHERE id=?",
                (now + 60 * 2 ** attempts, job_id))
    con.commit()
    backend = 'pi'
    start = time.monotonic()
    try:
        job = json.loads(payload)
        worker.validate(job)
        retry = con.execute("SELECT value FROM metadata WHERE key='remote_retry'").fetchone()
        if target and (not retry or int(retry[0]) <= now):
            try:
                capabilities = execute_remote(target, {'operation': 'capabilities'})
                if (capabilities['version'] != worker.VERSION or
                        capabilities['cpu_only'] is not True or
                        capabilities['accepting'] is not True or
                        job['method'] not in capabilities['methods']):
                    raise ValueError('incompatible worker')
                remote = execute_remote(target, {'operation': 'replay', 'job': job})
                worker.score(job, remote)
                partitions = list(worker.folds(job['rows']))
                for index in {0, len(partitions) - 1, int(job_id[:8], 16) % len(partitions)}:
                    _, train, _ = partitions[index]
                    expected = worker.fit(train, job['method'])
                    if any(abs(a - b) > 1e-9 for a, b in zip(expected, remote['folds'][index][1])):
                        raise ValueError('remote fit verification failed')
                result = remote
                backend = 'desktop-verified'
                con.execute("INSERT OR REPLACE INTO remote_work VALUES('completed',?,?)",
                            (time.time(),'thermal replay'))
                con.execute("DELETE FROM metadata WHERE key='remote_retry'")
            except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
                con.execute("INSERT OR REPLACE INTO metadata VALUES('remote_last_failure',?)",
                            (type(error).__name__,))
                con.execute("INSERT OR REPLACE INTO metadata VALUES('remote_retry',?)",
                            (str(now + 1800),))
        if backend == 'pi':
            result = worker.execute(job)
        metrics = worker.score(job, result)
        con.execute("""UPDATE jobs SET status='done', result=?, metrics=?, backend=?,
                       seconds=?, error=NULL WHERE id=?""",
                    (worker.canonical(result).decode(), worker.canonical(metrics).decode(),
                     backend, time.monotonic() - start, job_id))
        print(job_id[:12], backend, worker.canonical(metrics).decode(), flush=True)
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as error:
        con.execute("UPDATE jobs SET status=?, error=? WHERE id=?",
                    ('failed' if attempts >= 2 else 'pending', type(error).__name__, job_id))
    return True


def shadow(con, source, now):
    # Freeze one exploratory candidate per condition after all methods have
    # run on one snapshot. Never consume those later outcomes in selection.
    for domain, job_id, method, payload in con.execute("""
        SELECT j.domain,j.id,j.method,j.payload FROM jobs j
        WHERE j.status='done' AND j.payload!='' AND j.domain NOT LIKE 'window-study/%'
          AND j.domain NOT LIKE '%/coldest12/%'
          AND json_extract(j.metrics,'$.days') >= 7
          AND json_extract(j.metrics,'$.windows') >= 20
          AND NOT EXISTS (SELECT 1 FROM shadow_models s WHERE s.domain=j.domain)
          AND (SELECT count(*) FROM jobs k WHERE k.domain=j.domain
               AND k.dataset=j.dataset AND k.status='done') = 4
          AND json_extract(j.metrics,'$.challenger.mae') <
              json_extract(j.metrics,'$.baseline.mae')
        ORDER BY json_extract(j.metrics,'$.challenger.mae') -
                 json_extract(j.metrics,'$.baseline.mae'), j.id
    """).fetchall():
        rows = json.loads(payload)['rows']
        coefficients = worker.fit(rows, method)
        con.execute("INSERT OR IGNORE INTO shadow_models VALUES (?,?,?,?,?)",
                    (domain, job_id, now, method, json.dumps(coefficients)))

    models = {
        domain: (frozen, method, json.loads(coefficients))
        for domain, frozen, method, coefficients in con.execute(
            'SELECT domain,frozen_at,method,coefficients FROM shadow_models')
    }
    if not models:
        return
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=2)) as recorder:
        pending = recorder.execute("""
            SELECT id,scenario,label,car_id,issued_at,window_end,predicted_f,outside_f
            FROM observations WHERE status='PENDING' AND issued_at <= ?
            AND min(target_ts, window_end - 600) > ? AND label != 'coldest12'
            AND outside_f IS NOT NULL AND coalesce(forecast_source,'') NOT LIKE '%approved V5 thermal correction%'
            ORDER BY issued_at,id LIMIT 1000
        """, (now, now))
        for source_id, scenario, label, car, issue, end, baseline, ambient in pending:
            domain = '/'.join((scenario, label, worker.digest(car)[:12]))
            if domain not in models or issue <= models[domain][0] or time.time() >= end:
                continue
            if not all(-100 <= value <= 200 for value in (baseline, ambient)):
                continue
            previous_end = con.execute('SELECT max(window_end) FROM shadow_issues WHERE domain=?',
                                       (domain,)).fetchone()[0]
            if previous_end is not None and issue <= previous_end + worker.OBSERVATION_MARGIN:
                continue
            _, method, coefficients = models[domain]
            vector = worker.features((issue, end, None, baseline, ambient), method)
            correction = sum(a * b for a, b in zip(coefficients, vector))
            con.execute("INSERT OR IGNORE INTO shadow_issues VALUES (?,?,?,?,?,?,?)",
                        (source_id, domain, issue, int(time.time()), end, baseline,
                         baseline + max(-15, min(15, correction))))
        unresolved = con.execute("""
            SELECT i.source_id,i.domain,i.issue,i.window_end,i.baseline,i.challenger
            FROM shadow_issues i WHERE i.window_end <= ? AND NOT EXISTS (
                SELECT 1 FROM shadow_outcomes o WHERE o.domain=i.domain AND o.issue=i.issue)
            AND NOT EXISTS (SELECT 1 FROM shadow_closed x WHERE x.source_id=i.source_id)
            ORDER BY i.issue LIMIT 2000
        """, (now,)).fetchall()
        for source_id, domain, issue, end, baseline, challenger in unresolved:
            row = recorder.execute("""
                SELECT actual_f FROM observations WHERE id=? AND issued_at=? AND window_end=?
                AND predicted_f=? AND status='SCORED' AND scored_at <= ?
                AND reason='verified passive path; measured pack temperature'
            """, (source_id, issue, end, baseline, now)).fetchone()
            if row and row[0] is not None and -100 <= row[0] <= 200:
                con.execute("INSERT OR IGNORE INTO shadow_outcomes VALUES (?,?,?,?,?,?)",
                            (domain, issue, end, baseline, challenger, row[0]))
            else:
                status=recorder.execute('SELECT status FROM observations WHERE id=?',(source_id,)).fetchone()
                if status and status[0] not in ('PENDING','SCORED'):
                    con.execute('INSERT OR IGNORE INTO shadow_closed VALUES (?,?,?)',
                                (source_id,now,'recorder rejected'))
                elif end<now-7*worker.DAY:
                    con.execute('INSERT OR IGNORE INTO shadow_closed VALUES (?,?,?)',
                                (source_id,now,'no verified outcome'))
        con.execute("DELETE FROM shadow_closed WHERE closed_at < ?",(now-60*worker.DAY,))
        con.execute("DELETE FROM shadow_issues WHERE window_end < ?", (now - 30 * worker.DAY,))


def open_state(state):
    db=sqlite3.connect(state,timeout=2)
    db.execute('PRAGMA max_page_count=16384')
    return db


def cleanup_fold_artifacts(db, now):
    for table,column in (('advanced_trials','created'),('numeric_trials','at')):
        if db.execute('SELECT 1 FROM sqlite_schema WHERE name=?',(table,)).fetchone():
            db.execute(f'UPDATE {table} SET models=NULL WHERE {column}<? AND models IS NOT NULL',
                       (now-45*worker.DAY,))


def cycle(state, source, target=''):
    now = int(time.time())
    with closing(open_state(state)) as con, con:
        con.executescript(SCHEMA)
        cleanup_fold_artifacts(con,now)
        con.execute("""UPDATE jobs SET status='failed',error='interrupted or retry limit'
                       WHERE status='pending' AND attempts>=3 AND due<=?""", (now,))
        con.execute("""UPDATE jobs SET payload='',result=NULL WHERE status!='pending'
                       AND created < ? AND payload!=''""", (now - 30 * worker.DAY,))
        con.execute("DELETE FROM shadow_outcomes WHERE window_end < ?", (now - 365 * worker.DAY,))
        schedule(con, source, now)
        if source == SOURCE and target and not con.execute(
                "SELECT 1 FROM jobs WHERE status='pending'").fetchone():
            schedule_window_study(con, source, now)
        legacy_ran = run_one(con, now, target)
        shadow(con, source, now)
    if source == SOURCE:
        if not legacy_ran:
            with closing(open_state(state)) as con, con:
                advanced_scheduler.cycle(con, source, now, target, datasets, execute_remote)
        with closing(open_state(state)) as con, con:
            optimization.cycle(con,datasets(source,now),now)
            optimization.prospective(con,source,now)
        thermal_governance.cycle(state, source, now)
        with closing(open_state(state)) as con, con:
            audit_research.cycle(con, now)
            audit_research.live_shadow(con, audit_research.LIVE, now)
        if endpoint := os.environ.get('GHOST_RESEARCH_REASONING_URL',
                                      ''):
            with closing(open_state(state)) as con, con:
                audit_research.reason_remotely(con, now, endpoint)
        with closing(open_state(state)) as con, con:
            investigation.actions(con, now)
            investigation.inventory(con, audit_research.LIVE, now)
            investigation.qualification(con, state, source, now)


if __name__ == '__main__':
    if shutil.disk_usage(STATE).free < 1024**3:
        print('Research deferred due to Pi disk space', flush=True)
        raise SystemExit(0)
    temperature = Path('/sys/class/thermal/thermal_zone0/temp')
    if temperature.exists() and int(temperature.read_text()) >= 75000:
        print('Research deferred due to Pi temperature', flush=True)
        raise SystemExit(0)
    cycle(STATE / 'research.sqlite3', SOURCE, os.environ.get('GHOST_RESEARCH_SSH', ''))
