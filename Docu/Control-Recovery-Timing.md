# Control recovery timing correction

## Observed result on Echo — 1 December 2026

Normal operation and reboot passed with NMS reports through native Wi-Fi at
192.168.11.175. During the deliberate native-disconnection test, no reports
through AX210's 192.168.11.180 were observed. However, the watchdog did not
restore connectivity before the backup timer:

- 10:52:18: control-bound NMS probe failure detected.
- 10:52:41: backup timer logged `BACKUP_RECONNECT`.
- 10:52:44: backup activation completed.
- 10:52:48: watchdog observed restored NMS reachability.

This was a **failed watchdog recovery test**, not a recovery pass.

## Correction

The worker previously waited for HTTP discovery before inspecting native link
state. Discovery could also spend two full timeout budgets on the same NMS
address when cached and fixed endpoints matched. That is consistent with the
25-second gap between the initial outage log and the next recovery-state log.

The corrected worker checks the selected control interface first. Disconnected,
activating, missing-IP and unknown states go directly to the existing recovery
policy without an HTTP probe. That policy still owns its five-second initial
gate, activation grace, retry pacing, maintenance pause and unmanaged guards.
Only connected interfaces require an NMS health probe. State transitions are
logged explicitly.

Discovery no longer repeats a failed probe to the same cached/fixed endpoint.
The normal per-probe timeout and the connected-but-unreachable grace remain
unchanged. An HTTP probe already in progress when the link drops can still take
its normal timeout; the next worker check inspects link state first.

This is a small follow-up to Control-Reliability-Batch1-v1, not a replacement
for it. No NMS patch, installed-helper update, routing change or reboot is needed.

## Install

In the Windows RunScanner checkout, apply the follow-up patch, commit and push:

```powershell
git apply --check .\Native-Control-Recovery-Timing-v1.patch
git apply .\Native-Control-Recovery-Timing-v1.patch
```

Then on Echo:

```bash
git -C /opt/_RunScanner pull --ff-only
sudo systemctl restart scanner-agent
```

Confirm native NMS reports resume before any further disconnection test. The
watchdog item remains open until a bounded repeat test shows actual watchdog
activation and recovery before the backup reconnect. On that repeat test, arm
the backup and disconnect consecutively so time spent exchanging chat messages
does not consume the backup window.

Regression coverage includes recovery activation at the existing five-second
gate without any HTTP call, intentional-unmanaged preservation, connected-link
health checks, single-owner handoff, and cached/fixed endpoint deduplication.
