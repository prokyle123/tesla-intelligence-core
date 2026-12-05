"""Exercise bounded SSH framing with a subprocess standing in for SSH."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'research-worker' / 'v5'))
import coordinator


class Transport(unittest.TestCase):
    def response(self, script, timeout=2):
        popen = subprocess.Popen
        # Drain the request before simulating a worker response.
        command = [sys.executable, '-c', 'import sys; sys.stdin.buffer.read(); ' + script]
        with patch.object(coordinator.subprocess, 'Popen',
                          side_effect=lambda args, **kwargs: popen(command, **kwargs)):
            return coordinator.execute_remote('local-fixture', {'operation': 'capabilities'}, timeout)

    def test_diagnostics_do_not_contaminate_response(self):
        self.assertEqual(self.response("sys.stderr.write('diagnostic'); print('{\"healthy\":true}')"),
                         {'healthy': True})

    def test_worker_rejection_is_reported_before_json_parsing(self):
        with self.assertRaisesRegex(ValueError, 'exited with status 1'):
            self.response("sys.stderr.write('unsupported operation'); sys.exit(1)")

    def test_malformed_empty_and_oversized_responses(self):
        for script, message in (("print('bad')", 'malformed JSON'), ('pass', 'no response'),
                                ("print('x'*1000001)", 'exceeds protocol limit')):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.response(script)

    def test_worker_deadline_is_distinguished(self):
        with self.assertRaisesRegex(TimeoutError, 'deadline'):
            self.response('import time; time.sleep(20)', timeout=.2)
