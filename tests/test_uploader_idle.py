"""Uploader loop checks without network access or robot hardware."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


class StopLoop(BaseException):
    pass


class UploaderIdleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = types.ModuleType('config')
        config.BASE_DIR = self.root
        config.get_nms_base = Mock(return_value='http://nms')
        config.SCANNER_NAME_FILE = self.root / 'scanner_name.txt'
        config.SCANNER_NAME_FILE.write_text('twin-scout-echo')
        config.LATEST_JSON_FILE = self.root / 'latest_scan.json'
        config.local_ts = Mock()
        http = types.ModuleType('shared.control_http')
        http.request = Mock()
        common = types.ModuleType('shared.log')
        common.append_log_line = Mock()
        minute = types.ModuleType('robot.network.monitor_minute')
        minute.enabled = Mock(return_value=True)
        self.mode = minute.enabled
        modules = {'config': config, 'shared.control_http': http,
                   'shared.log': common, 'robot.network.monitor_minute': minute,
                   'requests': types.ModuleType('requests')}
        p = patch.dict(sys.modules, modules)
        p.start(); self.addCleanup(p.stop)
        spec = importlib.util.spec_from_file_location(
            'uploader_under_test', Path(__file__).resolve().parents[1] / 'robot/uploader.py')
        self.uploader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.uploader)
        self.pending = self.root / 'pending'
        self.pending.mkdir()
        p = patch.object(self.uploader, 'PENDING', self.pending)
        p.start(); self.addCleanup(p.stop)
        self.uploader.wait_for_scan_file = Mock(return_value=False)
        self.uploader.post_once = Mock()

    def cycle(self):
        with patch.object(self.uploader.time, 'sleep', side_effect=StopLoop) as sleep:
            with self.assertRaises(StopLoop):
                self.uploader.main()
        return sleep

    def queue(self):
        path = self.pending / 'report.json'
        path.write_text(json.dumps({'report_id': 'r1', 'status': 'completed'}))
        return path

    def test_idle_monitor_does_not_probe_or_wait_for_legacy_file(self):
        sleep = self.cycle()
        self.uploader.get_nms_base.assert_not_called()
        self.uploader.control_request.assert_not_called()
        self.uploader.wait_for_scan_file.assert_not_called()
        sleep.assert_called_once_with(5)

    def test_report_arriving_after_idle_cycle_uploads_with_matching_receipt(self):
        self.cycle()
        path = self.queue()
        self.uploader.control_request.return_value.json.return_value = {
            'status': 'accepted', 'report_id': 'r1'}
        self.cycle()
        self.uploader.get_nms_base.assert_called_once()
        self.uploader.control_request.assert_called_once()
        self.assertEqual(self.uploader.control_request.call_args.args,
                         ('POST', 'http://nms/ingest_monitor/twin-scout-echo'))
        self.assertFalse(path.exists())
        self.cycle()
        self.uploader.get_nms_base.assert_called_once()

    def test_offline_report_is_retained_and_retried(self):
        path = self.queue()
        self.uploader.get_nms_base.return_value = ''
        self.cycle()
        self.assertTrue(path.exists())
        self.uploader.control_request.assert_not_called()
        self.uploader.get_nms_base.return_value = 'http://nms'
        self.uploader.control_request.return_value.json.return_value = {
            'status': 'accepted', 'report_id': 'r1'}
        self.cycle()
        self.assertFalse(path.exists())

    def test_unregistered_queue_does_not_probe_or_delete(self):
        path = self.queue()
        with patch.object(self.uploader, 'read_scanner_name', return_value=''):
            self.cycle()
        self.uploader.get_nms_base.assert_not_called()
        self.assertTrue(path.exists())

    def test_wrong_receipt_retains_report(self):
        path = self.queue()
        self.uploader.control_request.return_value.json.return_value = {
            'status': 'accepted', 'report_id': 'different'}
        self.cycle()
        self.assertTrue(path.exists())

    def test_pending_monitor_report_uploads_in_legacy_mode(self):
        self.mode.return_value = False
        path = self.queue()
        self.uploader.control_request.return_value.json.return_value = {
            'status': 'accepted', 'report_id': 'r1'}
        sleep = self.cycle()
        self.assertFalse(path.exists())
        self.uploader.wait_for_scan_file.assert_called_once_with(self.uploader.WAIT_SCAN_MAX_SEC)
        sleep.assert_called_once_with(self.uploader.INTERVAL)

    def test_legacy_scan_upload_path_remains_available(self):
        self.mode.return_value = False
        self.uploader.wait_for_scan_file.return_value = True
        self.cycle()
        self.uploader.post_once.assert_called_once()


if __name__ == '__main__':
    unittest.main()
