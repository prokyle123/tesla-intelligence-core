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

    def test_post_drive_hold_withholds_score_and_recovers_after_verified_parking(self):
        self.observe(self.now-1800, driving=True)
        self.observe(self.now-30)
        held = self.winter(self.now)
        self.assertEqual(held['observed_thermal_state'], 'recently_driven')
        self.assertIn('one-hour post-drive hold', held['action'])
        self.assertEqual(held['now_score']['score'], 100.0)
        self.assertFalse(held['score_available'])
        self.assertIsNone(held['score'])
        self.assertIsNone(held['score_breakdown']['score_unrounded'])
        self.assertIsNone(held['score_breakdown']['total_penalty'])
        self.assertIsNone(held['departure']['departure_pack_f'])
        self.assertTrue(all(card['pack_f'] is None for card in held['forecast']))
        self.assertEqual(held['score_history_status'], 'SCORE UNAVAILABLE')
        self.assertEqual(held['score_history_24h'], [])

        self.observe(self.now+1860)
        ready = self.winter(self.now+1890)
        self.assertEqual(ready['observed_thermal_state'], 'parked_unplugged')
        self.assertTrue(ready['score_available'])
        self.assertEqual(ready['score'], 100)
        self.assertEqual(ready['departure']['departure_pack_f'], 68)
        self.assertEqual(ready['score_history_24h'], [{'ts': self.now+1890, 'score': 100}])

        self.observe(self.now+1920, driving=True)
        driving = self.winter(self.now+1930)
        self.assertIsNone(driving['score'])
        self.assertEqual(driving['score_history_24h'], ready['score_history_24h'])
        with closing(sqlite3.connect(self.history)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM score_samples_shared_v1').fetchone()[0], 1)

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

    def test_stale_telemetry_withholds_departure_score(self):
        self.observe(self.now-601)
        board = self.winter(self.now)
        self.assertEqual(board['observed_thermal_state'], 'stale')
        self.assertFalse(board['score_available'])
        self.assertIsNone(board['score'])
        self.assertEqual(board['score_history_24h'], [])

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
