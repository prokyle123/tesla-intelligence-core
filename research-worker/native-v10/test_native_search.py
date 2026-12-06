import unittest

import numpy as np

from native_search import candidates, cpu_objective, forecast, make_data, partition, tune


class NativeResearchTests(unittest.TestCase):
    def visit(self, day):
        stamp=day*86400+60
        rows=[[stamp+i*300,65-.2*i,47.,1.5] for i in range(74)]
        return {'issue':rows[1][0],'rows':rows}

    def test_archived_cohorts_reserve_nine_calibration_days_without_overlap(self):
        visits=[self.visit(day) for day in range(20000,20024)]
        fit,cal,tests=partition(visits)
        self.assertEqual(9,len(cal))
        self.assertLess(fit[-1]['rows'][-1][0],cal[0]['rows'][0][0])
        self.assertLess(cal[-1]['rows'][-1][0],tests[0]['rows'][0][0])
        with self.assertRaises(ValueError):
            partition(visits[:12])

    def test_reference_carries_visit_initial_states_and_day_weights(self):
        a=self.visit(20000)
        b=self.visit(20001)
        b['rows'][0][1]=74.
        data=make_data([a,b])
        self.assertEqual(2,int(data[:,6].sum()))
        self.assertAlmostEqual(1,data[:,4].sum())
        self.assertTrue(np.isfinite(cpu_objective(data,[.07,.2,.5,.2],True)).all())

    def test_halton_resume_generates_only_new_candidates(self):
        original=candidates(0,32)
        after=candidates(16,16)
        np.testing.assert_array_equal(after,original[16:])
        self.assertEqual(32,len(np.unique(original,axis=0)))

    def test_frozen_forecast_does_not_use_realized_future_ambient_or_power(self):
        visit=self.visit(20000)
        parameters=[.055,.14,.58,.22]
        before=forecast(visit,parameters,3,True)
        for row in visit['rows'][2:]:
            row[2]=80.
            row[3]=0.2
        self.assertEqual(before,forecast(visit,parameters,3,True))

    def test_completed_resume_preserves_existing_candidate_receipt(self):
        class NeverLaunch:
            def evaluate(self,*args):
                self.fail('completed candidate ranges must never run again')
        from native_search import LADDER
        state={'candidates':sum(LADDER),'parameters':[.07,.2,.5,.2],
               'training_robust_objective_f':.2,'training_mae_f':.4,
               'stages':[{'next_chunk':8192}]}
        self.assertEqual(state,tune(NeverLaunch(),None,None,False,0,None,81,state))


if __name__=='__main__':
    unittest.main()
