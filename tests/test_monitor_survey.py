"""Offline packet fixtures and simulated radio transitions; never touch real Wi-Fi."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ax210_radio
from ax210_monitor import capture, results, survey
from ax210_monitor.radiotap import decode, LAYOUT

PROFILE = {'primary_mhz': 5180, 'width_mhz': 80, 'center_mhz': 5210}
AP = bytes.fromhex('ae919bfffb60')


def packet(chains=((0, -40), (1, -45)), scalar=-39, fcs=True, corrupt=False,
           subtype=8, rate=12, channel=36, ssid=b'fixture', antenna_in_first=False):
    first = [(1, bytes([16 if fcs else 0])), (2, bytes([rate])),
             (3, struct.pack('<HH', 5180, 0)), (5, struct.pack('b', scalar))]
    namespaces = [first] + [[(5, struct.pack('b', value)), (11, bytes([ant]))] for ant, value in chains]
    if antenna_in_first:
        namespaces = [first + [(11, b'\x01')]]
    words = [sum(1 << k for k, _ in fields) | ((1 << 29) | (1 << 31) if i + 1 < len(namespaces) else 0)
             for i, fields in enumerate(namespaces)]
    rt = bytearray(struct.pack('<BBH', 0, 0, 0) + struct.pack('<' + 'I' * len(words), *words))
    for fields in namespaces:
        for index, data in fields:
            alignment, _ = LAYOUT[index]
            rt.extend(b'\0' * (-len(rt) % alignment))
            rt.extend(data)
    struct.pack_into('<H', rt, 2, len(rt))
    mac = struct.pack('<HH', subtype << 4, 0) + b'\xff' * 6 + AP + AP + struct.pack('<H', 16)
    mac += struct.pack('<QHH', 123456, 100, 0) + bytes([0, len(ssid)]) + ssid + bytes([3, 1, channel])
    crc = struct.pack('<I', zlib.crc32(mac) & 0xffffffff)
    if corrupt:
        crc = bytes([crc[0] ^ 1]) + crc[1:]
    return bytes(rt) + mac + (crc if fcs else b'')


def pcap(packets):
    out = struct.pack('<IHHIIII', 0xa1b2c3d4, 2, 4, 0, 0, 262144, 127)
    for i, packet_bytes in enumerate(packets):
        out += struct.pack('<IIII', 100 + i, 0, len(packet_bytes), len(packet_bytes)) + packet_bytes
    return out


class PacketTests(unittest.TestCase):
    def analyze(self, packets, verified=True):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'test.pcap').write_bytes(pcap(packets))
            output = results.analyze(root, {'captures': [{**PROFILE, 'tuning_verified': verified,
                                                         'files': [{'file': 'test.pcap'}]}]})
            with (root / 'frames.csv').open() as source:
                rows = list(csv.DictReader(source))
            return output, rows

    def test_two_antennas_and_scalar_are_separate(self):
        row = decode(packet(), PROFILE)
        self.assertEqual((row['rssi_dbm'], row['chain0_dbm'], row['chain1_dbm']), (-39, -40, -45))

    def test_missing_antenna_stays_null_and_csv_blank(self):
        output, rows = self.analyze([packet(chains=((1, -51),))])
        entry = output['entries'][0]
        self.assertEqual(entry['rssi_0']['samples'], 0)
        self.assertIsNone(entry['rssi_0']['mean_power_dbm'])
        self.assertEqual(entry['rssi_1']['mean_power_dbm'], -51)
        self.assertEqual(rows[0]['chain0_dbm'], '')
        self.assertEqual(entry['paired_samples'], 0)

    def test_first_namespace_antenna_id_is_honored(self):
        row = decode(packet(antenna_in_first=True), PROFILE)
        self.assertIsNone(row['chain0_dbm'])
        self.assertEqual(row['chain1_dbm'], -39)

    def test_scalar_only_does_not_become_chain_zero(self):
        output, _ = self.analyze([packet(chains=())])
        self.assertEqual(output['counts']['missing_both_chain_signals'], 1)
        self.assertFalse(output['entries'])

    def test_duplicate_antenna_labels_are_not_guessed(self):
        row = decode(packet(chains=((0, -40), (0, -50))), PROFILE)
        self.assertIsNone(row['chain0_dbm'])
        self.assertEqual(row['ambiguous_antennas'], [0])

    def test_bad_and_unknown_fcs_excluded(self):
        output, _ = self.analyze([packet(corrupt=True), packet(fcs=False), packet()])
        self.assertEqual(output['counts']['bad_fcs'], 1)
        self.assertEqual(output['counts']['unverified_fcs'], 1)
        self.assertEqual(output['counts']['accepted_frames'], 1)

    def test_beacons_rates_and_probe_responses_not_mixed(self):
        output, _ = self.analyze([packet(), packet(rate=24), packet(subtype=5)])
        self.assertEqual(len(output['entries']), 3)

    def test_mean_is_in_linear_power(self):
        output, _ = self.analyze([packet(chains=((0, -60),)), packet(chains=((0, -50),))])
        self.assertAlmostEqual(output['entries'][0]['rssi_0']['mean_power_dbm'], -52.5963731051)

    def test_wrong_advertised_channel_excluded(self):
        output, _ = self.analyze([packet(channel=40)])
        self.assertEqual(output['counts']['advertised_channel_mismatch'], 1)

    def test_unverified_tuning_excluded(self):
        output, _ = self.analyze([packet()], verified=False)
        self.assertEqual(output['counts']['unverified_tuning'], 1)

    def test_ssid_bytes_preserved(self):
        output, _ = self.analyze([packet(ssid=b'\xfftest')])
        self.assertEqual(output['entries'][0]['ssid_hex'], 'ff74657374')

    def test_partial_pcap_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            list(results.records(io.BytesIO(pcap([packet()])[:-1])))

    def test_center_frequency_required(self):
        self.assertIsNone(capture.parse_tuning('channel 36 (5180 MHz), width: 80 MHz'))
        self.assertEqual(capture.parse_tuning('channel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz'), (5180, 80, 5210))

    def test_drop_statistics_missing_is_not_zero(self):
        stats = capture.parse_tcpdump_stats('3 packets captured\n0 packets dropped by kernel\n')
        self.assertEqual(stats['dropped_by_kernel'], 0)
        self.assertIsNone(stats['dropped_by_interface'])


class FakeCollector(survey.SurveyCollector):
    last = None

    def __init__(self, cfg):
        self.cfg, self.iface, self.phy = cfg, 'ax', 'phy1'
        self.session = self.events = None
        self.managed = self.connected = True
        self.commands = []
        self.fail_reconnect = False
        self.native_route = 'native'
        FakeCollector.last = self

    def command(self, args, **kwargs):
        self.commands.append(args)
        out, rc = '', 0
        if args == ['iw', 'dev']:
            out = 'phy#1\n Interface ax\nphy#0\n Interface native\n'
        elif args[:3] == ['iw', 'dev', 'native']:
            out = 'Connected to 02:00:00:00:00:01'
        elif args == ['iw', 'dev', 'ax', 'link']:
            out = 'Connected to ae:91:9b:ff:fb:60' if self.connected else 'Not connected.'
        elif args == ['iw', 'dev', 'ax', 'info']:
            out = 'Interface ax\n type managed\n channel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n'
        elif args[:3] == ['nmcli', '-g', 'GENERAL.STATE']:
            out = '100 (connected)' if self.connected else '30 (disconnected)' if self.managed else '10 (unmanaged)'
        elif args[:4] == ['nmcli', '-t', '-f', 'UUID,DEVICE']:
            out = 'original-uuid:ax\n' if self.connected else ''
        elif args[:5] == ['nmcli', 'device', 'set', 'ax', 'managed']:
            self.managed = args[-1] == 'yes'
            if not self.managed:
                self.connected = False
        elif args[:5] == ['nmcli', '--wait', '20', 'connection', 'up']:
            if self.fail_reconnect:
                rc = 1
            else:
                self.connected = True
        elif args[:4] == ['ip', '-j', '-4', 'addr']:
            address = '192.168.11.232' if args[-1] == 'native' else '192.168.11.180'
            out = json.dumps([{'addr_info': [{'family': 'inet', 'scope': 'global', 'local': address}]}])
        elif args[:4] == ['ip', '-j', '-4', 'route']:
            out = json.dumps([{'dev': self.native_route, 'prefsrc': '192.168.11.232'}])
        elif args[:3] == ['iw', 'phy', 'phy1']:
            out = '\n'.join(f'* {f} MHz [36] (22 dBm)' for f in (5180, 5200, 5220, 5240))
        elif args[:4] == ['ip', 'link', 'set', 'dev']:
            (survey.NET / 'ax' / 'flags').write_text('0x1' if args[-1] == 'up' else '0x0')
        return {'command': args, 'rc': rc, 'stdout': out, 'stderr': 'simulated failure' if rc else ''}


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        net = self.root / 'net'
        for iface, driver in [('native', 'brcmfmac'), ('ax', 'iwlwifi')]:
            path = net / iface
            (path / 'device').mkdir(parents=True)
            (path / 'device/driver').symlink_to(self.root / driver)
            (path / 'flags').write_text('0x1')
            (path / 'address').write_text('02:00:00:00:00:01')
        (self.root / 'nms_base.txt').write_text('http://192.168.11.51:8000')
        self.patches = [patch.object(survey, 'NET', net), patch.object(capture, 'NET', net), patch.object(survey, 'BASE', self.root),
                        patch.object(ax210_radio, 'LOCK_DIR', self.root / 'locks'),
                        patch.object(survey, 'control_selection', return_value={'interface': 'native'}),
                        patch.object(survey, 'control_request', return_value=MagicMock())]
        for p in self.patches:
            p.start()
        survey.control_request.return_value.__enter__.return_value.status_code = 200
        self.cfg = {'iface': 'ax', 'root': self.root / 'results', 'profiles': [PROFILE],
                    'dwell_seconds': 1, 'monitor_seconds': 5, 'session_mb': 16, 'min_free_mb': 512}
        self.c = FakeCollector(self.cfg)
        self.c.session = self.root
        self.c.events = self.root / 'commands.jsonl'
        self.original = survey.nm_snapshot(self.c)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_native_preflight(self):
        self.assertEqual(survey.control_preflight(self.c)['iface'], 'native')

    def test_control_route_on_ax210_is_refused(self):
        survey.control_selection.return_value = {'interface': 'ax'}
        with self.assertRaisesRegex(RuntimeError, 'not configured to use native'):
            survey.control_preflight(self.c)
        self.assertTrue(self.c.connected)

    def test_missing_registration_endpoint_is_refused(self):
        (self.root / 'nms_base.txt').unlink()
        with self.assertRaises(FileNotFoundError):
            survey.control_preflight(self.c)
        self.assertTrue(self.c.connected)

    def test_other_netdev_on_ax210_phy_is_refused(self):
        with patch.object(self.c, 'checked', return_value='phy#1\n Interface ax\n Interface extra\n'):
            with self.assertRaisesRegex(RuntimeError, 'Other interfaces'):
                self.c.ensure_dedicated()

    def exercise_restore(self, failure):
        report = {'connection_before': self.original}
        with patch.object(capture.Collector, 'monitor', side_effect=failure):
            if failure:
                with self.assertRaises(type(failure)):
                    self.c.disconnect_and_capture(report)
            else:
                self.c.disconnect_and_capture(report)
        self.assertTrue(self.c.managed)
        self.assertTrue(self.c.connected)
        self.assertTrue(report['restore_ok'])
        self.assertIn(['nmcli', '--wait', '20', 'connection', 'up', 'uuid', 'original-uuid', 'ifname', 'ax'], self.c.commands)
        for command in self.c.commands:
            if 'managed' in command or command[:3] == ['ip', 'link', 'set']:
                self.assertNotIn('native', command)

    def test_restore_after_success(self):
        self.exercise_restore(None)

    def test_restore_after_capture_error(self):
        self.exercise_restore(RuntimeError('tcpdump failed'))

    def test_restore_after_interrupt(self):
        self.exercise_restore(KeyboardInterrupt())

    def test_reconnect_failure_not_reported_as_success(self):
        report = {'connection_before': self.original}
        self.c.fail_reconnect = True
        with patch.object(capture.Collector, 'monitor'):
            self.c.disconnect_and_capture(report)
        self.assertFalse(report['restore_ok'])
        self.assertTrue(self.c.managed)

    def test_actual_capture_engine_refuses_unverified_tuning_and_restores(self):
        report = {'connection_before': self.original, 'plan': [PROFILE],
                  'captures': [], 'attempted_profiles': 0}
        self.cfg['root'].mkdir()
        self.c.cfg['root'] = self.cfg['root']
        with patch.object(capture.sp, 'Popen') as popen, contextlib.redirect_stdout(io.StringIO()):
            # Fake command returns empty monitor info: it must not be accepted.
            self.c.disconnect_and_capture(report)
            popen.assert_not_called()
        self.assertFalse(report['captures'][0]['tuning_verified'])
        self.assertTrue(report['restore_ok'])
        self.assertTrue(self.c.connected)

    def test_actual_capture_engine_restores_when_tcpdump_cannot_start(self):
        report = {'connection_before': self.original, 'plan': [PROFILE],
                  'captures': [], 'attempted_profiles': 0}
        self.cfg['root'].mkdir()
        original_command = self.c.command
        def command(args, **kwargs):
            if len(args) == 4 and args[:2] == ['iw', 'dev'] and args[2].startswith('axcap') and args[-1] == 'info':
                return {'rc': 0, 'stdout': 'channel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz', 'stderr': ''}
            return original_command(args, **kwargs)
        with patch.object(self.c, 'command', side_effect=command), \
                patch.object(capture.sp, 'Popen', side_effect=OSError('tcpdump failed')), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError):
                self.c.disconnect_and_capture(report)
        self.assertTrue(report['restore_ok'])
        self.assertTrue(self.c.connected)

    def test_no_disconnect_if_intent_cannot_be_saved(self):
        with patch.object(self.c, 'save', side_effect=OSError('full disk')):
            with self.assertRaises(OSError):
                self.c.disconnect_and_capture({'connection_before': self.original})
        self.assertTrue(self.c.connected)
        self.assertFalse(any('managed' in c for c in self.c.commands))

    def test_diagnostic_log_error_does_not_prevent_command_result(self):
        self.c.events = self.root / 'missing-directory' / 'commands.jsonl'
        response = {'rc': 0, 'stdout': '', 'stderr': ''}
        with patch.object(survey, 'run', return_value=response):
            self.assertEqual(survey.SurveyCollector.command(self.c, ['fake']), response)
        self.assertTrue(self.c.log_errors)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux lock')
    def test_whole_run_releases_radio_after_restoration(self):
        def fake_monitor(collector, report):
            with self.assertRaises(ax210_radio.RadioBusy):
                with ax210_radio.RadioLease('traffic'):
                    pass
            (collector.session / 'test.pcap').write_bytes(pcap([packet()]))
            report['captures'] = [{**PROFILE, 'tuning_verified': True, 'capture_rc': 0,
                                   'files': [{'file': 'test.pcap'}]}]
        with patch.object(survey, 'SurveyCollector', FakeCollector), \
             patch.object(capture.Collector, 'monitor', fake_monitor), \
             patch.object(survey.os, 'geteuid', return_value=0), \
             patch.object(survey.shutil, 'which', return_value='/fake'), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(survey.run_survey(self.cfg))
        self.assertTrue(FakeCollector.last.connected)
        with ax210_radio.RadioLease('traffic'):
            pass
        manifests = list(self.cfg['root'].glob('*/manifest.json'))
        self.assertEqual(json.loads(manifests[0].read_text())['status'], 'completed')

    def test_invalid_configuration(self):
        with self.assertRaises(ValueError):
            survey.validate({**self.cfg, 'profiles': [{**PROFILE, 'center_mhz': 5230}]})


if __name__ == '__main__':
    unittest.main()
