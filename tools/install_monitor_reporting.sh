#!/usr/bin/env bash
set -euo pipefail
cd /opt/_RunScanner
[[ $EUID -eq 0 ]] || { echo 'Run with sudo'; exit 1; }
if systemctl is-active --quiet scanner-poller; then
  echo 'Stop scanner-poller before installing, then run this installer again.'
  exit 1
fi
# Check the deployed NMS before changing the producer format.
/usr/bin/python3 - <<'PY'
from pathlib import Path
from config import get_nms_base
from shared.control_http import request
from tools.scanner_control_wifi import get_control_iface
assert Path('/etc/scanner/control-wifi-driver').read_text().strip() == 'brcmfmac', 'Install native control reliability first'
assert get_control_iface(), 'Native interface unavailable'
base = get_nms_base()
assert base, 'NMS unavailable'
r = request('GET', base.rstrip('/') + '/scan/capabilities', timeout=5)
r.raise_for_status()
assert r.json().get('monitor_report') == 'ax210-minute-report-1', 'Deploy NMS monitor support first'
assert set('AP1 AP2 AP3 AP4 AP5 AP6'.split()) <= set(r.json().get('ap_tables', [])), 'Install valid AP1..AP6 tables on this NMS first'
print('Native-bound NMS monitor endpoint ready')
PY
install -d -m 755 /etc/scanner /etc/systemd/system/scanner-poller.service.d
backup=$(mktemp -d /var/backups/scanner-monitor.XXXXXXXX)
for file in /etc/scanner/scan-mode /etc/systemd/system/scanner-poller.service.d/monitor-report.conf /etc/sudoers.d/scanner-monitor-once; do
  if [[ -f "$file" ]]; then cp -a --parents "$file" "$backup/"; fi
done
temp=$(mktemp)
trap 'rm -f "$temp"' EXIT
printf '%s\n' 'pi ALL=(root) NOPASSWD: /usr/bin/python3 /opt/_RunScanner/tools/scan_ax210_minute.py once' > "$temp"
visudo -cf "$temp"
install -m 440 "$temp" /etc/sudoers.d/scanner-monitor-once
cat > /etc/systemd/system/scanner-poller.service.d/monitor-report.conf <<'UNIT'
[Service]
User=root
Group=root
ExecStart=
ExecStart=/usr/bin/python3 /opt/_RunScanner/tools/scan_ax210_minute.py loop
Restart=on-failure
RestartSec=30
# Explicit scan.stop does not restart. Cancellation remains a clean exit.
SuccessExitStatus=130
TimeoutStopSec=120
KillMode=mixed
UNIT
printf 'monitor\n' > /etc/scanner/scan-mode
/usr/bin/python3 -c 'from robot.network.monitor_minute import directories; directories()'
/usr/bin/bash tools/install_scan_shutdown.sh
echo "Installed monitor reporting. Backup: $backup"
echo 'No scanner worker started/restarted. Restart scanner-agent and scanner-uploader; use scan.once for the pilot, scan.start for periodic surveys.'
