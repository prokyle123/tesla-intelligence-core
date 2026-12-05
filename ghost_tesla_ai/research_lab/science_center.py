"""Read-only projections for the V6.1 scientific explorer."""
from functools import lru_cache
import json
import sqlite3
import time

from ghost_tesla_ai import thermal_trajectory as thermal
from . import particle, sync


@lru_cache(maxsize=2)
def vehicle(bucket):
    """Read the latest Tessie record and preserve missing fields."""
    now = bucket * 30
    try:
        with sync.ro(sync.PRIMARY) as db:
            fields = ','.join((*thermal.FIELDS, 'raw_json', 'module_temp_min_c', 'module_temp_max_c'))
            row = db.execute(f"""SELECT {fields} FROM telemetry
                WHERE source='tessie_api' AND ts <= ? ORDER BY ts DESC LIMIT 1""", (now + 32,)).fetchone()
            if not row:
                return None
            return {
                'at': row['ts'], 'state': thermal.classify(row),
                'timestamp_verified': thermal.timestamp_verified(row),
                'pack_f': thermal.fahrenheit(thermal.number(row['battery_temp_c'])),
                'ambient_f': thermal.fahrenheit(thermal.number(row['outside_temp_c'])),
                'module_min_f': thermal.fahrenheit(thermal.number(row['module_temp_min_c'])),
                'module_max_f': thermal.fahrenheit(thermal.number(row['module_temp_max_c'])),
                'charge_kw': thermal.number(row['charger_power_kw']),
            }
    except (OSError, sqlite3.Error, ValueError):
        return None


@lru_cache(maxsize=2)
def evidence(bucket):
    """Summarize thirty UTC days of indexed telemetry and the reconciliation ledger."""
    now = bucket * 300
    cutoff = (now // 86400 - 29) * 86400
    output = {'days': [], 'reconciliation': None, 'available': False}
    try:
        with sync.ro(sync.PRIMARY) as db:
            first = db.execute('SELECT car_id FROM telemetry ORDER BY car_id LIMIT 1').fetchone()
            last = db.execute('SELECT car_id FROM telemetry ORDER BY car_id DESC LIMIT 1').fetchone()
            single = first and last and first['car_id'] == last['car_id']
            car_filter = '' if single else """AND car_id=(SELECT car_id FROM telemetry
                WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1)"""
            for row in db.execute(f"""SELECT CAST(ts/86400 AS INTEGER)*86400 AS at, source,
                    count(*) AS samples FROM telemetry
                WHERE source IN ('tessie_api','tessie_history') AND ts>=? {car_filter}
                GROUP BY at,source ORDER BY at""", (cutoff,)):
                output['days'].append(dict(row))
            output['available'] = True
            row = db.execute("SELECT value FROM system_state WHERE key='tessie_history_sync'").fetchone()
            if row:
                ledger = json.loads(row[0])
                output['reconciliation'] = {key: ledger.get(key) for key in (
                    'status', 'checked_at', 'recent_cursor', 'historical_cursor', 'sleep_cursor',
                    'last_request', 'requests_total', 'empty_requests_total', 'inserted_total')}
            output['recovered_days'] = [list(row) for row in db.execute("""
                SELECT CAST(measured_at/86400 AS INTEGER)*86400, count(*)
                FROM tessie_history_reconciled WHERE measured_at>=?
                  AND car_id=(SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1)
                GROUP BY 1 ORDER BY 1""", (cutoff,))]
    except (OSError, sqlite3.Error, ValueError):
        pass
    return output


@lru_cache(maxsize=32)
def daily_evidence(day, bucket):
    """Count available sensor fields and within-day continuity on demand."""
    try:
        with sync.ro(sync.PRIMARY) as db:
            row = db.execute("""WITH samples AS (
                SELECT ts,battery_temp_c,outside_temp_c,module_temp_min_c,module_temp_max_c,
                       ts-lag(ts) OVER (ORDER BY ts,id) AS gap
                FROM telemetry WHERE source='tessie_api' AND ts>=? AND ts<?
                 AND car_id=(SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY ts DESC LIMIT 1)
            ) SELECT count(battery_temp_c) AS pack,count(outside_temp_c) AS ambient,
                     count(module_temp_min_c) AS module_min,count(module_temp_max_c) AS module_max,
                     sum(gap>900) AS gaps, max(gap) AS largest_gap FROM samples""",
                (day, day+86400)).fetchone()
            return dict(row)
    except (OSError, sqlite3.Error):
        return None


@lru_cache(maxsize=12)
def cohort(job_id, done):
    """Read existing immutable visits and scored checkpoints. Never rerun a forecast."""
    try:
        with sync.ro(sync.ROOT / 'particle.sqlite3') as db:
            job = db.execute("""SELECT j.id,j.scope,j.dataset,j.config,j.backend,j.done,j.total,j.runtime,
                j.created,j.finished,j.objective,d.received,d.data FROM jobs j
                JOIN particle_datasets d ON d.id=j.dataset WHERE j.id=? AND j.kind='particle'""", (job_id,)).fetchone()
            if not job or job['done'] != done:
                return None
            manifest = json.loads(job['data'])
            cfg = json.loads(job['config'])
            train, visits = particle.split(manifest, cfg['study'])
            rows = []
            for item in db.execute("""SELECT offset,at,seconds,json_remove(data,'$.visualization') AS record
                                      FROM batches WHERE job=? ORDER BY offset LIMIT 96""", (job_id,)):
                if not 0 <= item['offset'] < len(visits):
                    continue
                visit = visits[item['offset']]
                record = json.loads(item['record'])
                if record['issue'] != visit['observations'][-1][0]:
                    continue
                diagnostics = record['diagnostics']
                execution = record['execution']
                rows.append({
                    'issue': record['issue'], 'observations': visit['observations'], 'targets': visit['targets'],
                    'forecast': record['forecast'], 'errors': record['errors'],
                    'diagnostics': {key: diagnostics.get(key) for key in (
                        'ess','ess_min','resampling','updates','log_predictive_density','particles','retention','heat','max_weight')},
                    'execution': {key: execution.get(key) for key in (
                        'backend','updates','steps','wall_seconds','kernel_seconds','reference_wall_seconds','context_reused')},
                    'at': item['at'], 'checkpoint_seconds': item['seconds'],
                })
            return {
                **{key: job[key] for key in ('id','scope','dataset','backend','done','total','runtime',
                                              'created','finished','objective','received')},
                'config': cfg, 'visits': rows, 'training_visits': len(train),
            }
    except (OSError, sqlite3.Error, ValueError, KeyError, IndexError):
        return None
