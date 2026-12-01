"""Read-only dual-radio telemetry, including AX210 monitor-mode identity."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import robot_status_report as status
from tools import scanner_control_wifi as selector


class DualWifiStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.net = self.root / 'net'
        self.net.mkdir()
        self.links = {}
        for p in (patch.object(status, 'NET_ROOT', self.net),
                  patch.object(selector, 'NET_ROOT', self.net),
                  patch.object(status, 'get_scan_status', return_value={}),
                  patch.object(status, 'get_voice_status', return_value={}),
                  patch.object(status, '_run', side_effect=self.wifi_command)):
            p.start()
            self.addCleanup(p.stop)

    def wifi_command(self, cmd, **kwargs):
        self.assertEqual(cmd[:2], ['iw', 'dev'])
        self.assertEqual(cmd[-1], 'link')  # never activate, scan or change a device
        return self.links.get(cmd[2], 'Not connected.')

    def device(self, name, driver, mac, kind='1', bssid=None):
        dev = self.net / name
        (dev / 'wireless').mkdir(parents=True)
        (dev / 'device').mkdir()
        (dev / 'type').write_text(kind)
        (dev / 'address').write_text(mac)
        target = self.root / driver
        target.mkdir(exist_ok=True)
        (dev / 'device/driver').symlink_to(target)
        if bssid:
            self.links[name] = f'Connected to {bssid}\nSSID: Demo\nfreq: 5180.0\n'
        return dev

    def test_both_radios_and_different_associated_aps_are_reported(self):
        self.device('wlan1', 'brcmfmac', '2c:cf:67:3f:91:31', bssid='aa:bb:cc:dd:ee:01')
        self.device('wlan0', 'iwlwifi', '20:bd:1d:d9:40:81', bssid='aa:bb:cc:dd:ee:02')
        report = status.build_status_report()
        control, payload = (report['wifi_interfaces'][r] for r in ('control', 'payload'))
        self.assertEqual(control['iface'], 'wlan1')
        self.assertEqual(payload['iface'], 'wlan0')
        self.assertNotEqual(control['assoc_bssid'], payload['assoc_bssid'])
        self.assertEqual(report['wifi_status']['iface'], 'wlan0')

    def test_disconnected_and_monitor_ax210_keep_mac_without_claiming_association(self):
        for kind in ('1', '803'):
            with self.subTest(kind=kind):
                if not (self.net / 'wlP1p1s0').exists():
                    self.device('wlP1p1s0', 'iwlwifi', '20:bd:1d:d9:40:81', kind=kind)
                    self.device('wlan0', 'brcmfmac', '2c:cf:67:3f:91:31', bssid='aa:bb:cc:dd:ee:01')
                (self.net / 'wlP1p1s0/type').write_text(kind)
                self.links['wlP1p1s0'] = 'command failed: Operation not supported (-95)'
                report = status.build_status_report()
                payload = report['wifi_interfaces']['payload']
                self.assertEqual(payload['iface_mac'], '20:bd:1d:d9:40:81')
                self.assertFalse(payload['connected'])
                self.assertEqual(payload['assoc_bssid'], '')
                self.assertEqual(report['wifi_status']['iface'], 'wlan0')

    def test_missing_or_ambiguous_radio_is_unknown_without_role_fallback(self):
        self.device('wlan0', 'brcmfmac', '2c:cf:67:3f:91:31')
        self.assertEqual(status.build_status_report()['wifi_interfaces']['payload']['iface_mac'], '')
        self.device('ax0', 'iwlwifi', '20:bd:1d:d9:40:81')
        self.device('ax1', 'iwlwifi', '20:bd:1d:d9:40:82')
        self.assertEqual(status.build_status_report()['wifi_interfaces']['payload']['iface_mac'], '')

    def test_cloned_image_reads_mac_from_current_hardware(self):
        dev = self.device('wlan0', 'brcmfmac', '2c:cf:67:3f:91:31')
        self.assertEqual(status.build_status_report()['wifi_interfaces']['control']['iface_mac'], '2c:cf:67:3f:91:31')
        (dev / 'address').write_text('2c:cf:67:3f:83:02')
        self.assertEqual(status.build_status_report()['wifi_interfaces']['control']['iface_mac'], '2c:cf:67:3f:83:02')


if __name__ == '__main__':
    unittest.main()
