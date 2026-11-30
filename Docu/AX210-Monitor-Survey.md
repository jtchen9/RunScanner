# AX210 monitor survey, first manual revision

## Purpose and boundaries

Collect separate antenna-indexed received powers for AP beacons and probe
responses, while native Wi-Fi remains the NMS control connection. This revision
is a manual data-validation stage before changing the production uploader or
Game-1A1. It does not install or restart services, edit profiles, change routes,
modify regulatory settings, reload drivers, or publish `/tmp/latest_scan.*`.
It does temporarily disconnect AX210, capture, and restore its connection.

All implementation lives in `ax210_monitor/`. The capture engine and decoder
are promoted copies of the tested TestAX210 implementation, with stricter
tuning checks, antenna indexing and connection restoration. Production code
never imports TestAX210. The old experimental tools remain untouched.

## First run on Foxtrot

Apply the patch on the Windows development PC, commit/push, and pull on Foxtrot
through the usual workflow. This requires the previously installed radio
coordinator (`ax210_radio.py`, revision 607476a or later). No service restart
is needed for this new manual entry point.

From Foxtrot's SSH shell, with native control working:

```bash
sudo python3 /opt/_RunScanner/tools/scan_ax210_monitor.py
```

Settings are **inside the `CONFIG` dictionary at the bottom of
`tools/scan_ax210_monitor.py`**. There is no argument parser. Defaults:

| Primary MHz | Receiver width MHz | Receiver center MHz | Dwell |
| --- | --- | --- | --- |
| 2412 | 20 | 2412 | 3 seconds |
| 5180 | 80 | 5210 | 3 seconds |
| 6115 | 160 | 6185 | 3 seconds |

This is a sweep of the three known lab primary channels, not a full-spectrum
scan. Other channels require explicit profiles in CONFIG. A 30-second budget
covers capture and tuning; preflight and restoration are additional. Normal
capture dwell totals nine seconds. Every subprocess has a timeout; reconnect
uses NetworkManager's 20-second wait with a 25-second process timeout.

The tool checks that exactly one native brcmfmac interface is associated, has
IPv4, and is selected by the NMS TCP route with a native source address. It
reads the current `nms_base.txt`; this version requires a LAN IPv4 literal.
Missing registration data or a route through AX210 causes refusal before any
radio change. Interface discovery uses drivers, not `wlan0`/`wlan1` naming.

The same exclusive radio lease used by ordinary scans is held through AX210
disconnect, capture, and restoration. If traffic is active or waiting, it
returns `SCAN_DEFERRED` / exit 75 before disconnecting. Traffic arriving during
capture waits under the existing 45-second policy; it may time out if capture
plus restoration takes longer. Manual uncoordinated radio programs remain
outside this mechanism.

## Restoration

Before mutation the manifest records AX210's NetworkManager state, active
connection UUID, association, addresses and link state. Only this selected
adapter and the monitor interface created by this process are changed. The
tool refuses an additional named netdev on the same PHY.

Normal completion, command failure and Ctrl+C/SIGTERM all attempt restoration.
For a previously connected adapter, it reactivates the **same connection UUID**
and checks association and IPv4. The AP/BSSID, band or DHCP address may differ
after reconnect; `connection_before` and `connection_after` record that outcome.
The script does not silently pin a BSSID or claim exact link-state equality.

Expected final output: `Status: completed; AX210 restored: True`, followed by a
ZIP path under `/opt/_RunScanner/monitor_results/`. The ZIP is owned by the sudo
invoker for ordinary scp download. Raw session directories remain for diagnosis.

If `restore_ok` is false, inspect the saved restoration commands and error
before another capture. Native Wi-Fi is not manipulated. A power loss or
SIGKILL cannot run Python's restoration code: this revision provides recorded
restoration intent, not a new boot recovery service.

## Data contract

| Output | Contents |
| --- | --- |
| `manifest.json` | Requested/attempted/skipped profiles, native control route before/after, AX210 connection before/after, capture return codes, drop counters, file hashes and restoration status. |
| `commands.jsonl` | Commands and outcomes; no Wi-Fi passwords are read. |
| `*.pcap*` | Original Radiotap beacon/probe-response packets, captured with tcpdump's management-frame filter. |
| `frames.csv` | Packet time, transmitter/BSSID, SSID bytes, frame subtype, rate/PHY metadata, antenna signals, FCS checks and exclusion reason. |
| `measurements.json` | Separate groups by transmitter BSSID, frequency, frame subtype, PHY/rate and receiver profile; counts and statistics for each antenna. |
| `*.tcpdump.log` | Capture diagnostics and reported packet/drop counts. Missing counters remain null, not zero. |

`chain0_dbm` and `chain1_dbm` in frame rows correspond to `rssi_0` and `rssi_1`
summary statistics. Antenna IDs come from Radiotap's antenna field in the same
namespace as the signal. Unknown antenna readings stay JSON null / empty CSV
cells. The first reported signal (`rssi_dbm`) is retained separately and is
never used to fill a missing chain. Duplicate antenna labels are treated as
ambiguous. A frame with only one reported chain remains usable for that chain.

Statistics include sample count, linear-power mean expressed in dBm, median,
sample standard deviation in dB, minimum and maximum. Paired sample counts
are reported separately. Counts are frame observations, not proof of
statistical independence. Selection bias near sensitivity remains possible.

Beacons and probe responses are never pooled together, nor are distinct rates.
Only frames with verifiable, matching FCS, consistent frequency/tuning, and
valid management bodies contribute to summaries. Unknown/unsupported Radiotap
formats are counted as decoder errors and retained in raw PCAPs. Retries,
truncation, bad FCS, channel mismatches and unverified tuning are excluded.

Receiver width is not treated as transmitted PPDU width or the AP's configured
bandwidth. Unknown PHY quantities stay unknown. The actual transmitting BSSID
is used; nontransmitted BSSID profiles inside Multiple-BSSID elements are not
expanded into fictitious independent RSSI observations.

No AP transmit-power normalization is applied yet. The later NMS join must
select the AP table/rate and explicitly record the four-transmit-chain
assumption. This raw schema preserves the evidence needed for that step.

## Validation and remaining acceptance

Offline tests use synthetic Radiotap/PCAP fixtures and simulated network
commands; no Wi-Fi hardware is required. On Linux:

```bash
python3 -m unittest discover -s tests -p 'test_monitor_survey.py' -v
```

Historical replay also checked Foxtrot's 5 GHz archive and Julia's 6 GHz archive.
Foxtrot AP3 fronthaul beacon group reproduced 196 paired observations with
medians -32 / -34 dBm. Julia's 6 GHz backhaul beacon group retained 1,758 frames:
843 antenna-0 readings, 968 antenna-1 readings and only 53 paired observations.
Missing entries were not replaced by the scalar signal or by a fixed value.

Live acceptance still requires the first new Foxtrot sweep: inspect native
heartbeats during capture, all profile outcomes, restoration, FCS/decode/drop
counts, and per-chain coverage. Then adapt the NMS ingestion/normalization and
survey scheduling before collecting a replacement overnight radio map.

Radiotap field references:
- https://www.radiotap.org/fields/Antenna.html
- https://www.radiotap.org/fields/Antenna%20signal.html
- https://www.radiotap.org/fields/Radiotap%20Namespace.html
