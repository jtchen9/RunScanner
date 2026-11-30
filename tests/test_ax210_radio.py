"""Linux process-level tests; no Wi-Fi hardware or root required."""
import os
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ax210_radio as radio


@unittest.skipUnless(sys.platform == 'linux', 'Linux flock coordination')
class RadioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name) / 'locks'
        self.patch = patch.object(radio, 'LOCK_DIR', self.directory)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def probe(self, role):
        code = ('import ax210_radio as r; '
                'lease=r.RadioLease(sys.argv[2], sys.argv[1]); '
                'raise SystemExit(0 if lease.try_acquire() else 75)')
        return subprocess.run([sys.executable, '-c', 'import sys; ' + code,
                               str(self.directory), role], cwd=ROOT).returncode

    def test_cross_process_exclusion_and_shared_traffic(self):
        with radio.RadioLease('scan'):
            self.assertEqual(self.probe('scan'), 75)
            self.assertEqual(self.probe('traffic'), 75)
        with radio.RadioLease('traffic'):
            self.assertEqual(self.probe('scan'), 75)
            self.assertEqual(self.probe('traffic'), 0)
        self.assertEqual(self.probe('scan'), 0)

    def test_pending_traffic_prevents_next_scan(self):
        scan = radio.RadioLease('scan')
        traffic = radio.RadioLease('traffic')
        try:
            self.assertTrue(scan.try_acquire())
            self.assertFalse(traffic.try_acquire())
            scan.close()
            self.assertEqual(self.probe('scan'), 75)
            self.assertTrue(traffic.try_acquire())
            self.assertEqual(self.probe('scan'), 75)
        finally:
            scan.close()
            traffic.close()
        self.assertEqual(self.probe('scan'), 0)

    def test_child_keeps_resource_after_parent_closes(self):
        lease = radio.RadioLease('traffic')
        self.assertTrue(lease.try_acquire())
        proc = subprocess.Popen([sys.executable, '-c', 'input()'],
                                stdin=subprocess.PIPE, pass_fds=lease.pass_fds)
        try:
            lease.close()
            self.assertEqual(self.probe('scan'), 75)
        finally:
            proc.communicate(b'\n', timeout=3)
            lease.close()
        self.assertEqual(self.probe('scan'), 0)

    def test_exception_releases_lease(self):
        with self.assertRaises(ValueError):
            with radio.RadioLease('scan'):
                raise ValueError('capture failed')
        self.assertEqual(self.probe('traffic'), 0)

    def test_restrictive_umask_does_not_hide_lock_files(self):
        mask = os.umask(0o077)
        try:
            with radio.RadioLease('traffic'):
                self.assertEqual(self.directory.stat().st_mode & 0o777, 0o755)
                for path in self.directory.glob('*.lock'):
                    self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        finally:
            os.umask(mask)

    def run_cli(self, body):
        bootstrap = ('import sys; from pathlib import Path; import ax210_radio as r; '
                     'r.LOCK_DIR=Path(sys.argv[1]); '
                     'sys.argv=["ax210_radio.py", "scan", "--", sys.executable, "-c", sys.argv[2]]; '
                     'raise SystemExit(r.main())')
        return subprocess.run([sys.executable, '-c', bootstrap, str(self.directory), body],
                              cwd=ROOT, capture_output=True, text=True, timeout=3)

    def test_busy_cli_does_not_execute_scan(self):
        with radio.RadioLease('traffic'):
            result = self.run_cli('print("SHOULD NOT RUN")')
        self.assertEqual(result.returncode, 75)
        self.assertEqual(result.stdout, '')
        self.assertIn('SCAN_DEFERRED', result.stderr)

    def test_cli_holds_lock_through_worker_and_preserves_exit_code(self):
        body = ('import ax210_radio as r; '
                f'lease=r.RadioLease("traffic", {str(self.directory)!r}); '
                'assert not lease.try_acquire(); raise SystemExit(7)')
        self.assertEqual(self.run_cli(body).returncode, 7)
        self.assertEqual(self.probe('traffic'), 0)

    def test_existing_capture_context_participates_in_coordination(self):
        vendor = types.ModuleType('vendor.capture_wifi')
        for name in ('run', 'save_json', 'choose_iface', 'stop_process'):
            setattr(vendor, name, lambda *a, **k: None)
        spec = importlib.util.spec_from_file_location('capture_common_under_test', ROOT / 'TestAX210/common.py')
        common = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'vendor.capture_wifi': vendor}):
            spec.loader.exec_module(common)
        def path(value):
            if str(value) == '/opt/_RunScanner/.cache/scanner-poller.lock':
                return self.directory / 'scanner-poller.lock'
            return Path(value)
        with patch.object(common, 'Path', side_effect=path):
            with radio.RadioLease('traffic'):
                with self.assertRaises(radio.RadioBusy):
                    with common.scanner_lock():
                        self.fail('capture entered during traffic')
            with common.scanner_lock():
                self.assertEqual(self.probe('traffic'), 75)
            self.assertEqual(self.probe('traffic'), 0)


if __name__ == '__main__':
    unittest.main()
