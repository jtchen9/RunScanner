# Dual Wi-Fi routing prototype v0.3 — 2026-11-30

This is the next isolated TestAX210 increment. It does not replace production
scanning, network recovery, traffic handlers, or robot registration. Nothing is
installed merely by copying this directory. The default command is read-only.

## Evidence already obtained on Echo

- Both adapters associate to AP2 channel 36 and automatically reconnect after
  reboot when the native profile matches its hardware rather than wlan0/wlan1.
- NMS TCP/8000 exchanges were observed on native Wi-Fi; a 15-second AX210 capture
  observed none.
- The robot, as iperf3 CLIENT, transferred to the NMS ETHERNET server at
  10.143.199.219:5201, using AX210 at 192.168.11.180. Upload was 10.1 Mbit/s;
  reverse-direction download was 9.85 Mbit/s. This uses the intended upstream
  endpoint; an AP WAN packet capture was not performed in this test.
- Dedicated AX210 monitor capture recorded 9,867 packets in ten seconds.
  Direct native-Wi-Fi SSH survived. JT observed continuing NMS heartbeats at
  the console during capture. Tailscale dropped under the OLD routing.
- The initial SSH failure revealed asymmetric routing: SSH entered the native
  address but replies selected AX210. A source rule corrected that.

## What this increment implements

`policy.py` identifies one Ethernet-type brcmfmac interface and one Ethernet-type
`iwlwifi` interface. Monitor interfaces are
excluded. No interface name, robot MAC address, SSID, NMS host, or DHCP address is
hardcoded in the policy. It reads the current IPv4 NMS URL from the robot's
`nms_base.txt`, native IPv4 address from iproute2, and gateway from native DHCP
options. It never copies or prints Wi-Fi passwords.

| Traffic | Policy |
| --- | --- |
| Current NMS host + TCP port from nms_base.txt | Native control table |
| Replies sourced from native IPv4 address | Native control table (fixes SSH return path) |
| Tailscale outer sockets marked 0x80000/0xff0000 | Native control table |
| Normal application traffic | Existing main routes, normally AX210 |
| General application trying to leave native Wi-Fi | Rejected by an owned nftables output guard |
| NMS/Tailscale outer traffic trying to leave another interface | Rejected |

Native DHCP, DNS requests, IPv6 ICMP and DHCP maintenance, and replies to SSH on
port 22 are explicit native-interface exceptions. Tailscale tunnel traffic is
classified as management, including any application deliberately using that
tunnel. This is not a process-isolation/security boundary against root programs.

The control table includes a terminal unreachable default. Losing native Wi-Fi
must not cause its selected control traffic to fall through to AX210. A native
DHCP default is added ONLY to that separate table, never to main. Ordinary
internet application traffic continues to use AX210's main default.

The nftables table is independent of UFW. Its transaction is syntax-checked
before mutation; the script never flushes the global firewall or Tailscale table
52. Later UFW chains can still deny traffic. Existing UFW SSH rules are retained.

IPv4 control is supported in this increment. Tailscale's marked IPv6 outer
traffic gets an unreachable route, forcing it to find an IPv4 path rather than
silently use AX210 IPv6. Full IPv6 control routing is NOT implemented.

## First step on Echo (read-only)

Merge the ZIP's `TestAX210` directory into the existing repository on JT-Office.
Commit/push yourself, then pull on Echo, as usual. Do not replace the existing
TestAX210 directory: this adds only `TestAX210/dual_wifi`.

Run on Echo:

```bash
python3 /opt/_RunScanner/TestAX210/dual_wifi/policy.py
```

Review/paste that output first. It shows driver-selected interfaces, DHCP gateway,
NMS target, tool availability, and whether Tailscale's expected bypass rule is
visible. It makes NO route, firewall, profile or service changes. If the NMS URL
is a hostname or IPv6 address, the prototype fails explicitly rather than guess.

## Later actions — do not run all of these as a batch

Use the working direct native IPv4 SSH session for initial application, with
local-console recovery available. Tailscale's underlay changes, so the existing
Tailscale session may renegotiate. Keep AX210 connected while applying routing.

Apply TEMPORARILY:

```bash
sudo python3 /opt/_RunScanner/TestAX210/dual_wifi/policy.py apply
```

This needs the `nft` executable; if absent it stops before modifying networking.
It does not restart NetworkManager or disconnect either adapter.

After applying, the useful route checks are (substitute the inspected addresses):

```bash
ip -4 route get 192.168.11.51 ipproto tcp dport 8000
ip -4 route get 192.168.11.51 from 192.168.11.175
ip -4 route get 10.143.199.219 ipproto tcp dport 5201
ip -4 route get 1.1.1.1 mark 0x80000
```

The first two and the marked lookup should use native Wi-Fi/table 18100. The
payload lookup should use AX210. Then perform one functional capture with NMS
and Tailscale monitoring; an endurance wait is not a prerequisite.

Only after this functional check, optional persistence:

```bash
sudo python3 /opt/_RunScanner/TestAX210/dual_wifi/policy.py install
```

Installs `ax210-control-test.service`, which reconciles state every five seconds,
including DHCP/address/name changes. No per-robot address is stored in the unit.
Inspect logs with `journalctl -u ax210-control-test -n 30 --no-pager`.

Remove TEMPORARY policy (service must not be running):

```bash
sudo python3 /opt/_RunScanner/TestAX210/dual_wifi/policy.py rollback
```

Remove persistent service AND its policy:

```bash
sudo python3 /opt/_RunScanner/TestAX210/dual_wifi/policy.py uninstall
```

Rollback retains all earlier manual rules (1799/1800, table 1800), UFW settings,
Wi-Fi profiles, and production code. It returns to the pre-package experiment
configuration, not the old single-interface SD image. Existing old rules are
lower priority than the new 1700–1702 rules. The prototype owns only table 18100,
rule priorities 1700–1702, nft table `ax210_control_test`, one /run state file,
and its named systemd unit. On first application it refuses collisions.

## What remains before a shared production image

This ZIP is a routing prototype, NOT the completed production integration.

1. Native profiles must be available for every intended site. Echo's current
   native profile contains Echo's MAC. Before cloning an image, migrate matching
   to driver `brcmfmac` (NetworkManager `match.driver`), and prevent original
   payload profiles from selecting that adapter. This package does not edit any
   saved profile automatically. Keep existing credentials and site choices.
2. The current production network-recovery helper still targets AX210. It must
   recover the control adapter when NMS is unreachable, without disturbing an
   AX210 capture or payload session.
3. Current production iperf3 code binds AX210's IPv4 address with `-B`; add an
   explicit device binding and handle IP/interface changes. Do not alter the
   robot-client -> controller-WAN -> NMS-Ethernet-server topology.
4. One shared scheduler/lock must arbitrate AX210 capture versus all payload
   sessions. This routing script does NOT decide when a radio is idle and does
   NOT start or stop capture, mobility, browsers or traffic sessions.
5. Preserve robot ID as AX210 MAC; report both adapters and map AP association
   rows to that ID. Robot-wide disassociation semantics need both MACs.
6. Tailscale routing uses its documented Linux bypass mark. Echo's installed
   build and actual NMS/Tailscale continuity still need the short functional
   check. DNS resolution is not reconfigured here: verify fresh Tailscale DNS
   lookups with AX210 unavailable. A resolver pinned to AX210 needs a separate
   control-DNS change before production acceptance.
7. This polling reconciler is experimental. Changes to the NMS URL are adopted
   within five seconds; boot order, resolver handling and API discovery need
   coordinated production integration before claiming zero-leak startup or
   seamless site changes. Do not clone this as the finished production image.
8. The existing native LAN route has both DHCP and explicit copies on Echo;
   both are harmless for this test. Profile cleanup can remove duplication in
   the production profile setup. UFW's current native SSH rule is name-based;
   make the firewall's SSH handling portable before cloning too.

## Validation performed here

Python compilation and ten focused unit tests pass. One real iproute2 test
is skipped here because the execution environment blocks netlink sockets. These exercise invalid
NMS endpoints, DHCP parsing, address renewal, disconnected-control policy,
firewall isolation, and failure before applying invalid nft syntax. Network
commands were mocked in those tests. No claim is made that the new nft batch or
service has already run on Echo; `apply` checks nft syntax on the actual host.

Run tests without modifying networking:

```bash
python3 -m unittest discover -s /opt/_RunScanner/TestAX210/dual_wifi/tests -v
```

v0.2 fixes missing `ip -j` in the inspection and watch paths by enforcing JSON
output centrally in `jrun`. The regression test returns plain text without
`-j` and JSON with it, reproducing the original failure before the fix.

v0.3 reads DHCP options using explicit multiline output and strips indexed
field labels. The snapshot regression uses the DHCP fields observed on Echo
and checks the resulting gateway and DNS. Applying with a native address but
no discovered DHCP gateway now stops before any mutation.

Sources reviewed: NetworkManager nm-settings-nmcli (`match.driver`, policy
routing); Tailscale upstream `tsconst/linuxfw.go` and `net/netns/netns_linux.go`.
https://www.networkmanager.dev/docs/api/latest/nm-settings-nmcli.html
https://github.com/tailscale/tailscale/blob/main/tsconst/linuxfw.go
https://github.com/tailscale/tailscale/blob/main/net/netns/netns_linux.go
