"""Protocol integration tests use archival data on the Pi and isolated writable state."""
import gzip
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from edge import LEASE, ROOT, TAILNET, VERSION, calculate, create_app, digest, reference_fit


class Protocol(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/'archive.sqlite3').symlink_to(ROOT/'archive.sqlite3')
        token = '1'*64
        (self.root/'edge-workers.json').write_text(json.dumps({
            'mobile': {'peer': str(TAILNET.network_address + 15), 'sha256': digest(token.encode())}}))
        self.time = 1800000000.
        app = create_app(self.root, lambda address, minute: address == str(TAILNET.network_address + 15), lambda: self.time)
        self.client = app.test_client()
        self.headers = {'Authorization': 'Bearer '+token}
        self.address = {'REMOTE_ADDR': str(TAILNET.network_address + 15)}

    def request(self, endpoint, payload=None, *, headers=None, address=None):
        kwargs = {'headers': self.headers if headers is None else headers,
                  'environ_overrides': self.address if address is None else address}
        path = '/api/edge/v1/' + endpoint
        return self.client.get(path, **kwargs) if payload is None else self.client.post(path, json=payload, **kwargs)

    def poll(self, **extra):
        return self.request('poll', {'version': VERSION, 'device': 'isolated ARM', 'tier': 4, **extra})

    def dataset(self, offer):
        response = self.request('dataset/'+offer['job'], headers={**self.headers, 'X-Edge-Lease': offer['lease']})
        self.assertEqual(200, response.status_code)
        payload = gzip.decompress(response.data)
        self.assertEqual(digest(payload), offer['sha256'])
        return json.loads(payload)

    def result(self, offer, **fields):
        proof = {key: offer[key] for key in ('job', 'lease', 'dataset', 'sha256')}
        return self.request('result', {**proof, 'version': VERSION, 'duration_ms': 15, 'backend': 'ARM CPU', **fields})

    def test_trust_boundary_and_disabled_work(self):
        self.assertEqual(404, self.request('status', address={'REMOTE_ADDR': '192.168.1.8'}).status_code)
        self.assertEqual(404, self.request('status', headers={'X-Forwarded-For': str(TAILNET.network_address + 15)}).status_code)
        self.assertEqual(403, self.request('poll', {}, headers={}).status_code)
        self.assertIsNone(self.poll(tier=0).json['job'])
        self.assertIsNone(self.poll(tier=1).json['job'])

    def test_independent_train_replay_and_idempotency(self):
        offer = self.poll().json
        self.assertEqual(offer['lease'], self.poll().json['lease'])
        study = self.dataset(offer)
        self.assertEqual('train', study['kind'])
        model = study['model']
        initial, weights = reference_fit(study['rows'], model)
        bad = self.result(offer, steps=model['epochs'], weights=initial, inferences=0)
        self.assertEqual(422, bad.status_code)
        result = self.result(offer, steps=model['epochs'], weights=weights, inferences=0)
        self.assertEqual(200, result.status_code)
        receipt = result.json['receipt']
        self.assertEqual('SHADOW_ONLY', receipt['decision'])
        self.assertGreater(receipt['max_trained_weight_change'], 0)
        self.assertEqual(receipt, self.result(offer).json['receipt'])
        task = self.poll(tier=1).json
        replay = self.dataset(task)
        self.assertEqual('replay', replay['kind'])
        self.assertTrue(all(len(row) == 4 for row in replay['rows']))
        outputs = [calculate(row, weights) for row in replay['rows']]
        self.assertEqual(422, self.result(task, steps=0, inferences=len(outputs), predictions=[0]*len(outputs)).status_code)
        self.assertEqual(422, self.result(task, steps=0, inferences=len(outputs), predictions=outputs,
                                          sensitivity=[200, 200, 200]).status_code)
        accepted = self.result(task, steps=0, inferences=len(outputs), predictions=outputs)
        self.assertEqual('PI_REPLAY_VERIFIED', accepted.json['receipt']['validation'])
        status = self.request('status').json
        self.assertEqual(2, status['counts']['finished'])
        scored = next(result for result in status['results'] if result['kind'] == 'train')
        self.assertEqual('awaiting five later archive days', scored['time_forward_archive']['state'])
        self.assertTrue(status['desktop']['stale'])

    def test_disconnect_recovery_and_rejected_stale_lease(self):
        offer = self.poll().json
        progress = self.poll(job=offer['job'], lease=offer['lease'], checkpoint=8)
        self.assertEqual(200, progress.status_code)
        self.assertEqual(8, self.request('status').json['active'][0]['checkpoint'])
        self.time += LEASE + 1
        state = self.request('status').json
        self.assertTrue(state['workers'][0]['stale'])
        self.assertEqual([], state['active'])
        self.assertEqual(409, self.result(offer).status_code)
        self.assertNotEqual(offer['lease'], self.poll().json['lease'])
        with closing(sqlite3.connect(self.root/'edge.sqlite3')) as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM jobs WHERE state='finished'").fetchone()[0])

    def test_cancelled_assignment_cannot_submit(self):
        offer = self.poll().json
        with closing(sqlite3.connect(self.root/'edge.sqlite3')) as db, db:
            db.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (offer['job'],))
        self.assertEqual(409, self.poll(job=offer['job'], lease=offer['lease']).status_code)
        self.assertEqual(409, self.result(offer).status_code)
        followup = self.poll().json
        self.assertNotEqual(offer['job'], followup['job'])


if __name__ == '__main__':
    unittest.main()
