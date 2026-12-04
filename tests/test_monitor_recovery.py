"""Offline fault injection: no real radios, services, credentials or HTTP."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_monitor_survey as fixtures
from ax210_monitor import capture, survey


class RecoveryTests(unittest.TestCase):
    setUp = fixtures.LifecycleTests.setUp
    tearDown = fixtures.LifecycleTests.tearDown

    def fail_capture_restore(self):
        self.c.fail_reconnect = True
        report = {'connection_before': self.original}
        with patch.object(capture.Collector, 'monitor'), \
             patch.object(survey, 'run', return_value={'rc': 0, 'stdout': 'diagnostic', 'stderr': ''}):
            self.c.disconnect_and_capture(report)
        return report

    def test_failure_preserves_original_profile_and_diagnostics(self):
        report = self.fail_capture_restore()
        intent = json.loads(self.c.recovery_path.read_text())
        self.assertEqual(intent['original']['connection_uuid'], 'original-uuid')
        self.assertTrue(intent['original']['connected'])
        self.assertFalse(report['restore_ok'])
        self.assertEqual(intent['attempts'], 1)
        folder = Path(intent['diagnostics_saved'])
        self.assertTrue((folder / 'diagnostics.json').is_file())
        self.assertTrue((folder / 'restoration.json').is_file())
        self.assertNotIn(folder, list(self.cfg['root'].glob('monitor_*')))

    def new_collector(self, cfg, fail):
        collector = fixtures.FakeCollector(cfg)
        collector.connected = False
        collector.fail_reconnect = fail
        return collector

    def run_slot(self, fail):
        with patch.object(survey, 'SurveyCollector', side_effect=lambda cfg: self.new_collector(cfg, fail)), \
             patch.object(capture.Collector, 'monitor') as monitor, \
             patch.object(survey, 'control_preflight') as preflight, \
             patch.object(survey.os, 'geteuid', return_value=0), \
             patch.object(survey.shutil, 'which', return_value='/fake'):
            result = survey.run_survey(self.cfg, details=True, make_archive=False)
        monitor.assert_not_called()
        preflight.assert_not_called()  # Recovery must not depend on the NMS being up.
        return result

    def test_process_restart_retries_same_profile_without_capture(self):
        self.fail_capture_restore()
        for attempt in (2, 3):
            result = self.run_slot(fail=True)
            self.assertEqual(result['report']['recovery_attempt'], attempt)
            self.assertEqual(result['report']['status'], 'restore_failed')
            self.assertEqual(result['measurements']['entries'], [])
            activations = [c for c in fixtures.FakeCollector.last.commands if c[:2] == ['nmcli', '--wait']]
            self.assertEqual(len(activations), 1)
            self.assertIn('original-uuid', activations[0])
        self.assertEqual(len(list((self.root / 'monitor_reports/recovery').glob('incident_*'))), 1)

    def test_recovery_success_clears_intent_and_allows_next_capture(self):
        self.fail_capture_restore()
        result = self.run_slot(fail=False)
        self.assertEqual(result['report']['status'], 'recovery_complete')
        self.assertTrue(result['report']['restore_ok'])
        self.assertFalse(self.c.recovery_path.exists())
        c = fixtures.FakeCollector(self.cfg)
        c.session, c.events = self.root, self.root / 'commands.jsonl'
        self.assertFalse(c.recover_pending({}))
        with patch.object(capture.Collector, 'monitor') as monitor:
            c.disconnect_and_capture({'connection_before': survey.nm_snapshot(c)})
        monitor.assert_called_once()

    def test_bad_intent_never_starts_capture(self):
        self.fail_capture_restore()
        original = self.c.recovery_path.read_text()
        for value in ('not json', json.dumps({'schema': 1, 'iface': 'wrong', 'phy': 'phy1'})):
            self.c.recovery_path.write_text(value)
            result = self.run_slot(fail=False)
            self.assertEqual(result['report']['status'], 'failed')
            self.assertEqual(self.c.recovery_path.read_text(), value)
        self.c.recovery_path.write_text(original)

    def test_wrong_adapter_monitor_is_not_deleted(self):
        self.fail_capture_restore()
        intent = json.loads(self.c.recovery_path.read_text())
        intent['monitor_interface'] = 'axcapdead'
        self.c.recovery_path.write_text(json.dumps(intent))
        monitor = survey.NET / 'axcapdead'
        monitor.mkdir()
        (monitor / 'phy80211').symlink_to(self.root / 'phy9')
        result = self.run_slot(fail=False)
        self.assertFalse(result['report']['restore_ok'])
        self.assertFalse(any(c[-1:] == ['del'] for c in fixtures.FakeCollector.last.commands))
        self.assertTrue(self.c.recovery_path.exists())

    def test_missing_ipv4_is_not_recovery_success(self):
        self.fail_capture_restore()
        with patch.object(survey, 'ipv4_addresses', return_value=[]):
            result = self.run_slot(fail=False)
        self.assertFalse(result['report']['restore_ok'])
        self.assertTrue(self.c.recovery_path.exists())

    def test_stop_during_recovery_keeps_intent(self):
        self.fail_capture_restore()
        with patch.object(survey, 'nm_snapshot', side_effect=KeyboardInterrupt):
            result = self.run_slot(fail=False)
        self.assertTrue(result['report']['error'].startswith('KeyboardInterrupt:'))
        self.assertTrue(self.c.recovery_path.exists())

    def test_journal_failure_does_not_prevent_later_recovery(self):
        self.c.fail_reconnect = True
        report = {'connection_before': self.original}
        with patch.object(capture.Collector, 'monitor'), \
             patch.object(survey, 'run', side_effect=OSError('journal unavailable')):
            self.c.disconnect_and_capture(report)
        self.assertIn('journal unavailable', report['recovery_diagnostics_error'])
        self.assertTrue(self.run_slot(fail=False)['report']['restore_ok'])

    def test_intent_write_failure_does_not_disconnect(self):
        with patch.object(self.c, 'write_recovery', side_effect=OSError('full disk')):
            with self.assertRaises(OSError):
                self.c.disconnect_and_capture({'connection_before': self.original})
        self.assertTrue(self.c.connected)

    def test_disconnected_start_is_not_accepted_as_periodic_baseline(self):
        with patch.object(survey, 'SurveyCollector', side_effect=lambda cfg: self.new_collector(cfg, False)), \
             patch.object(capture.Collector, 'monitor') as monitor, \
             patch.object(survey, 'control_preflight', return_value={'iface': 'native'}), \
             patch.object(survey.os, 'geteuid', return_value=0), \
             patch.object(survey.shutil, 'which', return_value='/fake'):
            result = survey.run_survey({**self.cfg, 'require_connection': True}, details=True, make_archive=False)
        monitor.assert_not_called()
        self.assertIn('associated with IPv4', result['report']['error'])


if __name__ == '__main__':
    unittest.main()
