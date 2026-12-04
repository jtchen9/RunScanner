#!/usr/bin/env bash
# Update an existing monitor-mode installation; never start scanning here.
set -euo pipefail
cd /opt/_RunScanner
[[ $EUID -eq 0 ]] || { echo 'Run with sudo bash tools/install_monitor_recovery.sh'; exit 1; }
if systemctl is-active --quiet scanner-poller.service; then
  echo 'Send scan.stop first, then run this installer again.'
  exit 1
fi
/usr/bin/python3 - <<'PY'
from pathlib import Path
import shutil
import tempfile

assert Path('/etc/scanner/scan-mode').read_text().strip() == 'monitor', 'Requires monitor scan mode'
path = Path('/etc/systemd/system/scanner-poller.service.d/monitor-report.conf')
text = path.read_text()
assert 'ExecStart=/usr/bin/python3 /opt/_RunScanner/tools/scan_ax210_minute.py loop' in text, 'Unexpected service launcher; left unchanged'
assert text.count('[Service]') == 1, 'Unexpected drop-in; left unchanged'
backup = Path(tempfile.mkdtemp(prefix='scanner-monitor-recovery.', dir='/var/backups'))
shutil.copy2(path, backup / path.name)
lines = [line for line in text.splitlines() if not line.strip().startswith(('Restart=', 'RestartSec='))]
index = lines.index('[Service]') + 1
lines[index:index] = ['Restart=on-failure', 'RestartSec=30']
temp = path.with_suffix('.conf.tmp')
temp.write_text('\n'.join(lines) + '\n')
temp.chmod(0o644)
temp.replace(path)
print('Backup:', backup)
PY
systemctl daemon-reload
systemctl reset-failed scanner-poller.service
systemctl show scanner-poller.service -p Restart -p RestartUSec -p ActiveState -p DropInPaths
echo 'Installed. Service remains stopped. Use scan.start for the supervised test.'
