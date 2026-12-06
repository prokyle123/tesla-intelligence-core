import unittest

from edge import reference_fit
from edge_dense import POLICY, balanced, grouped_comparison, trailing_features, windows


class DenseTrajectoryTests(unittest.TestCase):
    def test_windows_use_observed_targets_and_respect_reserved_dates(self):
        def visit(day):
            start=day*86400
            rows=[[start+i*60,60-i*.01,45,1.2] for i in range(100)]
            return {'issue':start,'rows':rows}

        selected=windows([visit(10),visit(11),visit(12)],{11})
        self.assertEqual({10,12},set(selected))
        rows=balanced(selected,[10,12])
        self.assertEqual(len(selected[10])+len(selected[12]),len(rows))
        self.assertTrue(all(row[1]-row[0]==3600 for row in rows))
        self.assertEqual(len(rows),len({row[0] for row in rows}))

    def test_vectorized_neural_verification_matches_scalar_math(self):
        rows=[[i*.05, .7, .2, 50+i*.02, 51-i*.04] for i in range(40)]
        settings={'seed':487,'epochs':80,'learning_rate':.018,'regularization':.025}
        _, expected=reference_fit(rows,settings)
        _, observed=reference_fit(rows,{**settings,'policy':POLICY})
        self.assertLess(max(abs(a-b) for a,b in zip(observed,expected,strict=True)),1e-10)

    def test_bootstrap_preserves_balanced_visit_blocks(self):
        result=grouped_comparison(4,[2,2,1,1,1,1,2,2],[1,1,2,2,2,2,1,1])
        self.assertEqual(4,result['paired_visit_days'])
        self.assertEqual(0,result['day_balanced_mae_improvement_f'])

    def test_trailing_features_are_causal(self):
        rows=[[i*60,60+i*.1,40,1.2] for i in range(28)]
        got=trailing_features([{'rows':rows}],{600,1200})
        self.assertNotIn(600,got)
        self.assertAlmostEqual(.3,got[1200]['pack_slope'])
        rows[-1][1]=100
        self.assertEqual(got,trailing_features([{'rows':rows}],{600,1200}))
