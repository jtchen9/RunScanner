"""Robot iperf3 client execution with optional absolute launch targets.

Script reverse=True continues to mean robot upload. The iperf3 -R flag
therefore has the opposite value. Raw iperf3 JSON is never rewritten.
Pending records are durable; an HTTP success alone must not delete them.
"""
import math
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import uuid

from config import TRAFFIC_STATE_DIR, TRAFFIC_IPERF3_BIN, get_ax210_iface, local_ts
from robot.status_report import get_wifi_status
from ax210_radio import RadioLease

AC_TO_TOS = {"vo": 184, "vi": 136, "be": 0, "bk": 32}
_LOCK = threading.RLock()
_RUNNING = {}
RADIO_WAIT_SECONDS = 45
PREPARE_AHEAD_SEC = 0.6
AUTHORIZE_AHEAD_SEC = 0.15


def _authorized(base, scanner, execution):
    from shared.control_http import request
    with request('GET', f"{base.rstrip('/')}/traffic/_launch/{scanner}/{execution}",
                 timeout=(.5, .6)) as response:
        response.raise_for_status()
        return response.json().get("allowed") is True


def _wait_until(target, cancel, deadline):
    while not cancel.is_set():
        left = target - time.time()
        if left <= 0:
            return True
        if time.monotonic() >= deadline:
            raise TimeoutError("clock moved backwards before traffic launch")
        cancel.wait(min(left, .25))
    return False


def _interval_evidence(raw, upload):
    """Receiver intervals are session-relative. Never invent an epoch origin."""
    source = raw.get("server_output_json") if upload else raw
    source = source if isinstance(source, dict) else {}
    rows = []
    for interval in source.get("intervals") or []:
        if not isinstance(interval, dict):
            continue
        receiver = interval.get("sum") or next(iter(interval.get("streams") or []), {})
        if not isinstance(receiver, dict) or receiver.get("sender") is True:
            continue
        if not all(k in receiver for k in ("start", "end", "bytes")):
            continue
        rows.append({k: receiver[k] for k in ("start", "end", "seconds", "bytes",
                     "packets", "lost_packets", "lost_percent", "jitter_ms", "omitted")
                     if k in receiver})
    start = source.get("start") or {}
    return {"receiver": "server" if upload else "robot",
            "interval_basis": "session_relative_seconds",
            "receiver_timestamp_epoch": (start.get("timestamp") or {}).get("timesecs"),
            "first_relative_sec": rows[0].get("start") if rows else None,
            "intervals": rows, "available": bool(rows)}


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _record(kind, payload):
    record_id = uuid.uuid4().hex
    record = {"record_id": record_id, "kind": kind, **payload}
    _write(Path(TRAFFIC_STATE_DIR) / "pending" / (record_id + ".json"), record)
    return record


def pending_records(limit=20):
    """Read without consuming records."""
    records = []
    with _LOCK:
        for path in sorted((Path(TRAFFIC_STATE_DIR) / "pending").glob("*.json")):
            records.append(json.loads(path.read_text(encoding="utf-8")))
            if len(records) >= limit:
                break
    return records


def acknowledge_records(record_ids):
    """Call only for individual IDs durably accepted by the NMS."""
    with _LOCK:
        for record_id in record_ids:
            if re.fullmatch(r"[0-9a-f]{32}", str(record_id)):
                (Path(TRAFFIC_STATE_DIR) / "pending" / (record_id + ".json")).unlink(missing_ok=True)


def quarantine_records(rejections):
    """Keep rejected records on disk for inspection instead of dropping them."""
    with _LOCK:
        for item in rejections:
            record_id = item.get("record_id")
            if not isinstance(record_id, str) or not re.fullmatch(r"[0-9a-f]{32}", record_id):
                continue
            source = Path(TRAFFIC_STATE_DIR) / "pending" / (record_id + ".json")
            if source.exists():
                record = json.loads(source.read_text(encoding="utf-8"))
                record["rejection_detail"] = str(item.get("detail") or "")
                _write(Path(TRAFFIC_STATE_DIR) / "rejected" / source.name, record)
                source.unlink()


def _integer(value, name, low, high):
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
        raise ValueError(name + " must be an integer")
    value = int(value)
    if not low <= value <= high:
        raise ValueError(name + " out of range")
    return value


def _prepare(args):
    # server_host/server_port are internal delivery fields, not new script fields.
    host = str(args.get("server_host") or "").strip()
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError("server_host required")
    port = _integer(args.get("server_port"), "server_port", 1, 65535)
    duration = _integer(args.get("duration_sec"), "duration_sec", 1, 1200)
    interval = _integer(args.get("report_interval_sec", 60), "report_interval_sec", 1, 60)
    reverse = args.get("reverse")
    if not isinstance(reverse, bool):
        raise ValueError("reverse must be a boolean")
    ac = str(args.get("ac") or "").lower()
    protocol = str(args.get("protocol") or "").lower()
    if ac not in AC_TO_TOS or protocol not in ("tcp", "udp"):
        raise ValueError("invalid ac or protocol")
    iface = get_ax210_iface()
    if not iface:
        raise ValueError("AX210 interface unavailable")
    wifi = get_wifi_status(iface)
    if not wifi.get("connected"):
        raise ValueError("AX210 is not connected")
    addresses = json.loads(subprocess.check_output(
        ["ip", "-j", "-4", "addr", "show", "dev", iface], text=True, timeout=2))
    ips = [a["local"] for entry in addresses for a in entry.get("addr_info", [])
           if a.get("family") == "inet" and a.get("scope") == "global"]
    if not ips:
        raise ValueError("AX210 has no IPv4 address")
    if args.get("_timed"):
        from robot.network.sta_wifi import desired_state
        expected = desired_state().get("bssid")
        if expected and str(wifi.get("assoc_bssid") or "").lower() != expected.lower():
            raise ValueError("AX210 BSSID differs from requested association")
    cmd = [TRAFFIC_IPERF3_BIN, "-4", "-c", host, "-p", str(port),
           "--bind-dev", iface, "-B", ips[0], "-t", str(duration), "-i", str(interval),
           "--tos", str(AC_TO_TOS[ac]), "-J"]
    if not reverse:
        cmd.append("-R")
    metadata = {"reverse": reverse, "protocol": protocol, "ac": ac,
                "duration_sec": duration, "report_interval_sec": interval,
                "server_host": host, "server_port": port,
                "client_role": "robot", "iperf_reverse": not reverse,
                "wifi_start": wifi, "source_ip": ips[0]}
    if protocol == "udp":
        if args.get("_validation"):
            interval = 60 if reverse else 10
            cmd[cmd.index("-i") + 1] = str(interval)
            if reverse:
                cmd.append("--get-server-output")
            metadata.update(report_interval_sec=interval, validation_profile="udp_receiver_10s")
        bitrate = str(args.get("bitrate") or "")
        if not re.fullmatch(r"[1-9]\d*(?:\.\d+)?[KMG]?", bitrate):
            raise ValueError("invalid bitrate")
        size = _integer(args.get("packet_size"), "packet_size", 64, 1472)
        cmd += ["-u", "-b", bitrate, "-l", str(size)]
        metadata.update(bitrate=bitrate, packet_size=size)
    else:
        parallel = _integer(args.get("parallel", 1), "parallel", 1, 16)
        cmd += ["-P", str(parallel)]
        metadata["parallel"] = parallel
    return cmd, metadata


def _terminate(proc):
    """Reap a launched child before releasing its radio lease."""
    if proc is not None and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()


def start_session(scanner, args, execution_id, *, target=None, grace=2, validation=False, nms_base=""):
    """Launch, or accept a bounded background wait for the current scan."""
    session_id = str(args.get("session_id") or "").strip()
    if not scanner or not session_id or not execution_id:
        return False, "scanner, session_id and cmd_id required"
    args = dict(args, _validation=validation, _timed=target is not None)
    received = time.time()
    if target is not None:
        try:
            target, grace = float(target), float(grace)
            if not (math.isfinite(target) and 0 <= grace <= 60 and target <= received + 120):
                raise ValueError
        except (ValueError, TypeError):
            return False, "invalid traffic launch window"
    key = (scanner, session_id)
    digest = hashlib.sha256((scanner + ":" + str(execution_id)).encode()).hexdigest()
    claim = Path(TRAFFIC_STATE_DIR) / "executions" / (digest + ".json")
    with _LOCK:
        if claim.exists():
            previous = json.loads(claim.read_text(encoding="utf-8"))
            return previous.get("status") != "error", "execution already recorded: " + previous.get("status", "unknown")
        if key in _RUNNING:
            return False, "session already running"
        context = {"scanner": scanner, "session_id": session_id,
                   "execution_id": str(execution_id)}
        timing = {"requested_epoch": target, "robot_dispatch_epoch": received,
                  "state": "immediate" if target is None else "armed"}
        if target is not None:
            timing.update(grace_sec=grace, on_grid=target % 10 == 0,
                          late_delivery=received > target)
        context["traffic_timing"] = timing
        metadata, started_at, proc, lease = {}, None, None, None
        state = {"proc": None, "stop_requested": False,
                 "execution_id": str(execution_id), "cancel": threading.Event()}

        def launch(port, prepared=None):
            nonlocal proc, metadata, started_at
            # Check connectivity only after the scan has released AX210.
            cmd, metadata = prepared or _prepare({**args, "server_port": port})
            context.update(metadata)
            _write(claim, {**context, "status": "launching"})
            before = time.time()
            if target is not None and not target <= before <= target + grace:
                timing["state"] = "missed"
                raise TimeoutError("outside scheduled launch window")
            timing["spawn_requested_epoch"] = before
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, start_new_session=True, pass_fds=lease.pass_fds)
            stamp = time.time()
            timing.update(process_started_epoch=stamp, state="launched")
            if target is not None:
                timing.update(lateness_sec=stamp-target, outside_grace=stamp > target+grace,
                              missed_target=stamp > target+grace)
            state["proc"] = proc
            started_at = local_ts()

        def record_start():
            _record("event", {**context, "action": "traffic.session.start",
                              "status": "ok", "started_at": started_at,
                              "completion_time": started_at, "detail": "client process launched"})

        try:
            first_port = _integer(args.get("server_port"), "server_port", 1, 65535)
            ports = args.get("server_ports") or [first_port]
            if not isinstance(ports, list) or not 1 <= len(ports) <= 100:
                raise ValueError("invalid server_ports")
            ports = [_integer(port, "server_port", 1, 65535) for port in ports]
            ports = [first_port] + [port for port in ports if port != first_port]
            lease = RadioLease('traffic')
            ready = target is None and lease.try_acquire()
            if ready:
                launch(first_port)
                record_start()
            else:
                _write(claim, {**context, "status": "armed" if target is not None else "waiting_for_radio"})
        except Exception as exc:
            try:
                _terminate(proc)
            finally:
                if lease is not None:
                    lease.close()
            detail = "start failed: " + str(exc)
            _write(claim, {**context, "status": "error", "detail": detail})
            _record("result", {**context, "status": "error", "detail": detail,
                               "completion_time": local_ts(), "raw": {}})
            return False, detail
        _RUNNING[key] = state
        wait_deadline = time.monotonic() + RADIO_WAIT_SECONDS

        if target is not None:
            wait_deadline = time.monotonic() + max(0, target - time.time()) + grace + 1

        def watch():
            raw, detail, status = {}, "", "ok"
            attempts = []
            try:
                if target is not None:
                    cancel = state["cancel"]
                    _wait_until(target - PREPARE_AHEAD_SEC, cancel, wait_deadline)
                    while not cancel.is_set():
                        if time.time() > target + grace or time.monotonic() > wait_deadline:
                            timing["state"] = "missed"
                            raise TimeoutError("missed target: late delivery or busy AX210")
                        if not lease.try_acquire():
                            cancel.wait(.02)
                            continue
                        prepared = _prepare(args)
                        observed = prepared[1]["wifi_start"].get("assoc_bssid")
                        if not observed:
                            raise ValueError("AX210 association BSSID unavailable")
                        if not _wait_until(target - AUTHORIZE_AHEAD_SEC, cancel, wait_deadline):
                            break
                        if not _authorized(nms_base, scanner, execution_id):
                            state["stop_requested"] = True
                            break
                        timing["authorized_epoch"] = time.time()
                        if _wait_until(target, cancel, wait_deadline):
                            with _LOCK:
                                if not state["stop_requested"]:
                                    launch(first_port, prepared)
                                    record_start()
                        break
                elif not ready:
                    while not state["cancel"].is_set():
                        if time.monotonic() >= wait_deadline:
                            raise TimeoutError("AX210 scan did not finish within radio wait limit")
                        if lease.try_acquire():
                            with _LOCK:
                                if not state["stop_requested"]:
                                    launch(first_port)
                                    record_start()
                            break
                        state["cancel"].wait(.05)
                # Waiting for a scan does not consume the requested traffic duration.
                deadline = time.monotonic() + metadata.get("duration_sec", 0) + 45
                for index, port in enumerate(ports):
                    if proc is None:
                        break  # Cancelled before launch.
                    if index:
                        with _LOCK:
                            if state["stop_requested"]:
                                break
                            launch(port)
                    try:
                        out, err = proc.communicate(timeout=max(.1, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        out, err = proc.communicate()
                        status, detail = "error", "session timeout"
                    timing["process_completed_epoch"] = time.time()
                    try:
                        raw = json.loads(out)
                        if not isinstance(raw, dict):
                            raise ValueError("expected JSON object")
                    except (ValueError, TypeError):
                        raw = {"raw_output": out}
                        status, detail = "error", detail or "invalid iperf3 JSON"
                    attempts.append({"server_port": port,
                                     "process_started_epoch": timing["process_started_epoch"],
                                     "process_completed_epoch": timing["process_completed_epoch"], "error": str(raw.get("error") or ""),
                                     "returncode": proc.returncode})
                    busy = "server is busy" in str(raw.get("error") or "").lower()
                    if busy and index + 1 < len(ports) and not state["stop_requested"] and time.monotonic() < deadline:
                        continue
                    if proc.returncode != 0 or raw.get("error"):
                        status = "error"
                        detail = detail or str(raw.get("error") or err.strip() or "iperf3 failed")
                    break
                if state["stop_requested"]:
                    status, detail = "stopped", "stop requested"
                    timing["state"] = "stopped" if proc is not None else "cancelled"
            except Exception as exc:
                status, detail = "error", "watcher failed: " + str(exc)
                if timing["state"] == "armed":
                    timing["state"] = "missed" if isinstance(exc, TimeoutError) else "not_launched"
            finally:
                try:
                    _terminate(proc)
                finally:
                    timing["completed_epoch"] = time.time()
                    if target is not None and proc is None:
                        timing["missed_target"] = timing["state"] != "cancelled"
                        timing["decision_offset_sec"] = timing["completed_epoch"] - target
                    if proc is not None:
                        origin = (raw.get("start") or {})
                        stamp = origin.get("timestamp") if isinstance(origin, dict) else None
                        if isinstance(stamp, dict):
                            timing["iperf_timestamp_epoch"] = stamp.get("timesecs")
                        # iperf intervals are relative, not anchored to Popen.
                        rows = raw.get("intervals")
                        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                            total = rows[0].get("sum")
                            if isinstance(total, dict):
                                timing["first_interval_start_sec"] = total.get("start")
                    if validation:
                        try:
                            context["udp_receiver"] = _interval_evidence(raw, args["reverse"])
                        except (TypeError, ValueError, AttributeError):
                            context["udp_receiver"] = {"available": False, "intervals": []}
                    try:
                        wifi_end = get_wifi_status(metadata["wifi_start"]["iface"])
                    except Exception:
                        wifi_end = {}
                    with _LOCK:
                        try:
                            _record("result", {**context, "started_at": started_at,
                                               "completion_time": local_ts(), "status": status,
                                               "detail": detail, "raw": raw, "wifi_end": wifi_end,
                                               "attempts": attempts,
                                               "returncode": proc.returncode if proc is not None else None})
                            _write(claim, {**context, "status": status, "detail": detail})
                        finally:
                            lease.close()
                            _RUNNING.pop(key, None)

        try:
            threading.Thread(target=watch, daemon=True).start()
        except Exception as exc:
            try:
                _terminate(proc)
            finally:
                lease.close()
                _RUNNING.pop(key, None)
            detail = "watcher start failed: " + str(exc)
            _write(claim, {**context, "status": "error", "detail": detail})
            _record("result", {**context, "status": "error", "detail": detail,
                               "completion_time": local_ts(), "raw": {}})
            return False, detail
        if target is not None:
            return True, "scheduled traffic accepted: " + session_id
        return True, ("client process launched: " if ready else "waiting for AX210 scan: ") + session_id


def stop_session(scanner, args):
    key = (scanner, str(args.get("session_id") or "").strip())
    with _LOCK:
        state = _RUNNING.get(key)
        if state is None:
            return False, "no running session"
        expected = str(args.get("execution_id") or "")
        if expected and expected != state["execution_id"]:
            return False, "stop execution does not match running session"
        state["stop_requested"] = True
        state["cancel"].set()
        try:
            if state["proc"] is not None:
                os.killpg(state["proc"].pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as exc:
            state["stop_requested"] = False
            state["cancel"].clear()
            return False, "stop failed: " + str(exc)
        proc = state["proc"]
        def kill_if_needed():
            with _LOCK:
                if proc is not None and proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        timer = threading.Timer(3, kill_if_needed)
        timer.daemon = True
        timer.start()
        _record("event", {"scanner": scanner, "session_id": key[1],
                          "execution_id": state["execution_id"],
                          "action": "traffic.session.stop", "status": "ok",
                          "detail": "stop requested", "completion_time": local_ts()})
        return True, "stop requested"
