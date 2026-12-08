"""GHOST telemetry schema 1. Existing production SQLite is read-only here."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import shutil
import sqlite3
import time
import zlib

VERSION = 'ghost-telemetry-1'
SOURCE = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
STORE = SOURCE.with_name('telemetry-registry.sqlite3')
MIN_FREE_BYTES = 2 * 1024**3
# Canonical identifier, provider section, wire key, unit, validation.
FIELDS = {
    'soc_pct': ('charge_state','battery_level','%',(0,100)),
    'usable_soc_pct': ('charge_state','usable_battery_level','%',(0,100)),
    'module_min_c': ('charge_state','module_temp_min','C',(-80,100)),
    'module_max_c': ('charge_state','module_temp_max','C',(-80,100)),
    'pack_voltage_v': ('charge_state','pack_voltage','V',(0,1000)),
    'pack_current_a': ('charge_state','pack_current','A',(-1500,1500)),
    'remaining_kwh': ('charge_state','energy_remaining','kWh',(0,150)),
    'nominal_capacity_kwh': ('charge_state','nominal_full_pack_energy','kWh',(1,150)),
    'lifetime_charged_kwh': ('charge_state','lifetime_energy_charged','kWh',(0,1e7)),
    'lifetime_used_counter': ('charge_state','lifetime_energy_used','unknown',(0,1e9)),
    'charger_power_kw': ('charge_state','charger_power','kW',(0,400)),
    'charger_voltage_v': ('charge_state','charger_voltage','V',(0,1000)),
    'charger_actual_a': ('charge_state','charger_actual_current','A',(0,1000)),
    'charger_pilot_a': ('charge_state','charger_pilot_current','A',(0,1000)),
    'charger_requested_a': ('charge_state','charge_current_request','A',(0,1000)),
    'charger_requested_max_a': ('charge_state','charge_current_request_max','A',(0,1000)),
    'charge_amps_setting_a': ('charge_state','charge_amps','A',(0,1000)),
    'charger_phases_code': ('charge_state','charger_phases','provider code',(0,3)),
    'charge_limit_pct': ('charge_state','charge_limit_soc','%',(0,100)),
    'charge_energy_added_kwh': ('charge_state','charge_energy_added','kWh',(0,150)),
    'minutes_to_full': ('charge_state','minutes_to_full_charge','min',(0,10080)),
    'hours_to_full': ('charge_state','time_to_full_charge','h',(0,168)),
    'charge_state': ('charge_state','charging_state','enum',str),
    'charge_cable': ('charge_state','conn_charge_cable','enum',str),
    'fast_charger_present': ('charge_state','fast_charger_present','bool',bool),
    'fast_charger_type': ('charge_state','fast_charger_type','enum',str),
    'fast_charger_brand': ('charge_state','fast_charger_brand','enum',str),
    'charge_port_heating': ('charge_state','charge_port_cold_weather_mode','bool',bool),
    'heater_no_power': ('charge_state','not_enough_power_to_heat','bool',bool),
    'phantom_drain_pct': ('battery','phantom_drain_percent','%',(0,100)),
    'cabin_c': ('climate_state','inside_temp','C',(-80,100)),
    'ambient_c': ('climate_state','outside_temp','C',(-80,80)),
    'driver_setpoint_c': ('climate_state','driver_temp_setting','C',(10,40)),
    'passenger_setpoint_c': ('climate_state','passenger_temp_setting','C',(10,40)),
    'climate_active': ('climate_state','is_climate_on','bool',bool),
    'preconditioning': ('climate_state','is_preconditioning','bool',bool),
    'auto_conditioning': ('climate_state','is_auto_conditioning_on','bool',bool),
    'front_defrost': ('climate_state','is_front_defroster_on','bool',bool),
    'rear_defrost': ('climate_state','is_rear_defroster_on','bool',bool),
    'defrost_code': ('climate_state','defrost_mode','provider code',(0,10)),
    'fan_code': ('climate_state','fan_status','provider code',(0,20)),
    'battery_heater': ('climate_state','battery_heater','bool',bool),
    'gear': ('drive_state','shift_state','enum',str),
    'drive_power_kw': ('drive_state','power','kW',(-500,600)),
    'speed_mph': ('drive_state','speed','mph',(0,250)),
    'vehicle_state': ('root','state','enum',str),
}
# Fleet powers have different metering boundaries from the REST charger value.
FLEET_ONLY = {
    'ac_charger_actual_a': ('fleet','ChargeAmps','A',(0,1000)),
    'ac_charger_input_kw': ('fleet','ACChargingPower','kW',(0,100)),
    'dc_charging_power_kw': ('fleet','DCChargingPower','kW',(0,400)),
}
FIELDS.update(FLEET_ONLY)
THERMAL_EXTENSIONS = {
    'cabin_overheat_cooling': ('climate_state','cabin_overheat_protection_actively_cooling','bool',bool),
    'preconditioning_enabled': ('charge_state','preconditioning_enabled','bool',bool),
}
FIELDS.update(THERMAL_EXTENSIONS)
BATTERY_SHARED = frozenset(('module_min_c','module_max_c','pack_voltage_v','pack_current_a',
    'remaining_kwh','nominal_capacity_kwh','lifetime_charged_kwh','lifetime_used_counter'))
HISTORICAL_ALIASES = {'battery_heater':'battery_heater_on'}
MODEL_FEATURES = ('soc_centered','module_spread','cabin_gradient','charge_input','pack_slope','ambient_slope','utc_sin','utc_cos')
SCHEMA = """
CREATE TABLE IF NOT EXISTS observations(
 vehicle TEXT NOT NULL, source TEXT NOT NULL, measured REAL NOT NULL, available REAL NOT NULL,
 schema_id TEXT NOT NULL, signals TEXT NOT NULL, PRIMARY KEY(vehicle,source,measured)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS observation_time ON observations(vehicle,measured);
CREATE TABLE IF NOT EXISTS cursors(id TEXT PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS session_observations(
 vehicle TEXT NOT NULL, kind TEXT NOT NULL, started REAL NOT NULL, ended REAL NOT NULL,
 available REAL NOT NULL, signals TEXT NOT NULL, PRIMARY KEY(vehicle,kind,started,ended)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
"""


def timestamp(value):
    if type(value) not in (float,int) or not math.isfinite(value):
        return None
    value = value/1000 if value>10_000_000_000 else value
    return float(value) if 1_500_000_000<=value<5_000_000_000 else None


def validated(value, rule):
    if rule is bool:
        if type(value) is bool:return value
        return bool(value) if type(value) is int and value in (0,1) else None
    if rule is str:
        return value if isinstance(value,str) and 0<len(value)<=48 else None
    return float(value) if type(value) in (int,float) and math.isfinite(value) and rule[0]<=value<=rule[1] else None


def normalize(state, measured, *, battery=False):
    """Each signal records value, source field and source epoch. Missing fields stay absent."""
    if not isinstance(state,dict):
        return {}
    signals={}
    for name,(section,key,_unit,rule) in FIELDS.items():
        if battery and name not in BATTERY_SHARED|{'soc_pct','phantom_drain_pct'}:
            continue
        if not battery and section in ('battery', 'fleet'):
            continue
        subsection=state.get(section) if not battery else None
        if isinstance(subsection,dict) and key in subsection:
            raw, field=subsection[key], f'{section}.{key}'
            stamp=timestamp(subsection.get('timestamp')) or measured
        else:
            field=HISTORICAL_ALIASES.get(name,key) if key not in state else key
            raw,stamp=state.get(field),measured
            if name=='battery_heater' and raw is None:
                raw=(state.get('charge_state') or {}).get('battery_heater_on')
                field='charge_state.battery_heater_on'
                stamp=timestamp((state.get('charge_state') or {}).get('timestamp')) or measured
        value=validated(raw,rule)
        if value is not None and 0<=measured-stamp<=300:
            signals[name]=[value,field,stamp]
    return signals


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)


def connect(path):
    con=sqlite3.connect(path,timeout=2)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA busy_timeout=2000')
    con.executescript(SCHEMA)
    return con


def identity(car):
    return hashlib.sha256(car.encode()).hexdigest()


def encode_signals(signals):
    raw = json.dumps(signals, separators=(',', ':')).encode()
    compressed = zlib.compress(raw, level=1)
    return compressed if len(compressed) < len(raw) else raw.decode()


def decode_signals(payload):
    return json.loads(zlib.decompress(payload) if isinstance(payload, bytes) else payload)


def save(con,car,source,measured,available,signals):
    if signals and measured<=available:
        return con.execute('INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?,?)',
            (identity(car),source,measured,available,VERSION,encode_signals(signals))).rowcount
    return 0


def recover_thermal_extensions(inp, out, newest):
    """Merge verified new dimensions into already indexed recent REST observations."""
    marker = 'thermal_extensions_v1_cursor'
    checkpoint = out.execute('SELECT value FROM cursors WHERE id=?',(marker,)).fetchone()
    upper = checkpoint[0] if checkpoint is not None else newest+1
    lower = newest-24000
    if upper <= max(0,lower):
        return 0
    rows = inp.execute("""SELECT id,car_id,ts,raw_json,source FROM telemetry
        WHERE id<? AND id>? ORDER BY id DESC LIMIT 256""",(upper,max(0,lower))).fetchall()
    updated = 0
    for ident,car,stamp,raw,source in rows:
        measured=timestamp(stamp)
        if not raw or not car or not measured or source not in ('tessie_api','tessie_history'):
            continue
        try:
            doc=json.loads(raw)
            state=doc.get('state',doc)
            signals=normalize(state,measured)
        except (ValueError,TypeError,AttributeError):
            continue
        extra={name:signals[name] for name in THERMAL_EXTENSIONS if name in signals}
        if not extra:
            continue
        key=(identity(car),source,measured)
        entry=out.execute("SELECT signals FROM observations WHERE vehicle=? AND source=? AND measured=?",key).fetchone()
        if entry:
            stored=decode_signals(entry[0])
            missing={name:value for name,value in extra.items() if name not in stored}
            if missing:
                stored.update(missing)
                updated+=out.execute("UPDATE observations SET signals=? WHERE vehicle=? AND source=? AND measured=?",
                                     (encode_signals(stored),*key)).rowcount
    out.execute("INSERT OR REPLACE INTO cursors VALUES(?,?)",(marker,rows[-1][0] if rows else 0))
    return updated


def capture(db, registry, limit=512, clock=time.time):
    """Prioritize the latest rows, then backfill older stored rows by ID with resumable cursors."""
    now=clock()
    if shutil.disk_usage(Path(registry).resolve().parent).free < MIN_FREE_BYTES:
        return {'schema': VERSION, 'status': 'deferred_low_disk', 'added': 0}
    added=0
    with closing(readonly(db)) as inp, closing(connect(registry)) as out, out:
        out.execute('BEGIN IMMEDIATE')
        cursor=dict(out.execute('SELECT id,value FROM cursors'))
        previous=out.execute("SELECT value FROM metadata WHERE key='status'").fetchone()
        if previous:
            coverage=json.loads(previous[0])['coverage']
        else:
            coverage={src:{'records':n,'first':first,'last':last} for src,n,first,last in out.execute(
                'SELECT source,count(*),min(measured),max(measured) FROM observations INDEXED BY observation_time GROUP BY source')}
        def ingest(car,source,measured,available,signals):
            nonlocal added
            if not save(out,car,source,measured,available,signals):
                return
            added+=1
            bucket=coverage.setdefault(source,{'records':0,'first':measured,'last':measured})
            bucket['records']+=1
            bucket['first']=min(bucket['first'],measured)
            bucket['last']=max(bucket['last'],measured)
        # The collector records the completion time of the committed state write.
        committed = {}
        try:
            for raw, in inp.execute('SELECT detail FROM tessie_collection_diagnostics ORDER BY id DESC LIMIT 180'):
                try:
                    detail = json.loads(raw)
                    measured = timestamp(detail.get('vehicle_measured_at'))
                    stored = timestamp(detail.get('stored_at'))
                    if detail.get('disposition') == 'inserted' and measured and stored and measured <= stored <= now:
                        committed[measured] = stored
                except (ValueError, AttributeError, TypeError):
                    continue
        except sqlite3.OperationalError as exc:
            if 'no such table' not in str(exc):
                raise
        newest=inp.execute('SELECT COALESCE(max(id),0) FROM telemetry').fetchone()[0]
        if 'back' not in cursor:
            cursor={'back':newest+1,'forward':newest}
        orders=(('forward','>','ASC',limit),('back','<','DESC',limit))
        extensions=recover_thermal_extensions(inp,out,newest)
        for kind,op,order,count in orders:
            if kind=='back' and cursor[kind]<=0:
                continue
            rows=inp.execute(f'''SELECT id,car_id,source,ts,raw_json FROM telemetry
                WHERE id {op} ? ORDER BY id {order} LIMIT ?''',(cursor[kind],count)).fetchall()
            for _id,car,source,stamp,raw in rows:
                measured=timestamp(stamp)
                if not raw or not car or not measured or source not in ('tessie_api','tessie_history'):
                    continue
                try:
                    doc=json.loads(raw)
                    if not isinstance(doc,dict):continue
                    available = committed.get(measured, now) if source == 'tessie_api' else now
                    ingest(car,source,measured,available,normalize(doc.get('state',doc),measured))
                    battery=doc.get('battery')
                    if isinstance(battery,dict) and (btime:=timestamp(battery.get('timestamp'))):
                        ingest(car,'tessie_battery',btime,now,normalize(battery,btime,battery=True))
                except (ValueError,TypeError):
                    continue
            if rows or kind=='back':
                cursor[kind]=rows[-1][0] if rows else 0
        # A single retrieval can produce more rows than fit in one batch.
        key = 'reconciled_cursor_v2'
        saved = out.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        checkpoint = json.loads(saved[0]) if saved else [cursor.get('reconciled', 0), 0, '']
        try:
            rows = inp.execute('''SELECT car_id,measured_at,retrieved_at,observation FROM tessie_history_reconciled
                WHERE (retrieved_at,measured_at,car_id)>(?,?,?)
                ORDER BY retrieved_at,measured_at,car_id LIMIT ?''', (*checkpoint, limit)).fetchall()
        except sqlite3.OperationalError as exc:
            if 'no such table' not in str(exc):
                raise
            rows = []
        invalid = 0
        for car, measured, received, observation in rows:
            try:
                doc = json.loads(observation)
                raw = json.loads(doc['raw_json'])
                if not isinstance(raw, dict):
                    raise ValueError('invalid observation')
                ingest(car, 'tessie_reconciled', measured, received, normalize(raw.get('state', raw), measured))
            except (ValueError, KeyError, TypeError, AttributeError):
                invalid += 1
            checkpoint = [received, measured, car]
        out.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', (key, json.dumps(checkpoint)))
        out.executemany('INSERT OR REPLACE INTO cursors VALUES(?,?)',cursor.items())
        status={'schema':VERSION,'updated_at':now,'added':added,'historical_cursor':cursor['back'],
                'coverage':coverage, 'invalid_reconciled_this_batch':invalid,
                'thermal_extensions_updated':extensions}
        out.execute("INSERT OR REPLACE INTO metadata VALUES('status',?)",(json.dumps(status),))
    return status



def latest_vehicle(db=SOURCE):
    with closing(readonly(db)) as con:
        row=con.execute("SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY id DESC LIMIT 1").fetchone()
    return identity(row[0]) if row and row[0] else None


def seed_archive(db, registry, archive_db, now=None):
    """Index only the already approved archive visits before the full sequential pass reaches them."""
    now=time.time() if now is None else now
    stamps=set()
    with closing(readonly(archive_db)) as archived:
        rows=archived.execute('''SELECT manifest FROM archive_replays a WHERE id=(
            SELECT id FROM archive_replays b WHERE a.scope=b.scope AND a.label=b.label
            ORDER BY last_end DESC,id LIMIT 1) AND scope IN ('parked','level1') AND label IN ('h1','h3')''')
        for manifest, in rows:
            stamps.update(r[0] for r in json.loads(manifest)['rows'] if r[0]<=now)
    with closing(readonly(db)) as inp, closing(connect(registry)) as out, out:
        row=inp.execute("SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY id DESC LIMIT 1").fetchone()
        if not row:return 0
        car=row[0]
        cursor={'touched':0}
        for measured in sorted(stamps):
            key=f'archive:{int(measured)}'
            if out.execute('SELECT 1 FROM cursors WHERE id=?',(key,)).fetchone():continue
            rows=inp.execute('''SELECT source,ts,raw_json FROM telemetry
                WHERE car_id=? AND ts BETWEEN ? AND ? AND source IN ('tessie_api','tessie_history')
                ORDER BY ts LIMIT 160''',(car,measured-1800,measured)).fetchall()
            for source,stamp,raw in rows:
                if not raw:continue
                try:
                    doc=json.loads(raw)
                    cursor['touched']+=save(out,car,source,stamp,now,normalize(doc.get('state',doc),stamp))
                except (ValueError,TypeError,AttributeError):
                    continue
            out.execute('INSERT OR IGNORE INTO cursors VALUES(?,?)',(key,int(now)))
        out.execute("DELETE FROM cursors WHERE id LIKE 'archive:%' AND value<?",(now-120*86400,))
        if cursor['touched']:
            out.execute("DELETE FROM metadata WHERE key='status'")
    return cursor['touched']

def sample_features(con, vehicle, measured, available=None):
    """Reconstruct from inputs at or before issue. Strict available time is mandatory for live shadow."""
    observed={}
    older={}
    items=con.execute('''SELECT measured,source,signals FROM observations WHERE vehicle=?
        AND measured BETWEEN ? AND ? AND (? IS NULL OR (available<=? AND source NOT IN ('tessie_history','tessie_reconciled')))
        ORDER BY measured DESC, source='tessie_api' DESC LIMIT 128''',
        (vehicle,measured-3600,measured,available,available))
    for at,source,text in items:
        signals=decode_signals(text)
        for name,(value,_,stamp) in signals.items():
            if stamp>measured:continue
            if measured-stamp<=300:observed.setdefault(name,(value,stamp))
            if 600<=measured-stamp<=1800:older.setdefault(name,(value,stamp))
    def v(name):
        return observed.get(name,(None,None))[0]
    def difference(current,previous,scale):
        return (current-previous)/scale if current is not None and previous is not None else None
    def rate(key):
        if key not in observed or key not in older:return None
        y,t=observed[key];x,s=older[key]
        return max(-2,min(2,(y-x)*3600/(t-s)/10))
    angle=2*math.pi*(measured%86400)/86400
    return [difference(v('soc_pct'),50,50),difference(v('module_max_c'),v('module_min_c'),5),
            difference(v('cabin_c'),v('ambient_c'),30),
            v('charger_power_kw')/2 if v('charger_power_kw') is not None else None,
            rate('module_min_c'),rate('ambient_c'),math.sin(angle),math.cos(angle)]



SESSION_FIELDS = {
    'drives': {'odometer_distance':'distance_km','energy_used':'energy_kwh',
        'average_inside_temperature':'mean_cabin_c','average_outside_temperature':'mean_ambient_c',
        'starting_battery':'start_soc_pct','ending_battery':'end_soc_pct'},
    'charges': {'energy_added':'energy_added_kwh','energy_used':'energy_drawn_kwh',
        'capacity':'estimated_capacity_kwh','is_fast_charger':'fast_charger',
        'is_supercharger':'supercharger','starting_battery':'start_soc_pct','ending_battery':'end_soc_pct'},
    'idles': {'energy_used':'energy_kwh','charger_energy_used':'charger_energy_kwh',
        'climate_fraction':'climate_fraction','sentry_fraction':'sentry_fraction',
        'starting_battery':'start_soc_pct','ending_battery':'end_soc_pct'},
}


def import_sessions(source, path, now=None):
    """One seven-day slice per existing read-only endpoint, with durable per-endpoint cursors."""
    from .tessie_source import TessieClient, TessieError
    from .tessie_reconcile import retry_time, error_category

    now=time.time() if now is None else now
    with closing(readonly(source)) as inp:
        recent=inp.execute("SELECT car_id FROM telemetry WHERE source='tessie_api' ORDER BY id DESC LIMIT 1").fetchone()
    if not recent:return {}
    car=recent[0]
    client=TessieClient()
    from urllib.parse import quote
    result={}
    limit=7*86400
    with closing(connect(path)) as out:
        out.execute('PRAGMA busy_timeout=15000')
        for endpoint,fields in SESSION_FIELDS.items():
            key='session:'+endpoint
            prior=out.execute('SELECT value FROM metadata WHERE key=?',(key,)).fetchone()
            state=json.loads(prior[0]) if prior else {}
            bound=int(now-1800)
            end=state.get('before',bound)
            if state.get('retry_at',0)>now or bound-end>=84*86400:
                continue
            try:
                response=client.get(f'/{quote(car,safe="")}/{endpoint}',{'from':end-limit,'to':end,
                                      'distance_format':'km','temperature_format':'c'},timeout=15)
                rows=response.get('results') if isinstance(response,dict) else None
                if not isinstance(rows,list) or len(rows)>512:
                    raise TessieError('Unexpected session response')
            except (TessieError,OSError,ValueError,TypeError) as error:
                state.update(error=error_category(error),retry_at=retry_time(error,now,1))
                with out:
                    out.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(key,json.dumps(state)))
                result[endpoint]=state
                if state['error'] in ('http_401','http_403','http_429','network_or_io'):
                    break
                continue
            inserted=0
            with out:
                for row in rows:
                    start=timestamp(row.get('started_at'))
                    stop=timestamp(row.get('ended_at'))
                    if start is None or stop is None or not end-limit<=start<stop<=now:
                        continue
                    data={target:row[key] for key,target in fields.items() if key in row and
                          type(row[key]) in (int,float,bool) and math.isfinite(row[key])}
                    if data:
                        inserted+=out.execute('INSERT OR IGNORE INTO session_observations VALUES(?,?,?,?,?,?)',
                            (identity(car),endpoint,start,stop,now,json.dumps(data,separators=(',',':')))).rowcount
                state={'before':end-limit,'received':len(rows),'inserted':inserted,
                       'time_bound':now,'availability_policy':'verify provider summary was available by issue time'}
                out.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(key,json.dumps(state)))
            result[endpoint]=state
    return result


def completed_session_features(con, vehicle, issued):
    """Summaries become usable only after both vehicle completion and observed ingestion."""
    result={}
    for kind in SESSION_FIELDS:
        row=con.execute('''SELECT started,ended,available,signals FROM session_observations
            WHERE vehicle=? AND kind=? AND ended<=? AND available<=?
            ORDER BY ended DESC LIMIT 1''',(vehicle,kind,issued,issued)).fetchone()
        if row:
            start,end,available,fields=row
            result[kind]={'elapsed_since_s':issued-end,'duration_s':end-start,
                          'source_available_at':available,'signals':json.loads(fields)}
    return result


def scientific_snapshot(con, vehicle, issued):
    """Canonical as-of state and causal summaries for research consumers."""
    current={}
    history={}
    for measured,source,payload in con.execute('''SELECT measured,source,signals FROM observations
        WHERE vehicle=? AND measured>? AND measured<=? AND available<=?
        AND source NOT IN ('tessie_history','tessie_reconciled')
        ORDER BY measured DESC, source='tessie_api' DESC LIMIT 144''',(vehicle,issued-1800,issued,issued)):
        for name,(value,key,stamp) in decode_signals(payload).items():
            if 0<=issued-stamp<=300:
                current.setdefault(name,{'value':value,'source':source,'field':key,'measured_at':stamp,'age_s':issued-stamp})
            if 600<=issued-stamp<=1800:
                history.setdefault(name,(value,stamp))
    def value(key):
        point=current.get(key)
        return point['value'] if point else None
    def calc(keys, fn):
        vals=[value(k) for k in keys]
        return fn(*vals) if all(x is not None for x in vals) else None
    def rate(key):
        if key not in current or key not in history:return None
        old,stamp=history[key]; latest=current[key]
        return (latest['value']-old)*3600/(latest['measured_at']-stamp)
    def thermal_efficiency():
        keys=('module_min_c','module_max_c','charge_energy_added_kwh')
        if any(key not in current or key not in history for key in keys):return None
        old=[history[k] for k in keys]
        new=[current[k] for k in keys]
        if max(v[1] for v in old)-min(v[1] for v in old)>60 or max(v['measured_at'] for v in new)-min(v['measured_at'] for v in new)>60:
            return None
        energy=new[2]['value']-old[2][0]
        if value('charge_state')!='Charging' or energy<.25:
            return None
        return (new[0]['value']+new[1]['value']-old[0][0]-old[1][0])/(2*energy)
    pack_power = None
    if 'pack_voltage_v' in current and 'pack_current_a' in current:
        if abs(current['pack_voltage_v']['measured_at']-current['pack_current_a']['measured_at'])<=15:
            pack_power = value('pack_voltage_v')*value('pack_current_a')/1000
    midpoint=calc(('module_min_c','module_max_c'),lambda lo,hi:(lo+hi)/2 if hi>=lo else None)
    derived={
        'pack_midpoint_c':midpoint,
        'cell_module_spread_c':calc(('module_min_c','module_max_c'),lambda lo,hi:hi-lo if hi>=lo else None),
        'pack_minus_ambient_c':midpoint-value('ambient_c') if midpoint is not None and value('ambient_c') is not None else None,
        'pack_minus_cabin_c':midpoint-value('cabin_c') if midpoint is not None and value('cabin_c') is not None else None,
        'module_min_rate_c_per_hour':rate('module_min_c'),
        'ambient_rate_c_per_hour':rate('ambient_c'),
        'pack_power_signed_kw':pack_power,
        'charger_power_rate_kw_per_hour':rate('charger_power_kw'),
        'charge_soc_headroom_pct':calc(('charge_limit_pct','soc_pct'),lambda limit,soc:limit-soc),
        'thermal_response_c_per_metered_kwh':thermal_efficiency(),
    }
    return {'schema':VERSION,'issued_at':issued,'observations':current,'derived':derived,
            'completed_sessions':completed_session_features(con,vehicle,issued)}

ENDPOINTS = {'tessie_api':'GET /{vin}/state','tessie_battery':'GET /{vin}/battery',
             'tessie_history':'GET /{vin}/states','tessie_reconciled':'GET /{vin}/states',
             'tessie_fleet':'WebSocket /{vin}'}


def signal_inventory(vehicle, path=STORE, limit=512):
    """Summarize valid samples by measurement timestamp. Send no provider requests."""
    import statistics
    if not 1 <= limit <= 2048:
        raise ValueError('inventory sample size outside supported bounds')
    inventory={field:{'unit':rule[2],'wire_field':rule[1],'sources':{}}
               for field,rule in FIELDS.items()}
    with closing(readonly(path)) as con:
        for source,endpoint in ENDPOINTS.items():
            rows=con.execute("""SELECT signals FROM observations
                WHERE vehicle=? AND source=? ORDER BY measured DESC LIMIT ?""",
                (vehicle,source,limit)).fetchall()
            measurements={}
            for raw, in rows:
                for field,(_value,_key,stamp) in decode_signals(raw).items():
                    if field in inventory:
                        measurements.setdefault(field,[]).append(stamp)
            for field,stamps in measurements.items():
                times=sorted(set(stamps))
                intervals=[b-a for a,b in zip(times,times[1:])]
                inventory[field]['sources'][source]={
                    'endpoint':endpoint,'observations':len(stamps),'source_rows':len(rows),
                    'distinct_times':len(times),
                    'median_measurement_gap_seconds':statistics.median(intervals) if intervals else None}
    return inventory


def status(path=STORE):
    try:
        with closing(readonly(path)) as con:
            state=con.execute("SELECT value FROM metadata WHERE key='status'").fetchone()
            result = json.loads(state[0]) if state else {}
            fleet = con.execute("SELECT value FROM metadata WHERE key='fleet_status'").fetchone()
            if fleet:
                result['fleet'] = json.loads(fleet[0])
            return result
    except sqlite3.Error:
        return {}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--batch',type=int,default=512)
    parser.add_argument('--max-batches',type=int,default=1)
    parser.add_argument('--seed-archive',type=Path)
    parser.add_argument('--sessions',action='store_true')
    parser.add_argument('--inventory',action='store_true')
    args=parser.parse_args()
    if args.inventory:
        print(json.dumps(signal_inventory(latest_vehicle()),sort_keys=True))
        return
    if not 1<=args.batch<=4096 or not 1<=args.max_batches<=48:
        parser.error('batch must be 1..4096 and max-batches must be 1..48')
    if args.sessions:
        print(json.dumps({'sessions':import_sessions(SOURCE,STORE)}))
    if args.seed_archive:
        print(json.dumps({'archive_indexed':seed_archive(SOURCE,STORE,args.seed_archive)}))
    for attempt in range(args.max_batches):
        result=capture(SOURCE,STORE,args.batch)
        print(json.dumps(result),flush=True)
        if not result.get('historical_cursor'):
            break
        if attempt+1<args.max_batches:
            time.sleep(1)


if __name__=='__main__':
    main()
