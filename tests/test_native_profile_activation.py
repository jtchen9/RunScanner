"""Echo regression: NM profile activation works without supplicant control.

All network commands are mocked; these tests never disconnect a real device.
"""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import robot.network.wifi_recovery as policy
from robot.network.control_recovery import RecoveryWorker

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_profile_helper', ROOT / 'tools/scanner-wifi-activate.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
UUID = '118418f8-2373-4083-a454-7f53313f7818'
SELECTION = {'driver': 'brcmfmac', 'interface': 'wlan1', 'error': ''}


class NativeProfileHelperTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.state = '30 (disconnected)'
        self.after = '100 (connected)'
        self.active = UUID
        self.nm_rc = 0
        self.fields = {'connection.type': '802-11-wireless', 'connection.interface-name': ''}
        for p in (patch.object(h, 'IFACE', 'wlan1'),
                  patch.object(h._selector, 'control_selection', return_value=SELECTION),
                  patch.object(h, 'field', side_effect=lambda u, k: self.fields[k]),
                  patch.object(h, 'ipv4_ready', return_value=True),
                  patch.object(h.os.path, 'exists', return_value=False),
                  patch.object(h, 'run', side_effect=self.command),
                  patch.object(h, 'status', side_effect=AssertionError('no supplicant access')),
                  patch.object(h.shutil, 'which', side_effect=AssertionError('no wpa_cli dependency'))):
            p.start()
            self.addCleanup(p.stop)

    def command(self, args, timeout=3):
        self.commands.append(args)
        if 'GENERAL.STATE' in args:
            return 0, self.after if any('up' in c for c in self.commands) else self.state
        if 'GENERAL.CON-UUID' in args:
            return 0, self.active
        if 'up' in args:
            return self.nm_rc, ''
        raise AssertionError(args)

    def test_saved_profile_uses_nm_only_with_no_profile_mutation(self):
        self.assertEqual(h.native_activate(UUID), 0)
        self.assertIn([h.NM, '--wait', '15', 'connection', 'up', 'uuid', UUID,
                       'ifname', 'wlan1'], self.commands)
        self.assertFalse(any('wlP1p1s0' in c or 'modify' in c or 'disconnect' in c
                             for c in self.commands))

    def test_auto_selects_saved_profile_on_native_only(self):
        self.assertEqual(h.native_activate('auto'), 0)
        self.assertIn([h.NM, '--wait', '15', 'connection', 'up', 'ifname', 'wlan1'], self.commands)

    def test_success_requires_nm_state_address_and_correct_profile(self):
        for nm_rc, state, active, ip in [(4, '100', UUID, True),
                                       (0, '70', UUID, True),
                                       (0, '100', 'other', True),
                                       (0, '100', UUID, False),
                                       (0, '100', UUID, None)]:
            with self.subTest(nm_rc=nm_rc, state=state, active=active, ip=ip):
                self.commands.clear()
                self.nm_rc, self.after, self.active = nm_rc, state, active
                with patch.object(h, 'ipv4_ready', return_value=ip):
                    self.assertEqual(h.native_activate(UUID), 4)
                self.assertFalse(any('disconnect' in c for c in self.commands))

    def test_unmanaged_healthy_and_pending_are_not_overridden(self):
        for self.state in ('10', '20', '40', '70', '100', '110', ''):
            self.commands.clear()
            self.assertEqual(h.native_activate(UUID), 3)
            self.assertFalse(any('up' in c for c in self.commands))

    def test_explicit_paced_modes_allow_stale_link_reactivation(self):
        for self.state, reason in [('100', 'nms-unreachable'), ('70', 'activation-stalled')]:
            self.commands.clear()
            self.assertEqual(h.native_activate(UUID, reason), 0)
        self.commands.clear()
        self.state = '100'
        with patch.object(h, 'ipv4_ready', side_effect=[False, True]):
            self.assertEqual(h.native_activate(UUID, 'activation-stalled'), 0)

    def test_wrong_driver_missing_device_pause_and_wrong_profile_are_blocked(self):
        for selected in ({'driver': 'iwlwifi', 'interface': 'wlan1'},
                         {'driver': 'brcmfmac', 'interface': None}):
            with patch.object(h._selector, 'control_selection', return_value=selected):
                self.assertEqual(h.native_activate(UUID), 3)
        with patch.object(h.os.path, 'exists', return_value=True):
            self.assertEqual(h.native_activate(UUID), 3)
        self.fields['connection.interface-name'] = 'wlP1p1s0'
        self.assertEqual(h.native_activate(UUID), 2)
        self.assertFalse(any('up' in c for c in self.commands))

    def test_entrypoint_dispatches_native_mode_under_existing_lock(self):
        with tempfile.TemporaryFile(mode='w+') as lock, \
                patch('builtins.open', return_value=lock), \
                patch.object(h.os, 'geteuid', return_value=0), \
                patch.object(h._selector, 'get_control_iface', return_value='wlan1'), \
                patch.object(h.signal, 'signal'), \
                patch.object(h.sys, 'argv', ['helper', '--native', UUID]):
            self.assertEqual(h.main(), 0)

    def test_entrypoint_rejects_arbitrary_interface_and_extra_arguments(self):
        for args in (['--native', 'wlP1p1s0'], ['--native', UUID, 'anything'],
                     ['--native', UUID, 'nms-unreachable', 'wlP1p1s0']):
            with patch.object(h.os, 'geteuid', return_value=0), \
                    patch.object(h.sys, 'argv', ['helper'] + args):
                self.assertEqual(h.main(), 2)
        self.assertEqual(self.commands, [])


class NativeRecoveryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.logs = []
        for p in (patch.object(policy, 'get_control_iface', return_value='wlan1'),
                  patch.object(policy, 'control_selection', return_value=SELECTION),
                  patch.object(policy.os.path, 'exists', return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.recovery = policy.NetworkRecovery(self.logs.append, clock=lambda: self.now)
        self.recovery.context = (UUID, 'WPA2', 'AP2')

    def test_full_worker_uses_profile_at_five_seconds_without_bssid_cache_or_http(self):
        probe = Mock(side_effect=AssertionError('disconnected must not wait on HTTP'))
        worker = RecoveryWorker(self.logs.append, probe=probe,
                                state_reader=lambda **kw: 'disconnected')
        with patch.object(policy, 'wifi_state', return_value='disconnected'), \
                patch.object(policy, 'visible', side_effect=AssertionError('no scan required')), \
                patch.object(policy, 'run', return_value=(0, 'helper-result mode=native-profile rc=0')) as run:
            worker.check_once(self.recovery)
            run.assert_not_called()
            self.now = 5
            worker.check_once(self.recovery)
            run.assert_called_once_with(['/usr/bin/sudo', '-n',
                '/usr/local/libexec/scanner-wifi-activate', '--native', UUID], 45)
            self.assertEqual(self.recovery.started, 0)  # nmcli success alone is not NMS health
            self.now = 10
            worker.check_once(self.recovery)
            self.assertEqual(run.call_count, 1)
        self.assertTrue(any('helper-result mode=native-profile' in s for s in self.logs))

    def test_startup_without_context_uses_nm_automatic_selection(self):
        self.recovery.context = None
        with patch.object(policy, 'wifi_state', return_value='disconnected'), \
                patch.object(policy, 'run', return_value=(0, '')) as run:
            self.recovery.failed('offline')
            self.now = 5
            self.recovery.failed('offline')
            self.assertEqual(run.call_args.args[0][-2:], ['--native', 'auto'])

    def test_pending_activation_keeps_twenty_five_second_grace(self):
        with patch.object(policy, 'wifi_state', return_value='activating'), \
                patch.object(policy, 'run', return_value=(0, '')) as run:
            for self.now in (0, 5, 10, 20, 29):
                self.recovery.failed('offline')
            run.assert_not_called()
            self.now = 30
            self.recovery.failed('offline')
            self.assertEqual(run.call_args.args[0][-1], 'activation-stalled')

    def test_connected_outage_is_paced_and_can_read_active_profile_at_startup(self):
        self.recovery.context = None
        def command(args, timeout):
            return (0, UUID) if 'GENERAL.CON-UUID' in args else (0, '')
        with patch.object(policy, 'wifi_state', return_value='connected'), \
                patch.object(policy, 'run', side_effect=command) as run:
            for self.now in (0, 5, 29):
                self.recovery.failed('NMS down')
            run.assert_not_called()
            self.now = 30
            self.recovery.failed('NMS down')
            self.assertEqual(run.call_args.args[0][-3:], ['--native', UUID, 'nms-unreachable'])

    def test_link_change_and_pause_prevent_activation(self):
        with patch.object(policy, 'wifi_state', return_value='connected'), patch.object(policy, 'run') as run:
            self.assertFalse(self.recovery.recover_native('disconnected'))
            run.assert_not_called()
        with patch.object(policy, 'wifi_state', return_value='disconnected'), \
                patch.object(policy.os.path, 'exists', return_value=True), patch.object(policy, 'run') as run:
            self.assertFalse(self.recovery.recover_native('disconnected'))
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
