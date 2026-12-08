from contextlib import closing
from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

import bridge
import discovery
import engine
import gpu_lease
import hardware
import particle
import particle_cuda
import particle_jobs


def manifest():
    visits=[]
    for i in range(24):
        start=1_800_000_000+86400*i
        observations=[[start+offset, 50.-i/3-offset/2000, 27.+i/3, 1.1,'tessie_api']
                      for offset in (0,290,500,790,1000,1275,1553,1807)]
        targets={str(hour):[observations[-1][0]+3600*hour+83,45.-i/5,'tessie_api'] for hour in (1,3,6)}
        visits.append({'observations':observations,'targets':targets})
    return {'scope':'level1','hours':6,'visits':visits,'previous_end':0}


class ParticleTests(unittest.TestCase):
    def test_cooling_requires_hysteresis_and_fresh_reading(self):
        controller=hardware.ResearchCooling()
        for temperature,blocked in [(67,False),(68,True),(67,True),(64,False),
                                    (None,True),(65,True),(63,False)]:
            self.assertEqual(controller.blocked({'gpu':{'temperature_c':temperature}},68),blocked)

    def test_budget_reserves_headroom(self):
        high={'gpu':{'free_mib':11000,'total_mib':12288}}
        low={'gpu':{'free_mib':1900,'total_mib':12288}}
        self.assertEqual(hardware.particle_budget_mib(high,128),128)
        self.assertEqual(hardware.particle_budget_mib(low,128),56)
        self.assertEqual(hardware.particle_budget_mib({},128),0)

    def test_joint_noise_studies_run_without_new_holdout_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(engine.connect(Path(tmp)/'lab.sqlite3')) as db, db:
                item=manifest()
                item['previous_end']=item['visits'][15]['targets']['6'][0]
                particle_jobs.ingest(db,[item],time.time())
                particle_jobs.plan(db,time.time())
                particle_jobs.plan(db,time.time())
                jobs=db.execute("SELECT total FROM jobs WHERE json_extract(config,'$.design')='joint-noise-v1'").fetchall()
                self.assertEqual([row['total'] for row in jobs],[6,6])

    def test_followup_requires_paired_improvement(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(engine.connect(Path(tmp)/'lab.sqlite3')) as db, db:
                item=manifest()
                particle_jobs.ingest(db,[item],time.time())
                particle_jobs.plan(db,time.time())
                jobs=db.execute("SELECT id,config,dataset FROM jobs WHERE json_extract(config,'$.population')=65536").fetchall()
                for row in jobs:
                    cfg=json.loads(row['config'])
                    mae={1.25:4,.8:3,1.8:5}[cfg['measurement_f']]
                    data={'scores':{'6':{'particle':{'mae_f':mae}}},'endpoints':{'6':[[1,50,4]]}}
                    db.execute("UPDATE jobs SET state='completed',result=? WHERE id=?",(json.dumps(data),row['id']))
                cfg=particle_jobs.joint_noise_followup(db,jobs[0]['dataset'],'6')
                self.assertEqual((cfg['population'],cfg['measurement_f']),(262144,.8))

    def test_analytic_trajectory_matches_step_reference_in_both_forcing_modes(self):
        rows=[[0,54.,25.,1.2],[240,53.,27.,.5],[480,52.,29.,0.]]
        for model, members in [('single',[[.12,.2],[.015,1.]]),
                               ('dual',[[.12,.2,.4,.2],[.015,1.,1.5,.6]])]:
            for frozen in (False,True):
                parameters,forcing,initial=discovery.trajectory_inputs(
                    {'rows':rows},np.asarray(members),model,frozen)
                expected=[]
                slow=np.full(len(members),initial)
                fast=slow.copy()
                for dt,ambient,power in forcing:
                    for target,rate in ([(slow,parameters[:,0]),(fast,parameters[:,2])]
                                        if model=='dual' else [(slow,parameters[:,0])]):
                        target[:]=particle.cpu_step(np.column_stack((target,rate,parameters[:,1])),
                                                    np.zeros(len(target)),dt,ambient,power,0.,0.)[0]
                    weight=parameters[:,3]
                    expected.append(slow*(1-weight)+fast*weight)
                np.testing.assert_allclose(discovery.analytic_trajectory(parameters,forcing,initial,model),
                                           np.array(expected).T,rtol=0,atol=1e-10)

    def test_day_calibration_requires_enough_scores_for_finite_90_percent_radius(self):
        self.assertIsNone(discovery.conformal_radius(list(range(8))))
        self.assertEqual(discovery.conformal_radius(list(range(9))),8)

    def test_parked_calibration_requires_disjoint_complete_days(self):
        item=manifest()
        item['visits']=item['visits'][:18]
        cfg={'design':particle_jobs.PARKED_CALIBRATION}
        fit,later=particle_jobs.study_visits(item,cfg)
        self.assertEqual((len(fit),len(later)),(6,12))
        self.assertLess(fit[-1]['targets']['1'][0],later[0]['observations'][0][0])
        item['visits']=item['visits'][:17]
        self.assertEqual(particle_jobs.study_visits(item,cfg),([],[]))

    def test_exact_propagation_and_likelihood(self):
        states=np.array([[60.,.15,3.],[22.,.30,0.]])
        noise=np.array([.25,-.25])
        temp,like=particle.cpu_step(states,noise,.25,32.,1.5,54.,.64)
        expected=[32+(60-32)*math.exp(-.15*.25)+4.5/.15*(-math.expm1(-.15*.25))+.25,
                  32+(22-32)*math.exp(-.30*.25)-.25]
        np.testing.assert_allclose(temp,expected,atol=1e-12)
        np.testing.assert_allclose(like,-.32*(temp-54)**2,atol=1e-12)

    def test_log_weights_ess_and_systematic_resampling(self):
        weights,mass=particle.normalize(np.array([-9000.,-9000.,-10000.]))
        np.testing.assert_array_equal(weights,[.5,.5,0])
        self.assertAlmostEqual(mass,-9000+math.log(2))
        self.assertAlmostEqual(1/np.dot(weights,weights),2)
        counts=np.bincount(particle.systematic(np.array([0.,.1,.2,.7]),10,.3),minlength=4)
        np.testing.assert_array_equal(counts,[0,1,2,7])

    def test_targets_and_visualization_cannot_change_forecast(self):
        item=manifest()
        cfg=next(particle.configurations())
        visit=deepcopy(item['visits'][0])
        first,diagnostics,_,viz=particle.simulate(visit,'level1',6,cfg,visualize=True)
        for target in visit['targets'].values():
            target[1]=110
        later,again,_,_=particle.simulate(visit,'level1',6,cfg)
        self.assertEqual(first,later)
        self.assertEqual(diagnostics,again)
        self.assertEqual(len(viz['observations']),8)
        self.assertEqual(len(viz['paths']),1024)
        for frame in viz['frames'].values():
            self.assertAlmostEqual(sum(frame['density']['mass']),1)
        for forecast in first.values():
            self.assertEqual(forecast['q'],sorted(forecast['q']))
        self.assertGreaterEqual(diagnostics['ess'],1)
        self.assertLessEqual(diagnostics['ess'],cfg['population']+1e-10)

    def test_reject_duplicate_missing_and_long_gap(self):
        particle.validate(manifest())
        for damage in ('duplicate','missing_pack','gap'):
            with self.subTest(damage=damage):
                item=manifest()
                obs=item['visits'][0]['observations']
                if damage=='duplicate':
                    obs[1][0]=obs[0][0]
                elif damage=='missing_pack':
                    obs[1][1]=None
                else:
                    del obs[1]
                with self.assertRaises(ValueError):
                    particle.validate(item)

    def test_day_partitions_exclude_future_and_previously_evaluated_days(self):
        item=manifest()
        train,evals=particle.split(item,'historical')
        self.assertLess(train[-1]['targets']['6'][0],evals[0]['observations'][0][0])
        item['previous_end']=evals[0]['targets']['6'][0]
        _,advanced=particle.split(item,'historical')
        self.assertNotIn(evals[0],advanced)
        _,dev=particle.split(item,'convergence')
        self.assertTrue(all(v in train for v in dev))

    def test_adaptive_resampling_multiplies_no_evidence(self):
        item=manifest()
        cfg={**next(particle.configurations()),'ess_fraction':.999}
        visit=item['visits'][0]
        scored=particle.score(visit,item,cfg,{})
        diag=scored['diagnostics']
        self.assertGreater(diag['resampling'],0)
        self.assertEqual(diag['updates'],len(visit['observations'])-1)
        report=particle.report([scored])
        self.assertEqual(report['visits'],1)
        self.assertEqual(report['prospective'],0)
        for score in report['scores'].values():
            intervals=score['particle']['intervals']
            self.assertLessEqual(intervals['50']['width_f'],intervals['95']['width_f'])

    def test_scheduler_checkpoint_resumes_and_baselines_share_visits(self):
        now=time.time()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'lab.sqlite3'
            with closing(engine.connect(path)) as db,db:
                particle_jobs.ingest(db,[manifest()],now)
                particle_jobs.plan(db,now,cpu=True)
            with closing(engine.connect(path)) as db:
                job=engine.select(db,engine.DEFAULT,now)
                engine.run_batch(db,job,engine.DEFAULT,{},None,now)
                with db:
                    db.execute("UPDATE jobs SET state='running' WHERE id=?",(job['id'],))
            with closing(engine.connect(path)) as db:
                engine.recover(db,now)
                resumed=engine.select(db,engine.DEFAULT,now)
                self.assertEqual(resumed['done'],1)
                for _ in range(resumed['total']-1):
                    engine.run_batch(db,engine.select(db,engine.DEFAULT,now),engine.DEFAULT,{},None,now)
                summary=particle_jobs.dashboard(db)
                study=summary['studies']['level1']
                scores=study['result']['scores']['6']
                self.assertEqual(set(scores),{'particle','gap_ridge','single_rate','median_residual','persistence'})
                self.assertEqual({v['visits'] for v in scores.values()},{resumed['total']})
                self.assertEqual(summary['counts'],{'completed':1})
                self.assertEqual(db.execute('SELECT count(*) FROM batches').fetchone()[0],resumed['total'])

    def test_enrolled_transfer_and_inference_slot(self):
        now=time.time()
        request={'operation':bridge.OP,'rows':[],'pending':[],'commands':[],'particle':[manifest()]}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'lab.sqlite3'
            with closing(engine.connect(path)) as db:
                first=bridge.exchange(db,request,now)
                second=bridge.exchange(db,request,now+1)
                self.assertEqual(first['snapshot']['particle']['counts'],second['snapshot']['particle']['counts'])
                lease=gpu_lease.exchange(db,path,{'operation':gpu_lease.OP,'action':'begin','token':'c'*32})
                self.assertTrue(lease['research_waiting'])
                self.assertTrue(gpu_lease.active(db,now))
                with gpu_lease.slot(path):
                    with self.assertRaises(BlockingIOError),gpu_lease.slot(path):
                        pass

    def test_inference_preemption_preserves_committed_offset(self):
        now=time.time()
        with tempfile.TemporaryDirectory() as tmp, closing(engine.connect(Path(tmp)/'lab.sqlite3')) as db:
            with db:
                particle_jobs.ingest(db,[manifest()],now)
                particle_jobs.plan(db,now,cpu=True)
            job=engine.select(db,engine.DEFAULT,now)
            def waiting(*_):
                raise particle.YieldToInference
            engine.run_batch(db,job,engine.DEFAULT,{},None,now,particle_step=waiting)
            saved=engine.select(db,engine.DEFAULT,now)
            self.assertEqual((saved['state'],saved['done'],saved['attempts']),('queued',0,0))
            self.assertEqual(db.execute('SELECT count(*) FROM batches').fetchone()[0],0)

    @unittest.skipUnless(hardware.snapshot().get('gpu',{}).get('capability')=='5.2','requires GTX TITAN X')
    def test_native_cuda_and_independent_reference(self):
        gpu=hardware.snapshot()['gpu']
        result=particle_cuda.smoke(gpu)
        self.assertGreater(result['kernel_seconds'],0)
        self.assertLess(result['max_disagreement'],particle.CUDA_TOLERANCE)
        cfg=next(particle.configurations())
        item=manifest()
        with closing(particle_cuda.CUDAParticles()) as cuda:
            result=particle.score(item['visits'][0],item,cfg,{},visualize=True,
                                  step=lambda *args:cuda.step(*args,gpu=gpu,budget_mib=32))
        self.assertLess(result['execution']['forecast_cpu_disagreement_f'],particle.CUDA_TOLERANCE)


if __name__=='__main__':
    unittest.main()
