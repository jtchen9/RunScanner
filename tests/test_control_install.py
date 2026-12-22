"""Exercise the control installer with fake service commands and isolated paths."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ControlInstallTests(unittest.TestCase):
    def install(self, failure=''):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        repo=root/'repo'
        shutil.copytree(ROOT,repo,ignore=shutil.ignore_patterns('.git','__pycache__','.pytest_cache'))
        binary=root/'bin';binary.mkdir()
        script=(repo/'tools/install_control_reliability.sh').read_text()
        for directory in ('/var/backups/scanner-control-reliability', '/etc/systemd/system'):
            script=script.replace(directory,str(root/directory.lstrip('/')))
        script=script.replace('[[ $EUID == 0 ]]','true')
        script=script.replace('"$root_dir" == /opt/_RunScanner',f'"$root_dir" == {repo}')
        script=script.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin',f'export PATH={binary}:/usr/sbin:/usr/bin:/sbin:/bin')
        (repo/'tools/install_control_reliability.sh').write_text(script)
        (repo/'tools/install_wifi_recovery.sh').write_text('''#!/bin/bash
printf 'helper-install\n' >> "$TEST_ROOT/events"
[[ "$TEST_FAIL" != helper ]]
''')
        shim=f'''#!{sys.executable}
import os,sys,pathlib,subprocess
root=pathlib.Path(os.environ['TEST_ROOT']);name=pathlib.Path(sys.argv[0]).name
with (root/'events').open('a') as f:f.write(name+' '+' '.join(sys.argv[1:])+'\\n')
if name=='runuser':sys.exit(1 if os.environ.get('TEST_FAIL')=='preflight' else 0)
if name=='systemctl':
 if sys.argv[1]=='show':print('scanner-agent')
 sys.exit(0)
if name=='python3':sys.exit(subprocess.call([{sys.executable!r}]+sys.argv[1:]))
sys.exit(1)
'''
        for name in ('runuser','systemctl','python3'):
            p=binary/name;p.write_text(shim);p.chmod(0o755)
        dropin=root/'etc/systemd/system/scanner-agent.service.d/40-control-startup.conf'
        dropin.parent.mkdir(parents=True);dropin.write_text('old-setting\n')
        result=subprocess.run(['bash',str(repo/'tools/install_control_reliability.sh')],
            env={**os.environ,'TEST_ROOT':str(root),'TEST_FAIL':failure},
            capture_output=True,text=True,timeout=10)
        return result,(root/'events').read_text(),dropin.read_text()

    def test_preflight_failure_changes_nothing(self):
        result,events,setting=self.install('preflight')
        self.assertNotEqual(result.returncode,0)
        self.assertNotIn('helper-install',events)
        self.assertNotIn('daemon-reload',events)
        self.assertEqual(setting,'old-setting\n')

    def test_success_installs_after_preflight_and_restarts_existing_uploader(self):
        result,events,setting=self.install()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertLess(events.index('runuser'),events.index('helper-install'))
        self.assertIn('restart scanner-uploader',events)
        self.assertEqual(setting,'[Service]\nTimeoutStartSec=0\n')

    def test_helper_failure_restores_startup_setting(self):
        result,events,setting=self.install('helper')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(setting,'old-setting\n')
        self.assertNotIn('restart scanner-uploader',events)

    def test_registration_reaps_its_recovery_process(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=(ROOT/'register_until_ok.sh').read_text().replace('/opt/_RunScanner',str(root))
            source=source.replace('PY="/usr/bin/python3"',f'PY="{sys.executable}"')
            (root/'register_until_ok.sh').write_text(source)
            (root/'robot/network').mkdir(parents=True)
            (root/'robot/network/control_recovery.py').write_text('''import os,time
from pathlib import Path
(Path(__file__).parents[2]/'worker-pid').write_text(str(os.getpid()))
while True:time.sleep(.05)
''')
            (root/'register.py').write_text('''import time
from pathlib import Path
p=Path(__file__).with_name('worker-pid')
for _ in range(100):
 if p.exists():break
 time.sleep(.01)
else:raise SystemExit(4)
''')
            result=subprocess.run(['bash',str(root/'register_until_ok.sh')],capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            pid=int((root/'worker-pid').read_text())
            with self.assertRaises(ProcessLookupError):os.kill(pid,0)


if __name__=='__main__':unittest.main()
