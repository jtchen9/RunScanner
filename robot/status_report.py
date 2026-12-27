#!/usr/bin/env python3
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional


LATEST_SCAN_FILE = Path("/tmp/latest_scan.json")
VOICE_CONFIG_FILE = Path("/home/pi/_RunScanner/voice/voice_config.json")
STT_ECHO_FILE = Path("/home/pi/_RunScanner/voice/stt_echo.txt")
NET_ROOT = Path("/sys/class/net")


def _run(cmd: list[str], timeout: float = 1.0) -> str:
    try:
        return subprocess.check_output(
            cmd,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    except Exception:
        return ""


def wifi_freq_to_band(freq_mhz: int) -> str:
    if 2400 <= freq_mhz < 2500:
        return "2g"
    if 5000 <= freq_mhz < 5925:
        return "5g"
    if 5925 <= freq_mhz < 7125:
        return "6g"
    return ""


def wifi_freq_to_channel(freq_mhz: int) -> Optional[int]:
    if freq_mhz == 2484:
        return 14
    if 2412 <= freq_mhz <= 2472:
        return int((freq_mhz - 2407) / 5)
    if 5000 <= freq_mhz < 5925:
        return int((freq_mhz - 5000) / 5)
    if 5955 <= freq_mhz <= 7115:
        return int((freq_mhz - 5950) / 5)
    return None


def _managed(iface: str) -> bool:
    # Capture adds axcap... alongside the managed netdev on the same PHY.
    # Inspect both roles in one read; another radio's monitor is irrelevant.
    inventory = _run(["iw", "dev"], timeout=0.25)
    radios = re.split(r"(?m)^[ \t]*phy#\d+[ \t]*$", inventory)[1:]
    matches = []
    for radio in radios:
        devices = re.split(r"(?m)^[ \t]*Interface[ \t]+", radio)[1:]
        for device in devices:
            name, _, details = device.partition("\n")
            if name.strip() == iface:
                modes = re.findall(r"(?m)^[ \t]*type[ \t]+(\S+)", details)
                monitor = re.search(r"(?m)^[ \t]*type[ \t]+monitor\b", radio)
                matches.append(modes == ["managed"] and monitor is None)
    return matches == [True]


def _association_valid(out: str, bssid: str) -> bool:
    # An empty result includes failed commands and timeouts, never a disconnect.
    if out.strip() == "Not connected.":
        return True
    lines = out.strip().splitlines()
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", bssid):
        return False
    if not lines or not re.fullmatch(
        rf"Connected to {re.escape(bssid)}(?: \(on [^()]+\))?", lines[0], re.I
    ):
        return False
    if any(line.strip().startswith(("Connected to", "Not connected")) for line in lines[1:]):
        return False
    # A BSSID must be a nonzero individual address.
    return bssid != "00:00:00:00:00:00" and not (int(bssid[:2], 16) & 1)


def get_wifi_status(iface: str = "wlan0", *, qualify: bool = False) -> Dict[str, Any]:
    status: Dict[str, Any] = {
        "iface": iface,
        "iface_mac": get_iface_mac(iface),
        "connected": False,
        "assoc_bssid": "",
        "ssid": "",
        "freq_mhz": None,
        "channel": None,
        "band": "",
    }

    # Read-only mode checks bracket one link query. Do not contend for the
    # AX210 lease: a status poll must never cause a survey to be skipped.
    managed = qualify and _managed(iface)
    out = _run(["iw", "dev", iface, "link"], timeout=1.0)
    match = re.search(r"Connected to\s+([0-9a-fA-F:]{17})", out)
    bssid = match.group(1).lower() if match else ""
    status["connected"] = bool(match)
    if qualify:
        valid = managed and _association_valid(out, bssid) and _managed(iface)
        status["association_valid"] = valid
        if not valid:
            return status
    if not match:
        return status
    status["assoc_bssid"] = bssid

    m = re.search(r"SSID:\s*(.+)", out)
    if m:
        status["ssid"] = m.group(1).strip()

    m = re.search(r"freq:\s*(\d+)", out)
    if m:
        freq = int(m.group(1))
        status["freq_mhz"] = freq
        status["channel"] = wifi_freq_to_channel(freq)
        status["band"] = wifi_freq_to_band(freq)

    return status


def get_scan_status() -> Dict[str, Any]:
    active = _run(["systemctl", "is-active", "scanner-poller.service"], timeout=1.0).strip()

    last_scan_age_sec = None
    latest_scan_exists = LATEST_SCAN_FILE.exists()

    if latest_scan_exists:
        try:
            last_scan_age_sec = max(0, int(time.time() - LATEST_SCAN_FILE.stat().st_mtime))
        except Exception:
            last_scan_age_sec = None

    return {
        "scanning": active == "active",
        "scanner_poller_service": active or "unknown",
        "latest_scan_exists": latest_scan_exists,
        "last_scan_age_sec": last_scan_age_sec,
    }


def get_voice_status() -> Dict[str, Any]:
    active = _run(["systemctl", "is-active", "scanner-voice.service"], timeout=1.0).strip()

    voice_mode = ""
    try:
        cfg = json.loads(VOICE_CONFIG_FILE.read_text(encoding="utf-8"))
        voice_mode = str(cfg.get("mode") or "")
    except Exception:
        pass

    stt_echo_age_sec = None
    if STT_ECHO_FILE.exists():
        try:
            stt_echo_age_sec = max(0, int(time.time() - STT_ECHO_FILE.stat().st_mtime))
        except Exception:
            stt_echo_age_sec = None

    return {
        "voice_service": active or "unknown",
        "voice_ready": active == "active",
        "voice_mode": voice_mode,
        "stt_echo_exists": STT_ECHO_FILE.exists(),
        "stt_echo_age_sec": stt_echo_age_sec,
    }


def build_status_report() -> Dict[str, Any]:
    # Inventory both physical radios, including a disconnected/monitor radio.
    # No route, connection, recovery or registration changes are made here.
    from tools.scanner_control_wifi import control_selection
    wifi_interfaces = {}
    for role, driver in (("control", "brcmfmac"), ("payload", "iwlwifi")):
        try:
            selection = control_selection(driver)
            iface = selection["interface"]
        except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            selection = {"error": str(exc)}
            iface = ""
        selected = bool(iface)
        if not iface:
            # The control selector deliberately excludes monitor netdevs. For
            # telemetry only, retain the MAC while AX210 is in monitor mode.
            monitors = []
            try:
                for dev in NET_ROOT.iterdir():
                    try:
                        if ((dev / 'type').read_text().strip() == '803' and
                                (dev / 'device/driver').resolve(strict=True).name == driver):
                            monitors.append(dev.name)
                    except (OSError, RuntimeError):
                        continue
            except OSError:
                pass
            if len(monitors) == 1 and not selection.get('candidates'):
                iface = monitors[0]
        if iface:
            wifi_interfaces[role] = {**get_wifi_status(iface, qualify=role == "payload"), "driver": driver}
        else:
            wifi_interfaces[role] = {"iface": "", "iface_mac": "", "connected": False,
                                     "driver": driver, "error": selection.get("error", "interface unavailable")}
        if role == "payload" and not selected:
            # Monitor fallback identifies the radio only, never its association.
            wifi_interfaces[role]["association_valid"] = False
            if iface:
                wifi_interfaces[role].update(assoc_bssid="", ssid="", freq_mhz=None,
                                             channel=None, band="")
    # Preserve the existing single-interface field for older consumers.
    from robot.network.sta_wifi import desired_state, ipv4_addresses
    payload = wifi_interfaces['payload']
    if payload.get('iface'):
        try:
            payload['desired'] = desired_state()
            payload['ipv4'] = ipv4_addresses(payload['iface'])
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            payload['sta_status_error'] = str(exc)
    wifi_status = next((dict(wifi_interfaces[role]) for role in ("payload", "control")
                        if wifi_interfaces[role].get("connected") is True), None)
    if wifi_status is not None:
        wifi_status.pop("association_valid", None)
    if wifi_status is None:
        wifi_status = {
            "iface": "",
            "iface_mac": "",
            "connected": False,
            "assoc_bssid": "",
            "ssid": "",
            "freq_mhz": None,
            "channel": None,
            "band": "",
        }

    return {
        "wifi_status": wifi_status,
        "wifi_interfaces": wifi_interfaces,
        "scan_status": get_scan_status(),
        "voice_status": get_voice_status(),
    }


def detect_active_wifi_iface() -> Optional[str]:
    """Legacy wifi_status describes connected payload Wi-Fi, then native Wi-Fi.

    This is association telemetry, not the interface used by the HTTP poll.
    Match physical drivers so native wlan1 cannot be mistaken for AX210 wlan0.
    """
    from tools.scanner_control_wifi import control_selection
    for driver in ("iwlwifi", "brcmfmac"):
        iface = control_selection(driver)["interface"]
        if iface:
            link = _run(["iw", "dev", iface, "link"], timeout=1.0)
            if "Connected to" in link:
                return iface
    return None


def get_iface_mac(iface: str) -> str:
    try:
        p = NET_ROOT / iface / "address"
        return p.read_text(encoding="utf-8").strip().lower()
    except Exception:
        return ""

def observe_status(scanner, slot, source):
    """Time the real collection, including both role-resolved Wi-Fi reads."""
    from uuid import uuid4
    timing = dict(slot, report_id=uuid4().hex, scanner=scanner, source=source)
    start = time.monotonic()
    timing["started_epoch"] = time.time()
    report = build_status_report()
    timing["completed_epoch"] = time.time()
    timing["elapsed_sec"] = time.monotonic() - start
    report["status_timing"] = timing
    timing["generated_epoch"] = time.time()
    return report
