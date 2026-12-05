"""Bounded pack-temperature challenger using audit-aligned live outcomes."""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import sqlite3
import statistics

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np

VERSION = "pack-hybrid-ridge-v1"
TARGET = "pack_temp_60m"
DAY = 86400
BASE = '''o.battery_temp_c,o.outside_temp_c,o.inside_temp_c,o.battery_level,
          o.charge_input_kw,o.charger_power_kw,o.speed_kmh,o.climate_on,
          o.battery_heater_on,o.preconditioning,o.plugged_in,o.shift_state,o.charging_state'''
SCHEMA = '''
CREATE TABLE IF NOT EXISTS pack_hybrid_artifacts (
  artifact_id TEXT PRIMARY KEY, trained_at REAL NOT NULL, brand TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pack_hybrid_state (
  key TEXT PRIMARY KEY, checked_at REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pack_hybrid_forecasts (
  audit_id INTEGER PRIMARY KEY, incumbent_generation INTEGER NOT NULL, artifact_id TEXT NOT NULL,
  frozen_at REAL NOT NULL, issued_at REAL NOT NULL, target_at REAL NOT NULL,
  session_start REAL, regime TEXT NOT NULL, incumbent_c REAL NOT NULL, persistence_c REAL NOT NULL,
  physical_c REAL NOT NULL, residual_c REAL NOT NULL, actual_c REAL, status TEXT NOT NULL DEFAULT 'PENDING');
'''


def regime(row):
    if row['speed_kmh'] > 2:
        return "moving"
    if row['battery_heater_on'] or row['preconditioning'] or row['climate_on']:
        return "heated"
    if str(row['charging_state']).lower() == 'charging':
        return "charging"
    if row['shift_state'] == 'P':
        return "passive"
    return "other"


def features(row):
    numeric = ('battery_temp_c','outside_temp_c','inside_temp_c','battery_level',
               'speed_kmh','charge_input_kw','charger_power_kw','climate_on',
               'battery_heater_on','preconditioning','plugged_in')
    if any(row[k] is None or not math.isfinite(row[k]) for k in numeric):
        return None
    return [float(row[k]) for k in numeric]


def fit(rows):
    data = [(r, features(r)) for r in rows]
    data = [(r,x) for r,x in data if x is not None]
    if len(data) < 100 or len({int(r['target_ts']//DAY) for r,_ in data}) < 7:
        return None
    x = np.asarray([x for _,x in data])
    y = np.asarray([r['actual_value'] for r,_ in data]) - x[:,0]
    ambient_gap = x[:,1] - x[:,0]
    passive = np.asarray([regime(r) == 'passive' for r,_ in data])
    eligible = passive & (np.abs(ambient_gap) > 1)
    retention = (float(np.clip(np.median(y[eligible]/ambient_gap[eligible]),0,1))
                 if np.count_nonzero(eligible) >= 30 else 0.0)
    physical = np.where(passive, retention*ambient_gap, 0)
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale < 1e-6] = 1
    z = (x-mean)/scale
    residual = y-physical
    bias = float(residual.mean())
    weights = np.linalg.solve(z.T @ z + 8*np.eye(z.shape[1]), z.T @ (residual-bias))
    return {'center':mean.tolist(),'scale':scale.tolist(),'weights':weights.tolist(),
            'retention':retention,'bias':bias,'rows':len(data)}


def session_start(live, row):
    preceding = live.execute("""SELECT ts, source,shift_state,speed_kmh,charging_state,
          battery_heater_on,preconditioning,climate_on
          FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ? ORDER BY ts DESC""",
          (row['car_id'],row['predicted_at']-2*DAY,row['predicted_at']))
    earlier = row['predicted_at']
    state = regime(row)
    for sample in preceding:
        if sample['source'] != 'tessie_api' or sample['speed_kmh'] is None or (
                earlier - sample['ts'] > 300 or regime(sample) != state):
            return earlier
        earlier = sample['ts']
    return None


def _state(con, key, now, payload):
    con.execute('INSERT OR REPLACE INTO pack_hybrid_state VALUES (?,?,?)',
                (key,now,json.dumps(payload)))


def summarize(rows):
    windows = len(rows)
    days = len({int(r['issued_at']//DAY) for r in rows})
    sessions = len({r['session_start'] for r in rows if r['session_start'] is not None})
    result = dict(windows=windows, days=days, sessions=sessions, status="collecting")
    if not windows:
        return result
    def mae(data, key):
        return statistics.mean(abs(x[key]-x['actual_c']) for x in data)
    keys = ("incumbent_c","physical_c","persistence_c","residual_c")
    result["mae_c"] = {key: mae(rows,key) for key in keys}
    result["bias_c"] = statistics.mean(row["residual_c"]-row["actual_c"] for row in rows)
    by_regime = {}
    for row in rows:
        by_regime.setdefault(row['regime'],[]).append(row)
    if windows >= 20 and days >= 7 and sessions >= 10:
        guarded = all(len(data)>=5 and mae(data,"residual_c") <=
                      min(mae(data,key) for key in keys[:-1])+.15 for data in by_regime.values())
        wins = result["mae_c"]["residual_c"] < .95*min(result["mae_c"][key] for key in keys[:-1])
        result["status"] = ("qualified_shadow" if guarded and wins and abs(result["bias_c"]) < .75
                            else "review_degradation")
    return result


def run(primary, sidecar, now):
    with contextlib.closing(sqlite3.connect(primary.as_uri()+"?mode=ro",uri=True,timeout=5)) as live,             contextlib.closing(sqlite3.connect(sidecar,timeout=5)) as side:
        live.row_factory = side.row_factory = sqlite3.Row
        live.execute("PRAGMA query_only=ON")
        side.executescript(SCHEMA)
        with side:
            active = live.execute("""SELECT generation FROM model_runs
                          WHERE model_name=? AND promoted=1""",(TARGET,)).fetchall()
            if len(active) != 1:
                return {"status":"ambiguous_incumbent"}
            generation = active[0][0]
            for frozen in side.execute("SELECT * FROM pack_hybrid_forecasts WHERE status='PENDING'").fetchall():
                outcome = live.execute("""SELECT a.status,a.actual_value,a.resolved_at,a.generation,t.source
                     FROM prediction_audit a LEFT JOIN telemetry t ON t.id=a.actual_telemetry_id
                     WHERE a.id=?""",(frozen['audit_id'],)).fetchone()
                if outcome is None or outcome['status'] == 'pending' or frozen['target_at'] > now:
                    continue
                scored = (outcome['status'] == 'resolved' and outcome['source'] == 'tessie_api'
                          and outcome['generation'] == frozen['incumbent_generation']
                          and outcome['resolved_at'] is not None and
                          frozen['frozen_at'] < outcome['resolved_at'] <= now
                          and outcome['actual_value'] is not None)
                side.execute("UPDATE pack_hybrid_forecasts SET actual_c=?,status=? WHERE audit_id=?",
                             (outcome['actual_value'] if scored else None,
                              "SCORED" if scored else "EXCLUDED",frozen['audit_id']))
            last = side.execute("SELECT checked_at FROM pack_hybrid_state WHERE key='training'").fetchone()
            if last is None or now-last[0] >= DAY:
                rows = live.execute(f"""SELECT a.id,a.target_ts,a.actual_value,{BASE}
                    FROM prediction_audit a JOIN telemetry o ON o.id=a.source_telemetry_id
                    JOIN telemetry t ON t.id=a.actual_telemetry_id
                    WHERE a.model_name=? AND a.generation=? AND a.resolved_at<=?
                      AND a.predicted_at>=? AND a.status='resolved' AND a.actual_value IS NOT NULL
                      AND o.source='tessie_api' AND t.source=o.source AND o.car_id=t.car_id
                    ORDER BY a.predicted_at""",(TARGET,generation,now,now-28*DAY)).fetchall()
                sampled = {}
                for row in rows:
                    sampled.setdefault(int(row['target_ts']//900),row)
                dataset = list(sampled.values())
                fingerprint = hashlib.sha256(json.dumps([VERSION,[tuple(r) for r in dataset]]).encode()).hexdigest()
                exists = side.execute("SELECT 1 FROM pack_hybrid_artifacts WHERE artifact_id=?",(fingerprint,)).fetchone()
                artifact = None if exists else fit(dataset)
                if artifact:
                    side.execute("INSERT INTO pack_hybrid_artifacts VALUES (?,?,?,?)",
                                 (fingerprint,now,VERSION,json.dumps(artifact)))
                _state(side,"training",now,{"fingerprint":fingerprint,
                    "status":"unchanged" if exists else "trained" if artifact else "insufficient"})
            latest = side.execute("""SELECT * FROM pack_hybrid_artifacts WHERE brand=? AND trained_at>=?
                                    ORDER BY trained_at DESC LIMIT 1""",(VERSION,now-7*DAY)).fetchone()
            if latest is None:
                return {"status":"insufficient_train_data"}
            row = live.execute(f"""SELECT a.id,a.predicted_at,a.target_ts,a.predicted_value,
                    o.car_id,{BASE} FROM prediction_audit a JOIN telemetry o ON o.id=a.source_telemetry_id
                WHERE a.model_name=? AND a.generation=? AND a.status='pending'
                  AND a.predicted_at BETWEEN ? AND ? AND a.target_ts>?
                  AND o.source='tessie_api' ORDER BY a.predicted_at DESC LIMIT 1""",
                (TARGET,generation,now-180,now,now)).fetchone()
            end = side.execute("SELECT max(target_at) FROM pack_hybrid_forecasts").fetchone()[0]
            if row and (end is None or row['predicted_at'] >= end):
                x = features(row)
                if x is not None:
                    art = json.loads(latest['payload'])
                    kind = regime(row)
                    physical = x[0] + (art['retention']*(x[1]-x[0]) if kind == "passive" else 0)
                    corrected = physical + art['bias'] + float(((np.asarray(x)-art['center'])/art['scale']) @ art['weights'])
                    corrected = max(x[0]-15,min(x[0]+15,corrected))
                    side.execute("""INSERT OR IGNORE INTO pack_hybrid_forecasts(audit_id,incumbent_generation,
                        artifact_id,frozen_at,issued_at,target_at,session_start,regime,incumbent_c,persistence_c,
                        physical_c,residual_c) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (row['id'],generation,latest['artifact_id'],now,row['predicted_at'],row['target_ts'],
                         session_start(live,row),kind,row['predicted_value'],x[0],physical,corrected))
            scored = side.execute("""SELECT * FROM pack_hybrid_forecasts WHERE status='SCORED'
                    AND incumbent_generation=? AND frozen_at>=?""",(generation,now-45*DAY)).fetchall()
            result = summarize(scored)
            _state(side,"qualification",now,result)
            return result
