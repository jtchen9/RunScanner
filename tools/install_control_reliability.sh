#!/usr/bin/env bash
# Install only after the NMS patch is active and native Wi-Fi is connected.
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
root_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root_dir"
[[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
[[ "$root_dir" == /opt/_RunScanner ]] || { echo 'Install from /opt/_RunScanner.' >&2; exit 1; }
for cmd in runuser python3 systemctl install mktemp; do command -v "$cmd" >/dev/null; done
# Verify syntax before the first system mutation; also test binding as pi, not root.
python3 - <<'PY'
import ast
from pathlib import Path
for name in ('shared/control_http.py', 'robot/network/control_recovery.py', 'robot/network/control_heartbeat.py',
             'robot/agent.py', 'robot/network/wifi_recovery.py', 'config.py', 'shared/registration.py',
             'shared/timing.py', 'shared/nms.py', 'robot/uploader.py', 'robot/dispatch.py', 'robot/handlers/av.py',
             'robot/mobility/handlers.py', 'shared/bundle_manager.py'):
    ast.parse(Path(name).read_text(), filename=name)
PY
bash -n register_until_ok.sh
[[ " $(systemctl show scanner-agent -p RuntimeDirectory --value) " == *' scanner-agent '* ]] || {
    echo 'scanner-agent must declare RuntimeDirectory=scanner-agent; installation stopped.' >&2; exit 1;
}
runuser -u pi -- /usr/bin/python3 tools/check_control_reliability.py
uploader_active=0
if systemctl is-active --quiet scanner-uploader; then uploader_active=1; fi

dropin=/etc/systemd/system/scanner-agent.service.d/40-control-startup.conf
install -d -m 755 /var/backups/scanner-control-reliability
backup=$(mktemp -d /var/backups/scanner-control-reliability/install.XXXXXXXX)
if [[ -e "$dropin" ]]; then cp -a "$dropin" "$backup/startup.conf"; fi
restore_dropin() {
    local result=$?
    trap - ERR
    if [[ -e "$backup/startup.conf" ]]; then
        cp -a "$backup/startup.conf" "$dropin"
    else
        rm -f "$dropin"
    fi
    systemctl daemon-reload
    echo "Installation failed. Startup setting restored; inspect recovery installer output. Backup: $backup" >&2
    exit "$result"
}
trap restore_dropin ERR
install -d -m 755 "$(dirname "$dropin")"
printf '[Service]\nTimeoutStartSec=0\n' > "$backup/new-startup.conf"
install -m 644 "$backup/new-startup.conf" "$dropin"
systemctl daemon-reload
# This installer backs up/replaces root helpers, sudoers and driver selection;
# stops/restarts an already-running agent; and restores installed files on failure.
bash tools/install_wifi_recovery.sh native
if [[ $uploader_active == 1 ]]; then systemctl restart scanner-uploader; fi
trap - ERR
echo "Control reliability installed. Startup-setting backup: $backup"
echo 'Wi-Fi profiles/routes unchanged. No disconnection or reboot performed.'
echo 'If scanner-agent was stopped, start it when ready. Verify heartbeats before a reboot.'
