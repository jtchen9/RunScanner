#!/usr/bin/env python3
import os
import time
import json
from pathlib import Path

import requests
from control_http import request as control_request

from common_log import append_log_line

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


def build_payload(scanner: str):
    from scan_payload import build_payload as _build
    return _build(scanner, IFACE)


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
            from monitor_minute import enabled
            from monitor_upload import upload_pending, PENDING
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
