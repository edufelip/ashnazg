"""Offline controls for the opt-in, two-guest fixture runners."""
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import guest_isolation as markers, metro_pair as metro
from scripts.benchmark import IntegrationFailure, McpProcess, NoActiveWindow


class GuestIsolationTests(unittest.TestCase):
    def test_only_exact_correlated_read_can_wait_for_window(self):
        client = object.__new__(McpProcess)
        client.process = Mock()
        response = {'jsonrpc': '2.0', 'id': 7,
                    'error': {'code': -32000, 'message': 'no active accessibility window'}}
        for request, tool, expected in ((7, 'ui_snapshot', NoActiveWindow),
                                         (7, 'ui_screenshot', NoActiveWindow),
                                         (8, 'ui_screenshot', IntegrationFailure),
                                         (8, 'ui_snapshot', IntegrationFailure),
                                         (7, 'ui_act', IntegrationFailure)):
            client.read = Mock(return_value=response)
            client.request_id = request
            with self.assertRaises(IntegrationFailure) as raised:
                client.call_tool(tool, {})
            self.assertIs(type(raised.exception), expected)
            client.read.assert_called_once()

    def test_require_one_each_and_never_record_a_raw_marker(self):
        epoch = 'a' * 32
        nodes = [{'testId': markers.PREFIX + action} for action in ('inspect', 'clear', 'seed')]
        nodes.append({'testId': markers.PREFIX + 'status', 'text': 'all_match'})
        snap = {'nodes': nodes, 'truncated': False}
        self.assertEqual(markers.observation(snap, [epoch]), 'all_match')
        for bad in (dict(snap, truncated=True), dict(snap, nodes=nodes[:-1]),
                    dict(snap, nodes=nodes + nodes[-1:])):
            self.assertIsNone(markers.observation(bad, [epoch]))
        with self.assertRaisesRegex(RuntimeError, 'private marker'):
            markers.observation(dict(snap, label=epoch), [epoch])
        nodes[-1]['text'] = 'unspecified'
        with self.assertRaisesRegex(RuntimeError, 'unrecognized'):
            markers.observation(snap, [epoch])

    def test_failed_admission_releases_both_workers(self):
        first, second = Mock(), Mock()
        first.admitted, second.admitted = True, False
        first.release.return_value = True
        second.release.return_value = False
        second.acquire.side_effect = RuntimeError('no capacity')
        with patch.object(metro, 'paired_workers', return_value=[first, second]):
            with self.assertRaisesRegex(RuntimeError, 'no capacity'), metro.pair_lease(None):
                self.fail()
        first.release.assert_called_once()
        second.release.assert_called_once()
        second._start.assert_not_called()

    def test_same_boot_or_credential_rejected(self):
        for duplicate in ('token', 'boot_id', 'session_id'):
            workers = []
            for i in range(2):
                guest = Mock(boot_id=0 if duplicate == 'boot_id' else i)
                guest.device.token = 0 if duplicate == 'token' else i
                guest.lease = {'session_id': 0 if duplicate == 'session_id' else i}
                guest.release.return_value = True
                workers.append(guest)
            with patch.object(metro, 'paired_workers', return_value=workers):
                with self.assertRaisesRegex(RuntimeError, 'independent'), metro.pair_lease(None):
                    self.fail()
            for guest in workers:
                guest.release.assert_called_once()

    def test_no_duplicate_or_non_emulator_targets(self):
        with patch.dict(os.environ, ASHNAZG_STATE_ROOT='/tmp'):
            for pair in (['emulator-5554'] * 2, ['device', 'emulator-5554']):
                with self.assertRaisesRegex(RuntimeError, 'disposable'):
                    metro.paired_workers(SimpleNamespace(serials=pair))

    def test_branch_and_mock_user_both_mandatory(self):
        service = SimpleNamespace(epoch='1' * 32, branch='cedar', alias='abc')
        banner = {'testId': 'branch-banner', 'contentDescription': 'Branch cedar ' + '1' * 12}
        user = {'testId': 'branch-account', 'text': 'Synthetic user abc'}
        correct = {'nodes': [banner, user], 'truncated': False}
        self.assertTrue(metro.branch_screen(correct, service))
        for nodes in ([banner], [user], [banner, banner, user], [banner, dict(user, text='other user')]):
            self.assertFalse(metro.branch_screen(dict(correct, nodes=nodes), service))
        self.assertFalse(metro.branch_screen(dict(correct, truncated=True), service))
        service.epoch = '0' * 32
        self.assertFalse(metro.branch_screen(correct, service))

    def test_existing_or_replaced_reverse_is_not_removed(self):
        guest = object.__new__(metro.ProbeGuest)
        guest.command = Mock()
        own = {'tcp:18081': 'tcp:25001'}
        other = {'tcp:18081': 'tcp:25002'}
        guest.reverse = Mock(return_value=other)
        with self.assertRaisesRegex(RuntimeError, 'in use'), guest.mapping(18081, 25001):
            self.fail()
        guest.command.assert_not_called()
        guest.reverse = Mock(side_effect=[{}, own, other])
        with self.assertRaisesRegex(RuntimeError, 'owner changed'), guest.mapping(18081, 25001):
            pass
        guest.command.assert_called_once_with('reverse', '--no-rebind', 'tcp:18081', 'tcp:25001')

    def test_reject_changed_asset_before_launch_or_install(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / 'app.apk'
            app.write_bytes(b'different')
            with self.assertRaisesRegex(RuntimeError, 'pin mismatch'):
                metro.verify_apk(Path('not-reachable'), app, 'c'*64)
        guest = object.__new__(metro.ProbeGuest)
        guest.command = Mock()
        with self.assertRaisesRegex(RuntimeError, 'bundle pin'):
            guest.launch('a'*64 + ' extra')
        guest.command.assert_not_called()

    def test_refuse_preexisting_package(self):
        guest = object.__new__(metro.ProbeGuest)
        guest.command = Mock(return_value='package:' + metro.PACKAGE)
        with self.assertRaisesRegex(RuntimeError, 'already present'), guest.installation(None, None):
            self.fail()
        guest.command.assert_called_once()

    def test_interrupted_install_rechecks_identity_and_cleans_only_owned_package(self):
        for owned in (True, False):
            guest = object.__new__(metro.ProbeGuest)
            guest.command = Mock(side_effect=['', TimeoutError('lost install reply'),
                                               'package:' + metro.PACKAGE, '', 'Success', ''])
            guest.check_installed = Mock(side_effect=None if owned else RuntimeError('wrong digest'))
            with self.assertRaisesRegex(Exception, 'lost install reply' if owned else 'wrong digest'):
                with guest.installation(Path('fixture.apk'), 'digest'):
                    self.fail()
            guest.check_installed.assert_called_once_with('digest')
            removed = [c for c in guest.command.call_args_list if c.args[0] == 'uninstall']
            self.assertEqual(len(removed), int(owned))

    def test_private_root_and_distinct_epochs_required(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for name in ('app', 'metro', 'mock', 'reverse', 'evidence'):
                (root / name).mkdir(mode=0o700)
            self.assertEqual(metro.private_root(root), root)
            with self.assertRaisesRegex(RuntimeError, 'distinct'), metro.services([root, root], ['a', 'b']):
                self.fail()
            (root / 'mock').chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, 'unsafe'):
                metro.private_root(root)
