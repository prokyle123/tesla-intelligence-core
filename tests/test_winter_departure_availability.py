from contextlib import ExitStack, closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from flask import Flask

from ghost_tesla_ai import config, db, departure_learning, readiness, v3_api
from ghost_tesla_ai import winter_board, winter_dual_mode_v1, winter_score_history


class DepartureAvailability(unittest.TestCase):
    now = 1796437200

    def setUp(self):
        stack = self.enterContext(ExitStack())
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.history = directory / 'scores.sqlite3'
        stack.enter_context(patch.multiple(config, DATA_DIR=directory, DB_PATH=directory/'telemetry.sqlite3',
                                           MODEL_DIR=directory/'models'))
        stack.enter_context(patch.multiple(winter_score_history, HISTORY_DIR=directory, HISTORY_DB=self.history))
        stack.enter_context(patch.object(winter_dual_mode_v1, 'HISTORY', self.history))
        stack.enter_context(patch.object(readiness, '_next_departure',
                                         side_effect=lambda profile, now: (now+7200, 'fixture', {})))
        stack.enter_context(patch.object(winter_board, '_weather', return_value={'hours': []}))
        stack.enter_context(patch.object(v3_api, 'trip_energy_preview', return_value={}))
        stack.enter_context(patch.object(v3_api, 'recent_findings', return_value=[]))
        app = Flask(__name__)
        app.testing = True
        app.register_blueprint(v3_api.bp)
        self.client = app.test_client()
        db.init_db()

    def observe(self, ts, *, driving=False):
        return db.insert_telemetry({
            'ts': ts, 'source': 'tessie_api', 'car_id': 'fixture', 'state': 'online',
            'shift_state': 'D' if driving else 'P', 'speed_kmh': 35 if driving else 0,
            'battery_level': 82, 'battery_temp_c': 20, 'outside_temp_c': 8,
            'module_temp_min_c': 19.5, 'module_temp_max_c': 20.5,
            'battery_heater_on': 0, 'battery_heater_no_power': 0, 'not_enough_power_to_heat': 0,
            'preconditioning': 0, 'climate_on': 0, 'plugged_in': 0,
            'charging_state': 'Disconnected', 'charger_power_kw': 0, 'charge_input_kw': 0,
            'raw_json': json.dumps({'state': {'timestamp': ts*1000}}),
        })

    def winter(self, now):
        with patch.object(v3_api, 'build_winter_board',
                          side_effect=lambda **kwargs: winter_board.build_winter_board(now, **kwargs)):
            response = self.client.get('/api/v3/winter')
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_verified_parking_restores_departure_during_post_drive_recovery(self):
        self.observe(self.now-150, driving=True)
        self.observe(self.now-90)
        self.observe(self.now-30)
        board = self.winter(self.now)
        self.assertEqual(board['observed_thermal_state'], 'parked_unplugged')
        self.assertEqual(board['parked_scenario_kind'], 'recovery_unplugged_passive')
        self.assertEqual(board['now_score']['score'], 100.0)
        self.assertTrue(board['score_available'])
        self.assertEqual(board['departure']['thermal_model'], 'recovery_persistence')
        self.assertEqual(board['departure']['departure_pack_f'], 68)
        self.assertTrue(all(card['pack_f'] == 68 for card in board['forecast']))
        self.assertLessEqual(board['departure']['confidence'],35)
        self.assertEqual(board['score_history_24h'], [{'ts':self.now,'score':100}])

        self.observe(self.now+1860)
        later = self.winter(self.now+1890)
        self.assertEqual(later['parked_scenario_kind'], 'unplugged_passive')
        self.assertTrue(later['score_available'])
        self.assertEqual(later['departure']['departure_pack_f'], 68)

        self.observe(self.now+1920, driving=True)
        driving = self.winter(self.now+1930)
        self.assertIsNone(driving['score'])
        self.assertEqual(driving['score_history_24h'], later['score_history_24h'])
        with closing(sqlite3.connect(self.history)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM score_samples_shared_v2').fetchone()[0], 2)

    def test_empty_database_returns_null_and_has_no_score_history(self):
        board = self.winter(self.now)
        self.assertEqual(board['status'], 'WAITING')
        self.assertFalse(board['score_available'])
        self.assertIsNone(board['score'])
        self.assertFalse(board['now_score']['available'])
        self.assertFalse(self.history.exists())

    def test_departure_beyond_supported_horizon_leaves_short_forecasts_available(self):
        self.observe(self.now-30)
        with patch.object(readiness, '_next_departure', return_value=(self.now+37*3600, 'fixture', {})):
            board = self.winter(self.now)
        self.assertFalse(board['score_available'])
        self.assertIsNone(board['score'])
        self.assertIsNone(board['departure']['departure_pack_f'])
        self.assertIn('36-hour thermal forecast window', board['action'])
        self.assertTrue(all(card['pack_f'] is not None for card in board['forecast']))

    def test_stale_telemetry_leaves_previous_score_history_untouched(self):
        self.observe(self.now - 30)
        fresh = self.winter(self.now)
        later = self.winter(self.now + 1801)
        self.assertEqual(fresh['now_score_history_status'], 'LIVE')
        self.assertEqual(later['now_score']['state'], 'LAST KNOWN')
        self.assertEqual(later['now_score_history_status'], 'STALE TELEMETRY')
        self.assertEqual(later['now_score_history_12h'], fresh['now_score_history_12h'])

    def test_old_scoring_tables_do_not_seed_new_history(self):
        with closing(sqlite3.connect(self.history)) as con, con:
            for table in ('score_samples_shared_v1', 'now_score_samples_v2'):
                con.execute(f'CREATE TABLE {table} (ts REAL PRIMARY KEY, score REAL NOT NULL)')
                con.execute(f'INSERT INTO {table} VALUES (?, ?)', (self.now - 60, 1))
        self.observe(self.now - 30)
        response = self.winter(self.now)
        self.assertEqual(response['now_score_history_12h'], [{'ts': self.now, 'score': 100}])
        self.assertEqual(response['score_history_24h'], [{'ts': self.now, 'score': 100}])
        with closing(sqlite3.connect(self.history)) as con:
            for table in ('score_samples_shared_v1', 'now_score_samples_v2'):
                self.assertEqual(con.execute(f'SELECT score FROM {table}').fetchone(), (1,))

    def test_anchor_uses_local_clock_across_dst(self):
        self.addCleanup(time.tzset)
        with patch.dict('os.environ', {'TZ': 'America/Chicago'}):
            time.tzset()
            for day in (datetime(2026, 3, 7, 20), datetime(2026, 10, 31, 20)):
                with self.subTest(day=day):
                    state = {'anchor_minute': 360}
                    result = departure_learning.next_departure(day.timestamp(), state)
                    local = datetime.fromtimestamp(result['departure_ts'])
                    self.assertEqual((local.hour, local.minute), (6, 0))
                    self.assertEqual(local.date().toordinal(), day.date().toordinal()+1)
