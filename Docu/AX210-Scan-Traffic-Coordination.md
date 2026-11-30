# AX210 scan / traffic coordination

This revision prevents cooperating scan and iperf3 launchers from using AX210
at the same time. Native Wi-Fi remains the control connection. It makes no
changes to NetworkManager profiles, routes, firewall rules or service files.

## Behavior

| Situation | Result |
| --- | --- |
| No traffic is active or waiting | A scan can acquire AX210 exclusively. |
| Traffic is active or waiting | `scan_wifi.sh once` exits 75, without running `iw` or publishing a new result. The command handler reports the deferral as unsuccessful, not a completed scan. |
| Periodic scan meets traffic | That scan is skipped; the existing loop tries again after its 60-second sleep. |
| Traffic command arrives during a scan | Accepted as waiting, in a background worker. NMS polling is not blocked by the wait. |
| Current scan finishes | Waiting traffic checks AX210 connectivity and launches, provided AX210 is connected and has IPv4. |
| Scan does not finish within 45 seconds | Waiting traffic records an error and never launches. It does not interrupt the scan. |
| Stop targets waiting traffic | It is cancelled without launching iperf3. |
| Several traffic commands arrive | Multiple traffic sessions may run together, using shared leases. Scans remain excluded until all sessions finish. |

The traffic wait limit is `RADIO_WAIT_SECONDS` in `robot_handlers_traffic.py`.
It does not consume the requested iperf3 duration. It also does not extend an
NMS experiment's overall schedule. A start acknowledgment that says "waiting"
is not evidence that traffic has begun; the start event is recorded on launch.

## Scope

- Production `scan_wifi.sh`, both one-shot and periodic, acquires an exclusive
  lease around the bounded scan pipeline.
- The existing TestAX210 tools that use `common.scanner_lock()` also acquire an
  exclusive lease around their experiment, including normal restoration. The
  old scanner-poller singleton check remains in force.
- `robot_handlers_traffic.py` acquires a shared lease before checking the AX210
  address and keeps it through execution and server-busy retries. The explicit
  `--bind-dev` and source-IP binding from the previous revision remain.
- Waiting traffic retains intent so a subsequent scan cannot repeatedly get
  ahead of it. The current scan is allowed to finish normally.
- Lock files live under `/opt/_RunScanner/.cache`. Locks are held by open file
  descriptors, not stale PID files. Do not delete these files while processes
  are running: replacement would create separate, ineffective locks.
- Production subprocesses inherit the resource descriptor. Normal completion,
  cancellation, launch failure and worker failure release it after child cleanup.

These are advisory locks. Arbitrary manual `iperf3`, `iw`, browser traffic,
other capture tools and old already-running code do not participate. This patch
does not yet implement application-wide AX210 selection, a full monitor scan,
or reconnection after monitor mode. If capture restoration leaves AX210
disconnected, the waiting traffic command fails explicitly; it does not use
native Wi-Fi as a fallback.

## Deployment and focused validation

Apply this patch on top of the explicit iperf3 device-binding revision (4186681).
After the user commits/pushes and the robot pulls, restart `scanner-agent` when
no traffic session is active. An already-running scanner-poller must also be
restarted to load the new wrapper. Foxtrot's poller was inactive when this
revision was prepared; leave it inactive until the planned scan check.

Linux offline checks (no radio changes):

```bash
python3 -m unittest discover -s tests -p 'test_ax210_radio.py' -v
python3 -m unittest discover -s tests -p 'test_robot_traffic.py' -v
python3 -m unittest discover -s tests -p 'test_scan_radio_coordination.py' -v
bash -n scan_wifi.sh
```

The tests use real Linux processes and file locks, simulated iperf3 children,
and the actual scan shell wrapper with fake `iw` and parser programs. They
cover shared traffic, exclusive scans, queue cancellation/timeout, retries,
child cleanup, descriptor inheritance, scan timeout and stale-output rejection.
They do not establish hardware or NMS end-to-end reliability.

The next robot check should use one NMS-launched traffic session and one scan
attempt, confirm the scan is deferred while native heartbeats continue, then
confirm a scan succeeds after traffic finishes. No endurance test is required
for this functional check. A full monitor-mode survey remains a later revision.
