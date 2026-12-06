import unittest

import numpy as np

import native_profiles as p
from native_campaign import CANDIDATE_WIDTH,elite_indices


class ProfileTests(unittest.TestCase):
    def test_elite_ties_match_full_deterministic_sort(self):
        losses=np.resize(np.array([1.,2.,1.,0.]),100)
        reference=np.lexsort((np.arange(len(losses)),losses))[:CANDIDATE_WIDTH]
        np.testing.assert_array_equal(reference,elite_indices(losses))

    def test_conditional_profile_matches_chunked_resume(self):
        spec={'stage':'profile','family':'dual','budget':128,'axis':1,'sequence_shift':0}
        block=p.parameters(spec,0,128)
        outputs=np.column_stack((block[:,0],block[:,2]))
        expected=p.profile_minima(spec,0,outputs,block,{})
        resumed=p.profile_minima(spec,0,outputs[:47],block[:47],{})
        resumed=p.profile_minima(spec,47,outputs[47:],p.parameters(spec,47,81),resumed)
        self.assertEqual(expected,resumed)
        self.assertEqual(p.BINS,len(resumed))
        self.assertEqual(p.BINS,len(set(block[:,1])))

    def test_bootstrap_changes_day_weights_and_preserves_resets(self):
        trajectory=np.zeros((5,7))
        trajectory[:,4]=[.25,.25,1/6,1/6,1/6]
        trajectory[[0,2],6]=1
        changed=p.weighted_days(trajectory,[10,10,11,11,11],{10:2})
        np.testing.assert_allclose(changed[:,4],[.5,.5])
        np.testing.assert_array_equal(changed[:,6],trajectory[:2,6])

    def test_local_parameter_design_respects_bounds(self):
        spec={'stage':'local','family':'single','budget':256,'center':p.LOW.tolist(),'radius':.18}
        points=p.parameters(spec,0,256)
        self.assertTrue((points>=p.LOW).all())
        self.assertTrue((points<=p.LOW+.18*p.WIDTH).all())
        self.assertEqual(len(set(map(tuple,points))),256)
