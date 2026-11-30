"""Run the real shell scan wrapper with fake iw/parser and isolated paths."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ax210_radio import RadioLease


@unittest.skipUnless(sys.platform == 'linux', 'Linux scan wrapper')
class ScanCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / 'output'
        self.output.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        source = (ROOT / 'scan_wifi.sh').read_text()
        source = source.replace('/tmp/', str(self.output) + '/')
        source = source.replace('/opt/_RunScanner', str(self.root))
        net = self.root / 'net'
        device = net / 'test_ax210'
        (device / 'wireless').mkdir(parents=True)
        (device / 'type').write_text('1\n')
        (device / 'device').mkdir()
        driver = self.root / 'drivers/iwlwifi'
        driver.mkdir(parents=True)
        (device / 'device/driver').symlink_to(driver)
        source = source.replace('/sys/class/net', str(net))
        (self.root / 'scan_wifi.sh').write_text(source)
        shutil.copyfile(ROOT / 'ax210_radio.py', self.root / 'ax210_radio.py')
        (self.bin / 'iw').write_text('#!/bin/sh\necho ran >> "$TEST_SCAN_CALLED"\necho test\n')
        (self.bin / 'iw').chmod(0o755)
        (self.root / 'parse_iw.py').write_text(
            'import sys\nfrom pathlib import Path\nsys.stdin.read()\n'
            'Path(sys.argv[1]).write_text("fresh csv\\n")\n'
            'Path(sys.argv[2]).write_text("{\\"fresh\\": true}\\n")\n')
        self.env = {**os.environ, 'PATH': str(self.bin) + ':' + os.environ['PATH'],
                    'IFACE': 'test_ax210', 'TEST_SCAN_CALLED': str(self.root / 'called'),
                    'SCAN_TIMEOUT_SEC': '1'}

    def tearDown(self):
        self.tmp.cleanup()

    def run_scan(self):
        return subprocess.run(['bash', str(self.root / 'scan_wifi.sh'), 'once'],
                              env=self.env, capture_output=True, text=True, timeout=6)

    def test_traffic_defers_scan_without_running_iw_or_reusing_old_data(self):
        for name in ('latest_scan.json', 'latest_scan.csv'):
            (self.output / name).write_text('old result')
        with RadioLease('traffic', self.root / '.cache'):
            result = self.run_scan()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn('SCAN_DEFERRED', result.stderr)
        self.assertFalse((self.root / 'called').exists())
        self.assertEqual((self.output / 'latest_scan.json').read_text(), '')
        # The next invocation succeeds after traffic releases AX210.
        self.assertEqual(self.run_scan().returncode, 0)
        self.assertIn('fresh', (self.output / 'latest_scan.json').read_text())

    def test_scan_worker_holds_exclusive_lease(self):
        (self.bin / 'iw').write_text(
            '#!/usr/bin/python3\nimport sys\n'
            f'sys.path.insert(0, {str(self.root)!r})\n'
            'from ax210_radio import RadioLease\n'
            'lease=RadioLease("traffic")\n'
            'assert not lease.try_acquire(), "scan lost radio lease"\nprint("test")\n')
        self.assertEqual(self.run_scan().returncode, 0)
        with RadioLease('traffic', self.root / '.cache'):
            pass

    def test_timeout_releases_lease_and_discards_output(self):
        (self.bin / 'iw').write_text('#!/bin/sh\nsleep 10\n')
        result = self.run_scan()
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertEqual((self.output / 'latest_scan.json').read_text(), '')
        with RadioLease('traffic', self.root / '.cache'):
            pass


if __name__ == '__main__':
    unittest.main()
