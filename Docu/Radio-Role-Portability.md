# Radio roles in a shared robot image

The Office reboot check on Echo confirmed both Wi-Fi connections reconnect and
the NMS route uses native Wi-Fi. The SD card came from Foxtrot; robot identity
correctly changed to Echo using Echo's native MAC.

Saved profiles now use these rules at all three sites:

| Profiles | Driver | Fixed interface/MAC | Autoconnect | IPv4/IPv6 metric |
|---|---|---|---|---|
| Native-Control-AP1/AP2/AP3 | brcmfmac | none | yes | 700 |
| prplMesh_FH_FFF8B8/FFF8C8/FFF958 | iwlwifi | none | yes | 900 |

Each native profile uses its site's existing credentials and
`802-11-wireless.cloned-mac-address=permanent`. This keeps each physical robot's
MAC. AP1's profile is prepared but its wireless connection has not been tested
with the revised image at DemoRoom. AP3 was tested before removing the
Foxtrot-specific MAC restriction; the portable revision needs a later site test.

These are NetworkManager settings stored on the SD card, not files updated by
`git pull`. A robot receiving only the code patch does not automatically receive
these profiles or native-recovery installation. The shared image includes
`/etc/scanner/control-wifi-driver` containing `brcmfmac` and native Wi-Fi managed
by NetworkManager. Keep the established native recovery installer for other images.

## Code changes in this patch

- `config.get_reg_iface()` selects the unique physical brcmfmac interface for
  robot identity. AP `wan` identity remains supported. Missing or ambiguous
  native hardware yields no robot identity rather than another radio's MAC.
- `config.get_ax210_iface()` selects the unique physical iwlwifi interface.
- `scan_wifi.sh` discovers iwlwifi independent of interface name; an explicit
  `IFACE` selecting native Wi-Fi is rejected. Multiple Intel interfaces are
  treated as ambiguous.
- Legacy `wifi_status` selects connected AX210 first, then connected native
  Wi-Fi, using driver identity. A native wlan1 is no longer mistaken for AX210.

This patch uses the existing `tools/scanner_control_wifi.py` introduced by the
native recovery revision. It does not install profiles, alter routing or change
NMS schemas. Apply it to RunScanner, commit/push using the established workflow,
pull on the robot, then restart `scanner-agent` to load the Python changes.

## Distinguish identity, control and payload metadata

| Field / observation | Existing meaning |
|---|---|
| Registration MAC | Native hardware identity on robots |
| NMS `last_poll_ip` | Actual HTTP poll source observed by NMS |
| Legacy `wifi_status` | Connected AX210 association, falling back to native when AX210 is disconnected |
| Registration `ip` | Legacy AX210 address selected by `common_register.get_ip_best_effort()` |

The last two fields are not proof of the control transport. This patch preserves
their meanings for current consumers. Explicit control/payload status fields,
dual-MAC association/disassociation handling, and strict no-fallback control
routing remain separate integration work. Route metrics prefer native but do
not prohibit control traffic from falling back to AX210 if native goes down.
The iperf client remains explicitly bound to AX210 and its current IPv4 address.

Manual monitor survey frequencies remain configured in
`tools/scan_ax210_monitor.py`; review them when site channel plans change.

## Validation

Offline regression suites cover native recovery, payload binding, scan/traffic
exclusion, normal and swapped interface names, missing/ambiguous radios, native
scan override rejection and preserved AP WAN identity. Tests use fake hardware
and commands; no live radio operations are performed by the test suite.

Read-only check after pulling on a robot:

```sh
cd /opt/_RunScanner
python3 -c "from config import get_reg_iface,get_ax210_iface; print('Identity:',get_reg_iface()); print('Payload:',get_ax210_iface())"
```

Expected on Echo now: `Identity: wlan0`, `Payload: wlP1p1s0`.
