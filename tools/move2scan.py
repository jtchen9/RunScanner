"""Capture inline. Only the normal mobility poll carries this report to NMS."""
import json
import logging
import subprocess
import time

log = logging.getLogger(__name__)


def capture():
    # Called after the final drive function returns, before the location camera.
    stopped = time.time()
    try:
        from robot.network.monitor_minute import enabled
        from robot.handlers.scan import SCAN_SCRIPT
        if not enabled():
            raise RuntimeError("AX210 monitor mode is required")
        # Reuse the installed sudo rule, radio lock and live frequency selection.
        result = subprocess.run(
            ["/usr/bin/bash", SCAN_SCRIPT, "once"],
            input="move2scan-v1\n", text=True, capture_output=True, timeout=45,
        )
        lines = (s for s in result.stdout.splitlines() if s.startswith("M2S:"))
        payload = next(lines, None)
        if payload is None:
            raise RuntimeError(f"no inline report, rc={result.returncode}")
        if len(payload.encode()) > 2_000_000:
            raise ValueError("monitor report too large for mobility poll")
        report = json.loads(payload[4:])
        return dict(motion_finished_epoch=stopped, report=report,
                    status=report['status'])
    except Exception as exc:
        # Even an unavailable radio must not suppress the final pose solve.
        log.warning("move2scan missed: %s", exc)
        return dict(motion_finished_epoch=stopped, status="failed", detail=str(exc)[:200])
