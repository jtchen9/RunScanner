# Control reliability — batch 1

Status: implemented and tested offline; deployment and Echo hardware checks pending.

## Quick installation

Install while Echo is idle. Apply the NMS patch first. No AP firmware update is needed.

1. In the Windows **RunNMS** checkout, place `RunNMS-Control-Reliability-v1.patch` and run:

   ```powershell
   git apply --check .\RunNMS-Control-Reliability-v1.patch
   git apply .\RunNMS-Control-Reliability-v1.patch
   ```

   If the check reports an error, stop rather than applying with `--reject`. Commit/push using your usual workflow, then restart the NMS application.

2. Confirm the running NMS has the new endpoint:

   ```powershell
   Invoke-RestMethod "http://192.168.11.51:8000/cmd/control-capabilities"
   ```

   Expected: `protocol = native-control-v1`, `heartbeat_consumes_commands = False`.

3. In the Windows **RunScanner** checkout, place `RunScanner-Control-Reliability-v1.patch` and run:

   ```powershell
   git apply --check .\RunScanner-Control-Reliability-v1.patch
   git apply .\RunScanner-Control-Reliability-v1.patch
   ```

   Commit/push using your usual workflow.

4. On **Echo**, with native Wi-Fi already connected:

   ```bash
   git -C /opt/_RunScanner pull --ff-only
   sudo bash /opt/_RunScanner/tools/install_control_reliability.sh
   ```

   The installer tests native-bound HTTP as `pi` and checks the NMS capability before changing installed settings. It then installs the native recovery helpers, allows registration to keep retrying at boot, and restarts the agent if it was running. An active uploader is also restarted to load the bound transport. It does not change Wi-Fi profiles/routes, disconnect either radio or reboot. An agent that was stopped remains stopped.

5. Check the agent journal and confirm reports arrive at the NMS through Echo's native address (currently `192.168.11.175`):

   ```bash
   sudo journalctl -u scanner-agent -n 25 --no-pager
   ```

   `CONTROL_RECOVERY owner acquired` is expected. Startup and runtime can each print it in sequence; the lock prevents simultaneous ownership. Repeated `CONTROL_HEARTBEAT failed` or worker errors need investigation before a reboot test.

Update/restart the NMS at each site before using an updated robot there. The new NMS remains compatible with robots that still use ordinary polling.

## What changed

| Tracking item | Implementation | Still required |
|---|---|---|
| 1. Native watchdog | One independent owner runs the existing paced recovery logic. A successful bound health response also requires a usable control interface before resetting recovery. | Verify a short native outage/recovery on Echo; the original initiating cause of its disconnection remains undiagnosed. |
| 2. No AX210 control fallback | Device-bound transport covers NMS health/discovery, registration, polling, ACKs, scan uploads, bootstrap reports and bundle downloads. No unbound retry, proxy fallback or hostname DNS escape. | Confirm actual native packet/source behavior on Echo after installation. |
| 3. Startup recovery | Registration starts a recovery worker; it is stopped/reaped before the runtime worker takes over. Both share an ownership lock. Registration can wait without systemd's startup timeout repeatedly killing it. | One reboot after normal operation is confirmed. |
| 4. Long commands | Commands remain sequential. A separate status heartbeat runs during each command batch, nominally every 10 seconds. Recovery continues independently. Ordinary poll timing also accounts for work already done in the cycle. | One bounded, non-motion long-command check. |
| 5. AX210 scan constraint | No AX210 watchdog was added. Native selection and the existing radio lease/capture behavior are preserved and regression-tested. | Abrupt-capture interruption/restoration remains in the later scan work. |

Items 6–18 in the master list remain separate work. This batch does not fix association labels, two-MAC disassociation, other payload applications, durable ACK/scan queues or Tailscale routing. Do not mark the first four items closed until the short hardware checks pass.

## Operational details

- Native control is selected by `/etc/scanner/control-wifi-driver = brcmfmac`, discovered by driver rather than `wlan0`/`wlan1` name. Missing/ambiguous hardware fails closed.
- Unmigrated robots retain their configured/default AX210 control selection until explicitly migrated. The native installer performs that migration only after the native HTTP preflight succeeds.
- Each HTTP request gets a fresh device-bound session. A lost device or failed binding produces a transport failure. Redirected connections remain device-bound.
- This release supports the existing **numeric-IP control URLs**, including the NMS LAN address. Hostname URLs are rejected so system DNS cannot use another interface. A custom hostname-based bundle URL must be replaced with a suitable numeric-IP URL or handled in later native-scoped DNS work. Normal AP shared HTTP behavior is retained.
- Recovery runs independently of registration, location capture and command execution. It retains the existing retry pacing, pause marker and deliberate-unmanaged guards. It does not replay commands or change identity.
- `/cmd/heartbeat/{scanner}` is whitelist-checked and only updates status/liveness. It cannot collect commands, complete mobility results or ACK traffic records. Existing poll/ACK paths retain those responsibilities.
- The NMS records `last_control_heartbeat` and its peer IP separately from `last_poll`. Mobility link freshness accepts either contact; execution/result deadlines and the fixed link-grace expiry remain unchanged. The dashboard continues receiving `last_seen`.
- A registration or permission error is not solved by switching to AX210. Native-only connectivity means a real native outage will be visible while recovery operates.
- The new modules are included in the existing package lists, including the shared AP HTTP dependency. This does not certify the older bundle installation path as complete for every other dependency; use the Git deployment above for this batch. Full bundle/image parity remains item 16.

## Validation

- RunScanner: **141 targeted tests passed**, plus 16 subtests. Coverage includes real loopback device-bound HTTP, binding-denied/missing-device failure without fallback, proxy/DNS guards, AP shared behavior, one-owner handoff, heartbeat during a blocked command, startup process cleanup, installer preflight/rollback, native recovery and existing scan/iperf3 coordination.
- RunNMS: **8 targeted tests passed**, including real FastAPI heartbeat requests, whitelist/validation checks, no command consumption, old-robot poll compatibility and fixed-grace expiry.
- Python/shell syntax and patch whitespace checks passed.
- Five older tests in `tests/test_nms_mobility_link.py` fail on both the unchanged NMS baseline and this version because their extracted-function harness lacks current decorator/helper dependencies. They are not counted as passes. The fixed-deadline case and new focused link tests pass. No unrelated production mobility logic was changed to hide these failures.
- Echo's earlier unprivileged `SO_BINDTODEVICE` test passed. The offline tests do not substitute for Echo's live reconnect/reboot checks.

Patch baselines: RunScanner `750e1894679162bb6cd5612c4e577e6b070b35d3`; RunNMS `d7e2d64bb4119c95eaa1e39892a1564b381064ae`.

## Rollback

Keep these changes in their own commit in each repository. If rollback is needed, revert the **RunScanner batch commit** on the development PC, push, and pull on Echo. Do not use a destructive reset that discards local robot settings.

After restoring the prior robot code, rerun the previous installer:

```bash
sudo bash /opt/_RunScanner/tools/install_wifi_recovery.sh native
```

Restart `scanner-uploader` if it was running so it loads the restored code. The new startup timeout override may remain safely, or restore its previous contents from the printed `/var/backups/scanner-control-reliability/install.*` backup. If there was no previous override, remove only `40-control-startup.conf` and run `sudo systemctl daemon-reload`.

The NMS patch can remain because it is backward compatible. If reverting it too, revert it **after** the robot rollback and restart the NMS. Keep a local console available for the later deliberate native-loss test; this batch does not change Tailscale's route policy.
