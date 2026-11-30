"""No hardware or network changes: fake physical NICs in a temporary sysfs tree."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import scanner_control_wifi as selection


def load(name):
    spec = importlib.util.spec_from_file_location('portability_' + name, ROOT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config = load('config')
status = load('robot_status_report')


class RadioRoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.net = Path(self.tmp.name) / 'net'
        self.net.mkdir()
        self.patch = patch.object(selection, 'NET_ROOT', self.net)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def device(self, name, driver):
        dev = self.net / name
        (dev / 'wireless').mkdir(parents=True)
        (dev / 'device').mkdir()
        (dev / 'type').write_text('1\n')
        target = Path(self.tmp.name) / 'drivers' / driver
        target.mkdir(parents=True, exist_ok=True)
        (dev / 'device/driver').symlink_to(target)

    def scan_selection(self, override=''):
        source = (ROOT / 'scan_wifi.sh').read_text()
        section = source[source.index('get_ax210_iface()'):source.index('\nOUT_CSV=')]
        section = section.replace('/sys/class/net', str(self.net))
        return subprocess.run(['bash', '-c', 'set -eu\nIFACE="$1"\n' + section + '\nprintf "%s" "$IFACE"',
                               'test', override], capture_output=True, text=True, timeout=3)

    def test_normal_and_swapped_names(self):
        for native, payload in [('wlan0', 'wlP1p1s0'), ('wlan1', 'wlan0')]:
            with self.subTest(native=native, payload=payload):
                # Each arrangement is independent.
                import shutil
                for dev in self.net.iterdir():
                    shutil.rmtree(dev)
                self.device(native, 'brcmfmac')
                self.device(payload, 'iwlwifi')
                with patch.object(config.Path, 'exists', return_value=False):
                    self.assertEqual(config.get_reg_iface(), native)
                self.assertEqual(config.get_ax210_iface(), payload)
                result = self.scan_selection()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, payload)
                with patch.object(status, '_run', return_value='Connected to 02:00:00:00:00:01'):
                    self.assertEqual(status.detect_active_wifi_iface(), payload)

    def test_missing_or_ambiguous_payload_never_selects_native(self):
        self.device('wlan0', 'brcmfmac')
        self.assertEqual(config.get_ax210_iface(), '')
        self.assertNotEqual(self.scan_selection().returncode, 0)
        self.device('wlan1', 'iwlwifi')
        self.device('wlan2', 'iwlwifi')
        self.assertEqual(config.get_ax210_iface(), '')
        self.assertNotEqual(self.scan_selection().returncode, 0)

    def test_native_scan_override_rejected(self):
        self.device('wlan0', 'brcmfmac')
        self.device('wlP1p1s0', 'iwlwifi')
        self.assertNotEqual(self.scan_selection('wlan0').returncode, 0)

    def test_status_falls_back_to_connected_native_only(self):
        self.device('wlan1', 'brcmfmac')
        self.device('wlan0', 'iwlwifi')
        def link(args, **kwargs):
            return 'Connected to 02:00:00:00:00:01' if args[2] == 'wlan1' else 'Not connected.'
        with patch.object(status, '_run', side_effect=link):
            self.assertEqual(status.detect_active_wifi_iface(), 'wlan1')
        with patch.object(status, '_run', return_value='Not connected.'):
            self.assertIsNone(status.detect_active_wifi_iface())

    def test_ap_wan_identity_preserved(self):
        with patch.object(config.Path, 'exists', return_value=True):
            self.assertEqual(config.get_reg_iface(), 'wan')


if __name__ == '__main__':
    unittest.main()
