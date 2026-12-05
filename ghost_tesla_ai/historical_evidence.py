"""Content-preserving provenance selection for retrospective research."""
from bisect import bisect_left
import json
import math

from . import db
from .event_evidence import exclude_conflicting_motion

HISTORY='tessie_history'
LIVE='tessie_api'
OVERLAP_SECONDS=60
NUMERIC={'battery_level':.5,'battery_temp_c':.35,'outside_temp_c':.5,
         'module_temp_min_c':.5,'module_temp_max_c':.5,'pack_current_a':1.,
         'pack_voltage_v':1.,'charge_input_kw':.15,'odometer_km':.025,
         'speed_kmh':2.,'charge_energy_added_kwh':.03,'energy_remaining_kwh':.15}
CATEGORICAL=('state','shift_state','plugged_in','charging_state','climate_on',
             'preconditioning','battery_heater_on')


def equivalent(live, history):
    observed=0
    for name,tolerance in NUMERIC.items():
        value=history.get(name)
        if value is None:
            continue
        other=live.get(name)
        if (not isinstance(value,(int,float)) or not math.isfinite(value)
                or not isinstance(other,(int,float)) or not math.isfinite(other)
                or abs(other-value)>tolerance):
            return False
        observed+=1
    if not observed:
        return False
    return all(history.get(name) is None or str(live.get(name)).lower()==str(history[name]).lower()
               for name in CATEGORICAL)


def select(con, car, start, end, columns=None):
    """Return a read-only retrospective view. Archived rows stay source-tagged."""
    fields=tuple(dict.fromkeys((*(f for f in columns if f!='retrieved_at'), 'id','ts','source',
                                'car_id', *NUMERIC,*CATEGORICAL))) if columns else (
        'id',*db.TELEMETRY_FIELDS)
    normal=[dict(r) for r in con.execute(
        f"SELECT {','.join(fields)} FROM telemetry WHERE car_id=? AND ts BETWEEN ? AND ? ORDER BY ts,id",
        (car,start,end))]
    live=[r for r in normal if r['source']==LIVE]
    stamps=[r['ts'] for r in live]
    history=[r for r in normal if r['source']==HISTORY]
    history_times={r['ts'] for r in history}
    selected=[r for r in normal if r['source']!=HISTORY]
    exists=con.execute("SELECT 1 FROM sqlite_master WHERE name='tessie_history_reconciled'").fetchone()
    if exists:
        for ts,retrieved,observation in con.execute(
            """SELECT measured_at,retrieved_at,observation FROM tessie_history_reconciled
               WHERE car_id=? AND measured_at BETWEEN ? AND ? ORDER BY measured_at""",(car,start,end)):
            if ts in history_times or retrieved<ts:
                continue
            payload=json.loads(observation)
            if payload.get('ts')!=ts or payload.get('car_id')!=car:
                continue
            row={name:payload.get(name) for name in fields}
            # Negative identities distinguish archive rows from ordinary SQLite IDs.
            row.update(id=-round(ts*1_000_000),source=HISTORY,retrieved_at=retrieved)
            history.append(row)
    for row in history:
        ix=bisect_left(stamps,row['ts'])
        candidates=live[max(0,ix-1):ix+1]
        if any(abs(r['ts']-row['ts'])<=OVERLAP_SECONDS and equivalent(r,row) for r in candidates):
            continue
        selected.append(row)
    fields=columns or fields
    ordered = sorted(selected, key=lambda row: (row['ts'],row['source']==HISTORY,row['id']))
    return [{name: row.get(name) for name in fields} for row in exclude_conflicting_motion(ordered, con)]
