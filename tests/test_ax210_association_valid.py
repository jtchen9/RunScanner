"""Offline tests: no real radio, service, network or database access."""
import subprocess
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from robot import status_report as sr


CONNECTED = "Connected to 02:aa:bb:cc:dd:ee (on ax0)\n\tSSID: test\n\tfreq: 5180\n"
DISCONNECTED = "Not connected.\n"


class AssociationTests(unittest.TestCase):
    def setUp(self):
        self.link = CONNECTED
        self.modes = ["managed", "managed"]
        self.links = 0
        self.selector = Mock(side_effect=self.select)
        self.sta = SimpleNamespace(desired_state=Mock(return_value={"mode": "associated"}),
                                   ipv4_addresses=Mock(return_value=[]))
        modules = {"tools.scanner_control_wifi": SimpleNamespace(control_selection=self.selector),
                   "robot.network.sta_wifi": self.sta}
        for ctx in (patch.dict("sys.modules", modules),
                    patch.object(sr.subprocess, "check_output", side_effect=self.read),
                    patch.object(sr, "get_iface_mac", return_value="02:00:00:00:00:01"),
                    patch.object(sr, "NET_ROOT", Mock(iterdir=Mock(return_value=[]))),
                    patch.object(sr, "get_scan_status", return_value={}),
                    patch.object(sr, "get_voice_status", return_value={})):
            ctx.start()
            self.addCleanup(ctx.stop)

    def select(self, driver):
        return {"interface": "ax0" if driver == "iwlwifi" else "native"}

    def read(self, cmd, **kwargs):
        self.assertEqual(cmd[:2], ["iw", "dev"])
        if cmd == ["iw", "dev"]:
            mode = self.modes.pop(0)
            if mode.startswith("phy#") or not mode:
                return mode
            return "phy#1\n\tInterface ax0\n\t\ttype " + mode + "\n"
        if cmd[2] == "native":
            return CONNECTED.replace("ax0", "native")
        self.assertEqual(cmd[3], "link")
        self.links += 1
        if isinstance(self.link, Exception):
            raise self.link
        return self.link

    def snapshot(self):
        report = sr.build_status_report()
        self.assertNotIn("association_valid", report["wifi_status"])
        self.assertNotIn("association_valid", report["wifi_interfaces"]["control"])
        return report["wifi_interfaces"]["payload"]

    def test_connected_without_ipv4(self):
        p = self.snapshot()
        self.assertIs(p["association_valid"], True)
        self.assertTrue(p["connected"])
        self.assertEqual((p["assoc_bssid"], p["freq_mhz"]), ("02:aa:bb:cc:dd:ee", 5180))
        self.assertEqual(self.links, 1)

    def test_disconnected_with_control_connected(self):
        self.link = DISCONNECTED
        r = sr.build_status_report()
        self.assertEqual(r["wifi_status"]["iface"], "native")
        p = r["wifi_interfaces"]["payload"]
        self.assertIs(p["association_valid"], True)
        self.assertFalse(p["connected"])
        self.assertEqual(p["assoc_bssid"], "")
        self.assertIsNone(p["freq_mhz"])

    def test_unknown(self):
        for link in ("", "unknown", "Connected to aa:bx", CONNECTED + DISCONNECTED,
                     CONNECTED * 2, CONNECTED.replace("02:", "01:"),
                     subprocess.TimeoutExpired("iw", 1), OSError("no iw"),
                     subprocess.CalledProcessError(1, "iw", output=DISCONNECTED)):
            with self.subTest(link=link):
                self.link = link
                self.modes = ["managed", "managed"]
                p = self.snapshot()
                self.assertIs(p["association_valid"], False)
                self.assertEqual(p["assoc_bssid"], "")
                self.assertIsNone(p["freq_mhz"])

    def test_mode_and_transition(self):
        for modes in (["monitor"], ["managed", "monitor"], ["unknown"]):
            self.modes = modes
            self.link = DISCONNECTED
            self.assertIs(self.snapshot()["association_valid"], False)

    def test_missing_interface(self):
        for failure in ({"interface": "", "error": "missing"}, OSError("missing")):
            self.selector.side_effect = [self.select("brcmfmac"), failure]
            p = self.snapshot()
            self.assertIs(p["association_valid"], False)
            self.assertEqual(p["error"], "missing")

    def test_profile_error(self):
        self.sta.desired_state.side_effect = RuntimeError("profile")
        p = self.snapshot()
        self.assertIs(p["association_valid"], True)
        self.assertEqual(p["sta_status_error"], "profile")

    def test_monitor_only_fallback(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as root:
            dev = Path(root) / "ax0"
            (dev / "device").mkdir(parents=True)
            (dev / "type").write_text("803")
            self.selector.side_effect = [self.select("brcmfmac"), {"interface": "", "error": "no STA"}]
            self.link = DISCONNECTED
            self.modes = ["monitor"]
            with patch.object(sr, "NET_ROOT", Path(root)), patch.object(
                Path, "resolve", return_value=Path("iwlwifi")
            ):
                p = self.snapshot()
            self.assertEqual(p["iface_mac"], "02:00:00:00:00:01")
            self.assertIs(p["association_valid"], False)

    def test_ipv4_error(self):
        self.sta.ipv4_addresses.side_effect = subprocess.TimeoutExpired("ip", 1)
        self.link = DISCONNECTED
        p = self.snapshot()
        self.assertIs(p["association_valid"], True)
        self.assertIn("sta_status_error", p)

    def test_parallel_monitor_on_payload_radio(self):
        self.link = DISCONNECTED
        sta = "phy#1\n\tInterface ax0\n\t\ttype managed\n"
        mon = "\tInterface axcap123\n\t\ttype monitor\n"
        for before, after, expected in (
            (sta, mon, False), (mon, sta, False), (sta, "", True)
        ):
            # Test both interface orders, then restoration.
            radio = "phy#1\n" + (before + after).replace("phy#1\n", "")
            self.modes = [radio, radio]
            p = self.snapshot()
            self.assertIs(p["association_valid"], expected)
            self.assertFalse(p["connected"])
            self.assertEqual(p["iface_mac"], "02:00:00:00:00:01")

    def test_monitor_appears_during_link_read(self):
        self.link = DISCONNECTED
        self.modes = ["managed", "phy#1\n Interface ax0\n type managed\n Interface axcap1\n type monitor\n"]
        self.assertIs(self.snapshot()["association_valid"], False)

    def test_monitor_on_other_radio(self):
        other = "phy#0\n Interface mon0\n type monitor\n"
        sta = "phy#1\n Interface ax0\n type managed\n"
        self.modes = [other + sta, sta + other]
        self.assertIs(self.snapshot()["association_valid"], True)

    def test_invalid_inventory(self):
        for inventory in ("", "phy#0\n Interface native\n type managed\n"):
            self.modes = [inventory]
            self.assertIs(self.snapshot()["association_valid"], False)
