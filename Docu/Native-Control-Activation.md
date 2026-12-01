# Native control recovery: NetworkManager activation

## Install this follow-up

Apply `Native-Control-Activation-v1.patch` to RunScanner after the control
reliability and recovery timing patches, then commit/push as usual.
On the robot:

```bash
git -C /opt/_RunScanner pull
sudo bash /opt/_RunScanner/tools/install_wifi_recovery.sh native
systemctl is-active scanner-agent
```

The installer updates the root-owned helper as well as the control selector.
A git pull and agent restart alone do not update that installed helper.
The installer backs up installed files and restarts an already-running agent;
it does not disconnect Wi-Fi, edit profiles/routes, or reboot.
Confirm heartbeats resume on native Wi-Fi before the next live recovery test.

## What changed

Echo's second test detected disconnection at 11:03:13 and attempted recovery
at 11:03:18. The targeted helper failed; the backup's normal NetworkManager
activation restored the link at 11:04:17. That was not a watchdog success.

Native control now uses `nmcli --wait 15 connection up uuid UUID ifname IFACE`,
with the remembered control profile. Without remembered context while
disconnected, `connection up ifname IFACE` lets NetworkManager select an
available compatible saved profile. IFACE is discovered by the configured
brcmfmac driver, so wlan0/wlan1 changes and cloned SD cards are supported.
There are no hardcoded robot names, MACs, IPs, SSIDs or profile UUIDs.

The native path does not require wpa_cli access, initiate an extra rescan,
temporarily pin a BSSID, alter a profile, explicitly disconnect a device, or
touch AX210. NetworkManager selects the AP within the saved profile's rules.
The legacy AX210 targeted recovery path remains available to unmigrated robots.

Existing protections remain: one recovery owner, pause marker, unmanaged-device
guard, five-second initial gate, 25-second activation/IP grace, and 30-second
pacing for an associated link whose NMS path is unavailable. After a native
activation attempt, the worker waits 25 seconds before another attempt.
NM success requires the expected active profile, connected state and usable
IPv4; only a subsequent native-bound NMS health response clears the outage.
Native-only HTTP binding and heartbeat behavior are unchanged.

## Validation and remaining live check

161 offline regression tests and 25 subtests passed, covering native activation,
recovery timing, startup/runtime ownership, HTTP binding, installer behavior,
legacy targeted recovery, and scan/traffic coordination. No live radios were
changed by these tests. Patch applicability was checked against RunScanner
`bd5cd4aa2b5f7850b3335632cce9b35ccc6272f3`.

The live watchdog issue remains OPEN until one controlled disconnection restores
heartbeats without the backup timer. Expected log sequence:
`mode=native-profile`, `helper-result ... rc=0`, then
`control-bound NMS reachability restored`. If the backup prints
`BACKUP_RECONNECT`, the watchdog test has not passed.

This follow-up covers native activation only. Dashboard dual-MAC mapping,
disassociation of both radios, checker policies, other application binding and
the remaining dual-Wi-Fi audit items are still separate pending work.

Reference: https://networkmanager.dev/docs/api/latest/nmcli.html
