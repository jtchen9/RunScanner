"""Exercise installer ordering/rollback with fake services and temporary paths.

The production installer is copied, its four system destinations and backup
directory redirected, and service/privilege commands replaced with test doubles.
No real system service, networking command or system configuration is touched.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def run_install(self, role='native', fail='', old_driver=None, active=True):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        repo = root / 'repo'
        (repo / 'tools').mkdir(parents=True)
        (repo / 'robot/network').mkdir(parents=True)
        shutil.copy(ROOT / 'robot/network/wifi_recovery.py', repo / 'robot/network')
        for name in ('scanner-wifi-activate.py', 'scanner_control_wifi.py', 'scanner-agent-wifi-recovery.sudoers'):
            shutil.copy(ROOT / 'tools' / name, repo / 'tools')
        script = (ROOT / 'tools/install_wifi_recovery.sh').read_text()
        destinations = ['/usr/local/libexec', '/etc/sudoers.d', '/etc/scanner', '/var/backups/scanner-wifi-recovery']
        for directory in destinations:
            replacement = root / directory.lstrip('/')
            replacement.mkdir(parents=True)
            script = script.replace(directory, str(replacement))
        # Test under an ordinary account too, using unprivileged copies.
        script = script.replace('if [[ $EUID -ne 0 ]]; then', 'if false; then')
        binary = root / 'bin'
        binary.mkdir()
        script = script.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin', f'export PATH={binary}:/usr/sbin:/usr/bin:/sbin:/bin')
        installer = repo / 'tools/install_wifi_recovery.sh'
        installer.write_text(script)
        files = [root / p.lstrip('/') for p in (
            '/usr/local/libexec/scanner-wifi-activate',
            '/usr/local/libexec/scanner_control_wifi.py',
            '/etc/sudoers.d/scanner-agent-wifi-recovery',
            '/etc/scanner/control-wifi-driver')]
        before = [b'old helper\n', None, b'old permissions\n', old_driver]
        for path, data in zip(files, before):
            if data is not None:
                path.write_bytes(data)
        (root / 'active').write_text('yes' if active else 'no')
        shim = f'''#!{sys.executable}
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ['TEST_INSTALL_ROOT'])
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / 'calls').open('a') as f: f.write(json.dumps([name] + args) + '\\n')
fail = os.environ.get('TEST_INSTALL_FAIL')
if name == 'systemctl':
    if args[0] == 'is-active': sys.exit(0 if (root/'active').read_text() == 'yes' else 3)
    if args[0] == 'stop': (root/'active').write_text('no')
    if args[0] == 'start':
        if fail == 'start' and not (root/'failed-once').exists():
            (root/'failed-once').touch(); sys.exit(1)
        (root/'active').write_text('yes')
    sys.exit(0)
if name in ('visudo', 'chown'): sys.exit(0)
if name in ('nmcli', 'ip', 'wpa_cli'): sys.exit('Unexpected network command')
if name == 'python3':
    if args[-1].endswith('scanner_control_wifi.py') or (len(args)>1 and args[-2].endswith('scanner_control_wifi.py')):
        if fail == 'preflight': sys.exit(1)
        print('{{"driver":"brcmfmac","interface":"wlan0"}}'); sys.exit(0)
    sys.exit(subprocess.call([{sys.executable!r}] + args))
if name == 'install':
    clean=[]; i=0
    while i<len(args):
        if args[i] in ('-o','-g'): i+=2
        else: clean.append(args[i]); i+=1
    sys.exit(subprocess.call(['/usr/bin/install'] + clean))
if name == 'cmp':
    if fail == 'compare': sys.exit(1)
    sys.exit(subprocess.call(['/usr/bin/cmp'] + args))
sys.exit(1)
'''
        for name in ('systemctl', 'visudo', 'chown', 'nmcli', 'ip', 'wpa_cli', 'python3', 'install', 'cmp'):
            path = binary / name
            path.write_text(shim)
            path.chmod(0o755)
        command = ['bash', str(installer)] + ([role] if role else [])
        result = subprocess.run(command, capture_output=True, text=True,
                                env={**os.environ, 'TEST_INSTALL_ROOT': str(root), 'TEST_INSTALL_FAIL': fail}, timeout=15)
        after = [p.read_bytes() if p.exists() else None for p in files]
        return result, before, after, (root/'active').read_text(), (root/'calls').read_text()

    def test_native_install_updates_files_then_restarts_agent(self):
        result, before, after, state, calls = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(after[3], b'brcmfmac\n')
        self.assertEqual(after[0], (ROOT/'tools/scanner-wifi-activate.py').read_bytes())
        self.assertEqual(after[1], (ROOT/'tools/scanner_control_wifi.py').read_bytes())
        self.assertEqual(state, 'yes')
        self.assertLess(calls.index('"stop"'), calls.index('"start"'))

    def test_failed_preflight_does_not_stop_agent_or_change_files(self):
        result, before, after, state, calls = self.run_install(fail='preflight')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, after)
        self.assertEqual(state, 'yes')
        self.assertNotIn('"stop"', calls)

    def test_compare_failure_restores_all_installed_files_and_setting(self):
        result, before, after, state, calls = self.run_install(fail='compare', old_driver=b'iwlwifi\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, after)
        self.assertEqual(state, 'yes')

    def test_start_failure_restores_files_and_retries_original_state(self):
        result, before, after, state, calls = self.run_install(fail='start')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, after)
        self.assertEqual(state, 'yes')

    def test_no_argument_preserves_existing_native_setting(self):
        result, before, after, state, calls = self.run_install(role='', old_driver=b'brcmfmac\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(after[3], before[3])

    def test_no_argument_keeps_legacy_default_without_creating_setting(self):
        result, before, after, state, calls = self.run_install(role='')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(after[3])

    def test_inactive_agent_is_not_started_by_installer(self):
        result, before, after, state, calls = self.run_install(active=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state, 'no')
        self.assertNotIn('"start"', calls)
        self.assertNotIn('"stop"', calls)


if __name__ == '__main__':
    unittest.main()
