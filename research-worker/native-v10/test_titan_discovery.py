"""Chronology, independent-candidate verification and ensemble safeguards."""
from contextlib import closing
import json
import unittest

import discovery
import particle
import titan_discovery as titan


class DiscoveryTests(unittest.TestCase):
    def test_real_arms_validate_on_enrolled_parent_and_share_scoring_days(self):
        seed=titan.load(titan.HOME/titan.SEED)
        arms=titan.plan(seed,discovery.study_partitions)
        self.assertEqual(2,len(arms))
        self.assertEqual(arms,titan.plan(seed,discovery.study_partitions))
        self.assertNotEqual(arms[0]['dataset'],arms[1]['dataset'])
        self.assertLess(arms[0]['mean_fit_gradient_f'],arms[1]['mean_fit_gradient_f'])
        with titan.sync.ro(titan.HOME/'particle.sqlite3') as db:
            for arm in arms:
                discovery.validate(db,arm['manifest'])
                fit,cal,test=discovery.study_partitions(arm['manifest'],{'calibration':True})
                self.assertEqual(6,len(fit))
                self.assertEqual(9,len({int(v['rows'][0][0]//86400) for v in cal}))
                self.assertEqual(5,len({int(v['rows'][0][0]//86400) for v in test}))
        self.assertEqual([r['issue'] for r in discovery.study_partitions(arms[0]['manifest'],{'calibration':True})[2]],
                         [r['issue'] for r in discovery.study_partitions(arms[1]['manifest'],{'calibration':True})[2]])

    def test_analytic_point_reference_horizon_and_family(self):
        row=[1_790_000_000,64.,32.,1.2]
        for family, params in [('single',[.065,.18]),('dual',[.07,.2,.65,.3])]:
            for hours in (1,3,6):
                result=titan.fixed_point(row,params,family,hours)
                self.assertAlmostEqual(result,titan.point_reference(discovery,row,params,family,hours),places=9)

    def test_day_weighted_blend_resists_duplicate_observations_from_one_day(self):
        inputs=[(1,0.,1.,.2),(2,0.,1.,.3)]+[(3,0.,1.,.8)]*25
        self.assertAlmostEqual(.3,titan.blend_weight(inputs))
        self.assertAlmostEqual(.5,titan.blend_weight([(1,1.,1.,2.)]))
        self.assertEqual(1,titan.blend_weight([(1,0.,1.,3.)]))

    def test_invalid_desktop_or_future_clock_result_is_not_screened(self):
        for backend, clock in [('CPU','fixed-issue-v1'),('CUDA','observation-clock-v1')]:
            result={'state':'completed','backend':backend,'result':{'decision':'DEVELOPMENT_ONLY'},
                    'config':{'replay_clock':clock}}
            self.assertIsNone(titan.screened(result,{},None,None,None,particle.CUDA_TOLERANCE))


if __name__=='__main__':
    unittest.main()
