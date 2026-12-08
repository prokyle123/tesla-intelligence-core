from contextlib import closing
import importlib
import importlib.machinery
import json
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask
import archive
import archive_models
import bridge
import engine
import gpu_lease
import gradient_shadow
import hardware
import pi_archive
import research_inference
import sync
import install
import thermal_fit

package=types.ModuleType('lab_fixture')
package.__path__=[str(Path(__file__).resolve().parent)]
package.__spec__=importlib.machinery.ModuleSpec('lab_fixture',None,is_package=True)
sys.modules[package.__name__]=package
routes=importlib.import_module('lab_fixture.routes')


class LabTests(unittest.TestCase):
    def test_coupled_modes_reconstruct_physical_states_on_irregular_inputs(self):
        import numpy as np
        import coupled_cuda
        from ghost_tesla_ai.thermal_twin import Network

        forcing=np.array([[25/3600,22,1.3],[60/3600,20,1.4],[300/3600,18,0],
                          [45/3600,15,1.2],[240/3600,16,0]])
        for family,bounds in coupled_cuda.BOUNDS.items():
            members=np.array([list(zip(*bounds))[0],list(zip(*bounds))[1]])
            modes=coupled_cuda.encode_modes(members,60.,family)
            self.assertLessEqual(modes[:,:,0].max()*forcing[:,0].max(),1.)
            actual=coupled_cuda.cpu_paths(modes,forcing)
            for i,params in enumerate(members):
                expected=Network((1.,*params[2::2]),tuple(params[3::2]),params[0],params[1],0.)
                state,_=expected.initial(60.,60.,0.)
                for j,(elapsed,ambient,power) in enumerate(forcing):
                    state=expected.propagate(state,elapsed,ambient,power)
                    self.assertAlmostEqual(state[0],actual[i,j],places=10)

    def test_coupled_bridge_admission_requires_enrolled_cohort_and_is_idempotent(self):
        import discovery

        dataset='a'*64
        request={'operation':bridge.OP,'rows':[],'pending':[],'commands':[],'discovery_rc':dataset}
        with self.assertRaisesRegex(ValueError,'previously enrolled'):
            bridge.exchange(self.db,request,self.now)
        visits=[{'issue':day*86400.,'rows':[[day*86400.,50.,30.,1.4],[day*86400.+21600,49.,31.,1.4]]}
                for day in range(1,24)]
        with self.db:
            self.db.execute('INSERT INTO discovery_datasets VALUES(?,?)',(dataset,json.dumps({'visits':visits})))
        for _ in range(2):
            status=bridge.exchange(self.db,request,self.now)['snapshot']['discovery']
            self.assertIn(dataset,status['coupled_rc_datasets'])
        jobs=self.db.execute('SELECT * FROM jobs ORDER BY id').fetchall()
        self.assertEqual(sorted(json.loads(row['config'])['family'] for row in jobs),['rc2','rc3'])
        self.assertTrue(all(engine.needs_gpu(row) and row['total']==discovery.ITERATIONS+1 for row in jobs))

    def test_prospective_weather_pairs_preserve_issue_and_score_only_matched_outcomes(self):
        now=1800000000
        weather={'status':'ready','fetched_at':now-60,
                 'inputs_f':[[now+i*3600,30+i] for i in range(7)]}
        telemetry={'source':'tessie_api','battery_temp_c':10,'outside_temp_c':0,'charge_input_kw':1.2}
        model=('receipt',now-1,thermal_fit.proposal(900,True))
        with closing(sqlite3.connect(':memory:')) as lab, closing(sqlite3.connect(':memory:')) as truth:
            lab.executescript(gradient_shadow.SCHEMA)
            truth.execute("""CREATE TABLE thermal_issues(
                id TEXT,session TEXT,issued_at REAL,window_end REAL,telemetry TEXT,predictions TEXT,
                weather TEXT,status TEXT,scenario TEXT,label TEXT,actual_f REAL,resolved_at REAL)""")
            for key,forecast in (('valid',weather),('future',{**weather,'fetched_at':now+1}),
                                 ('excluded',weather)):
                truth.execute('INSERT INTO thermal_issues VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (key,key,now,now+21600,json.dumps(telemetry),'{"served":["model",42]}',
                     json.dumps(forecast),'PENDING','charging_passive','h6',None,None))
            gradient_shadow.freeze(lab,truth,model,now)
            original=lab.execute('SELECT * FROM gradient_shadow_weather ORDER BY issue_id').fetchall()
            self.assertEqual([row[0] for row in original],['excluded','valid'])
            truth.execute('UPDATE thermal_issues SET weather=? WHERE id=?',('{}','valid'))
            gradient_shadow.freeze(lab,truth,model,now+60)
            self.assertEqual(lab.execute('SELECT * FROM gradient_shadow_weather ORDER BY issue_id').fetchall(),original)
            truth.execute("UPDATE thermal_issues SET status='SCORED',actual_f=39,resolved_at=? WHERE id='valid'",
                          (now+21660,))
            truth.execute("UPDATE thermal_issues SET status='EXCLUDED',resolved_at=? WHERE id='excluded'",
                          (now+21660,))
            gradient_shadow.score(lab,truth,now+22000)
            summary=gradient_shadow.summary(lab,model,now+22000)
            self.assertEqual(summary['excluded_windows'],1)
            self.assertEqual(summary['weather_forcing']['frozen_sessions'],2)
            self.assertEqual(summary['weather_forcing']['matched_sessions'],1)
            self.assertEqual(summary['temperature_regimes']['at_or_below_freezing']['matched_sessions'],1)
            self.assertAlmostEqual(summary['weather_forcing']['weather_mae_f'],abs(39-original[1][1]))

    def test_cpu_pressure_gate_requires_recovery_headroom(self):
        gate=hardware.ResearchCPU()
        self.assertIsNone(gate.reason({'cpu_some_psi_pct':.5}))
        self.assertIsNotNone(gate.reason({'cpu_some_psi_pct':20.}))
        self.assertIsNotNone(gate.reason({'cpu_some_psi_pct':11.}))
        self.assertIsNotNone(gate.reason({}))
        self.assertIsNone(gate.reason({'cpu_some_psi_pct':10.}))

    def test_research_memory_admission_recovers_with_hysteresis(self):
        guard=hardware.ResearchMemory()
        self.assertIsNone(guard.reason({'memory_available_mib':2100}))
        self.assertTrue(guard.reason({'memory_available_mib':980}))
        self.assertTrue(guard.reason({'memory_available_mib':1350}))
        self.assertIsNone(guard.reason({'memory_available_mib':1600}))
        self.assertTrue(guard.reason({'memory_available_mib':2100,'memory_full_psi_pct':2.5}))
        self.assertTrue(guard.reason({'memory_available_mib':2100,'memory_full_psi_pct':.6}))
        self.assertTrue(guard.reason({'memory_available_mib':2100,'swap_io_mib_per_second':37}))
        self.assertIsNone(guard.reason({'memory_available_mib':2100,'swap_io_mib_per_second':2}))
        self.assertIn('unavailable',guard.reason({}))
        self.assertTrue(guard.reason({'memory_available_mib':1100}))
        self.assertIsNone(guard.reason({'memory_available_mib':2100}))

    def test_inflight_safety_uses_headroom_and_contention_not_own_utilization(self):
        cooling=hardware.ResearchCooling()
        memory=hardware.ResearchMemory()
        resources={'memory_available_mib':6000, 'gpu':{
            'temperature_c':60,'other_compute':False,'utilization_pct':100,
            'power_w':160,'power_limit_w':250}}
        self.assertIsNone(hardware.inflight_reason(resources,engine.DEFAULT,cooling,memory))
        for override, expected in (({'other_compute':True},'compute'),
                                   ({'power_w':245},'power'),
                                   ({'temperature_c':68},'cooling')):
            sample={**resources,'gpu':{**resources['gpu'],**override}}
            self.assertIn(expected,hardware.inflight_reason(sample,engine.DEFAULT,cooling,memory))
        self.assertIsNone(hardware.inflight_reason(resources,engine.DEFAULT,cooling,memory))

    def test_admission_probes_do_not_compress_telemetry_history(self):
        for sec in (0.,.05,.1,9.99,10.,10.1,20.):
            engine.record_state(self.db,self.now+sec,self.now,'active','fixture',{},sample=True)
        stamps=[row[0] for row in self.db.execute('SELECT at FROM telemetry ORDER BY at')]
        self.assertEqual(stamps,[self.now,self.now+10,self.now+20])

    def test_gpu_work_accounting_excludes_uncommitted_and_unsampled_work(self):
        rows=[('recent',0,7,self.now-30,.24,'{"execution":{"kernel_seconds":0.01}}'),
              ('old',0,7,self.now-4000,.4,'{"execution":{"kernel_seconds":0.02}}'),
              ('cpu',0,7,self.now-45,1.,'{"execution":{"kernel_seconds":0}}')]
        self.db.executemany('INSERT INTO batches VALUES(?,?,?,?,?,?)',rows)
        report=engine.gpu_work_accounting(self.db,self.now)
        self.assertEqual(report['1800']['cuda_checkpoints'],1)
        self.assertEqual(report['1800']['distinct_jobs'],1)
        self.assertEqual(report['1800']['minutes_with_checkpoint_starts'],1)
        self.assertEqual(report['3600']['cuda_checkpoints'],1)
        self.assertAlmostEqual(report['86400']['kernel_seconds'],.03)
        self.assertAlmostEqual(report['86400']['checkpoint_wall_seconds'],.64)

    def test_gpu_pacing_respects_policy_and_path_budget(self):
        self.assertAlmostEqual(engine.gpu_batch_pause('ECO',.2),.3)
        self.assertAlmostEqual(engine.gpu_batch_pause('CONTINUOUS',.2),.2*(1/.85-1))
        self.assertEqual(engine.gpu_batch_pause('MAXIMUM',.2),.03)
        self.assertEqual(engine.worker_delay(True,False,.1),2)
        self.assertEqual(engine.worker_delay(True,True,.09),.09)
        self.assertEqual(engine.thermal_candidates(8192,34),120)

    def test_clock_migration_reuses_checkpoint_without_retraining(self):
        import discovery
        cfg={'family':'single','ensemble':384,'block':96,'policy':discovery.POLICY,'execution':'fused-v1'}
        old=engine.enqueue(self.db,'discovery','level1','fixture',cfg,138,discovery.ITERATIONS+1,self.now)
        self.db.execute("UPDATE jobs SET state='completed' WHERE id=?",(old,))
        self.db.execute('INSERT INTO batches VALUES(?,?,?,?,?,?)',
                        (old,discovery.ITERATIONS-1,1,self.now,0.01,'{}'))
        engine.plan_discovery_replay(self.db,'fixture',cfg,138,self.now)
        engine.plan_discovery_replay(self.db,'fixture',cfg,138,self.now)
        result=self.db.execute("SELECT total,config FROM jobs WHERE id<>?",(old,)).fetchall()
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['total'],1)
        self.assertEqual(json.loads(result[0]['config'])['training_job'],old)
        schedule=discovery.nominal_forcing([1000.,50.,30.,1.3])['rows']
        self.assertEqual(schedule[12],[4600.,50.,30.,1.3])
        self.assertEqual(schedule[-1],[22600.,50.,30.,1.3])

    def test_charge_interruption_grid_agrees_with_closed_form(self):
        item={'scope':'level1','label':'h6','rows':[[1,21601,55.,25.,1.2,46.]]}
        count=archive.interruption_count(item)
        cases=archive.interruption_inputs(item,0,count)
        result=archive.combine_sensitivity([archive.interruption_summary(
            item,engine.reference_paths(cases),0)])
        self.assertIsNotNone(archive.check_interruption(item,result))
        self.assertLess(result['stop_after_0m']['mean_delta_f'],
                        result['stop_after_300m']['mean_delta_f'])
        result['stop_after_0m']['mean_delta_f']+=.01
        self.assertIsNone(archive.check_interruption(item,result))

    def test_cpu_selection_skips_gpu_only_and_preserves_queue_priority(self):
        with self.db:
            gpu_job=engine.enqueue(self.db,'simulation','parked','demo',{},200,8,self.now)
            fused=engine.enqueue(self.db,'discovery','level1','demo',
                {'family':'single','execution':'fused-v1'},110,6,self.now)
            gradient=engine.enqueue(self.db,'discovery','level1','demo',
                {'family':'gradient'},100,6,self.now)
        self.assertEqual(engine.select(self.db,engine.DEFAULT,self.now)['id'],gpu_job)
        self.assertEqual(engine.select(self.db,engine.DEFAULT,self.now,cpu_only=True)['id'],fused)
        self.db.execute('UPDATE jobs SET done=5 WHERE id=?',(fused,))
        self.assertEqual(engine.select(self.db,engine.DEFAULT,self.now,cpu_only=True)['id'],gradient)
        self.db.execute('UPDATE jobs SET retry_at=? WHERE id=?',(self.now+60,gradient))
        self.assertIsNone(engine.select(self.db,engine.DEFAULT,self.now,cpu_only=True))

    def test_desktop_package_release_requires_a_valid_manifest_version(self):
        with tempfile.TemporaryDirectory() as root:
            manifest=Path(root)/'VERSION'
            with self.assertRaises(RuntimeError):
                install.package_release(manifest)
            manifest.write_text('2026.12.02.24\n',encoding='ascii')
            self.assertEqual(install.package_release(manifest),'2026.12.02.24')
            manifest.write_text('2026.12.02.24\nobsolete',encoding='ascii')
            with self.assertRaises(RuntimeError):
                install.package_release(manifest)

    def test_hybrid_discovery_admits_cuda_only_at_replay_checkpoint(self):
        study={'kind':'discovery','config':'{"execution":"fused-v1"}','done':0,'total':6}
        self.assertFalse(engine.needs_gpu(study))
        self.assertTrue(engine.needs_gpu(dict(study,done=5)))
        self.assertTrue(engine.needs_gpu(dict(study,config='{}')))
        self.assertFalse(engine.needs_gpu(dict(study,kind='replay')))

    def test_gradient_replay_uses_cpu_and_matches_step_reference(self):
        import numpy as np
        import discovery
        import particle

        for offset in (0,5):
            study={'kind':'discovery','config':'{"family":"gradient"}','done':offset,'total':6}
            self.assertFalse(engine.needs_gpu(study))
        params=np.array([[.008,0.,-.7],[.30,4.,.7],[.19,1.,0.]])
        visit={'rows':[[0,39.,20.,1.],[300,40.,14.,0.],[480,41.,33.,2.]]}

        def reference_step(*args):
            temps,weights=particle.cpu_step(*args)
            stats={'kernel_seconds':0.,'allocated_bytes':0}
            return temps,weights,stats

        for frozen in (False,True):
            old=discovery.forward(visit,params,'gradient',reference_step,block=2,
                                  timing=discovery.new_timing(reference_step),frozen=frozen)
            new=discovery.forward(visit,params,'gradient',frozen=frozen)
            np.testing.assert_allclose(new,old,rtol=0,atol=particle.CUDA_TOLERANCE)

    def test_worker_checks_distinguish_failures_stale_and_unmeasured_gaps(self):
        now=1800000000
        with sqlite3.connect(':memory:') as db:
            db.executescript(sync.SCHEMA)
            sync.retain_worker_check(db,None,now)
            sync.retain_worker_check(db,{'worker':{'at':now-200}},now+20)
            sync.retain_worker_check(db,{'worker':{'at':now+30}},now+35)
            later=now+1800
            checks=sync.retain_worker_check(db,{'worker':{'at':later}},later)
            self.assertEqual(checks,[[now,1,1,1],[later,1,0,0]])
            expired=later+8*86400
            self.assertEqual(sync.retain_worker_check(db,None,expired),[[expired,0,1,0]])

    def test_gpu_history_keeps_actual_latest_sample_and_retains_gaps(self):
        now=1800001200
        with sqlite3.connect(':memory:') as db:
            db.executescript(sync.SCHEMA)
            samples=[{'at':now-750,'gpu':{'utilization_pct':90}},
                     {'at':now-740,'gpu':{'utilization_pct':30}},
                     {'at':now-10,'gpu':{'utilization_pct':0,'used_mib':9}},
                     {'at':now+600,'gpu':{'utilization_pct':100}},
                     {'at':now-650000,'gpu':{'utilization_pct':1}}]
            observed=sync.retain_gpu_history(db,{'hardware':samples},now)
            self.assertEqual([(row[0],row[1]) for row in observed],
                             [(now-740,30),(now-10,0)])
            self.assertEqual(sync.retain_gpu_history(db,{'hardware':samples[:1]},now),observed)
            self.assertEqual(sync.retain_gpu_history(db,{},now+8*86400),[])

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.dir=Path(self.directory.name)
        self.db=engine.connect(self.dir/'lab.sqlite')
        self.addCleanup(self.db.close)
        self.now=1_800_000_000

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

    def test_cancelled_job_retains_prior_checkpoint_and_cannot_be_resurrected(self):
        cfg={'seed':5,'inertia_rate':[]}
        with self.db:
            job=engine.enqueue(self.db,'simulation','stopped','dataset',cfg,10,4,self.now)
        settings=engine.config(self.db)
        gpu={'gpu':{'power_w':30}}
        def backend(rows,*_):
            return engine.reference_paths(rows),{'backend':'CUDA','kernel_seconds':.001}
        first=engine.select(self.db,settings,self.now)
        self.assertGreater(engine.run_batch(self.db,first,settings,gpu,backend,self.now,batch_limit=2),0)
        claimed=engine.select(self.db,settings,self.now)
        def cancel_while_executing(rows,*args):
            engine.cancel_job(self.db,job,self.now+1)
            return backend(rows,*args)
        self.assertEqual(engine.run_batch(self.db,claimed,settings,gpu,cancel_while_executing,self.now+1,batch_limit=2),0)
        self.assertEqual(engine.run_batch(self.db,claimed,settings,gpu,backend,self.now+2,batch_limit=2),0)
        engine.recover(self.db,self.now+2)
        with self.db:
            engine.enqueue(self.db,'simulation','stopped','dataset',cfg,10,4,self.now+2)
        self.assertIsNone(engine.select(self.db,settings,self.now+2))
        self.assertEqual(engine.cancel_job(self.db,job,self.now+2),
                         {'state':'cancelled','done':2,'total':4})
        self.assertEqual(self.db.execute('SELECT count(*) FROM batches WHERE job=?',(job,)).fetchone()[0],1)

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

    def test_nominal_horizon_ignores_report_delay_during_research(self):
        rows=[[self.now-archive.DAY*(30-i),self.now-archive.DAY*(30-i)+3600,
               54+i%5,30+i%20,1.3,52+i%6] for i in range(24)]
        early={'scope':'level1','label':'h1','rows':rows}
        late={**early,'rows':[[r[0],r[1]+240,*r[2:]] for r in rows]}
        self.assertEqual(archive.replay(early),archive.replay(late))
        self.assertEqual(archive_models.replay(early),archive_models.replay(late))
        candidate=thermal_fit.proposal(14,True)
        self.assertEqual(thermal_fit.cpu_prediction(rows[0],candidate,'h1'),
                         thermal_fit.cpu_prediction(late['rows'][0],candidate,'h1'))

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
            job=response['jobs'][0]
            archived=job['result']['effects']['ambient_cold']['mean_delta_f']
            job['result']['effects']['ambient_cold']['mean_delta_f']=archived+0.01
            self.assertEqual(pi_archive.ingest_results(local,response,self.now+2),0)
            job['result']['effects']['ambient_cold']['mean_delta_f']=archived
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
              'free_mib':8000,'total_mib':12288,'power_w':36,'power_limit_w':250}
        self.assertIsNone(hardware.admission({'gpu':idle},engine.DEFAULT,(60,85)))
        self.assertIn('thermal',hardware.admission({'gpu':{**idle,'temperature_c':72}},engine.DEFAULT,(60,85)))
        self.assertIn('compute',hardware.admission({'gpu':{**idle,'other_compute':True}},engine.DEFAULT,(60,85)))
        self.assertIn('graphics',hardware.admission({'gpu':{**idle,'utilization_pct':48}},engine.DEFAULT,(60,85)))

    def test_watchdog_pulse_uses_service_manager_datagram(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            address = str(self.dir/'watchdog.sock')
            receiver.bind(address)
            receiver.settimeout(.5)
            with patch.dict(engine.os.environ, {'NOTIFY_SOCKET':address}):
                engine.notify_watchdog()
            self.assertEqual(receiver.recv(64), b'WATCHDOG=1')

    def test_inference_lease_waits_for_research_slot_and_expires(self):
        import threading
        import time
        path=self.dir/'lab.sqlite3'
        token='a'*32
        request={'operation':gpu_lease.OP,'token':token,'action':'begin'}
        entered=threading.Event()
        release=threading.Event()
        def hold_slot():
            with gpu_lease.slot(path):
                entered.set()
                release.wait(2)
        with closing(engine.connect(path)) as conn:
            worker=threading.Thread(target=hold_slot)
            worker.start()
            self.assertTrue(entered.wait(1))
            timer=threading.Timer(.15,release.set)
            timer.start()
            try:
                response=gpu_lease.exchange(conn,path,request)
                self.assertTrue(response['ready'])
                self.assertGreaterEqual(response['checkpoint_wait_seconds'],.1)
                self.assertTrue(gpu_lease.active(conn,time.time()))
                self.assertFalse(gpu_lease.active(conn,time.time()+gpu_lease.MAX_SECONDS))
                self.assertTrue(gpu_lease.exchange(conn,path,{**request,'action':'end'})['ready'])
                self.assertFalse(gpu_lease.active(conn,time.time()))
            finally:
                release.set()
                worker.join()
                timer.join()

    def test_inference_client_uses_short_idle_expiry_and_releases_after_error(self):
        reply={'research_waiting':True,'checkpoint_wait_seconds':.25}
        with patch.object(research_inference,'enrolled',return_value=True), \
                patch.object(research_inference,'exchange',return_value=reply) as remote:
            with self.assertRaisesRegex(RuntimeError,'fixture'):
                with research_inference.lease() as (options, wait):
                    self.assertEqual(options,{'keep_alive':'90s'})
                    self.assertEqual(wait,.25)
                    raise RuntimeError('fixture')
        begin,end=[call.args for call in remote.call_args_list]
        self.assertEqual((begin[0],end[0]),('begin','end'))
        self.assertEqual(begin[1],end[1])

    def test_thermal_search_checkpoints_and_holdout_cannot_select(self):
        rows=[[self.now-(31-i)*archive.DAY,self.now-(31-i)*archive.DAY+3617,
               59+i%5,22+i%8,1.25,51+i%6] for i in range(28)]
        item={'scope':'level1','label':'h1','rows':rows}
        engine.ingest_archive(self.db,[item],self.now)
        engine.plan_thermal_fits(self.db,self.now)
        engine.plan_thermal_fits(self.db,self.now)
        job=engine.select(self.db,engine.DEFAULT,self.now)
        self.assertEqual(job['kind'],'thermal_fit')
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
        def reference_fixture(inputs, *_):
            return engine.reference_paths(inputs),{'backend':'CUDA','kernel_seconds':.01}
        engine.run_batch(self.db,job,engine.DEFAULT,{'gpu':{}},reference_fixture,self.now,batch_limit=28)
        engine.recover(self.db,self.now+1)
        resumed=engine.select(self.db,engine.DEFAULT,self.now+1)
        self.assertEqual(resumed['done'],1)
        batch=json.loads(self.db.execute('SELECT data FROM batches').fetchone()[0])
        self.assertAlmostEqual(batch['best']['single'][0],
                               thermal_fit.report(item,{'single':0})['metrics']['single']['train_mae_f'])
        finalists={'single':0,'dual':400,'gradient':800}
        original=thermal_fit.report(item,finalists)
        for row in thermal_fit.partitions(item)[-1]:
            row[-1]+=3
        changed=thermal_fit.report(item,finalists)
        self.assertEqual(original['selected_on_calibration'],changed['selected_on_calibration'])
        self.assertNotEqual(original['metrics']['dual']['evaluation_mae_f'],
                            changed['metrics']['dual']['evaluation_mae_f'])

    def test_compact_thermal_endpoints_preserve_all_family_scores(self):
        rows=[[self.now-(31-i)*archive.DAY,self.now-(31-i)*archive.DAY+21600,
               62+i%3,32,1.25,56+i%4] for i in range(28)]
        item={'scope':'level1','label':'h6','rows':rows}
        evidence={'backend':'CUDA','kernel_seconds':.01}
        def full(inputs,*_):
            return engine.reference_paths(inputs),evidence
        def compact(inputs,*_):
            expanded=[[t,decay,*([ambient]*48),*([power]*48)]
                      for t,decay,ambient,power,_ in inputs]
            paths=engine.reference_paths(expanded)
            return [[path[row[-1]-1]] for path,row in zip(paths,inputs)],evidence
        expected=[thermal_fit.batch(item,index,index+2,{},128,full,engine.reference_paths)
                  for index in (0,400,800)]
        full.endpoints=compact
        actual=[thermal_fit.batch(item,index,index+2,{},128,full,engine.reference_paths)
                for index in (0,400,800)]
        self.assertEqual(actual,expected)

    def test_fit_receipt_requires_matching_pi_reproduction(self):
        rows=[[self.now-(31-i)*archive.DAY,self.now-(31-i)*archive.DAY+3600,
               62,32,1.25,56+i%4] for i in range(28)]
        item={'scope':'level1','label':'h1','rows':rows}
        dataset=archive.digest(item)
        result=thermal_fit.report(item,{'single':0,'dual':400,'gradient':800})
        result['execution']={'backend':'CUDA','device':'GeForce GTX TITAN X','kernel_seconds':.01,
                             'max_cpu_disagreement_f':0.}
        job={'id':archive.digest([thermal_fit.POLICY,dataset]),'dataset':dataset,'state':'completed',
             'done':thermal_fit.CANDIDATES,'kind':'thermal_fit','backend':'CUDA','result':result}
        snapshot={'thermal_searches':[job]}
        with closing(pi_archive.connect(self.dir)) as conn, conn:
            conn.execute('INSERT INTO archive_replays VALUES(?,?,?,?,?,?,?,?)',
                         (dataset,'level1','h1',archive.encode(item),rows[-1][1],self.now,self.now,'{}'))
            score=result['metrics']['dual']['evaluation_mae_f']
            result['metrics']['dual']['evaluation_mae_f']=score+.01
            self.assertEqual(pi_archive.ingest_thermal_fits(conn,snapshot,self.now),0)
            result['metrics']['dual']['evaluation_mae_f']=score
            self.assertEqual(pi_archive.ingest_thermal_fits(conn,snapshot,self.now),1)
            self.assertEqual(pi_archive.ingest_thermal_fits(conn,snapshot,self.now),0)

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

    def test_ssh_disconnect_is_distinct_from_worker_protocol_rejection(self):
        process=MagicMock()
        process.stdout.read.return_value=b''
        with patch.object(sync.subprocess,'Popen') as spawn:
            spawn.return_value.__enter__.return_value=process
            process.wait.return_value=255
            with self.assertRaises(sync.DesktopTransportError):
                sync.remote('enrolled-worker',{'operation':sync.OP})
            process.wait.return_value=1
            with self.assertRaises(ValueError):
                sync.remote('enrolled-worker',{'operation':sync.OP})

    def test_pi_offline_keeps_prior_desktop_cache(self):
        with patch.object(sync,'ROOT',self.dir),patch.object(sync,'LEDGER',self.dir/'missing'),                 patch.object(sync,'pi_evidence',return_value={'telemetry':None}),                 patch.object(sync,'remote',side_effect=OSError('desktop offline')):
            sync.write_cache({'connected_at':self.now-20,'desktop':{'worker':{'state':'idle'}}})
            sync.once(self.now)
            result=sync.cache()
        self.assertEqual(result['desktop']['worker']['state'],'idle')
        self.assertEqual(result['connected_at'],self.now-20)
        self.assertEqual(result['transport_error'],'OSError')

    def test_manifest_transfer_resumes_at_first_unacknowledged_hash(self):
        rows=[[self.now-archive.DAY*(25-i),self.now-archive.DAY*(25-i)+3600,52,30,1.3,51]
              for i in range(20)]
        manifests=[{'scope':'level1','label':label,
                    'rows':[[row[0],row[1]+delay,*row[2:]] for row in rows]}
                   for label,delay in (('h1',0),('h3',7200))]
        sent=[]
        def desktop(_, request):
            sent.extend(archive.digest(item) for item in request['archive'])
            response=bridge.exchange(self.db,request,self.now)
            if len(sent)==1:
                raise OSError('connection lost after commit')
            return response
        with patch.object(sync,'ROOT',self.dir), patch.object(sync,'LEDGER',self.dir/'missing'), \
                patch.object(sync,'pi_evidence',return_value={}), patch.object(sync,'remote',side_effect=desktop), \
                patch.object(pi_archive,'manifests',return_value=manifests):
            sync.write_cache({'desktop':{'archive_protocol':1,'archive_ids':[]}})
            for offset in (0,30,60):
                sync.once(self.now+offset)
        first,second=map(archive.digest,manifests)
        self.assertEqual(sent,[first,first,second])
        self.assertEqual(self.db.execute('SELECT count(*) FROM archive_datasets').fetchone()[0],2)

    def test_route_privacy_and_control_requires_key_and_origin(self):
        app=Flask(__name__)
        app.register_blueprint(routes.bp)
        @app.get('/')
        def home():
            return '<div class="tabs"></div><section>Winter layout</section></body>'
        tail={'REMOTE_ADDR':str(routes.NETWORKS[0].network_address + 5)}
        outside={'REMOTE_ADDR':'192.168.2.30'}
        lan={'REMOTE_ADDR':'192.168.1.30'}
        key=self.dir/'operator.key'
        key.write_text('aa'*32)
        with patch.object(routes,'enrolled_peer',return_value=True),patch.object(routes,'ADMIN_KEY',key),              patch.object(routes.sync,'ROOT',self.dir),app.test_client() as client:
            self.assertEqual(client.get('/api/research-lab',environ_overrides=outside).status_code,404)
            self.assertEqual(client.get('/api/research-lab',environ_overrides=tail).status_code,200)
            self.assertEqual(client.get('/api/research-lab',environ_overrides=lan).status_code,200)
            self.assertEqual(client.get('/research-lab/assets/live.js',environ_overrides=lan,
                                      headers={'X-Forwarded-For':'192.168.1.9'}).status_code,404)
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
        location={'REMOTE_ADDR':str(routes.NETWORKS[0].network_address + 99)}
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

    def test_installer_database_backup_includes_uncheckpointed_wal(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)/'state'
            destination=Path(folder)/'backup'
            state.mkdir()
            destination.mkdir()
            path=state/'research.sqlite3'
            with closing(sqlite3.connect(path)) as writer:
                writer.execute('PRAGMA journal_mode=WAL')
                writer.execute('PRAGMA wal_autocheckpoint=0')
                writer.execute('CREATE TABLE evidence(value TEXT)')
                writer.execute("INSERT INTO evidence VALUES('retained result')")
                writer.commit()
                self.assertGreater(path.with_name(path.name+'-wal').stat().st_size,0)
                install.backup_databases(state,destination)
                with closing(sqlite3.connect(destination/(path.name+'.consistent'))) as restored:
                    self.assertEqual(restored.execute('SELECT value FROM evidence').fetchone(),
                                     ('retained result',))

    def test_install_integration_is_idempotent(self):
        original=b'def example():\n    return 0\n'
        patched=install.append_once(original,'test marker','def example():\n','    # test marker\n')
        self.assertEqual(patched,install.append_once(patched,'test marker','def example():\n','    # test marker\n'))
        self.assertIn('StateDirectory=ghost-research-lab',install.DESK_UNIT)
        self.assertIn('OnUnitInactiveSec=25s',(install.SOURCE/'systemd-pi'/install.TIMER).read_text())


if __name__=='__main__':
    unittest.main()
