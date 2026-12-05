from collections import Counter
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ghost_tesla_ai import config, db, event_evidence, preconditioning_shadow as shadow
from ghost_tesla_ai.collector import store_tessie_sample, save_diagnostic, DIAGNOSTIC_LIMIT
from ghost_tesla_ai.tessie_reconcile import queue_slice, note_request, REQUEST_LOG_LIMIT, REVISIT_DELAYS
from ghost_tesla_ai.tessie_source import parse_state, TessieError
from ghost_tesla_ai.thermal_outcomes import outcome

FIXTURE = Path(__file__).parent / 'fixtures/synthetic_heating.json'


def heating_rows():
    return json.loads(FIXTURE.read_text())


class TelemetryRepair(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(config, 'DB_PATH', Path(root) / 'test.sqlite3'))
        db.init_db()

    def test_tessie_independent_timestamps_and_duplicates(self):
        state = {'timestamp': 1000, 'battery_temp': 12, 'charge_state': {'lifetime_energy_used': 4200}}
        battery = {'timestamp': 1095.9, 'battery_temperature': 35, 'lifetime_energy_used': 4210}
        initial = parse_state(state, battery, 'test', require_timestamp=True)
        self.assertEqual((1000, 1095.9, 12), (initial['ts'], initial['_battery_timestamp'],
                                             initial['battery_temp_c']))
        rid, status, supplemental = store_tessie_sample(initial, 1100)
        self.assertEqual((status, supplemental), ('inserted', 'inserted'))
        enriched = parse_state(state, dict(battery, pack_voltage=390), 'test')
        self.assertEqual(store_tessie_sample(enriched, 1101), (None, 'duplicate', 'enriched'))
        near = parse_state(state, {'timestamp': 1000.1, 'battery_temperature': 35}, 'test')
        self.assertEqual(near['battery_temp_c'], 12)
        store_tessie_sample(near, 1102)
        store_tessie_sample(parse_state(state, {'timestamp': 1000, 'pack_current': 2}, 'test'), 1103)
        with closing(db.connect()) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM telemetry').fetchone()[0], 1)
            self.assertEqual(tuple(con.execute('SELECT * FROM tessie_state_counters').fetchone()),
                             (rid, 1000, 4200))
            rows = con.execute('SELECT measured_at, state_telemetry_id, payload '
                               'FROM tessie_battery_measurements ORDER BY measured_at').fetchall()
            self.assertEqual([(r[0], r[1]) for r in rows], [(1000, rid), (1000.1, None), (1095.9, None)])
            self.assertEqual(json.loads(rows[-1][2])['pack_voltage'], 390)

    def test_missing_vehicle_timestamp_keeps_only_timed_battery(self):
        with self.assertRaises(TessieError):
            parse_state({}, require_timestamp=True)
        sample = parse_state({'battery_temp': 12}, {'timestamp': 1100, 'battery_temp': 16}, 'test')
        self.assertEqual(store_tessie_sample(sample, 1101), (None, 'missing_vehicle_timestamp', 'inserted'))
        with closing(db.connect()) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM telemetry').fetchone()[0], 0)
            self.assertEqual(con.execute('SELECT measured_at FROM tessie_battery_measurements').fetchone()[0], 1100)

    def test_live_source_anchors_targets_paths_and_motion(self):
        for t in (1000, 1060, 1120, 1180):
            db.insert_telemetry({
                'car_id': 'test', 'ts': t, 'source': 'tessie_api', 'state': 'online',
                'speed_kmh': 0, 'shift_state': 'P', 'plugged_in': 0,
                'charging_state': 'Disconnected', 'charge_input_kw': 0, 'charger_power_kw': 0,
                'battery_temp_c': 10, 'climate_on': 0, 'battery_heater_on': 0, 'preconditioning': 0,
                'raw_json': json.dumps({'state': {'timestamp': t}}),
            })
        for t in (1000, 1080, 1179, 1900):
            db.insert_telemetry({'car_id': 'test', 'ts': t, 'source': 'tessie_history',
                                 'speed_kmh': 10, 'shift_state': 'D', 'battery_temp_c': 99})
        issue = dict(car='test', observed_at=1000, issued_at=1001, window_end=1179,
                     label='departure', observed_state='parked_unplugged')
        with closing(db.connect()) as con:
            self.assertEqual(outcome(con, issue)[:2], (50, 1180))
            source = con.execute('SELECT * FROM telemetry ORDER BY ts,id').fetchall()
            picked = list(event_evidence.exclude_conflicting_motion(source, con))
            self.assertEqual([r['ts'] for r in picked if r['source']=='tessie_history'], [1000, 1900])
            con.execute("UPDATE telemetry SET raw_json='{}' WHERE source='tessie_api' AND ts=1120")
            self.assertIsNone(outcome(con, issue)[0])
            self.assertIn(1080, [r['ts'] for r in event_evidence.exclude_conflicting_motion(source, con)])
            self.assertEqual(len(source), 8)

    def test_diagnostic_buffer(self):
        with closing(db.connect()) as con, con:
            con.executemany('INSERT INTO tessie_collection_diagnostics(started_at,detail) VALUES(?,?)',
                            [(i, '{}') for i in range(DIAGNOSTIC_LIMIT)])
        save_diagnostic(2000, {'disposition': 'duplicate'})
        with closing(db.connect()) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM tessie_collection_diagnostics').fetchone()[0],
                             DIAGNOSTIC_LIMIT)
            self.assertEqual(con.execute('SELECT min(id) FROM tessie_collection_diagnostics').fetchone()[0], 2)

    def test_revisit_and_request_caps(self):
        state = {}
        queue_slice(state, 100, 200, 1000)
        queue_slice(state, 100, 200, 1001)
        queue_slice(state, 200, 300, 1000, len(REVISIT_DELAYS))
        self.assertEqual(state['unresolved_slices'], [
            {'start': 100, 'end': 200, 'attempt': 0, 'due': 1000+REVISIT_DELAYS[0]}])
        for stamp in range(REQUEST_LOG_LIMIT+3):
            note_request(state, {'start': stamp})
        self.assertEqual(len(state['recent_requests']), REQUEST_LOG_LIMIT)
        self.assertEqual(state['recent_requests'][0]['start'], 3)


class HeatingRepair(unittest.TestCase):
    def test_synthetic_heating_fixture(self):
        events, inventory = shadow.events_from_rows(heating_rows())
        self.assertEqual(inventory['combined_heat'], 12)
        self.assertEqual(inventory['driving'], 1)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual({r['charge_context'] for r in event['samples']}, {'plugged_idle','level1'})
        self.assertEqual(Counter(h for h, _, _ in shadow.labels(event['samples'])),
                         {1: 11, 3: 9, 5: 7, 10: 2})
        self.assertEqual(event['first_nonheating_observed_at'], 1_700_000_720)
        h, start, stop = next(pair for pair in shadow.labels(event['samples']) if pair[0] == 10)
        self.assertEqual(shadow.delta(event['samples'][start], event['samples'][stop]), 2.5)

    def test_cabin_only_dc_and_observation_gaps(self):
        rows = heating_rows()
        dc = dict(rows[3], raw_json=json.dumps({'state': {'timestamp': rows[3]['ts'],
                 'charge_state': {'fast_charger_present': True}}}))
        self.assertEqual(shadow.classify(dc)[0], 'dc_fast_charge')
        self.assertEqual(shadow.classify(rows[-2])[0], 'cabin_only')
        events, _ = shadow.events_from_rows(rows[:5] + rows[8:])
        self.assertEqual(len(events), 2)
        self.assertFalse(any(h >= 10 for e in events for h, _, _ in shadow.labels(e['samples'])))

    def test_thirty_minute_heat_and_fit_gate(self):
        samples = [{'ts': index * 60} for index in range(31)]
        self.assertIn((30, 0, 30), list(shadow.labels(samples)))
        series = shadow.collect_metrics(shadow.events_from_rows(heating_rows())[0])
        artifact, reason = shadow.fit_shadow(series, SimpleNamespace(retention_rate=.06, trained_through=10))
        self.assertIsNone(artifact)
        self.assertIn('Insufficient independent events', reason)

    def test_shared_fit_uses_independent_earlier_event_days(self):
        series = {h: [] for h in shadow.HORIZONS}
        for i in range(61):
            origin = {'id': i*4, 'ts': 86400*(i+1)+600, 'battery_temp_c': 10,
                      'outside_temp_c': 1, 'battery_level': 70, 'observed_heating_seconds': 0,
                      'charge_context': 'level1', 'charge_input_kw': 1.4, 'climate_on': 1}
            for h in (1, 3):
                passive, terms = shadow.basis(origin, h*60, .06)
                target = dict(origin, id=i*4+h, ts=origin['ts']+h*60,
                              battery_temp_c=passive+60*terms[0])
                series[h].append((origin['id'], 1, origin, target))
        candidate, _ = shadow.fit_shadow(series, SimpleNamespace(retention_rate=.06, trained_through=10))
        self.assertEqual(candidate['status'], 'SHADOW_ONLY')
        self.assertEqual(set(candidate['retrospective_holdout']), {1, 3})
        self.assertTrue(all(coefficient >= 0 for coefficient in candidate['coefficients']))
        for holdout in candidate['retrospective_holdout'].values():
            self.assertGreaterEqual(holdout['train_events'], shadow.MIN_TRAIN_EVENTS)
            self.assertGreaterEqual(holdout['test_events'], shadow.MIN_TEST_EVENTS)


if __name__ == '__main__':
    unittest.main()
