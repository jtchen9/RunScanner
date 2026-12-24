#!/usr/bin/env python3
import json
import time
from typing import Any, Dict, Tuple, Callable, Optional

import requests
from shared.control_http import request as control_request


def fetch_commands(
    nms_base: str,
    scanner: str,
    poll_limit: int,
    http_timeout_sec: int,
    av_streaming: Optional[int] = None,
    mobility_report: Optional[Dict[str, Any]] = None,
    status_report: Optional[Dict[str, Any]] = None,
    traffic_records: Optional[list[Dict[str, Any]]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Poll NMS for due commands using POST.

    Body:
      {
        "limit": int,
        "av_streaming": 0/1,
        "status_report": {...} | null,
        "mobility_report": {...} | null
      }
    """
    url = f"{nms_base}/cmd/poll/{scanner}"

    body: Dict[str, Any] = {
        "limit": poll_limit,
        "traffic_timing_v1": True,
        "av_streaming": av_streaming,
        "status_report": status_report,
        "mobility_report": mobility_report,
        "traffic_records": traffic_records or [],
    }

    try:
        if status_report and isinstance(status_report.get("status_timing"), dict):
            status_report["status_timing"]["send_attempt_epoch"] = time.time()
        sample = mobility_report.get("move2scan") if isinstance(mobility_report, dict) else None
        if isinstance(sample, dict):
            # Per attempt only: do not mutate the pending observation on retry.
            body["mobility_report"] = {**mobility_report,
                "move2scan": {**sample, "send_attempt_epoch": time.time()}}
        if traffic_records:
            stamp = time.time()
            body["traffic_records"] = [
                {**r, "traffic_timing": {**r.get("traffic_timing", {}), "send_attempt_epoch": stamp}}
                for r in traffic_records]
        r = control_request('POST', url, json=body, timeout=http_timeout_sec)
        if r.status_code != 200:
            return False, {"error": f"http {r.status_code}", "text": r.text[:200]}
        return True, r.json()
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        return False, {"error": f"exception {type(e).__name__}",
                       "detail": str(e)[:200], "transport_failure": True}
    except Exception as e:
        return False, {"error": f"exception {type(e).__name__}", "detail": str(e)[:200]}
    

def ack_command(
    nms_base: str,
    scanner: str,
    cmd_id: str,
    status: str,
    detail: str,
    http_timeout_sec: int,
    ts_func: Callable[[], str],
    log_func: Optional[Callable[[str], None]] = None,
    *, send: Callable = control_request,
) -> None:
    """
    Best-effort ACK. Never raises.
    """
    url = f"{nms_base}/cmd/ack/{scanner}"
    body = {
        "cmd_id": cmd_id,
        "status": status,
        "detail": detail,
        "finished_at": ts_func(),
    }
    try:
        r = send('POST', url, json=body, timeout=http_timeout_sec)
        if r.status_code != 200 and log_func is not None:
            log_func(f"ACK fail cmd_id={cmd_id} http={r.status_code} body={r.text[:200]}")
    except Exception as e:
        if log_func is not None:
            log_func(f"ACK exception cmd_id={cmd_id} {type(e).__name__}: {e}")


def parse_args_json(s: str) -> Dict[str, Any]:
    """
    NMS stores args_json as JSON text. Device parses it into dict.
    """
    if not s:
        return {}
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}
    