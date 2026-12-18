# AP integration and deployment

[Operations](Operations.md) · [Robot scanning and traffic](Scanning_and_Traffic.md)

## Interface and identity

RunScanner adds registration, command polling and traffic reporting to the
existing AP firmware. The AP initiates HTTP requests to NMS (default TCP 8000).
Verify management reachability and /health, then check the WAN MAC against
the NMS roster. Do not substitute a client-facing BSSID for registration identity.

| Request | Expected behavior |
|---|---|
| POST /registry/register | Establish the assigned scanner identity. Resolve a rejected MAC before troubleshooting polls. |
| POST /ap/poll/{scanner} | Agent posts status and obtains queued commands. Default interval 10 s (AP_POLL_INTERVAL_SEC). |
| POST /cmd/ack/{scanner} | Match status and detail to cmd_id. Check the subsequent device state as well. |
| POST /ap/traffic/{scanner} | Uploader sends best-effort traffic reports when enabled. Default interval 60 s (AP_UPLOAD_INTERVAL_SEC). |

Status is distinct from a completed traffic interval. Check SSID, BSSID, band,
channel and station MAC in the correct radio context. Association data can
include signal, MCS and TX/RX rates. Do not equate a missing interval with zero
traffic. Compare measurements at the same interface and over the same window:
LAN-only traffic need not traverse WAN, and station counters do not establish
per-access-category bytes or individual mesh backhaul hops.

## Commands and checks

- ap.association.get returns a count and device list. Compare with the station's
  actual BSSID. ap.sta.associate only records a passive request; use the robot's
  sta.ap.associate workflow to select a target BSSID and profile.
- ap.sta.disassociate requires sta_mac. time_period is the nonnegative ban
  duration in seconds (default 10). This differs from a robot voluntarily
  leaving its payload network. Verify reassociation after the interval.
- ap.txpower.set takes integer txpower and optional sta_mac. Verify firmware
  support and actual power behavior before using it for normalization.
- ap.traffic.enable and ap.traffic.disable control reporting. Verify the next
  reporting window separately from the ACK.

## Provision or update

1. Check the target firmware, WAN identity, available storage and management
   access. Preserve the previous bundle and configuration. From the build
   checkout review BUNDLE_ID and the file lists in ap_make_bundle.sh and
   ap_installer.sh. Build with Bash and verify the ZIP contains install.sh,
   the AP Python modules, shared dependencies and services/ap-*.init files.
2. Publish the intended bundle to the NMS bundle repository. For first setup
   verify the retrieved GET /bootstrap/bundle/{bundle_id} archive and use
   its installer on the intended AP. For an existing AP verify the update
   mechanism on that firmware first: bundle.apply can be acknowledged before
   installation. Never infer successful installation from that response.
3. Check /opt/_RunScanner/bundle_apply.log, installed init scripts, registration
   and a fresh poll after restart. Check the MCS sampler and uploader separately.
   The AP uses init scripts, not the Pi systemd units. Avoid launching a second
   copy of an agent already managed by init.
4. If unresponsive, check logread, the NMS endpoint, WAN link and DHCP leases
   from the management console. Restore the previous known-working bundle and
   configuration if needed. Firmware flashing and factory reset are separate
   maintenance operations, not normal bundle recovery.
