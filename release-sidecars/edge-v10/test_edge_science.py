import gzip
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest

import edge
import edge_science as science
from ghost_tesla_ai import thermal_outcomes
from ghost_tesla_ai.research_lab import thermal_fit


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
            peer = '192.0.2.77'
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
    def test_historical_tesla_transcript_through_prospective_scorer(self):
        if not science.LEDGER.is_file():
            self.skipTest('authoritative transcript unavailable')
        with science.reader(science.LEDGER) as live, science.reader(edge.ROOT/'archive.sqlite3') as archived:
            source = live.execute("""SELECT * FROM thermal_issues WHERE status='SCORED'
                AND scenario='charging_passive' AND label='h3' AND observed_state='passive_level1'
                AND issued_at-observed_at BETWEEN 0 AND 120 AND actual_at>issued_at+300
                AND actual_f IS NOT NULL AND session<>'drive-boundary-unverified'
                ORDER BY issued_at DESC LIMIT 1""").fetchone()
            manifest = archived.execute("""SELECT manifest FROM archive_replays WHERE scope='level1'
                AND label='h3' ORDER BY last_end DESC LIMIT 1""").fetchone()
        if source is None or manifest is None:
            self.skipTest('insufficient archived evidence for transcript rehearsal')
        cutoff = source['issued_at']-1
        splits = thermal_fit.partitions(json.loads(manifest[0]))
        if splits is None:
            self.skipTest('no qualified archive split')
        earlier = [row for row in splits[0] if row[1]<cutoff]
        if len(earlier)<5:
            self.skipTest('no qualified earlier training split')
        fit = edge.archive.fit(earlier, True, horizon=3)
        with sqlite3.connect(':memory:') as local, sqlite3.connect(':memory:') as ledger:
            local.row_factory = ledger.row_factory = sqlite3.Row
            local.executescript(edge.DATABASE + science.SCHEMA)
            ledger.executescript(thermal_outcomes.SCHEMA)
            row = dict(source)
            for field in ('actual_f','actual_at','resolved_at','signed_error_f','absolute_error_f'):
                row[field] = None
            row['status'] = 'PENDING'
            ledger.execute('INSERT INTO thermal_issues ('+','.join(row)+') VALUES ('+
                           ','.join('?' for _ in row)+')',tuple(row.values()))
            self.assertTrue(science.register(local,'level1','h3','bias','transcript-rehearsal',[fit['residual']],
                fit,None,{},max(r[1] for r in earlier),cutoff,'isolated transcript'))
            self.assertEqual(1,science.freeze(local,ledger,source['issued_at']+30))
            self.assertEqual(0,science.score(local,ledger,source['issued_at']+31))
            ledger.execute("UPDATE thermal_issues SET status='SCORED',actual_f=?,actual_at=?,resolved_at=? WHERE id=?",
                           (source['actual_f'],source['actual_at'],source['resolved_at'],source['id']))
            self.assertEqual(1,science.score(local,ledger,source['resolved_at']+1))
            pair = science.summarize(local)['paired'][0]
            self.assertEqual(1,pair['samples'])
            served = json.loads(source['predictions'])['served'][1]
            self.assertEqual(abs(source['actual_f']-served),pair['production']['mae_f'])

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
        from unittest.mock import patch
        from ghost_tesla_ai import telemetry_registry as registry
        self.assertTrue(science.register(db,'parked','h1','expanded','new-job',[1.,.5],fit,2.,
            {'feature_schema':registry.VERSION,'definition':{'indices':[0,8]}},
            start-600,start-10,'mobile feature campaign'))
        with patch.object(registry,'sample_features',return_value=[None]*8):
            self.assertEqual(0,science.freeze(db,ledger,start+30,db,expanded=True))
        with patch.object(registry,'sample_features',return_value=[.3]+[None]*7):
            self.assertEqual(1,science.freeze(db,ledger,start+30,db,expanded=True))
            self.assertEqual(0,science.freeze(db,ledger,start+60,db,expanded=True))
        expanded=db.execute('SELECT issue_id,production FROM edge_feature_shadow_issues').fetchone()
        self.assertEqual((1,64.),tuple(expanded))
        frozen_inputs=db.execute('SELECT * FROM edge_feature_shadow_inputs WHERE issue_id=1').fetchone()
        self.assertEqual(registry.VERSION,frozen_inputs['feature_schema'])
        self.assertEqual(.3,json.loads(frozen_inputs['features'])['soc_centered'])

        frozen = db.execute('SELECT * FROM edge_shadow_issues').fetchone()
        self.assertEqual(1,frozen['issue_id'])
        self.assertEqual(64.,frozen['production'])
        self.assertEqual('cooling',frozen['regime'])
        self.assertEqual(0,science.score(db,ledger,start+50))
        ledger.execute("UPDATE thermal_issues SET status='SCORED',actual_f=67,actual_at=?,resolved_at=? WHERE id=1",
                       (start+3600,start+3650))
        self.assertEqual(1,science.score(db,ledger,start+3700))
        self.assertEqual(0,science.score(db,ledger,start+3800))
        self.assertEqual(1,science.score(db,ledger,start+3700,expanded=True))
        self.assertEqual(0,science.score(db,ledger,start+3800,expanded=True))
        paired=science.summarize(db)['paired']
        self.assertEqual(2,len(paired))
        pair = paired[0]
        self.assertEqual(3.,pair['production']['mae_f'])
        self.assertEqual(1,pair['samples'])
        self.assertEqual(1.,pair['interval_coverage'])
        self.assertIsNone(pair['day_block_bootstrap_95_f'])
        self.assertFalse(science.register(db,'parked','h1','bias','lexically-new',[1.],fit,2.,{},start,start+2*science.DAY,'test'))

    def test_regularization_campaign_fits_enrolled_phone_contract(self):
        models = edge.campaign.families(('soc_centered',), 'regularization-sensitivity')
        self.assertEqual(9, len(models))
        for name, definition in models.items():
            self.assertRegex(name, r'^[a-z_]{1,48}$')
            self.assertTrue(.05 <= definition['ridge'] <= 2.)
            self.assertTrue(all(0 <= i < 16 for i in definition['indices']))

    def test_six_hour_freeze_uses_same_production_identity_and_excludes_gap(self):
        db=sqlite3.connect(':memory:')
        ledger=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.addCleanup(ledger.close)
        db.row_factory=ledger.row_factory=sqlite3.Row
        db.executescript(edge.DATABASE+science.SCHEMA)
        ledger.executescript(thermal_outcomes.SCHEMA)
        start=1800000000.
        target=start+6*3600
        self.assertTrue(science.register(db,'level1','h6','bias','test-h6',[0.],
            {'rate':.05,'heat':.2,'residual':0},None,{},start-120,start-60,'test'))
        telemetry={'ts':start,'source':'tessie_api','battery_temp_c':20.,'outside_temp_c':10.,'charge_input_kw':1.2}
        ledger.execute("""INSERT INTO thermal_issues(car,bucket,issued_at,observed_at,target_at,window_end,
            observed_state,scenario,band,label,telemetry,weather,served_model,predictions,status,session)
            VALUES('case',1,?,?,?,?,'passive_level1','charging_passive','cold','h6',?,'{}','persistence',?,'PENDING','a')""",
            (start,start,target,target,json.dumps(telemetry),json.dumps({'served':['persistence',68.]})))
        self.assertEqual(1,science.freeze(db,ledger,start+45))
        self.assertEqual(0,science.score(db,ledger,target-1))
        frozen=db.execute('SELECT production,frozen FROM edge_shadow_issues').fetchone()
        self.assertEqual((68.,start+45),tuple(frozen))
        ledger.execute("""UPDATE thermal_issues SET status='EXCLUDED',reason='observed operating-state transition'
                        WHERE id=1""")
        self.assertEqual(0,science.score(db,ledger,target+60))
        self.assertEqual(('EXCLUDED','production outcome excluded: observed operating-state transition'),
                         tuple(db.execute('SELECT status,reason FROM edge_shadow_issues').fetchone()))

    def test_scheduled_recovery_without_worker_poll(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript(edge.DATABASE)
            db.executemany("""INSERT INTO jobs(id,dataset,kind,profile,priority,state,attempts,expires)
                VALUES(?,?,'replay',0,0,'leased',?,?)""",
                [('recover','d',1,10), ('exhausted','d',edge.MAX_ATTEMPTS,10), ('active','d',1,20)])
            self.assertEqual(2, edge.recycle_leases(db, 12))
            self.assertEqual({'recover': 'queued', 'exhausted': 'failed', 'active': 'leased'},
                             dict(db.execute('SELECT id,state FROM jobs')))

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
