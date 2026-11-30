# Native Wi-Fi recovery: Foxtrot pilot

## Scope

Foxtrot has already rebooted with Native-Control-AP3 connected, AX210
disconnected, and NMS reporting through 192.168.11.232. Registration already
uses the native Wi-Fi MAC. Do not change the registry identity.

This revision changes recovery interface selection only. It does not change
registration, scanner-agent.service, scanning, traffic generation, routes,
firewall, NetworkManager profiles or Tailscale settings. No reboot is needed
to install it. Scanning and iperf3 continue to select AX210.

## Per-robot selection

The root-owned file `/etc/scanner/control-wifi-driver` selects recovery:

| File content | Recovery interface |
| --- | --- |
| File absent | Exactly one `iwlwifi` Wi-Fi interface (existing AX210 behavior) |
| `iwlwifi` | Exactly one `iwlwifi` Wi-Fi interface |
| `brcmfmac` | Exactly one `brcmfmac` Wi-Fi interface (native Wi-Fi) |

Invalid/unreadable settings, missing hardware or multiple matching interfaces
cause recovery to wait, with no fallback to the other driver. Detection uses
sysfs driver/type/wireless entries, not `wlan0` versus `wlan1`. Interface changes
discard cached profile/BSSID context. Native profiles bound by MAC are accepted
only when their MAC matches the selected interface. Unmanaged/unavailable
devices and maintenance pause markers remain respected.

`tools/scanner_control_wifi.py` is the shared read-only selector. The agent
imports its repository copy; the privileged helper loads an adjacent,
root-owned installed copy. The installer updates both installed components
while the agent is stopped, then writes the selected driver. There is no NMS
address-file dependency and no new background service.

The existing narrow direct-nmcli sudo permission for `wlP1p1s0` is retained
for robots still using the legacy AX210 recovery fallback. Native automatic
activation goes through the root-owned helper's `--auto` operation, which
derives the interface itself and only activates a disconnected/failed device.
It does not accept an interface name from the caller. Targeted activation
and rescan also use the selected control driver.

## Shared-code workflow

On the Windows code repository, apply Native-WiFi-Recovery-v1.patch, inspect
the diff, then commit and push normally. No GitHub commit or push was made
when preparing this patch.

On Foxtrot, pull the commit. The initial check is read-only:

```sh
cd /opt/_RunScanner
python3 tools/scanner_control_wifi.py brcmfmac
```

Expect driver `brcmfmac`, interface `wlan0` or `wlan1`, one candidate and no
error. Passing the driver here only inspects it; it does not opt the robot in.
Before installation, the no-argument inspection still shows the legacy driver
if no setting exists.

When instructed to install on stationary Foxtrot with no experiment active:

```sh
sudo bash tools/install_wifi_recovery.sh native
```

This command validates the files and selector, saves installed-file backups
under `/var/backups/scanner-wifi-recovery/install.*`, installs the helper,
selector and sudoers file, and writes `brcmfmac` to the per-robot setting. It
briefly stops/restarts an already-running scanner-agent. An inactive agent
is left inactive. Wi-Fi connections are not explicitly disconnected.

The existing service registration pre-start runs again on restart. It must
still be able to reach the NMS through native Wi-Fi. The installer does not
claim that an active service alone proves heartbeat reception.

If a checked installation step fails after replacement begins, the installer
attempts to restore its four installed files/settings and the prior running
state. It reports restoration failures. This is not protection against power
loss or SIGKILL. The backup does not revert repository source, Wi-Fi profiles,
or this robot's earlier migration settings.

Do not run the `native` installation on other robots until their native
connection has been prepared. No-argument installation preserves an existing
setting; if absent it preserves the AX210 default. A git pull alone does not
select native mode. Existing robots with the old helper keep the legacy
AX210 calls until their helper is updated; no native setting should be created
manually before installing the matching helper.

## Focused verification

After installation, inspect the effective installed selector:

```sh
python3 /usr/local/libexec/scanner_control_wifi.py
```

Confirm NMS heartbeats still arrive through native Wi-Fi and AX210 remains
disconnected. Only then plan one supervised recovery test. Do not disconnect
the sole control interface without an agreed recovery path. Hardware recovery
on Foxtrot has NOT been tested by the automated checks.

Offline checks from the repository root:

```sh
python3 -m unittest discover -s tests -p 'test_*wifi_recovery*.py'
python3 -m unittest discover -s tests -p test_native_wifi_install.py
bash -n tools/install_wifi_recovery.sh
```

48 recovery/selection tests and 7 installer simulations pass. The installer
simulations redirect system paths to temporary directories and mock service
commands. They verify installation, preflight rejection, retained defaults,
and rollback after replacement/restart failures. They do not validate the
Pi's NetworkManager or wireless driver. The older `tools/test_network_recovery.py`
is a historical test for an earlier recovery API, not the current test suite.

## Limits and next work

Initial boot connectivity remains NetworkManager's responsibility: registration
finishes before the agent recovery loop starts. Long-running commands and NMS
timeouts can delay recovery; its existing timing policy is unchanged.

This per-robot setting is not yet a complete common-image migration. The
Native-Control-AP3 profile currently contains Foxtrot's MAC; profile portability
and other sites need their own review. Dashboard association roles, concurrent
payload/scan scheduling and two-radio routing are outside this revision.
