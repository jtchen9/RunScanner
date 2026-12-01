# One-minute dual-chain reports

## Pilot procedure

Deploy the matching RunPDT and RunNMS patches first, then pull RunScanner on Echo.
On the NMS, `GET /scan/capabilities` must show `ax210-minute-report-1` and all six AP tables.

```bash
sudo systemctl stop scanner-poller
sudo bash /opt/_RunScanner/tools/install_monitor_reporting.sh
sudo systemctl restart scanner-agent scanner-uploader
sudo python3 /opt/_RunScanner/tools/scan_ax210_minute.py once
```

After upload, read `GET /scan/monitor/latest/twin-scout-echo` on the NMS. Check `status=completed`, `restore_ok=true`, known-AP normalization, and actual samples for each branch. Native heartbeats should continue from `.175`. A null second branch is missing data, not a zero-power reading.

For periodic acquisition, use the existing `scan.start` / `scan.stop` experiment commands. To start the pilot directly:

```bash
sudo systemctl start scanner-poller
```

Apply to additional robots only after native control reliability and profiles are installed there. The installer checks native control and refuses an active poller; it does not disconnect interfaces, change routes, or start services. No reboot is needed.

## Data contract

- Native Wi-Fi carries reports. AX210 surveys the configured primary frequencies 2412, 5180 and 6115 MHz, with 3 seconds dwell each. This is a survey of these channels, not an all-channel scan. Receiver widths remain 20/80/160 MHz.
- A cycle targets a 60-second start interval. Slow cycles skip catch-up starts. This is a short beacon sample each minute, not continuous 60-second reception.
- Capture uses the existing radio lease, including restoration. Busy cycles produce `skipped_busy` with no observations. Restoration failure stops the periodic producer rather than repeatedly changing the radio.
- `RSSI_0` / `RSSI_1` are raw sample-weighted linear-power means expressed in dBm. `normalized_RSSI_0` / `normalized_RSSI_1` use the NMS tables and 20 dBm reference total transmit power. Both representations are retained.
- Each entry includes BSSID, SSID, frequency, first/last frame times, `samples_0`, `samples_1`, `paired_samples`, normalization status, and original per-rate `measurement_groups` with statistics and table/profile identifiers.
- Normalization assumes four active beacon TX chains and the existing inferred per-chain firmware-target semantics. It is not a measured EIRP calibration. Missing/unknown/ineligible normalization remains null. AP tables must be refreshed when configuration/firmware changes.
- Groups are normalized before pooling by BSSID/frequency. Probe responses are excluded from radiomap entries. Unknown AP beacons retain raw readings. No missing branch is replaced by scalar RSSI or the other branch.
- Legacy `signal` is raw chain 0 when present, otherwise raw chain 1, explicitly marked by `signal_basis`. Existing scalar UI views still use this compatibility value; new Game-1A1 dual-chain visualization is a separate step.
- This measures receive-branch powers under the agreed channel assumptions. It does not measure a full MIMO channel matrix, phase, or branch independence.

## Delivery and storage

Immutable reports are queued in `monitor_reports/pending` until the NMS acknowledges the matching report ID. The NMS normalizes once at acceptance, stores the result in its existing uplink queue, and deduplicates robot retries for 30 days. Reports stay at the NMS until the web backend confirms History storage. Redis persistence remains governed by the existing NMS configuration.

Oversized reports are split into identified parts below the upload limit. The dataset exporter rejoins those parts and adds raw/normalized RSSI columns. It rejects incomplete/failed surveys and capture intervals crossing scheduled robot motion from qualified map data. Capture timestamps, not delayed upload timestamps, drive exported scan timing. Raw groups retain their precise first/last frame epochs.

Only the newest three local raw capture directories are retained in `monitor_reports/captures`; per-chain summary statistics are retained in delivered reports. The pending queue stops new acquisition at 2,000 unsent reports rather than deleting them. Monitor mode ignores stale `/tmp/latest_scan.json` files.

Before ending an overnight experiment, allow its last capture to upload and verify no pending robot reports remain. Offline backlog arriving after experiment finalization requires separate review of experiment attribution; this patch does not redesign that existing lifecycle.

## Rollback

Stop capture, remove only this opt-in configuration, and restart the report processes:

```bash
sudo systemctl stop scanner-poller
sudo rm -f /etc/scanner/scan-mode /etc/systemd/system/scanner-poller.service.d/monitor-report.conf /etc/sudoers.d/scanner-monitor-once
sudo systemctl daemon-reload
sudo systemctl restart scanner-agent scanner-uploader
```

The next `scan.start` uses the original iw scanner. Pending monitor reports are still delivered; they are not erased by rollback. The installer prints the backup directory for any pre-existing files.
