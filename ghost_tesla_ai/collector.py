from __future__ import annotations
import json
import math
import signal
import threading
import time
from contextlib import closing
from . import config, db
from .mqtt_collector import Collector as MQTTCollector
from .tessie_source import TessieClient, TessieError, parse_state
from .prediction_audit import on_new_sample
from .tessie_reconcile import error_category

DIAGNOSTIC_LIMIT = 1440


def store_tessie_sample(sample, received_at):
    """Store the state once and keep independently timestamped battery evidence."""
    car, stamp = sample['car_id'], sample['ts']
    battery = sample.get('_battery_payload')
    battery_stamp = sample.get('_battery_timestamp')

    def write():
        with closing(db.connect()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            state_id = inserted = None
            disposition = 'missing_vehicle_timestamp'
            if stamp is not None and math.isfinite(stamp) and stamp <= received_at + 30:
                prior = con.execute("""SELECT id,ts,source FROM telemetry
                    WHERE car_id=? AND ts>? AND ts<? ORDER BY source!='tessie_api',id LIMIT 1""",
                    (car, stamp-.5, stamp+.5)).fetchone()
                if prior is None:
                    row = db.enrich_sample(sample)
                    names = ','.join(db.TELEMETRY_FIELDS)
                    parameters = ','.join('?' for _ in db.TELEMETRY_FIELDS)
                    state_id = inserted = con.execute(
                        f'INSERT INTO telemetry({names}) VALUES({parameters})',
                        [row.get(k) for k in db.TELEMETRY_FIELDS]).lastrowid
                    disposition = 'inserted'
                else:
                    if prior['source'] == 'tessie_api' and prior['ts'] == stamp:
                        state_id = prior['id']
                    disposition = 'duplicate'
                counter = sample.get('_lifetime_energy_counter')
                if state_id is not None and counter is not None and math.isfinite(counter):
                    con.execute('INSERT OR IGNORE INTO tessie_state_counters VALUES(?,?,?)',
                                (state_id, stamp, counter))
            elif stamp is not None:
                disposition = 'invalid_vehicle_timestamp'

            supplement = 'absent' if battery is None else 'missing_battery_timestamp'
            if isinstance(battery, dict) and battery_stamp is not None and battery_stamp <= received_at + 30:
                aligned_id = state_id if stamp == battery_stamp else None
                prior = con.execute("""SELECT payload,state_telemetry_id FROM tessie_battery_measurements
                    WHERE car_id=? AND measured_at=?""", (car, battery_stamp)).fetchone()
                merged = json.loads(prior['payload']) if prior else {}
                missing = {k: v for k, v in battery.items() if merged.get(k) is None and v is not None}
                merged.update(missing)
                if prior is None or missing or (aligned_id is not None and prior['state_telemetry_id'] is None):
                    counter = db._num(merged.get('lifetime_energy_used'))
                    if counter is not None and not math.isfinite(counter):
                        counter = None
                    con.execute("""INSERT INTO tessie_battery_measurements VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(car_id,measured_at) DO UPDATE SET
                          last_enriched_at=excluded.last_enriched_at,
                          state_telemetry_id=coalesce(state_telemetry_id,excluded.state_telemetry_id),
                          lifetime_energy_used_counter=coalesce(lifetime_energy_used_counter,
                                                                excluded.lifetime_energy_used_counter),
                          payload=excluded.payload""",
                        (car, battery_stamp, received_at, received_at, aligned_id, counter,
                         json.dumps(merged, separators=(',', ':'))))
                    supplement = 'inserted' if prior is None else 'enriched'
                else:
                    supplement = 'duplicate'
            return inserted, disposition, supplement

    return db._retry_write(write)


def save_diagnostic(started, detail):
    with closing(db.connect()) as con, con:
        sequence = con.execute('INSERT INTO tessie_collection_diagnostics(started_at,detail) VALUES(?,?)',
                               (started, json.dumps(detail, separators=(',', ':')))).lastrowid
        con.execute('DELETE FROM tessie_collection_diagnostics WHERE id<=?', (sequence-DIAGNOSTIC_LIMIT,))

class UnifiedCollector:
    def __init__(self):
        self.stop = threading.Event()
        self.token = config.tessie_token()
        self.mode = config.SOURCE_MODE
        self.tessie = None
        self.mqtt = None


    def _choose(self):
        if self.mode not in {'auto','tessie','mqtt'}:
            raise RuntimeError(f'Invalid SOURCE_MODE={self.mode!r}; use auto, tessie, or mqtt')
        if self.mode == 'tessie' or (self.mode == 'auto' and self.token):
            return 'tessie'
        return 'mqtt'

    def run_tessie(self):
        self.tessie = TessieClient(self.token)
        selected = self.tessie.discover_vehicle()
        db.set_state('source', {'active':'tessie_api','status':'connected','vin_tail':self.tessie.vin[-6:] if self.tessie.vin else None,'at':time.time()})
        # Prefer last_state from /vehicles for the very first sample when available.
        initial = selected.get('last_state') if isinstance(selected, dict) else None
        if isinstance(initial, dict):
            try:
                s = parse_state(initial, None, self.tessie.vin or 'tessie')
                rid, _, _ = store_tessie_sample(s, time.time())
                if rid is not None:
                    db.set_state('collector', {'status':'collecting','source':'tessie_api','last_row_id':rid,'last_sample_at':s['ts']})
                    on_new_sample(rid)
            except Exception:
                pass
        while not self.stop.is_set():
            started = time.time()
            before = time.monotonic()
            diagnostic = {'stage': 'state_request'}
            try:
                state = self.tessie.state()
                received = time.time()
                diagnostic['state_received_at'] = received
                normalized_state = str((state or {}).get('state') or (state or {}).get('status') or '').lower() if isinstance(state, dict) else ''
                battery = None
                if config.TESSIE_FETCH_BATTERY_WHEN_ACTIVE and normalized_state in {'online','awake','driving','charging'}:
                    diagnostic['battery_started_at'] = time.time()
                    try:
                        battery = self.tessie.battery()
                    except Exception as e:
                        diagnostic['battery_error'] = error_category(e)
                        db.set_state('tessie_battery', {'status':'error','error':f'{type(e).__name__}: {e}','at':time.time()})
                    finally:
                        diagnostic['battery_finished_at'] = time.time()
                diagnostic['stage'] = 'ingest'
                sample = parse_state(state, battery, self.tessie.vin or 'tessie')
                rid, disposition, supplement = store_tessie_sample(
                    sample, diagnostic.get('battery_finished_at', received))
                diagnostic.update(vehicle_measured_at=sample['ts'], battery_measured_at=sample['_battery_timestamp'],
                                  disposition=disposition, supplement=supplement, stored_at=time.time(),
                                  state=sample['state'],
                                  stale=sample['ts'] is not None and received-sample['ts']>120)
                if rid is not None:
                    db.set_state('collector', {'status':'collecting','source':'tessie_api','last_row_id':rid,'last_sample_at':sample['ts'],'fields':[k for k,v in sample.items() if v is not None and not k.startswith('_')]})
                    on_new_sample(rid)
                else:
                    db.set_state('collector', {'status':'cached-no-change' if disposition=='duplicate' else disposition,
                                               'source':'tessie_api','last_sample_at':sample['ts']})
                db.set_state('source', {'active':'tessie_api','status':'connected','vin_tail':self.tessie.vin[-6:] if self.tessie.vin else None,'at':time.time(),'cached':bool(config.TESSIE_USE_CACHE)})
                db.set_state('tessie', {'connected':True,'vin_tail':self.tessie.vin[-6:] if self.tessie.vin else None,'last_ok':time.time(),'cached':bool(config.TESSIE_USE_CACHE)})
            except Exception as e:
                diagnostic.update(error=error_category(e), error_type=type(e).__name__)
                err = f'{type(e).__name__}: {e}'
                db.set_state('source', {'active':'tessie_api','status':'error','error':err,'at':time.time()})
                db.set_state('tessie', {'connected':False,'error':err,'at':time.time()})
                db.set_state('collector_error', {'at':time.time(),'error':err})
            diagnostic['elapsed_seconds'] = round(time.monotonic()-before, 3)
            try:
                save_diagnostic(started, diagnostic)
            except Exception as error:
                print(f'Tessie diagnostics unavailable: {type(error).__name__}', flush=True)
            elapsed = time.monotonic() - before
            self.stop.wait(max(1, config.TESSIE_POLL_SECONDS - elapsed))

    def run_mqtt(self):
        db.set_state('source', {'active':'teslamate_mqtt','status':'starting','at':time.time()})
        self.mqtt = MQTTCollector()
        # Share stop so systemd SIGTERM stops the old collector too.
        self.mqtt.stop = self.stop
        self.mqtt.run()

    def run(self):
        db.init_db()
        chosen = self._choose()
        db.set_state('collector', {'status':'starting','source':chosen,'started_at':time.time()})
        if chosen == 'tessie':
            try:
                self.run_tessie()
            except Exception as e:
                err = f'{type(e).__name__}: {e}'
                db.set_state('source', {'active':'tessie_api','status':'error','error':err,'at':time.time()})
                db.set_state('collector_error', {'at':time.time(),'error':err})
                # In AUTO, fall back to MQTT after a hard Tessie startup failure.
                if self.mode == 'auto':
                    db.set_state('source', {'active':'teslamate_mqtt','status':'fallback','reason':err,'at':time.time()})
                    self.run_mqtt()
                else:
                    raise
        else:
            self.run_mqtt()

if __name__ == '__main__':
    c = UnifiedCollector()
    signal.signal(signal.SIGTERM, lambda *a: c.stop.set())
    signal.signal(signal.SIGINT, lambda *a: c.stop.set())
    c.run()
