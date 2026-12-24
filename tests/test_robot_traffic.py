import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ax210_radio
config = types.ModuleType('config')
config.TRAFFIC_STATE_DIR = Path('/unused')
config.TRAFFIC_IPERF3_BIN = '/usr/bin/iperf3'
config.get_ax210_iface = lambda: 'ax210'
config.local_ts = lambda: '2026-10-22-16:00:00'
status = types.ModuleType('robot.status_report')
status.get_wifi_status = lambda iface: {'iface': iface, 'connected': True}
sys.modules['config'] = config
sys.modules['robot.status_report'] = status
spec = importlib.util.spec_from_file_location('robot.handlers.traffic', ROOT / 'robot/handlers/traffic.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ARGS = dict(session_id='S1', server_host='example.test', server_port=5201,
            duration_sec=180, report_interval_sec=60, reverse=True,
            protocol='udp', ac='bk', bitrate='5M', packet_size=1200)

@unittest.skipUnless(sys.platform == 'linux', 'Linux robot process lifecycle')
class TrafficTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        m.TRAFFIC_STATE_DIR = Path(self.tmp.name)
        self.radio_patch = patch.object(ax210_radio, 'LOCK_DIR', Path(self.tmp.name) / 'locks')
        self.radio_patch.start()
    def tearDown(self):
        self.assertFalse(m._RUNNING)
        self.radio_patch.stop()
        self.tmp.cleanup()
    def wait_result(self):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            records = m.pending_records()
            results = [r for r in records if r['kind'] == 'result']
            if results and not m._RUNNING:
                return results[0]
            time.sleep(.01)
        self.fail('no completed result')
    def fake_prepare(self, body):
        return ([sys.executable, '-c', body], {'duration_sec': 1, 'wifi_start': {'iface': 'ax210'}, 'reverse': True})
    def test_absolute_launch_nonblocking_and_no_early_process(self):
        prepared = self.fake_prepare('print("{}")')
        prepared[1]['wifi_start']['assoc_bssid'] = '00:11:22:33:44:55'
        target = time.time() + .38
        with patch.object(m, '_prepare', return_value=prepared), patch.object(m, '_authorized', return_value=True):
            self.assertTrue(m.start_session('alpha', ARGS, 'timed', target=target)[0])
            self.assertLess(time.time(), target)
            self.assertFalse(m.pending_records())
            self.assertTrue(m.start_session('alpha', ARGS, 'timed', target=target)[0])
            result = self.wait_result()
        timing = result['traffic_timing']
        self.assertEqual(result['status'], 'ok')
        self.assertGreaterEqual(timing['spawn_requested_epoch'], target)
        self.assertGreaterEqual(timing['process_completed_epoch'], timing['process_started_epoch'])
        self.assertEqual(len([r for r in m.pending_records() if r['kind']=='event']), 1)

    def test_revoked_before_launch_and_radio_busy(self):
        prepared = self.fake_prepare('print("{}")')
        prepared[1]['wifi_start']['assoc_bssid'] = '00:11:22:33:44:55'
        with patch.object(m, '_prepare', return_value=prepared), patch.object(m, '_authorized', return_value=False), patch.object(m.subprocess, 'Popen') as child:
            m.start_session('alpha', ARGS, 'revoked', target=time.time()+.2)
            self.assertEqual(self.wait_result()['traffic_timing']['state'], 'cancelled')
            m.acknowledge_records([r['record_id'] for r in m.pending_records()])
            with ax210_radio.RadioLease('scan'):
                m.start_session('alpha', ARGS, 'busy', target=time.time()+.05, grace=.05)
                self.assertEqual(self.wait_result()['traffic_timing']['state'], 'missed')
            child.assert_not_called()

    def test_cancel_armed_and_expired(self):
        with patch.object(m.subprocess, 'Popen') as child:
            m.start_session('alpha', ARGS, 'cancel', target=time.time()+15)
            self.assertTrue(m.stop_session('alpha', ARGS)[0])
            result = self.wait_result()
            self.assertEqual(result['traffic_timing']['state'], 'cancelled')
            m.acknowledge_records([r['record_id'] for r in m.pending_records()])
            m.start_session('alpha', ARGS, 'late', target=time.time()-5)
            self.assertEqual(self.wait_result()['traffic_timing']['state'], 'missed')
            child.assert_not_called()

    def test_udp_receiver_options_and_partial_tail(self):
        addresses = json.dumps([{'addr_info':[dict(family='inet', scope='global', local='192.0.2.3')]}])
        with patch.object(m.subprocess, 'check_output', return_value=addresses):
            for up in (True, False):
                cmd, _ = m._prepare(dict(ARGS, reverse=up, _validation=True))
                self.assertEqual(cmd[cmd.index('-i')+1], '60' if up else '10')
                self.assertEqual('--get-server-output' in cmd, up)
                self.assertEqual('-R' in cmd, not up)
                tail = dict(start=60, end=61.25, bytes=1200, lost_packets=1, jitter_ms=.7)
                raw = {'intervals':[{'sum':tail}]}
                ev = m._interval_evidence({'server_output_json':raw} if up else raw, up)
                self.assertEqual(ev['intervals'], [tail])
        self.assertFalse(m._interval_evidence({}, True)['available'])

    def test_directions_and_ax210_binding(self):
        addresses = json.dumps([{'addr_info': [{'family': 'inet', 'scope': 'global', 'local': '192.0.2.3'}]}])
        with patch.object(m.subprocess, 'check_output', return_value=addresses):
            for protocol in ('tcp', 'udp'):
                for reverse in (True, False):
                    with self.subTest(protocol=protocol, reverse=reverse):
                        cmd, meta = m._prepare({**ARGS, 'protocol': protocol, 'reverse': reverse})
                        self.assertEqual('-R' in cmd, not reverse)
                        self.assertEqual(cmd[cmd.index('--bind-dev') + 1], 'ax210')
                        self.assertEqual(cmd[cmd.index('-B') + 1], '192.0.2.3')
                        self.assertEqual(meta['iperf_reverse'], not reverse)
    def test_nonblocking_duplicate_and_durable_result(self):
        command = self.fake_prepare('import time; time.sleep(.2); print(\'{"end": {}}\')')
        with patch.object(m, '_prepare', return_value=command):
            before = time.monotonic()
            self.assertTrue(m.start_session('alpha', ARGS, 'cmd1')[0])
            self.assertLess(time.monotonic() - before, .15)
            self.assertTrue(m.start_session('alpha', ARGS, 'cmd1')[0])
            self.assertFalse(m.start_session('alpha', ARGS, 'cmd2')[0])
            result = self.wait_result()
            self.assertTrue(m.start_session('alpha', ARGS, 'cmd1')[0])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len([r for r in m.pending_records() if r['kind'] == 'result']), 1)
        self.assertEqual(m.pending_records(), m.pending_records())
        m.acknowledge_records([result['record_id'], '../bad'])
        self.assertFalse(any(r['kind'] == 'result' for r in m.pending_records()))
    def test_json_error_is_failure(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('print(\'{"error":"busy"}\')')):
            self.assertTrue(m.start_session('alpha', ARGS, 'cmd3')[0])
            self.assertEqual(self.wait_result()['status'], 'error')
    def test_exit_failure_even_with_valid_json(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('import sys; print(\'{"end":{}}\'); sys.exit(1)')):
            m.start_session('alpha', ARGS, 'cmd4')
            self.assertEqual(self.wait_result()['status'], 'error')
    def test_stop_and_other_session_untouched(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('import time; time.sleep(20)')):
            m.start_session('alpha', ARGS, 'cmd5')
            m.start_session('bravo', ARGS, 'cmd6')
            self.assertTrue(m.stop_session('alpha', ARGS)[0])
            self.assertIsNone(m._RUNNING[('bravo', 'S1')]['proc'].poll())
            self.assertTrue(m.stop_session('bravo', ARGS)[0])
            self.assertEqual(self.wait_result()['status'], 'stopped')
    def test_launch_failure_recorded(self):
        command, metadata = self.fake_prepare('')
        with patch.object(m, '_prepare', return_value=(['/no/such/iperf3'], metadata)):
            self.assertFalse(m.start_session('alpha', ARGS, 'cmd7')[0])
        self.assertEqual(self.wait_result()['status'], 'error')
    def test_invalid_arguments_fail_before_process(self):
        with patch.object(m.subprocess, 'Popen') as popen:
            self.assertFalse(m.start_session('alpha', {**ARGS, 'reverse': 'false'}, 'cmd8')[0])
            popen.assert_not_called()
        self.assertEqual(self.wait_result()['status'], 'error')

    def test_busy_retry_uses_next_port(self):
        def prepare(args):
            port = args['server_port']
            body = 'print(\'{"error":"the server is busy running a test. try again later"}\')' if port == 5201 else 'print(\'{"end": {}}\')'
            command, metadata = self.fake_prepare(body)
            metadata['server_port'] = port
            return command, metadata
        with patch.object(m, '_prepare', side_effect=prepare) as prepare_mock:
            m.start_session('alpha', {**ARGS, 'server_ports': [5201, 5202]}, 'retry1')
            result = self.wait_result()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['server_port'], 5202)
        self.assertEqual([a['server_port'] for a in result['attempts']], [5201, 5202])
        self.assertEqual(prepare_mock.call_count, 2)

    def test_nonbusy_failure_does_not_retry(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('print(\'{"error":"connection refused"}\')')) as prepare_mock:
            m.start_session('alpha', {**ARGS, 'server_ports': [5201, 5202]}, 'retry2')
            self.assertEqual(self.wait_result()['status'], 'error')
        self.assertEqual(prepare_mock.call_count, 1)

    def test_scan_blocks_payload_without_blocking_caller(self):
        scan = ax210_radio.RadioLease('scan')
        self.assertTrue(scan.try_acquire())
        with patch.object(m, '_prepare', return_value=self.fake_prepare('print(\'{"end": {}}\')')) as prepare:
            try:
                before = time.monotonic()
                ok, detail = m.start_session('alpha', ARGS, 'queued')
                self.assertTrue(ok)
                self.assertIn('waiting', detail)
                self.assertLess(time.monotonic() - before, .15)
                time.sleep(.1)
                prepare.assert_not_called()
                self.assertFalse(m.pending_records())
                self.assertTrue(m.start_session('alpha', ARGS, 'queued')[0])
                self.assertFalse(m.start_session('alpha', ARGS, 'other-command')[0])
            finally:
                scan.close()
            result = self.wait_result()
            self.assertEqual(result['status'], 'ok')
            prepare.assert_called_once()
        with ax210_radio.RadioLease('scan'):
            pass

    def test_stop_queued_session_never_launches(self):
        with ax210_radio.RadioLease('scan'), patch.object(m, '_prepare') as prepare:
            self.assertTrue(m.start_session('alpha', ARGS, 'cancel-queued')[0])
            self.assertTrue(m.stop_session('alpha', ARGS)[0])
            result = self.wait_result()
            prepare.assert_not_called()
            self.assertEqual(result['status'], 'stopped')
            self.assertIsNone(result['started_at'])
            self.assertIsNone(result['returncode'])
        with ax210_radio.RadioLease('scan'):
            pass

    def test_queued_session_times_out_without_launching(self):
        with ax210_radio.RadioLease('scan'), patch.object(m, '_prepare') as prepare, \
                patch.object(m, 'RADIO_WAIT_SECONDS', .08):
            self.assertTrue(m.start_session('alpha', ARGS, 'queue-timeout')[0])
            result = self.wait_result()
            prepare.assert_not_called()
            self.assertEqual(result['status'], 'error')
            self.assertIn('radio wait limit', result['detail'])
        with ax210_radio.RadioLease('scan'):
            pass

    def test_concurrent_payloads_block_scan_until_both_stop(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('import time; time.sleep(20)')):
            m.start_session('alpha', ARGS, 'shared-a')
            m.start_session('bravo', ARGS, 'shared-b')
            with self.assertRaises(ax210_radio.RadioBusy):
                with ax210_radio.RadioLease('scan'):
                    pass
            m.stop_session('alpha', ARGS)
            deadline = time.monotonic() + 3
            while ('alpha', 'S1') in m._RUNNING and time.monotonic() < deadline:
                time.sleep(.01)
            with self.assertRaises(ax210_radio.RadioBusy):
                with ax210_radio.RadioLease('scan'):
                    pass
            m.stop_session('bravo', ARGS)
            self.wait_result()
        with ax210_radio.RadioLease('scan'):
            pass

    def test_retry_retains_radio_lease(self):
        def prepare(args):
            with self.assertRaises(ax210_radio.RadioBusy):
                with ax210_radio.RadioLease('scan'):
                    pass
            body = 'print(\'{"error":"server is busy"}\')' if args['server_port'] == 5201 else 'print(\'{"end":{}}\')'
            return self.fake_prepare(body)
        with patch.object(m, '_prepare', side_effect=prepare):
            m.start_session('alpha', {**ARGS, 'server_ports': [5201, 5202]}, 'lease-retry')
            self.assertEqual(self.wait_result()['status'], 'ok')
        with ax210_radio.RadioLease('scan'):
            pass

    def test_launch_failure_releases_radio(self):
        with patch.object(m, '_prepare', side_effect=ValueError('no AX210 address')):
            self.assertFalse(m.start_session('alpha', ARGS, 'failed-lease')[0])
        with ax210_radio.RadioLease('scan'):
            pass

    def test_watcher_failure_terminates_child_before_unlocking(self):
        real_popen = m.subprocess.Popen
        children = []
        def popen(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            children.append(proc)
            communicate = proc.communicate
            first = True
            def fail_once(*args, **kwargs):
                nonlocal first
                if first:
                    first = False
                    raise RuntimeError('simulated pipe failure')
                return communicate(*args, **kwargs)
            proc.communicate = fail_once
            return proc
        with patch.object(m, '_prepare', return_value=self.fake_prepare('import time; time.sleep(20)')), \
                patch.object(m.subprocess, 'Popen', side_effect=popen):
            m.start_session('alpha', ARGS, 'watcher-failure')
            self.assertEqual(self.wait_result()['status'], 'error')
        self.assertIsNotNone(children[0].poll())
        with ax210_radio.RadioLease('scan'):
            pass

    def test_rejection_preserves_record(self):
        with patch.object(m, '_prepare', return_value=self.fake_prepare('print(\'{"end": {}}\')')):
            m.start_session('alpha', ARGS, 'reject1')
            result = self.wait_result()
        m.quarantine_records([{'record_id': result['record_id'], 'detail': 'unknown execution'}])
        self.assertFalse(any(r['record_id'] == result['record_id'] for r in m.pending_records()))
        stored = json.loads((m.TRAFFIC_STATE_DIR / 'rejected' / (result['record_id'] + '.json')).read_text())
        self.assertEqual(stored['raw'], result['raw'])

if __name__ == '__main__':
    unittest.main()
