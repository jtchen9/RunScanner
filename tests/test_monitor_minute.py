import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import robot.network.monitor_minute as minute
import robot.uploader as upload
from ax210_radio import RadioBusy


class MinuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for obj, name, value in [(minute, 'ROOT', self.root), (minute, 'PENDING', self.root/'pending'),
                                  (minute, 'LATEST', self.root/'latest.json'),
                                  (minute, 'CAPTURES', self.root/'captures'),
                                  (upload, 'PENDING', self.root/'pending')]:
            p = patch.object(obj, name, value); p.start(); self.addCleanup(p.stop)
        self.result = {'report': {'status': 'completed', 'restore_ok': True, 'iface': 'ax0'},
                       'session': str(self.root/'captures/test'),
                       'measurements': {'schema': 'ax210-monitor-survey-1', 'normalization_applied': False,
                                        'entries': [{'rssi_0': {'samples': 2, 'mean_power_dbm': -50},
                                                     'rssi_1': {'samples': 0, 'mean_power_dbm': None}}]}}

    def test_minute_grid_skips_overruns_and_repeated_minutes(self):
        def target(previous, times):
            with patch('shared.timing.time.time', side_effect=times), \
                 patch('shared.timing.time.monotonic', side_effect=times), \
                 patch('shared.timing.time.sleep'):
                return minute.next_survey(previous)
        self.assertEqual(target(None, [7, 60])['scheduled_epoch'], 60)
        late = target(60, [123, 180])
        self.assertEqual((late['scheduled_epoch'], late['skipped_slots']), (180, 1))
        self.assertEqual(target(180, [119, 120, 180, 240])['scheduled_epoch'], 240)

    def test_once_is_immediate_and_periodic_is_not_a_counter(self):
        with patch.object(minute, 'run_survey', return_value=self.result), \
             patch.object(minute.os, 'geteuid', return_value=0), \
             patch.object(minute, 'next_survey') as wait:
            minute.main('once')
            wait.assert_not_called()
            saved = json.loads(next(minute.PENDING.glob('*.json')).read_text())
            self.assertEqual(saved['trigger'], 'once')
            periodic = minute.collect(120, slot={'scheduled_epoch': 120})
            self.assertEqual(periodic['trigger'], 'periodic')
            self.assertEqual(periodic['scheduled_epoch'], 120)
            self.assertGreater(periodic['started_epoch'], 120)

    def test_live_primaries_and_per_band_fallback(self):
        from ax210_monitor.survey import validate
        with patch.object(minute, 'CHANNEL_FILE', self.root/'plan'), patch.object(minute.time, 'monotonic') as clock:
            def plan():
                return validate(minute.scan_config())['profiles']
            clock.return_value = 10
            minute.update_channels({'2412': 30, '5180': 10, '5200': 30, '6115': 30})
            self.assertEqual([p['primary_mhz'] for p in plan()], [2412, 5180, 5200, 6115])
            clock.return_value = 21
            self.assertEqual([p['primary_mhz'] for p in plan()], [2412, 5200, 6115])
            minute.update_channels({'5220': 30})
            self.assertEqual([p['primary_mhz'] for p in plan()], [2412, 5220, 6115])
            self.assertTrue(plan()[1]['controller_primary'])
            clock.return_value = 52
            self.assertEqual(plan(), minute.CONFIG['profiles'])

    def test_report_is_durable_and_missing_branch_stays_missing(self):
        with patch.object(minute, 'run_survey', return_value=self.result) as run:
            report = minute.collect()
        run.assert_called_once_with(minute.CONFIG, details=True, make_archive=False)
        saved = json.loads(next(minute.PENDING.glob('*.json')).read_text())
        self.assertEqual(saved, report)
        self.assertIsNone(saved['measurements']['entries'][0]['rssi_1']['mean_power_dbm'])

    def test_busy_creates_explicit_empty_report_not_previous_measurements(self):
        with patch.object(minute, 'run_survey', return_value=self.result):
            old = minute.collect()
        with patch.object(minute, 'run_survey', side_effect=RadioBusy('busy')):
            new = minute.collect()
        self.assertEqual(new['status'], 'skipped_busy')
        self.assertEqual(new['measurements']['entries'], [])
        self.assertNotEqual(old['report_id'], new['report_id'])
        self.assertEqual(len(list(minute.PENDING.glob('*.json'))), 2)

    def test_upload_retains_on_network_error_wrong_receipt_and_removes_matching_ack(self):
        with patch.object(minute, 'run_survey', return_value=self.result):
            report = minute.collect()
        request, log = Mock(), Mock()
        request.side_effect = OSError('offline')
        self.assertEqual(upload.upload_pending('http://nms', 'echo', request, log), 0)
        request.side_effect = None
        request.return_value.json.return_value = {'status': 'accepted', 'report_id': 'wrong'}
        self.assertEqual(upload.upload_pending('http://nms', 'echo', request, log), 0)
        request.return_value.json.return_value = {'status': 'accepted', 'report_id': report['report_id']}
        self.assertEqual(upload.upload_pending('http://nms', 'echo', request, log), 1)
        self.assertFalse(list(minute.PENDING.glob('*.json')))

    def test_restore_failure_waits_for_next_slot_and_stop_interrupts_wait(self):
        with patch.object(minute, 'collect', return_value={'status': 'restore_failed', 'restore_ok': False}) as capture, \
             patch.object(minute.os, 'geteuid', return_value=0), \
             patch.object(minute, 'next_survey', side_effect=[{'scheduled_epoch': 120}, KeyboardInterrupt]) as wait:
            with self.assertRaises(KeyboardInterrupt):
                minute.main('loop')
        capture.assert_called_once()
        self.assertEqual(wait.call_args.args, (120,))
        self.assertEqual(capture.call_args.args[0], 120)

    def test_cancelled_survey_is_saved_before_interruption_propagates(self):
        self.result['report'].update(status='interrupted', restore_ok=True)
        with patch.object(minute, 'run_survey', return_value=self.result):
            with self.assertRaises(KeyboardInterrupt):
                minute.collect()
        saved = json.loads(next(minute.PENDING.glob('*.json')).read_text())
        self.assertEqual(saved['status'], 'interrupted')
        self.assertTrue(saved['restore_ok'])

    def test_cancelled_survey_with_restore_failure_still_honors_stop(self):
        # Keep the failure report/intent, but never restart a cancelled runner.
        self.result['report'].update(status='restore_failed', restore_ok=False)
        self.result['report']['error'] = 'KeyboardInterrupt: '
        with patch.object(minute, 'run_survey', return_value=self.result), \
             patch.object(minute, 'next_survey', return_value={'scheduled_epoch': 120}), \
             patch.object(minute.os, 'geteuid', return_value=0):
            with self.assertRaises(KeyboardInterrupt):
                minute.main('loop')
        saved = json.loads(next(minute.PENDING.glob('*.json')).read_text())
        self.assertEqual(saved['status'], 'restore_failed')
        self.assertFalse(saved['restore_ok'])

    def test_only_three_raw_sessions_retained_without_deleting_pending_reports(self):
        minute.directories()
        for i in range(5):
            p = minute.CAPTURES / ('monitor_' + str(i)); p.mkdir()
            (p/'test.pcap').write_bytes(b'pcap')
        with patch.object(minute, 'run_survey', return_value=self.result):
            minute.collect()
        self.assertEqual(len(list(minute.CAPTURES.glob('monitor_*'))), 3)
        self.assertEqual(len(list(minute.PENDING.glob('*.json'))), 1)


if __name__ == '__main__':
    unittest.main()
