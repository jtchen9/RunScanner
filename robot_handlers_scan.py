#!/usr/bin/env python3
import subprocess
from typing import Tuple, List

from config import (
    BASE_DIR,
    SYSTEMCTL,
    SUDO,
    SERVICE_SCANNER_POLLER,
)

SCAN_SCRIPT = str(BASE_DIR / "scan_wifi.sh")


def _run_systemctl(args: List[str]) -> Tuple[bool, str, str]:
    """Run systemctl. Try without sudo first; if that fails, retry with sudo -n."""
    try:
        cp = subprocess.run(
            [SYSTEMCTL] + args,
            check=True,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        return True, (cp.stdout or "").strip(), (cp.stderr or "").strip()
    except subprocess.CalledProcessError as e1:
        try:
            cp2 = subprocess.run(
                [SUDO, "-n", SYSTEMCTL] + args,
                check=True,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
            )
            return True, (cp2.stdout or "").strip(), (cp2.stderr or "").strip()
        except subprocess.CalledProcessError as e2:
            return False, (e2.stdout or "").strip(), (e2.stderr or e1.stderr or "").strip()


def exec_scan_start(primary_mhz=None) -> Tuple[bool, str]:
    from monitor_minute import STARTUP_PRIMARY_FILE, enabled, parse_startup_primary
    previous = STARTUP_PRIMARY_FILE.exists()
    if primary_mhz is not None:
        if not enabled():
            return False, "scheduled channel selection requires AX210 monitor mode"
        try:
            value = parse_startup_primary(primary_mhz)
            temporary = STARTUP_PRIMARY_FILE.with_suffix(".tmp")
            temporary.write_text(str(value), encoding="ascii")
            temporary.replace(STARTUP_PRIMARY_FILE)
        except (OSError, ValueError) as exc:
            return False, f"cannot install startup 5 GHz primary: {exc}"
    elif previous:
        try:
            STARTUP_PRIMARY_FILE.unlink()
        except OSError as exc:
            return False, f"cannot clear startup 5 GHz primary: {exc}"
    verb = "restart" if primary_mhz is not None or previous else "start"
    ok, out, err = _run_systemctl([verb, SERVICE_SCANNER_POLLER])
    return (True, f"{verb}: scanner-poller.service") if ok else (False, f"{verb} failed: {err or out}")


def exec_scan_stop() -> Tuple[bool, str]:
    ok, out, err = _run_systemctl(["stop", SERVICE_SCANNER_POLLER])
    return (True, "stopped scanner-poller.service") if ok else (False, f"stop failed: {err or out}")


def exec_scan_once() -> Tuple[bool, str]:
    """Run one scan immediately (does not rely on systemd service)."""
    try:
        from monitor_minute import enabled
        cp = subprocess.run(
            ["/usr/bin/bash", SCAN_SCRIPT, "once"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=300 if enabled() else 40,
        )
        if cp.returncode == 0:
            return True, "scan_once ok"
        if cp.returncode == 75:
            return False, "scan_once deferred: AX210 busy with traffic or another scan; no new result"
        return False, f"scan_once rc={cp.returncode} stderr={((cp.stderr or '')[:200]).strip()}"
    except Exception as e:
        return False, f"scan_once exception: {type(e).__name__}: {e}"
