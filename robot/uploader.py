#!/usr/bin/env python3
import os
import time
import json
from pathlib import Path

from shared.control_http import request as control_request

from shared.log import append_log_line

from config import (
    BASE_DIR,
    get_nms_base,
    SCANNER_NAME_FILE,
    LATEST_JSON_FILE,
    local_ts,
)

IFACE = os.getenv("IFACE", "wlan0")
INTERVAL = int(os.getenv("UPLOAD_INTERVAL_SEC", "60"))
WAIT_SCAN_MAX_SEC = int(os.getenv("WAIT_SCAN_MAX_SEC", "10"))
HTTP_TIMEOUT_SEC = int(os.getenv("HTTP_TIMEOUT_SEC", "8"))

LOG_PATH = BASE_DIR / "uploader.log"


def log(msg: str) -> None:
    append_log_line(
        log_path=LOG_PATH,
        msg=msg,
        ts_func=local_ts,
        ensure_parent=True,
        also_print=True,
    )


def read_scanner_name() -> str:
    # Keep env override for debugging only
    env = (os.getenv("SCANNER", "") or "").strip()
    if env:
        return env
    try:
        return SCANNER_NAME_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


PENDING = Path(__file__).resolve().parents[1] / 'monitor_reports/pending'


def upload_pending(nms_base, scanner, request, log, limit=10):
    count = 0
    for path in sorted(PENDING.glob('*.json'), key=lambda p: p.stat().st_mtime)[:limit]:
        try:
            body = path.read_bytes()
            report = json.loads(body)
            response = request('POST', nms_base.rstrip('/') + '/ingest_monitor/' + scanner,
                               data=body, headers={'Content-Type': 'application/json'}, timeout=10)
            response.raise_for_status()
            receipt = response.json()
            if receipt.get('status') != 'accepted' or receipt.get('report_id') != report['report_id']:
                raise ValueError('NMS receipt does not match report')
            path.unlink()
            count += 1
            log(f"MONITOR_UPLOAD ok report_id={report['report_id']} status={report['status']}")
        except Exception as exc:
            log(f'MONITOR_UPLOAD retained {path.name}: {exc}')
            break
    return count


def build_payload(scanner: str) -> list[dict]:
    """
    Read /tmp/latest_scan.json (written by scan_wifi.sh + parse_iw.py).
    Returns [] if missing or invalid.
    """
    try:
        if not LATEST_JSON_FILE.exists():
            return []
        s = LATEST_JSON_FILE.read_text(encoding="utf-8").strip()
        if not s:
            return []
        obj = json.loads(s)
        return obj if isinstance(obj, list) else []
    except Exception:
        return []


def wait_for_scan_file(max_wait_sec: int) -> bool:
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        try:
            if LATEST_JSON_FILE.exists() and LATEST_JSON_FILE.stat().st_size > 2:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def post_once() -> bool:
    scanner = read_scanner_name()
    if not scanner:
        log("skip upload: scanner_name.txt missing/empty (not registered yet)")
        return False

    nms_base = get_nms_base()
    if not nms_base:
        log("skip upload: offline (no NMS reachable)")
        return False

    payload = build_payload(scanner)
    if not payload:
        log("skip upload: no scan entries")
        return False

    url = f"{nms_base}/ingest/{scanner}"

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/octet-stream"}

    try:
        r = control_request('POST', url, data=body, headers=headers, timeout=HTTP_TIMEOUT_SEC)
        if 200 <= r.status_code < 300:
            log(f"UPLOAD ok scanner={scanner} via={nms_base} status={r.status_code} bytes={len(body)}")

            try:
                if LATEST_JSON_FILE.exists():
                    LATEST_JSON_FILE.unlink()
            except Exception as e:
                log(f"warning: failed to delete {LATEST_JSON_FILE}: {e}")

            return True

        log(f"UPLOAD fail scanner={scanner} via={nms_base} status={r.status_code} body={r.text[:200]}")
        return False
    except Exception as e:
        log(f"UPLOAD exception scanner={scanner} via={nms_base}: {e}")
        return False


def main() -> None:
    log(f"uploader started IFACE={IFACE} INTERVAL={INTERVAL}s")

    while True:
        try:
            from robot.network.monitor_minute import enabled
            # Pending monitor reports survive mode changes and NMS outages.
            if any(PENDING.glob('*.json')):
                scanner = read_scanner_name()
                if scanner:
                    base = get_nms_base()
                    if base:
                        upload_pending(base, scanner, control_request, log)
            # An idle monitor uploader only watches its local queue. Native
            # control reachability and recovery remain the agent's job.
            if enabled():
                time.sleep(5)
                continue
            if not wait_for_scan_file(WAIT_SCAN_MAX_SEC):
                log(f"skip upload: {str(LATEST_JSON_FILE)} not ready after {WAIT_SCAN_MAX_SEC}s")
            else:
                post_once()
        except Exception as e:
            log(f"loop error: {type(e).__name__}: {e}")

        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
