# AX210 scanning and traffic

[Networking](Networking.md) · [Operations](Operations.md)

## Select the radio state first

Keep native control Wi-Fi connected. Check the Intel interface with
`iw dev` and `nmcli device status`. Do not disconnect the control radio.

| Intended use | Required state |
|---|---|
| Scripted RSSI survey | Issue sta.ap.disassociate first; verify AX210 is unmanaged and unassociated. Keep it that way throughout the survey. |
| Scripted payload traffic | Stop scanning, issue sta.ap.associate for the intended BSSID and profile UUID, then verify the actual BSSID and AX210 IPv4 address. |
| Periodic monitor capture with no explicit STA selection | The default connection check requires AX210 association and IPv4 before capture. Do not apply this rule to explicit unassociated mode. |

An explicit associated reservation rejects monitor capture. Stopping traffic
alone does not clear that reservation. A script should allow time for each
state change and check its result. Use the NMS site policy for allowed actions.

## Produce and inspect a report

1. Check NMS GET /scan/capabilities for ax210-minute-report-1 and the relevant
   AP normalization tables. Check /etc/scanner/scan-mode and systemctl cat
   scanner-poller. A monitor installation uses the monitor override, not just
   the original iw loop.
2. When commissioning monitor reporting on an idle robot, review the installer
   and retain its backup directory. From /opt/_RunScanner:

       sudo systemctl stop scanner-poller
       sudo bash tools/install_monitor_reporting.sh
       sudo systemctl restart scanner-agent scanner-uploader
       sudo python3 tools/scan_ax210_minute.py once

3. Check monitor_reports/latest.json and NMS GET /scan/monitor/latest/{scanner}.
   Match the report ID, status, restore_ok, frequency and per-branch sample
   counts. Look for a fresh poll during capture. A successful command ACK
   alone does not confirm an uploaded measurement.
4. Use scan.start and scan.stop for periodic work or scan.once for one cycle.
   tools/install_scan_shutdown.sh installs shutdown handling and disables the
   boot-time poller link; disabling the link does not stop an active scan.

The minute producer targets 60-second starts without catch-up bursts.
robot/network/monitor_minute.py uses recent channel data in /run/scanner-agent/scan-channels.json
and falls back by band to 2412, 5200 and 6115 MHz. Dwell is normally three
seconds per selected profile. The report is a sample, not a full minute of capture.
For a standalone diagnostic review CONFIG in tools/scan_ax210_monitor.py
first: its fixed channel list is independent of the minute producer. Run
`sudo python3 tools/scan_ax210_monitor.py` and inspect the session manifest
and ZIP in monitor_results/. Check restoration even after interruption.

## Read the data and recover failures

- RSSI_0 and RSSI_1 are raw receive-chain powers, averaged in linear power and
  reported in dBm. Check samples_0, samples_1, paired_samples, BSSID, frequency
  and measurement_groups. Missing data is null, never zero or the other chain.
- NMS normalization uses eligible beacon groups and AP power tables before
  pooling. The 20 dBm reference is a model, not measured EIRP. Refresh tables
  after applicable firmware or power-profile changes. Preserve raw readings.
  Scalar signal is a compatibility field, not a second branch or a channel matrix.
- A busy scan can defer (exit 75) or report skipped_busy. Do not count it as
  coverage. If restore_ok is false, inspect the interface and agent/poller logs.
  The next periodic slot can retry restoration without collecting new samples.
- monitor_reports/pending holds immutable reports until matching acceptance.
  At 2,000 pending files acquisition stops. Check uploader connectivity and
  receipts before resuming; do not clear the queue. Raw captures are separate.
- To revert monitor reporting, stop the poller, restore the installer's previous
  scan-mode, monitor-report.conf drop-in and scanner-monitor-once sudoers
  settings, reload systemd and restart agent/uploader. Verify the selected
  scanner before restarting acquisition. Retain pending reports.

## iperf3 client

The robot agent handles traffic.session.start and traffic.session.stop. NMS
supplies the server endpoint and execution identity. Confirm the endpoint is
reachable through AX210. The client binds both device and source IPv4 address.
Script reverse=true means robot upload (no iperf3 -R); false means download
(-R). Do not infer direction from the older robot server service.

Scans take an exclusive radio lease; traffic can share with traffic. A waiting
start is not an active transfer. Check launch and terminal result records by
execution ID. Stop through the owning agent and session ID. Do not restart
the agent mid-session or delete lock files while workers run. Inspect
TRAFFIC_STATE_DIR pending and rejected records if NMS results are missing.
