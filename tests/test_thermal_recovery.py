from dataclasses import replace
import math
import unittest

from ghost_tesla_ai import thermal_recovery as recovery
from ghost_tesla_ai.thermal_trajectory import Trajectory


class RecoveryTests(unittest.TestCase):
    def test_forecast_matches_fitted_equation_and_ends_at_verified_support(self):
        params=(.12,.4,2.0,.5)
        curve=Trajectory(100,100,'passive_level1','recovery_charging_passive',
                         'post_drive_recovery',65.,45.,(),None,0,'recovery','fixture','Fixture',
                         recovery_context={'elapsed_hours':.1,'parameters':params,'power_kw':1.2,
                                           'supported_hours':.5,'charge_until':None,'cohort':'fixture'})
        expected=65+recovery.change(params,.5,.1,65,45,1.2)
        self.assertAlmostEqual(curve.project(1900)[0],expected)
        self.assertAlmostEqual(curve.project(3700)[0],expected)
        self.assertTrue(curve.card(.5)['recovery']['within_historical_horizon'])
        self.assertFalse(curve.card(1)['recovery']['within_historical_horizon'])
        self.assertIn('persistence after',curve.card(1)['source'])
        cooling=replace(curve,recovery_context={**curve.recovery_context,'charge_until':100})
        self.assertAlmostEqual(cooling.project(1900)[0],65+recovery.change(params,.5,.1,65,45,0))

    def test_retrospective_evaluation_is_chronological(self):
        params=(.10,0.,2.,.5)
        visits=[]
        for day in range(18):
            for second in (0,1800):
                stamp=day*recovery.DAY+second
                pack,ambient=65.+day/5,40.
                targets=[[h,stamp+h*3600,pack+recovery.change(params,h,.03,pack,ambient,0.)]
                         for h in recovery.TIMES]
                visits.append([stamp,.03,pack,ambient,0.,targets])
        report=recovery.fit(visits,'parked_unplugged')
        self.assertEqual(report['selected'],'recovery')
        self.assertLess(report['training_end'],visits[-1][0])
        self.assertEqual(report['training_visits']+report['holdout_visits'],len(visits))
        self.assertTrue(all(math.isfinite(row['mae_f']) for row in report['evaluation'].values()))
        self.assertFalse(recovery.qualified(report,100.,5.,0.))
        self.assertTrue(recovery.qualified(report,65.,40.,0.))
