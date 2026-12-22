import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.avd_admission import Admissions


class ScopeAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.authority = Admissions(Path(__file__), 'test-adb')
        self.worker = Mock(admitted=True, host=None)
        self.worker.release.return_value = True
        self.row = {'index': 0, 'released': False}
        self.scope = 'ashnazg-avd-unit.scope'
        self.receipt = {'errors': [], 'cleanup': {'staging_removed': True}}

    @patch('scripts.avd_admission.check_port_available')
    @patch('scripts.avd_admission.AndroidWorker')
    @patch('scripts.avd_admission.subprocess.run')
    def test_reserves_device_and_ports_before_launch(self, capacity, factory, check):
        factory.return_value = self.worker
        budget = 4608 << 20
        capacity.return_value.stdout = json.dumps(
            {'limit': {'pressure': False, 'memory': budget}}).encode()
        cmd = self.authority.reserve({'console_port': 5580, 'adb_port': 5581, 'grpc_port': 8580},
                                     ['emulator', '-read-only'])
        self.assertEqual(factory.call_args.args[1], 'emulator-5580')
        self.worker.acquire.assert_called_once_with(0, {'locks': ['port.5580', 'port.5581', 'port.8580']})
        check.assert_called_once_with('test-adb', 5580)
        self.assertIn('--scope', cmd)
        self.assertEqual(cmd[-2:], ['emulator', '-read-only'])
        self.assertIn('--property=MemorySwapMax=0', cmd)
        self.assertIn('--property=MemoryMax=4608M', cmd)
        self.assertEqual(self.authority.entries[0][2]['startup_headroom_bytes'], budget)
        self.assertEqual(self.authority.entries[0][2]['scope_limit_bytes'], budget)

    @patch('scripts.avd_admission.check_port_available')
    @patch('scripts.avd_admission.AndroidWorker')
    @patch('scripts.avd_admission.subprocess.run')
    def test_full_boot_requires_more_than_a_prebooted_lease(self, capacity, factory, ports):
        factory.return_value = self.worker
        for limit in ({'pressure': False, 'memory': (4608 << 20) - 1},
                      {'pressure': True, 'memory': 8 << 30}, {'memory': 8 << 30},
                      {'pressure': False, 'memory': 'unknown'}, {}):
            with self.subTest(limit=limit):
                capacity.return_value.stdout = json.dumps({'limit': limit}).encode()
                with self.assertRaisesRegex(RuntimeError, 'startup headroom'):
                    self.authority.reserve({'console_port': 5580, 'adb_port': 5581,
                                            'grpc_port': 8580}, ['emulator', '-read-only'])
                self.assertFalse(self.authority.entries[-1][2]['released'])
        self.assertEqual(self.worker.acquire.call_count, 5)
        self.worker.release.assert_not_called()

    @patch('scripts.avd_admission.subprocess.run')
    def test_cleanup_retains_charge_for_staging_leak(self, status):
        self.authority.entries = [(self.worker, self.scope, self.row)]
        self.receipt['cleanup']['staging_removed'] = False
        status.return_value = SimpleNamespace(returncode=0, stdout='inactive')
        self.authority.finish(self.receipt)
        self.worker.release.assert_not_called()
        self.assertTrue(self.receipt['errors'])
        self.assertFalse(self.row['released'])

    @patch('scripts.avd_admission.subprocess.run')
    def test_inactive_scope_and_disposed_staging_require_authority_release(self, status):
        self.authority.entries = [(self.worker, self.scope, self.row)]
        status.return_value = SimpleNamespace(returncode=0, stdout='inactive')
        self.authority.finish(self.receipt)
        self.worker.release.assert_called_once()
        self.assertEqual(self.receipt['errors'], [])
        self.assertTrue(self.row['released'])

    @patch('scripts.avd_admission.subprocess.run')
    def test_a_host_that_will_not_exit_does_not_stop_the_other_releases(self, status):
        stuck = Mock(admitted=True)
        stuck.release.side_effect = RuntimeError('no reply')
        stuck.host.wait.side_effect = subprocess.TimeoutExpired('ashnazg', 10)
        self.authority.entries = [(self.worker, self.scope, self.row),
                                  (stuck, 'ashnazg-avd-stuck.scope', {'index': 1, 'released': False})]
        status.return_value = SimpleNamespace(returncode=0, stdout='inactive')
        self.authority.finish(self.receipt)
        self.worker.release.assert_called_once()
        self.assertTrue(self.row['released'])
        self.assertTrue(self.receipt['errors'])

    @patch('scripts.avd_admission.subprocess.run', side_effect=OSError('unknown'))
    def test_missing_scope_observation_does_not_release(self, status):
        self.authority.entries = [(self.worker, self.scope, self.row)]
        self.authority.finish(self.receipt)
        self.worker.release.assert_not_called()
        self.assertFalse(self.row['released'])
        self.assertTrue(self.receipt['errors'])
