import base64
import struct
import unittest

from ghost_tesla_ai.research_lab import archive
import v9_replay


class TrajectoryReplayTest(unittest.TestCase):
    def setUp(self):
        self.rows = [[0, 0, 0, 36], [0, 0, 0, 42]]
        self.spec = {'rows': self.rows, 'model': {'weights': []}}
        self.calibration = {'actual': [35, 42], 'days': [1, 2]}
        self.payload = {'backend': 'ARM CPU', 'steps': 0, 'inferences': 2,
                        'duration_ms': 1, 'replay_compute_ns': 100,
                        'predictions_f32': self.pack(36, 42)}

    @staticmethod
    def pack(*predictions):
        return base64.b64encode(struct.pack(f'<{len(predictions)}f', *predictions)).decode()

    def verify(self):
        return v9_replay.verify(self.spec, self.calibration, self.payload, lambda row, _: row[3], archive)

    def test_replay_credit_cannot_be_prospective(self):
        receipt = self.verify()
        self.assertEqual(receipt['validation'], 'PI_TRAJECTORY_REPLAY_VERIFIED')
        self.assertEqual(receipt['inferences'], 2)
        self.assertEqual(receipt['compute_ns'], 100)
        self.assertFalse(receipt['prospective_eligible'])

    def test_reject_mismatches_and_unverified_backend_labels(self):
        for bad in (float('nan'), 36.02):
            with self.subTest(bad=bad):
                self.payload['predictions_f32'] = self.pack(bad, 42)
                with self.assertRaises(ValueError):
                    self.verify()
        self.payload.update(backend='Qualcomm HTP', predictions_f32=self.pack(36, 42))
        with self.assertRaises(ValueError):
            self.verify()

    def test_hardware_claim_needs_dsp_execution(self):
        case={'source':'v9','horizon':'h3','rows':self.rows,'labels':[35,42],
              'persistence':[35,40],'weights':[],'day_count':2}
        receipt={'source':'v9','horizon':'h3','rows':2,'cpu_ns':100,'cpu_f32':self.pack(36,42),
                 'gpu':{'dispatch_readback_ns':100,'outputs_f32':self.pack(36,42)},
                 'htp_requested':{'shape':256,'invoke_ns':100,'outputs_f32':self.pack(36,42)}}
        trace='qnn-case-0 begin rows=2 fixed-shape=256\n2 nodes delegated out of 2 nodes with 1 partitions\n{}\nqnn-case-0 end'
        with self.assertRaises(ValueError):
            v9_replay.hardware_acceptance([case],[receipt],trace.format(''),[],lambda row,_:row[3])
        accepted=v9_replay.hardware_acceptance([case],[receipt],
            trace.format('QnnDsp <I> QnnGraph_execute done. status 0x0'),[],lambda row,_:row[3])
        self.assertEqual(accepted['results'][0]['dsp_executions'],1)
        self.assertEqual(accepted['backends']['Qualcomm HTP']['rows'],2)
