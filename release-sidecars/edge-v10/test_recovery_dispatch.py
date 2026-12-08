from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import edge
import intelligence_research as intelligence


class RecoveryDispatch(unittest.TestCase):
    def test_offline_admission_policy_expiration_and_certified_return(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = [1_800_000_000.]
            key = 'b'*64
            peer = str(edge.TAILNET.network_address + 48)
            (root/'edge-workers.json').write_text(json.dumps(
                {'phone':{'peer':peer,'sha256':edge.digest(key.encode())}}))
            app = edge.create_app(root, lambda *_: True, lambda: now[0], continuous=True)
            days = [[1.,day/20,0.,.5,0.,.1,-.2] for day in range(12)]
            records = [[features,65.,65.,day,66.] for day,features in enumerate(days)]
            cases = [('a'*64,'parked_unplugged',.25,records[:6],records[6:])]
            with closing(sqlite3.connect(root/'edge.sqlite3')) as db, db:
                self.assertEqual(intelligence.plan_recovery(db,cases,now[0],edge.VERSION,edge.SCHEMA),1)
                self.assertEqual(intelligence.plan_recovery(db,cases,now[0],edge.VERSION,edge.SCHEMA),0)
            client = app.test_client()
            auth = {'Authorization':'Bearer '+key}
            addr = {'REMOTE_ADDR':peer}

            def poll(tier):
                response = client.post('/api/edge/v1/poll',headers=auth,environ_overrides=addr,json={
                    'device':'test phone','version':edge.VERSION,'tier':tier,
                    'study_protocol':edge.science.PROTOCOL,'feature_schema':edge.registry.VERSION,
                    'intelligence_protocol':intelligence.POLICY})
                self.assertEqual(response.status_code,200)
                return response.json

            self.assertIsNone(poll(0)['job'])
            first = poll(1)
            now[0] += edge.LEASE+1
            assignment = poll(1)
            self.assertEqual(first['job'],assignment['job'])
            self.assertNotEqual(first['lease'],assignment['lease'])
            uri = '/api/edge/v1/dataset/'+assignment['job']
            denied = client.get(uri,headers={**auth,'X-Edge-Lease':first['lease']},environ_overrides=addr)
            self.assertEqual(denied.status_code,409)
            response = client.get(uri,headers={**auth,'X-Edge-Lease':assignment['lease']},environ_overrides=addr)
            spec = json.loads(gzip.decompress(response.data))
            self.assertEqual(len(spec['rows'][0]),len(intelligence.COLUMNS)+1)
            self.assertNotIn('calibration',spec)
            # The synthetic training residuals are zero, with a unique ridge solution.
            answers = {k:[0.]*len(f['indices']) for k,f in spec['model']['families'].items()}
            submitted = {k:assignment[k] for k in ('job','lease','dataset','sha256')}
            submitted.update(version=edge.VERSION,backend='ARM CPU',duration_ms=1,
                             steps=len(answers),inferences=0,solutions=answers)
            result = client.post('/api/edge/v1/result',json=submitted,headers=auth,environ_overrides=addr)
            self.assertEqual(result.status_code,200)
            receipt = result.json['receipt']
            self.assertEqual(receipt['validation'],'PI_INTELLIGENCE_CERTIFIED')
            self.assertEqual(receipt['lease_attempt'],2)
            self.assertEqual(receipt['accepted_at'],now[0])
            self.assertFalse(receipt['prospective_eligible'])
            repeat = client.post('/api/edge/v1/result',json=submitted,headers=auth,environ_overrides=addr)
            self.assertEqual(repeat.json['receipt'],receipt)
