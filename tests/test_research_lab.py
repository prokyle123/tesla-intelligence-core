from contextlib import closing
import importlib
import importlib.machinery
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from flask import Flask
from ghost_tesla_ai.research_lab import archive, archive_models, bridge, engine, hardware, pi_archive, routes, sync
from ipaddress import IPv4Address


class LabTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.dir=Path(self.directory.name)
        self.db=engine.connect(self.dir/'lab.sqlite')
        self.addCleanup(self.db.close)
        self.now=1_800_000_000
        self.enterContext(patch.dict(os.environ, {'GHOST_RESEARCH_SSH': 'fixture-worker'}))

    def issue(self,index,scope='stopped',label='h3'):
        issue=self.now+index*86400
        return {'id':f'issue-{index}','session':f'session-{index}','scope':scope,'label':label,
                'issue':issue,'target':issue+10800,'resolved':issue+12000,'pack_f':60,
                'outside_f':35,'actual_f':55,'ambient_f':[35]*engine.STEPS,
                'generation':'supported-1','predictions':{'served':['supported-1',54],'tree':['gen-13',65]}}

    def test_queue_idempotency_and_mode_controls(self):
        with self.db:
            engine.plan(self.db,self.now)
            engine.plan(self.db,self.now+90)
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0],5)
        message={'id':'f'*32,'action':'mode','value':'ECO'}
        with self.db:
            engine.apply_command(self.db,message,self.now)
            engine.apply_command(self.db,message,self.now)
            engine.apply_command(self.db,{'id':'a'*32,'action':'pause','value':None},self.now)
        self.assertEqual(engine.config(self.db)['mode'],'ECO')
        self.assertTrue(engine.config(self.db)['paused'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM requests').fetchone()[0],2)
        with self.assertRaises(ValueError):
            engine.validate_command('limits',{'limit_c':90,'vram_mb':128,'rate_kwh':.14})

    def test_checkpoint_recovery_and_unique_committed_paths(self):
        with self.db:
            job=engine.enqueue(self.db,'simulation','stopped','dataset',
              {'seed':5,'inertia_rate':[]},10,4,self.now)
        settings={**engine.config(self.db),'mode':'ECO'}
        gpu={'gpu':{'power_w':30}}
        backend=lambda rows, *_:(engine.reference_paths(rows),{'backend':'CUDA','kernel_seconds':.001})
        with patch.object(engine,'BATCH',2):
            first=engine.select(self.db,settings,self.now)
            engine.run_batch(self.db,first,settings,gpu,backend,self.now)
            with self.db:
                self.db.execute("UPDATE jobs SET state='running' WHERE id=?",(job,))
            engine.recover(self.db,self.now+5)
            second=engine.select(self.db,settings,self.now+5)
            self.assertEqual(second['done'],2)
            engine.run_batch(self.db,second,settings,gpu,backend,self.now+5)
        snapshot=engine.display_state(self.db,self.now+10)
        self.assertEqual(snapshot['paths_total'],4)
        self.assertEqual(snapshot['jobs'][0]['state'],'completed')
        self.assertEqual(snapshot['simulations']['stopped']['completed'],4)
        self.assertEqual(self.db.execute('SELECT count(*) FROM batches').fetchone()[0],2)

    def test_archive_fit_isolated_from_holdout_labels(self):
        rows=[[self.now-archive.DAY*(30-i),self.now-archive.DAY*(30-i)+3600,52,30,1.3,51+i/20]
              for i in range(24)]
        manifest={'scope':'level1','label':'h1','rows':rows}
        before=archive.replay(manifest)
        for row in rows[18:]:
            row[-1]+=5
        after=archive.replay(manifest)
        self.assertEqual(before['coefficients'],after['coefficients'])
        self.assertEqual(before['walk_forward'],after['walk_forward'])
        self.assertNotEqual(before['candidates']['residual']['mae_f'],after['candidates']['residual']['mae_f'])

    def test_architecture_selection_and_calibration_ignore_holdout_truth(self):
        rows=[[self.now-archive.DAY*(61-i),self.now-archive.DAY*(61-i)+3600,
               54+i%5,30+i%20,1.3,52+i%6] for i in range(52)]
        manifest={'scope':'level1','label':'h1','rows':rows}
        before=archive_models.replay(manifest)
        for row in rows[39:]:
            row[-1]+=10
        after=archive_models.replay(manifest)
        self.assertEqual(before['coefficients'],after['coefficients'])
        self.assertEqual(before['ensemble'],after['ensemble'])
        self.assertEqual(before['walk_forward'],after['walk_forward'])
        self.assertEqual(before['candidates']['gap_ridge']['calibration_half_width_f'],
                         after['candidates']['gap_ridge']['calibration_half_width_f'])
        self.assertNotEqual(before['candidates']['gap_ridge']['mae_f'],after['candidates']['gap_ridge']['mae_f'])

    def test_archive_exchange_checkpoints_and_receipts_are_idempotent(self):
        rows=[[self.now-archive.DAY*(25-i),self.now-archive.DAY*(25-i)+3600,52,30,1.3,51]
              for i in range(20)]
        item={'scope':'level1','label':'h1','rows':rows}
        request={'operation':bridge.OP,'rows':[],'pending':[],'commands':[],'archive':[item]}
        bridge.exchange(self.db,request,self.now)
        bridge.exchange(self.db,request,self.now)
        settings=engine.config(self.db)
        first=engine.select(self.db,settings,self.now)
        self.assertEqual(first['kind'],'sensitivity')
        expected=archive.cuda_count(item)

        def runner(inputs, *_):
            return engine.reference_paths(inputs),{'backend':'CUDA','kernel_seconds':.001,'device':'NVIDIA GeForce GTX TITAN X'}

        engine.run_batch(self.db,first,settings,{'gpu':{}},runner,self.now,batch_limit=99)
        engine.recover(self.db,self.now+1)
        second=engine.select(self.db,settings,self.now+1)
        self.assertEqual(second['done'],99)
        engine.run_batch(self.db,second,settings,{'gpu':{}},runner,self.now+1,batch_limit=expected)
        response=bridge.exchange(self.db,request,self.now+2)['snapshot']
        self.assertEqual(response['paths_total'],expected)
        self.assertEqual(len(response['jobs']),1)
        self.assertEqual(response['jobs'][0]['state'],'completed')
        self.assertEqual(response['jobs'][0]['result']['effects']['ambient_cold']['paths'],expected//3)
        with closing(pi_archive.connect(self.dir)) as local, local:
            key=archive.digest(item)
            local.execute('INSERT INTO archive_replays VALUES(?,?,?,?,?,?,?,?)',
                          (key,'level1','h1',archive.encode(item),rows[-1][1],self.now,self.now,'{}'))
            self.assertEqual(pi_archive.ingest_results(local,response,self.now+2),1)
            self.assertEqual(pi_archive.ingest_results(local,response,self.now+3),0)
        second_horizon={'scope':'level1','label':'h3','rows':[[r[0],r[1]+7200,*r[2:]] for r in rows]}
        third=bridge.exchange(self.db,{**request,'archive':[item,second_horizon]},self.now+4)['snapshot']
        self.assertEqual(third['jobs'][0]['config']['label'],'h3')
        self.assertEqual(third['jobs'][0]['state'],'queued')
        self.assertEqual(third['paths_total'],expected)

    def test_archive_gpu_scheduler_waits_for_four_distinct_later_visits(self):
        def cohort(revisions):
            rows=[[self.now-archive.DAY*(30-i),self.now-archive.DAY*(30-i)+3600,
                   52,30,1.3,51] for i in range(20+revisions)]
            return {'scope':'level1','label':'h1','rows':rows}

        with self.db:
            engine.ingest_archive(self.db,[cohort(0)],self.now)
            engine.plan_archive(self.db,self.now)
            original=self.db.execute("SELECT id FROM jobs WHERE kind='sensitivity'").fetchone()[0]
            self.db.execute("UPDATE jobs SET state='completed' WHERE id=?",(original,))
            engine.ingest_archive(self.db,[cohort(3)],self.now)
            engine.plan_archive(self.db,self.now)
            self.assertIsNone(engine.select(self.db,engine.config(self.db),self.now))
            engine.ingest_archive(self.db,[cohort(4)],self.now)
            engine.plan_archive(self.db,self.now)
        followup=engine.select(self.db,engine.config(self.db),self.now)
        self.assertNotEqual(original,followup['id'])
        self.assertEqual(followup['dataset'],archive.digest(cohort(4)))

    def test_failed_batches_create_no_simulations(self):
        with self.db:
            key=engine.enqueue(self.db,'simulation','stopped','dataset',
              {'seed':1,'inertia_rate':[]},10,2,self.now)
        def error(*_):
            raise RuntimeError('test driver failure')
        for scale in range(3):
            now=self.now+scale*900
            engine.run_batch(self.db,engine.select(self.db,engine.config(self.db),now),
                             engine.config(self.db),{'gpu':{}},error,now)
        _,state=self.db.execute('SELECT done,state FROM jobs WHERE id=?',(key,)).fetchone()
        self.assertEqual(state,'failed')
        self.assertEqual(engine.display_state(self.db,self.now)['paths_total'],0)

    def test_simulation_inputs_and_reference_reproducibility(self):
        job={'id':'0123456789abcdef','config':'{"seed":1051,"inertia_rate":[]}','scope':'level1'}
        rows,_=engine.parameters(job,0,40)
        a=engine.reference_paths(rows)
        b=engine.reference_paths(engine.parameters(job,10,15)[0])
        self.assertEqual(a[10:25],b)
        hist=engine.summarize_paths(a)
        self.assertTrue(all(sum(values)==40 for values in hist))

    def test_holdout_is_causal_and_sessions_are_disjoint(self):
        dataset=[self.issue(i) for i in range(32)]
        dataset[15]['resolved']=dataset[17]['issue']
        with self.db:
            self.assertEqual(engine.ingest(self.db,dataset,self.now+40*86400),32)
            self.assertEqual(engine.ingest(self.db,dataset,self.now+40*86400),0)
            engine.plan(self.db,self.now+40*86400)
        rows=engine.cohorts(self.db,'stopped','h3')
        train,cal,test=engine.partitions(rows)
        self.assertLess(max(x['resolved'] for x in train),min(x['issue'] for x in cal))
        self.assertLess(max(x['resolved'] for x in cal),min(x['issue'] for x in test))
        self.assertEqual(len(set(r['session'] for r in train+cal+test)),len(train+cal+test))
        job=engine.select(self.db,engine.config(self.db),self.now+40*86400)
        self.assertEqual(job['kind'],'replay')
        engine.run_batch(self.db,job,engine.config(self.db),{},None,self.now+40*86400)
        result=json.loads(self.db.execute('SELECT result FROM jobs WHERE id=?',(job['id'],)).fetchone()[0])
        self.assertEqual(result['evidence'],'historical replay')
        self.assertEqual(result['candidates']['retention_residual']['windows'],len(test))
        self.assertIn('tree/gen-13',result['paired_archived'])
        self.assertEqual(result['decision'],'PROSPECTIVE_EVIDENCE_REQUIRED')

    def test_frozen_candidate_cannot_backfill_or_consume_unresolved_truth(self):
        with self.db:
            job=engine.enqueue(self.db,'replay','stopped','fixed',{'label':'h3'},80,1,self.now)
            result={'decision':'PROSPECTIVE_EVIDENCE_REQUIRED','horizon':'h3','rate_per_hour':.06,
                    'residual_f':0,'planning_half_width_f':3}
            self.db.execute("UPDATE jobs SET state='completed',finished=?,result=? WHERE id=?",
                            (self.now+.5,engine.encode(result),job))
        row=self.issue(1)
        pending={k:v for k,v in row.items() if k not in ('actual_f','resolved')}
        with self.db:
            self.assertEqual(engine.capture_prospective(self.db,[pending],row['target']),0)
            self.assertEqual(engine.capture_prospective(self.db,[pending],row['issue']+15),1)
            self.assertFalse(engine.prospective_reviews(self.db,row['issue']+20))
            engine.ingest(self.db,[row],row['resolved']+1)
        summary=engine.prospective_reviews(self.db,row['resolved']+1)
        self.assertEqual(summary[0]['metrics']['sessions'],1)
        self.assertEqual(summary[0]['status'],'COLLECTING_OR_BELOW_GATE')

    def test_busy_gpu_and_temperature_fail_closed(self):
        idle={'capability':'5.2','temperature_c':55,'utilization_pct':2,'other_compute':False,
              'free_mib':8000,'power_w':36,'power_limit_w':250}
        self.assertIsNone(hardware.admission({'gpu':idle},engine.DEFAULT,(60,85)))
        self.assertIn('thermal',hardware.admission({'gpu':{**idle,'temperature_c':72}},engine.DEFAULT,(60,85)))
        self.assertIn('compute',hardware.admission({'gpu':{**idle,'other_compute':True}},engine.DEFAULT,(60,85)))
        self.assertIn('graphics',hardware.admission({'gpu':{**idle,'utilization_pct':48}},engine.DEFAULT,(60,85)))

    def test_compute_admission_distinguishes_own_context(self):
        model='GeForce GTX TITAN X, 00000000:01:00.0, GPU-fixture, 5.2, 580.0, 55, 3, 450, 12288, 38, 250, 800'
        with patch.object(hardware.os,'getpid',return_value=77), \
                patch.object(hardware,'query',side_effect=[model,'GPU-fixture, 77']):
            self.assertFalse(hardware.snapshot()['gpu']['other_compute'])
        with patch.object(hardware.os,'getpid',return_value=77), \
                patch.object(hardware,'query',side_effect=[model,'GPU-fixture, 77\nGPU-fixture, 78']):
            self.assertTrue(hardware.snapshot()['gpu']['other_compute'])

    def test_cuda_context_and_buffers_survive_repeated_dispatch(self):
        cuda=hardware.CUDAPaths()
        rows=[[0.0]*hardware.INPUT_VALUES for _ in range(8)]
        gpu={'bus':'00000000:01:00.0'}

        def fake_driver(name,_,*args):
            if name=='cuDeviceGetName':
                args[0].value=b'GeForce GTX TITAN X'
            elif name in ('cuCtxCreate_v2','cuMemAlloc_v2'):
                args[0]._obj.value=1

        with patch.object(hardware.c,'CDLL'),patch.object(cuda,'call',side_effect=fake_driver) as calls:
            _,cold=cuda.paths(rows,gpu,32)
            _,warm=cuda.paths(rows[:4],gpu,32)
            self.assertFalse(cold['context_reused'])
            self.assertTrue(warm['context_reused'] and warm['buffers_reused'])
            self.assertEqual(warm['allocated_bytes'],8*hardware.BYTES_PER_PATH)
            cuda.close()
            self.assertEqual(cuda.capacity,0)
            names=[call.args[0] for call in calls.call_args_list]
            self.assertEqual(names.count('cuCtxCreate_v2'),1)
            self.assertEqual(names.count('cuMemAlloc_v2'),2)
            self.assertEqual(names.count('cuCtxDestroy_v2'),1)

    def test_bridge_validates_allowlisted_command_and_persists_ack(self):
        command={'id':'abc0'*8,'action':'priority','value':'level1'}
        request={'operation':bridge.OP,'rows':[],'pending':[],'commands':[command]}
        first=bridge.exchange(self.db,request,self.now)
        second=bridge.exchange(self.db,request,self.now+10)
        self.assertEqual(first['accepted'],[command['id']])
        self.assertEqual(second['snapshot']['settings']['priority'],'level1')
        self.assertEqual(len(second['snapshot']['events']),1)
        with self.assertRaises(ValueError):
            bridge.exchange(self.db,{**request,'command':'shell'},self.now)

    def test_pi_offline_keeps_prior_desktop_cache(self):
        with patch.object(sync,'ROOT',self.dir),patch.object(sync,'LEDGER',self.dir/'missing'),                 patch.object(sync,'pi_evidence',return_value={'telemetry':None}),                 patch.object(sync,'remote',side_effect=OSError('desktop offline')):
            sync.write_cache({'connected_at':self.now-20,'desktop':{'worker':{'state':'idle'}}})
            sync.once(self.now)
            result=sync.cache()
        self.assertEqual(result['desktop']['worker']['state'],'idle')
        self.assertEqual(result['connected_at'],self.now-20)
        self.assertEqual(result['transport_error'],'OSError')

    def test_route_privacy_and_control_requires_key_and_origin(self):
        app=Flask(__name__)
        app.register_blueprint(routes.bp)
        @app.get('/')
        def home():
            return '<div class="tabs"></div><section>Winter layout</section></body>'
        tail={'REMOTE_ADDR':str(IPv4Address(0x64400001))}
        outside={'REMOTE_ADDR':'192.0.2.30'}
        key=self.dir/'operator.key'
        key.write_text('aa'*32)
        with patch.object(routes,'enrolled_peer',return_value=True),patch.object(routes,'ADMIN_KEY',key),              patch.object(routes.sync,'ROOT',self.dir),app.test_client() as client:
            self.assertEqual(client.get('/api/research-lab',environ_overrides=outside).status_code,404)
            self.assertEqual(client.get('/api/research-lab',environ_overrides=tail).status_code,200)
            self.assertEqual(client.get('/api/research-lab',environ_overrides=tail,
                                        headers={'X-GHOST-Funnel-Authenticated':'1'}).status_code,404)
            self.assertNotIn(b'Research Lab',client.get('/',environ_overrides=outside).data)
            content=client.get('/',environ_overrides=tail).data
            self.assertIn(b'Research Lab',content)
            self.assertIn(b'<section>Winter layout</section>',content)
            form={'action':'mode','value':'MAXIMUM'}
            self.assertEqual(client.post('/api/research-lab/control',json=form,environ_overrides=tail).status_code,403)
            headers={'Origin':'http://localhost','X-GHOST-Research-Key':'aa'*32}
            self.assertEqual(client.post('/api/research-lab/control',json=form,headers=headers,
                                         environ_overrides=tail).status_code,202)
        with patch.object(routes,'enrolled_peer',return_value=False),app.test_client() as client:
            self.assertEqual(client.get('/api/research-lab',environ_overrides=tail).status_code,404)

    def test_admin_command_reaches_desktop_and_round_trips_ack(self):
        app=Flask(__name__)
        app.register_blueprint(routes.bp)
        secret=self.dir/'operator'
        secret.write_text('fe'*32)
        location={'REMOTE_ADDR':str(IPv4Address(0x64400001))}
        connection=lambda _,payload:bridge.exchange(self.db,payload,self.now)
        with patch.object(routes,'enrolled_peer',return_value=True),patch.object(routes,'ADMIN_KEY',secret), \
             patch.object(routes.sync,'ROOT',self.dir),patch.object(sync,'ROOT',self.dir), \
             patch.object(sync,'LEDGER',self.dir/'missing'),patch.object(sync,'pi_evidence',return_value={}), \
             patch.object(sync,'remote',side_effect=connection),app.test_client() as client:
            posted=client.post('/api/research-lab/control',
                json={'action':'mode','value':'STANDBY'},environ_overrides=location,
                headers={'Origin':'http://localhost','X-GHOST-Research-Key':'fe'*32})
            self.assertEqual(posted.status_code,202)
            sync.once(self.now)
            result=client.get('/api/research-lab',environ_overrides=location).json
        self.assertEqual(result['desktop']['settings']['mode'],'STANDBY')
        self.assertEqual(result['commands'][0]['ack'],self.now)
        self.assertEqual(result['commands'][0]['id'],posted.json['id'])



if __name__ == "__main__":
    unittest.main()
