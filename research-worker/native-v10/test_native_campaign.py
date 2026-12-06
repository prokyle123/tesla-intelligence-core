import unittest
from unittest.mock import patch

import numpy as np

from native_campaign import RUNGS, TOTAL, aggregate, boundary, open_workspace, parameters


class NativeCampaignTests(unittest.TestCase):
    def test_workspace_retries_cuda_memory_pressure_at_half_capacity(self):
        expected=object()
        with patch('native_campaign.Workspace',side_effect=[
                RuntimeError('cuMemAlloc_v2 returned 2'),expected]) as driver:
            self.assertIs(open_workspace(None,None,32768),expected)
            self.assertEqual([c.args[-1] for c in driver.call_args_list],[32768,16384])

    def test_resume_uses_same_lattice_rows_without_overlap(self):
        block = parameters(8190, 12)
        before = parameters(8190, 2)
        after = parameters(8192, 10)
        np.testing.assert_array_equal(block, np.concatenate([before, after]))
        self.assertEqual(len(set(map(tuple, block))), len(block))

    def test_campaign_rungs_do_not_extend_while_resuming(self):
        done = 0
        for stage in RUNGS:
            self.assertEqual(boundary(done), done + stage)
            self.assertEqual(boundary(done + stage - 1), done + stage)
            done += stage
        self.assertEqual(done, TOTAL)
        self.assertEqual(boundary(TOTAL), TOTAL)

    def test_checkpoint_elite_selection_is_stable(self):
        candidates = [(float(i % 2), 0.0, i, []) for i in reversed(range(60))]
        first = aggregate([], candidates[:30])
        self.assertEqual(aggregate(first, candidates[30:]), aggregate([], candidates))
        self.assertEqual(len(aggregate([], candidates)), 12)


if __name__ == '__main__':
    unittest.main()
