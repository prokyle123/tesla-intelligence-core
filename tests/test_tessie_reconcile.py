from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ghost_tesla_ai import config, db
from ghost_tesla_ai.backfill import history_lock, import_history
from ghost_tesla_ai.tessie_reconcile import DAY, KEY, NIGHT_HOUR_UTC, gaps, reconcile, retry_time, unfilled
from ghost_tesla_ai.tessie_source import TessieError


class Reconciliation(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(config, 'DB_PATH', Path(root) / 'test.sqlite3'))
        self.enterContext(patch.object(config, 'SOURCE_MODE', 'auto'))
        db.init_db()
        db.set_state('source', {'active': 'tessie_api'})
        self.now = 20_000 * DAY + NIGHT_HOUR_UTC * 3600 + 3600
        self.start = self.now - 7200
        self.end = self.start + 2400
        for stamp in (self.start, self.end, self.now - 1):
            db.insert_telemetry({'ts': stamp, 'battery_level': 80, 'source': 'tessie_api', 'car_id': 'sample'})
        self.calls = []
        self.behavior = self.response

    def response(self, start, end):
        return {'results': [{'timestamp': stamp, 'battery_level': 80, 'outside_temp': 1}
                           for stamp in range(start, end, 300)]}

    def client(self):
        test = self
        class HistoryOnly:
            vin = None

            def history(self, start, end, interval):
                test.calls.append((start, end, interval))
                return test.behavior(start, end)

        return HistoryOnly()

    def step(self):
        return reconcile(self.client, lambda: self.now)

    def test_resumes_and_is_idempotent_with_immutable_live_telemetry(self):
        with closing(db.connect()) as con:
            original = [tuple(row) for row in con.execute('SELECT * FROM telemetry')]
        state = self.step()
        self.assertEqual(state['requests_total'], 2)
        self.now += 900
        while state['cursor'] < self.now - 1800 and self.now - 1800 < self.end + 7200:
            previous = state['cursor']
            state = self.step()
            if previous == state['cursor']:
                break
        with closing(db.connect()) as con:
            self.assertEqual(original, [tuple(row) for row in con.execute('SELECT * FROM telemetry')])
            recovered = con.execute('SELECT * FROM tessie_history_reconciled').fetchall()
            self.assertTrue(recovered)
            self.assertTrue(all(r['measured_at'] < r['retrieved_at'] and
                                json.loads(r['observation'])['source'] == 'tessie_history' for r in recovered))
            groups = con.execute('SELECT count(*) FROM tessie_history_reconciled GROUP BY car_id,measured_at').fetchall()
            self.assertTrue(all(group[0] == 1 for group in groups))
        calls = list(self.calls)
        self.step()
        self.assertEqual(self.calls, calls)

    def test_network_interruption_preserves_cursor_and_recovers(self):
        def interrupted(*_):
            raise TimeoutError
        self.behavior = interrupted
        failed = self.step()
        self.assertEqual(failed['status'], 'retrying')
        attempt = list(self.calls)
        self.behavior = self.response
        self.assertEqual(self.step(), failed)
        self.assertEqual(attempt, self.calls)
        self.now = failed['retry_at']
        state = self.step()
        self.assertEqual(state['status'], 'ok')
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertGreater(state['cursor'], failed['cursor'])

    def test_unexpected_json_is_retryable_and_source_is_gated(self):
        self.behavior = lambda *_: {'error': 'upstream'}
        self.assertEqual(self.step()['status'], 'retrying')
        self.assertEqual(db.get_state(KEY)['requests_total'], 0)
        db.set_state('source', {'active': 'teslamate_mqtt'})
        self.assertEqual(self.step()['status'], 'inactive_source')
        self.assertEqual(len(self.calls), 1)

    def test_ignores_preceding_aligned_bucket_without_changing_measurement_time(self):
        self.behavior = lambda start, end: {'results': [
            {'timestamp': start - 233, 'battery_level': 80},
            {'timestamp': start + 123, 'battery_level': 80},
        ]}
        self.assertEqual(self.step()['last_request']['boundary_rows'], 1)
        with closing(db.connect()) as con:
            observed = {row[0] for row in con.execute('SELECT measured_at FROM tessie_history_reconciled')}
        self.assertEqual(observed, {start + 123 for start, _, _ in self.calls})

    def test_manual_and_automatic_importers_use_same_lock(self):
        with history_lock():
            self.assertEqual(import_history()['status'], 'error')
            with self.assertRaises(BlockingIOError):
                self.step()

    def test_gap_spans_cross_chunk_boundaries(self):
        with closing(db.connect()) as con:
            self.assertEqual(gaps(con, 'sample', self.start + 800, self.start + 1000),
                             [(self.start + 800, self.start + 1000)])

    def test_existing_archive_coverage_prevents_another_download(self):
        with closing(db.connect()) as con, con:
            con.executemany("""INSERT INTO telemetry(ts,source,car_id,battery_temp_c)
                VALUES(?,'tessie_history','sample',10)""",
                            [(stamp,) for stamp in range(self.start + 300, self.end, 300)])
            interval = [(self.start, self.end)]
            self.assertEqual(unfilled(con, 'sample', interval), [])
            con.execute("DELETE FROM telemetry WHERE source='tessie_history' AND ts=?", (self.start + 600,))
            self.assertEqual(unfilled(con, 'sample', interval), interval)

    def test_retry_after_is_respected(self):
        error = TessieError('rate limited')
        error.__cause__ = HTTPError('https://example.com', 429, '', {'Retry-After': '7200'}, None)
        self.assertEqual(retry_time(error, self.now, 1), self.now + 7200)
