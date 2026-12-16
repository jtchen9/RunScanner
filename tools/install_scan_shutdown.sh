#!/usr/bin/env bash
set -euo pipefail
cd /opt/_RunScanner
[[ $EUID -eq 0 ]] || { echo 'Run with sudo'; exit 1; }

install -m 644 services/scanner-scan-shutdown.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now scanner-scan-shutdown.service
# Keep scan.start and scan.stop as explicit controls for the current boot.
# Disabling the boot link does not stop a scan already in progress.
systemctl disable scanner-poller.service
