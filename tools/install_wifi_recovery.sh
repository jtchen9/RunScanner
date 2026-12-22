#!/usr/bin/env bash
# sudo bash tools/install_wifi_recovery.sh [native|ax210]
# No argument preserves the per-robot setting; no setting means legacy AX210.
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C
root_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root_dir"
if [[ $EUID -ne 0 ]]; then
    echo 'Run with sudo; optional role: native or ax210.' >&2
    exit 1
fi
driver=''
if [[ $# -gt 1 ]]; then
    echo 'Usage: sudo bash tools/install_wifi_recovery.sh [native|ax210]' >&2
    exit 1
fi
case "${1:-}" in
    '') ;;
    native) driver=brcmfmac ;;
    ax210) driver=iwlwifi ;;
    *) echo 'Role must be native or ax210.' >&2; exit 1 ;;
esac
for cmd in python3 nmcli ip wpa_cli visudo install systemctl cmp mktemp; do
    command -v "$cmd" >/dev/null || { echo "Missing required command: $cmd" >&2; exit 1; }
done
# Finish read-only preflight before stopping anything.
python3 -I - <<'PY'
import ast
from pathlib import Path
for name in ('robot/network/wifi_recovery.py', 'tools/scanner-wifi-activate.py',
             'tools/scanner_control_wifi.py'):
    ast.parse(Path(name).read_text(), filename=name)
PY
visudo -cf tools/scanner-agent-wifi-recovery.sudoers
systemctl cat scanner-agent >/dev/null
if [[ -n "$driver" ]]; then
    python3 -I tools/scanner_control_wifi.py "$driver"
else
    python3 -I tools/scanner_control_wifi.py
fi

was_active=0
if systemctl is-active --quiet scanner-agent; then was_active=1; fi
install -d -o root -g root -m 755 /var/backups/scanner-wifi-recovery
backup=$(mktemp -d /var/backups/scanner-wifi-recovery/install.XXXXXXXX)
paths=(/usr/local/libexec/scanner-wifi-activate
       /usr/local/libexec/scanner_control_wifi.py
       /etc/sudoers.d/scanner-agent-wifi-recovery
       /etc/scanner/control-wifi-driver)
for i in "${!paths[@]}"; do
    if [[ -e "${paths[$i]}" ]]; then cp -a -- "${paths[$i]}" "$backup/$i"; fi
done
echo "Installed-file backup: $backup"
changing=0
temps=()
cleanup() {
    for temporary in "${temps[@]}"; do rm -f -- "$temporary"; done
}
failed() {
    local result=$?
    local restore_failed=0 restore_tmp
    trap - ERR
    set +e
    if [[ $changing == 1 ]]; then
        echo 'Installation failed; restoring previous installed files and driver setting.' >&2
        systemctl stop scanner-agent
        for i in "${!paths[@]}"; do
            if [[ -e "$backup/$i" ]]; then
                restore_tmp=$(mktemp "${paths[$i]}.restore.XXXXXXXX")
                if [[ -n "$restore_tmp" ]]; then
                    temps+=("$restore_tmp")
                    if ! cp -a -- "$backup/$i" "$restore_tmp" || ! mv -f -- "$restore_tmp" "${paths[$i]}"; then
                        restore_failed=1
                    fi
                else
                    restore_failed=1
                fi
            else
                rm -f -- "${paths[$i]}" || restore_failed=1
            fi
        done
        if [[ $restore_failed == 1 ]]; then
            echo 'Installed-file restoration failed; agent left stopped. Use the printed backup for recovery.' >&2
        elif [[ $was_active == 1 ]]; then
            systemctl start scanner-agent
            systemctl is-active --quiet scanner-agent || echo 'scanner-agent did not recover; inspect its journal.' >&2
        fi
    fi
    echo "Installation not completed. Backup: $backup" >&2
    exit "$result"
}
trap cleanup EXIT
trap failed ERR

# Stage complete replacements on their destination filesystems.
install -d -o root -g root -m 755 /usr/local/libexec /etc/scanner
sources=(tools/scanner-wifi-activate.py tools/scanner_control_wifi.py
         tools/scanner-agent-wifi-recovery.sudoers)
modes=(755 644 440)
for i in 0 1 2; do
    temporary=$(mktemp "${paths[$i]}.XXXXXXXX")
    temps+=("$temporary")
    install -o root -g root -m "${modes[$i]}" "${sources[$i]}" "$temporary"
done
visudo -cf "${temps[2]}"
if [[ -n "$driver" ]]; then
    temporary=$(mktemp "${paths[3]}.XXXXXXXX")
    temps+=("$temporary")
    printf '%s\n' "$driver" > "$temporary"
    chown root:root "$temporary"
    chmod 644 "$temporary"
fi

# The agent and its helper must not observe a partially installed selection.
changing=1
if [[ $was_active == 1 ]]; then systemctl stop scanner-agent; fi
for i in "${!temps[@]}"; do mv -f -- "${temps[$i]}" "${paths[$i]}"; done
for i in 0 1 2; do cmp "${sources[$i]}" "${paths[$i]}"; done
python3 -I /usr/local/libexec/scanner_control_wifi.py
if [[ $was_active == 1 ]]; then
    systemctl start scanner-agent
    systemctl is-active --quiet scanner-agent
fi
changing=0
echo 'Recovery selection installed. Wi-Fi profiles, routes and registration unchanged.'
echo 'No disconnection or reboot performed. Live recovery still needs verification.'
