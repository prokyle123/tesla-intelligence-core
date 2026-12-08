import gzip
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest

import edge
import edge_science as science


def solve(rows, indices):
    """Independent pivoted elimination for protocol tests."""
    matrix = [[sum(row[i]*row[j] for row in rows)/len(rows)+(science.RIDGE if i==j else 0)
               for j in indices]+[sum(row[i]*row[-1] for row in rows)/len(rows)] for i in indices]
    for i in range(len(indices)):
        pivot = max(range(i,len(indices)),key=lambda j:abs(matrix[j][i]))
        matrix[i],matrix[pivot] = matrix[pivot],matrix[i]
        divisor = matrix[i][i]
        matrix[i] = [v/divisor for v in matrix[i]]
        for j in range(len(indices)):
            if j != i:
                factor = matrix[j][i]
                matrix[j] = [x-factor*y for x,y in zip(matrix[j],matrix[i])]
    return [row[-1] for row in matrix]


class ContinuousProtocol(unittest.TestCase):
    def test_new_training_days_open_one_opportunity(self):
        with science.reader(edge.ROOT/'archive.sqlite3') as original:
            row = original.execute("""SELECT manifest FROM archive_replays
                WHERE scope='level1' AND label='h1' ORDER BY last_end DESC LIMIT 1""").fetchone()
        item = json.loads(row[0])
        with sqlite3.connect(':memory:') as db, sqlite3.connect(':memory:') as archives:
            db.row_factory = archives.row_factory = sqlite3.Row
            db.executescript(edge.DATABASE + science.SCHEMA)
            archives.execute('CREATE TABLE archive_replays(id TEXT,scope TEXT,label TEXT,manifest TEXT,last_end REAL)')
            def add(current):
                archives.execute('INSERT INTO archive_replays VALUES(?,?,?,?,?)',
                    (edge.archive.digest(current),current['scope'],current['label'],json.dumps(current),current['rows'][-1][1]))
            add(item)
            self.assertEqual(1,science.plan(db,archives,None,1800000000,edge.VERSION,edge.SCHEMA))
            self.assertEqual(0,science.plan(db,archives,None,1800000001,edge.VERSION,edge.SCHEMA))
            later = {**item,'rows':[[row[0]+21*science.DAY,row[1]+21*science.DAY,*row[2:]] for row in item['rows']]}
            add(later)
            self.assertEqual(1,science.plan(db,archives,None,1800000002,edge.VERSION,edge.SCHEMA))
            self.assertEqual({'queued':1,'superseded':1},dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state")))
            latest = db.execute("SELECT spec,physical FROM edge_studies ORDER BY created DESC LIMIT 1").fetchone()
            spec = json.loads(latest['spec'])
            k = json.loads(latest['physical'])['rate']
            gap = spec['rows'][0][1]
            self.assertEqual(science.PHYSICS_BASIS,spec['model']['physics_basis'])
            self.assertAlmostEqual(gap*abs(gap)*math.expm1(-k),spec['rows'][0][4])

    def test_batch_acceptance_capability_and_deduplication(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'archive.sqlite3').symlink_to(edge.ROOT/'archive.sqlite3')
            token = '2'*64
            peer = str(edge.TAILNET.network_address + 77)
            (root/'edge-workers.json').write_text(json.dumps({'test':{'peer':peer,'sha256':edge.digest(token.encode())}}))
            app = edge.create_app(root, lambda *_:True, lambda:1800000000, continuous=True, ledger_path=root/'not-present')
            cycle = app.extensions['edge_science_cycle']
            cycle()
            cycle()
            client = app.test_client()
            headers = {'Authorization':'Bearer '+token}
            env = {'REMOTE_ADDR':peer}
            initial = client.get('/api/edge/v1/status',environ_overrides=env).json['research']['studies']['queued']
            self.assertGreater(initial,0)

            def poll(tier, capability=True):
                return client.post('/api/edge/v1/poll',json={
                    'version':edge.VERSION,'device':'isolated-test','tier':tier,
                    'study_protocol':science.PROTOCOL if capability else None}, headers=headers,environ_overrides=env)

            self.assertIsNone(poll(3,False).json['job'])
            self.assertIsNone(poll(0).json['job'])
            offer = poll(1).json
            self.assertEqual('study',offer['kind'])
            downloaded = client.get('/api/edge/v1/dataset/'+offer['job'],
                                    headers={**headers,'X-Edge-Lease':offer['lease']},environ_overrides=env)
            data = json.loads(gzip.decompress(downloaded.data))
            self.assertTrue(all(len(row)==9 for row in data['rows']))
            self.assertNotIn('calibration',data)
            solutions = {name:solve(data['rows'],indices) for name,indices in science.FAMILIES.items()}
            submission = {k:offer[k] for k in ('job','lease','dataset','sha256')}
            submission.update(version=edge.VERSION,backend='ARM CPU',duration_ms=2,steps=4,inferences=0)
            endpoint = '/api/edge/v1/result'
            corrupt = {**solutions,'bias':[solutions['bias'][0]+.1]}
            self.assertEqual(422,client.post(endpoint,json={**submission,'solutions':corrupt},
                                             headers=headers,environ_overrides=env).status_code)
            receipt = client.post(endpoint,json={**submission,'solutions':solutions},headers=headers,environ_overrides=env)
            self.assertEqual(200,receipt.status_code)
            self.assertEqual('PI_RIDGE_CERTIFIED',receipt.json['receipt']['validation'])
            self.assertEqual(receipt.json,client.post(endpoint,json={**submission,'solutions':solutions},
                                                      headers=headers,environ_overrides=env).json)
            cycle()
            status = client.get('/api/edge/v1/status',environ_overrides=env).json
            self.assertEqual(1,status['research']['studies']['finished'])
            self.assertEqual(initial-1,status['research']['studies'].get('queued',0))


class Prospective(unittest.TestCase):
    def test_freeze_future_paired_score_and_no_overlapping_issues(self):
        db = sqlite3.connect(':memory:')
        ledger = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.addCleanup(ledger.close)
        db.row_factory = ledger.row_factory = sqlite3.Row
        db.executescript(edge.DATABASE + science.SCHEMA)
        ledger.execute("""CREATE TABLE thermal_issues(id INTEGER PRIMARY KEY,car TEXT,session TEXT,
            scenario TEXT,label TEXT,status TEXT,observed_at REAL,issued_at REAL,target_at REAL,window_end REAL,
            telemetry TEXT,predictions TEXT,served_model TEXT,observed_state TEXT,actual_f REAL,actual_at REAL,resolved_at REAL,
            absolute_error_f REAL)""")
        start = 1800000000.
        fit = {'rate':.05,'heat':0,'residual':0}
        self.assertTrue(science.register(db,'parked','h1','bias','job',[1.],fit,2.,{},start-600,start-10,'test'))
        telemetry = {'ts':start,'source':'tessie_api','battery_temp_c':20,'outside_temp_c':10}
        served = json.dumps({'served':['retention',64.]})
        def issue(identifier, session, at=start, status='PENDING'):
            ledger.execute('INSERT INTO thermal_issues VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (identifier,'fixture',session,'unplugged_passive','h1',status,at,at,at+3600,at+3600,
                 json.dumps({**telemetry,'ts':at}),served,'retention','parked_unplugged',
                 None if status=='PENDING' else 67.,None if status=='PENDING' else at+3600,
                 None if status=='PENDING' else at+3650,None))
        issue(1,'session-a')
        issue(2,'session-b',start+1,'SCORED')
        issue(3,'session-c',start+2)
        self.assertEqual(1,science.freeze(db,ledger,start+30))
        self.assertEqual(0,science.freeze(db,ledger,start+60))
        frozen = db.execute('SELECT * FROM edge_shadow_issues').fetchone()
        self.assertEqual(1,frozen['issue_id'])
        self.assertEqual(64.,frozen['production'])
        self.assertEqual('cooling',frozen['regime'])
        self.assertEqual(0,science.score(db,ledger,start+50))
        ledger.execute("UPDATE thermal_issues SET status='SCORED',actual_f=67,actual_at=?,resolved_at=? WHERE id=1",
                       (start+3600,start+3650))
        self.assertEqual(1,science.score(db,ledger,start+3700))
        self.assertEqual(0,science.score(db,ledger,start+3800))
        pair = science.summarize(db)['paired'][0]
        self.assertEqual(3.,pair['production']['mae_f'])
        self.assertEqual(1,pair['samples'])
        self.assertEqual(1.,pair['interval_coverage'])
        self.assertIsNone(pair['day_block_bootstrap_95_f'])
        self.assertFalse(science.register(db,'parked','h1','bias','lexically-new',[1.],fit,2.,{},start,start+2*science.DAY,'test'))

    def test_calibration_interval_is_unavailable_with_insufficient_days(self):
        small = [[0]*10+[i] for i in range(8)]
        self.assertEqual((None,8),science.interval_width(small,[1.]*8))
        self.assertEqual((1.,9),science.interval_width([*small,[0]*10+[8]],[1.]*9))

    def test_unused_bootstrap_can_give_way_to_first_study(self):
        with sqlite3.connect(':memory:') as db:
            db.row_factory = sqlite3.Row
            db.executescript(edge.DATABASE + science.SCHEMA)
            fit = {'rate':.05,'heat':0,'residual':0}
            start = 1800000000.
            self.assertTrue(science.register(db,'parked','h1','legacy_relu','old',[0.]*31,
                fit,None,{},start-600,start,'mobile legacy calibration bootstrap'))
            self.assertTrue(science.register(db,'parked','h1','bias','new',[.1],
                fit,2.,{},start-600,start+10,'mobile ridge batch'))
            status = science.summarize(db)
            self.assertEqual(2,status['registered_generations'])
            self.assertEqual(['new'],[row['source_job'] for row in status['shadow_models']])


if __name__ == '__main__':
    unittest.main()
