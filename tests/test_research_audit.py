import json
import unittest

from ghost_tesla_ai.research_audit import paired_day_delta


class PairedDays(unittest.TestCase):
    def sample(self, day, served, baseline=0):
        return {'issued_at': day * 86400, 'actual_f': 0,
                'predictions': json.dumps({'served': ['a', served], 'persistence': ['p', baseline]})}

    def test_multiple_outcomes_in_one_day_do_not_weight_the_comparison(self):
        result = paired_day_delta([self.sample(1, 2), self.sample(1, 4), self.sample(2, 1)])
        self.assertEqual(result, {'days': 2, 'mean_difference_f': 2.0, 'bootstrap_95pct_f': None})

    def test_bootstrap_is_reproducible_for_supported_optimum(self):
        rows = [self.sample(day, 1, 2) for day in range(1, 8)]
        self.assertEqual(paired_day_delta(rows), paired_day_delta(rows[::-1]))
        self.assertEqual(paired_day_delta(rows)['bootstrap_95pct_f'], [-1.0, -1.0])
