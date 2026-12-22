"""Offline regression tests: no live interfaces, services or routes are changed."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import mock_open, patch

import robot.network.wifi_recovery as r
from tools import scanner_control_wifi as selection

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_helper', ROOT / 'tools/scanner-wifi-activate.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
UID = '12345678-1234-1234-1234-123456789abc'
MAC = '2c:cf:67:3f:83:02'
AP = 'AA:BB:CC:DD:EE:01'


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.net = self.root / 'net'
        self.net.mkdir()
        self.conf = self.root / 'control-wifi-driver'
        for module in (selection, h._selector):
            for name, value in [('CONFIG_FILE', self.conf), ('NET_ROOT', self.net)]:
                mocked = patch.object(module, name, value)
                mocked.start()
                self.addCleanup(mocked.stop)

    def device(self, name, driver, kind='1'):
        path = self.net / name
        (path / 'device').mkdir(parents=True)
        (path / 'wireless').mkdir()
        (path / 'type').write_text(kind)
        target = self.root / 'drivers' / driver
        target.mkdir(parents=True, exist_ok=True)
        (path / 'device/driver').symlink_to(target, target_is_directory=True)

    def test_no_setting_preserves_ax210_on_unmigrated_robot(self):
        self.device('wlP1p1s0', 'iwlwifi')
        self.device('wlan0', 'brcmfmac')
        self.assertEqual(selection.get_control_iface(), 'wlP1p1s0')
        self.assertEqual(h._selector.get_control_iface(), 'wlP1p1s0')

    def test_native_selection_survives_interface_name_change(self):
        self.device('wlP1p1s0', 'iwlwifi')
        self.device('wlan0', 'brcmfmac')
        self.conf.write_text('brcmfmac\n')
        for name in ('wlan0', 'wlan1'):
            if name == 'wlan1':
                (self.net / 'wlan0').rename(self.net / 'wlan1')
            self.assertEqual(selection.get_control_iface(), name)
            self.assertEqual(h._selector.get_control_iface(), name)

    def test_native_missing_never_falls_back_to_ax210(self):
        self.conf.write_text('brcmfmac\n')
        self.device('wlP1p1s0', 'iwlwifi')
        self.assertIsNone(selection.get_control_iface())
        self.assertIsNone(h._selector.get_control_iface())

    def test_invalid_and_empty_settings_never_fall_back(self):
        self.device('wlP1p1s0', 'iwlwifi')
        for value in ('', 'wlan0', 'brcmfmac\niwlwifi', 'invalid'):
            self.conf.write_text(value)
            self.assertIsNone(selection.get_control_iface())

    def test_ambiguous_native_interfaces_do_not_pick_arbitrarily(self):
        self.conf.write_text('brcmfmac')
        self.device('wlan0', 'brcmfmac')
        self.device('wlan1', 'brcmfmac')
        self.assertIsNone(selection.get_control_iface())

    def test_monitor_interface_not_selected(self):
        self.conf.write_text('brcmfmac')
        self.device('wlan0', 'brcmfmac')
        self.device('mon0', 'brcmfmac', kind='803')
        self.assertEqual(selection.get_control_iface(), 'wlan0')

    def test_read_error_does_not_use_default(self):
        self.device('wlP1p1s0', 'iwlwifi')
        self.conf.mkdir()
        self.assertIsNone(selection.get_control_iface())


class NativeAgentTests(unittest.TestCase):
    def setUp(self):
        mocked = patch.object(r, 'get_control_iface', return_value='wlan0')
        self.select = mocked.start()
        self.addCleanup(mocked.stop)
        driver = patch.object(r, 'control_selection', side_effect=lambda: {
            'driver': 'brcmfmac', 'interface': self.select.return_value})
        driver.start()
        self.addCleanup(driver.stop)
        self.now = 0
        self.agent = r.NetworkRecovery(lambda _: None, clock=lambda: self.now)

    def test_nms_success_reads_only_native_status(self):
        with patch.object(r, 'wifi_state', return_value='connected'), patch.object(r, 'run', return_value=(0, UID)) as run, patch.object(r, 'visible', return_value=[('*', AP, '80', 'WPA2', 'AP3')]) as visible:
            self.agent.nms_ok()
        self.assertEqual(run.call_args.args[0][-1], 'wlan0')
        visible.assert_called_once_with('wlan0')
        self.assertEqual(self.agent.context, (UID, 'WPA2', 'AP3'))

    def test_disconnected_native_fallback_uses_scoped_helper(self):
        with patch.object(r, 'wifi_state', return_value='disconnected'), patch.object(self.agent, 'restore_context'), patch.object(r.os.path, 'exists', return_value=False), patch.object(r, 'run', return_value=(0, '')) as run:
            self.assertFalse(self.agent.failed('offline'))
            self.now = 5
            self.assertTrue(self.agent.failed('offline'))
            self.assertEqual(run.call_args.args[0], ['/usr/bin/sudo', '-n', '/usr/local/libexec/scanner-wifi-activate', '--native', 'auto'])

    def test_missing_native_does_not_invoke_any_recovery_command(self):
        self.select.return_value = None
        with patch.object(r, 'run') as run:
            self.assertFalse(self.agent.failed('offline'))
            self.agent.nms_ok()
            run.assert_not_called()

    def test_interface_change_discards_old_profile_context(self):
        self.agent.context = UID, 'WPA2', 'old'
        self.agent.cached = [('*', AP, '80', 'WPA2', 'old')]
        self.select.return_value = 'wlan1'
        self.assertTrue(self.agent.select_interface())
        self.assertIsNone(self.agent.context)
        self.assertEqual(self.agent.cached, [])
        self.assertEqual(self.agent.iface, 'wlan1')

    def test_mac_bound_native_profile_is_restored_and_other_mac_rejected(self):
        for mac, expected in [(MAC, True), (MAC.replace(':', '\\:'), True), ('20:bd:1d:d9:4f:72', False)]:
            agent = r.NetworkRecovery(lambda _: None, clock=lambda: 0)
            def command(args, timeout):
                if 'GENERAL.CON-UUID' in args:
                    return 0, UID
                return 0, f'802-11-wireless\n\nyes\n\n{mac}\nAP3'
            with patch.object(r, 'run', side_effect=command), patch('builtins.open', mock_open(read_data=MAC)), patch.object(r, 'visible', return_value=[]):
                agent.restore_context()
                self.assertEqual(agent.context is not None, expected)

    def test_unmanaged_native_is_not_forced_up(self):
        with patch.object(r, 'run', return_value=(0, '10 (unmanaged)')) as run, patch.object(r.os.path, 'exists', return_value=False):
            self.agent.failed('offline')
            self.now = 5
            self.assertFalse(self.agent.failed('offline'))
            self.assertFalse(any('/usr/bin/sudo' in c.args[0] for c in run.call_args_list))


class NativeHelperTests(unittest.TestCase):
    def setUp(self):
        mocked = patch.object(h, 'IFACE', 'wlan1')
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_automatic_activation_uses_native_only(self):
        with patch.object(h, 'run', side_effect=[(0, '30 (disconnected)'), (0, '')]) as run:
            self.assertEqual(h.automatic(), 0)
            self.assertEqual(run.call_args.args[0], ['/usr/bin/nmcli', '--wait', '12', 'connection', 'up', 'ifname', 'wlan1'])

    def test_automatic_activation_respects_existing_connection_and_unmanaged(self):
        for state in ('10', '20', '40', '60', '70', '100', '110'):
            with patch.object(h, 'run', return_value=(0, state)) as run:
                self.assertEqual(h.automatic(), 3)
                run.assert_called_once()

    def test_root_entrypoint_refuses_missing_native_without_commands(self):
        with patch.object(h.os, 'geteuid', return_value=0), patch.object(h.sys, 'argv', ['helper', '--auto']), patch.object(h._selector, 'get_control_iface', return_value=None), patch.object(h, 'run') as run:
            self.assertEqual(h.main(), 3)
            run.assert_not_called()

    def test_entrypoint_rejects_caller_supplied_interface(self):
        with patch.object(h.os, 'geteuid', return_value=0), patch.object(h.sys, 'argv', ['helper', '--auto', 'wlP1p1s0']), patch.object(h, 'run') as run:
            self.assertEqual(h.main(), 2)
            run.assert_not_called()

    def test_legacy_targeted_activation_still_checks_profile_mac_and_selected_interface(self):
        for mac, wanted in [(MAC, 0), ('20:bd:1d:d9:4f:72', 2)]:
            fields = {'connection.type': '802-11-wireless', 'connection.interface-name': '',
                      '802-11-wireless.bssid': '', '802-11-wireless.mac-address': mac}
            def command(args, timeout=3):
                if args[-1] == 'ping': return 0, 'PONG'
                if 'GENERAL.STATE' in args: return 0, '30 (disconnected)'
                if 'bssid' in args: return 0, 'OK'
                return 0, ''
            with patch.object(h, 'field', side_effect=lambda u, k: fields[k]), patch.object(h, 'run', side_effect=command) as run, patch.object(h.shutil, 'which', return_value='/usr/sbin/wpa_cli'), patch.object(h, 'ipv4_ready', return_value=True), patch.object(h, 'status', return_value={'wpa_state': 'COMPLETED', 'bssid': AP, 'id': '0'}), patch.object(h.Path, 'read_text', return_value=MAC):
                self.assertEqual(h.activate(UID, AP), wanted)
                calls = [c.args[0] for c in run.call_args_list]
                self.assertFalse(any('wlP1p1s0' in c for c in calls))
                if wanted == 0:
                    self.assertTrue(any(c[-2:] == ['ifname', 'wlan1'] for c in calls))
                else:
                    self.assertFalse(any('modify' in c or 'up' in c or 'disconnect' in c for c in calls))

    def test_isolated_python_loads_installed_adjacent_selector(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp)
            shutil.copy(ROOT / 'tools/scanner-wifi-activate.py', destination / 'scanner-wifi-activate')
            shutil.copy(ROOT / 'tools/scanner_control_wifi.py', destination)
            # No arguments: validate import layout, then reject without network I/O.
            result = subprocess.run([sys.executable, '-I', str(destination / 'scanner-wifi-activate')], capture_output=True, text=True, cwd='/')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stderr, '')


if __name__ == '__main__':
    unittest.main()
