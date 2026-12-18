#!/usr/bin/env python3
import json
import os
import time
import subprocess
from typing import Any, Dict, Tuple
from pathlib import Path

from config import (
    BASE_DIR,
    MPV_BIN,
    AUDIO_AO_DEFAULT,
    AUDIO_DEVICE_DEFAULT,
    AUDIO_VOLUME_DEFAULT,
    AV_DIR,
    AV_CFG_FILE,
    AV_DEFAULT_SERVER,
    AV_DEFAULT_RTSP_PORT,
    AV_DEFAULT_TRANSPORT,
    AV_DEFAULT_VIDEO_DEV,
    AV_DEFAULT_AUDIO_DEV,
    AV_DEFAULT_SIZE,
    AV_DEFAULT_FPS,
    SYSTEMCTL,
    SUDO,
)

SERVICE_AVSTREAM = "scanner-avstream.service"


def _run_systemctl(args: list[str]) -> Tuple[bool, str, str]:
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


def _ensure_dir(p: Path) -> None:
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def _write_json(p: Path, obj: Dict[str, Any]) -> Tuple[bool, str]:
    try:
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
        return True, f"wrote {p}"
    except Exception as e:
        return False, f"write_json failed {p}: {type(e).__name__}: {e}"


def get_av_streaming_flag() -> int:
    try:
        r = subprocess.run(
            ["systemctl", "is-active", SERVICE_AVSTREAM],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return 1 if r.stdout.strip() == "active" else 0
    except Exception:
        return 0


def exec_av_stream_start(scanner: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    _ensure_dir(AV_DIR)

    camera_role = (args.get("camera_role") or "front").strip().lower()
    if camera_role not in ("", "front", "rear"):
        return False, f"bad camera_role={camera_role}; expected front|rear"

    # Base config, backward compatible with old one-camera runner
    cfg = {
        "server": (args.get("server") or "").strip() or AV_DEFAULT_SERVER,
        "port": int(args.get("port") or AV_DEFAULT_RTSP_PORT),
        "transport": (args.get("transport") or "").strip() or AV_DEFAULT_TRANSPORT,
        "scanner": scanner,
        "fps": int(args.get("fps") or AV_DEFAULT_FPS),
    }

    if camera_role:
        # New role-based mode.
        # av_stream_runner.sh will resolve video/audio/path/codec by camera_role.
        cfg["camera_role"] = camera_role

        # Optional overrides, normally not needed
        if args.get("path"):
            cfg["path"] = str(args.get("path")).strip()
        if args.get("size"):
            cfg["size"] = str(args.get("size")).strip()
        if "audio_enabled" in args:
            cfg["audio_enabled"] = bool(args.get("audio_enabled"))

    else:
        # Legacy mode: preserve old behavior exactly
        cfg.update({
            "path": (args.get("path") or "").strip() or scanner,
            "video_dev": (args.get("video_dev") or "").strip() or AV_DEFAULT_VIDEO_DEV,
            "audio_dev": (args.get("audio_dev") or "").strip() or AV_DEFAULT_AUDIO_DEV,
            "size": (args.get("size") or "").strip() or AV_DEFAULT_SIZE,
        })

    ok, msg = _write_json(AV_CFG_FILE, cfg)
    if not ok:
        return False, msg

    # Restart, not start, so switching front <-> rear takes effect immediately.
    ok2, out, err = _run_systemctl(["restart", SERVICE_AVSTREAM])
    return (True, f"started {SERVICE_AVSTREAM} camera_role={camera_role or 'legacy'}") if ok2 else (False, f"start failed: {err or out}")


def exec_av_stream_stop() -> Tuple[bool, str]:
    ok, out, err = _run_systemctl(["stop", SERVICE_AVSTREAM])
    return (True, f"stopped {SERVICE_AVSTREAM}") if ok else (False, f"stop failed: {err or out}")


AUDIO_PID_FILE = "/tmp/scanner_audio_play.pid"
TTS_SCRIPT = str(BASE_DIR / "av" / "tts_say.sh")


def exec_audio_play(scanner: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    audio_file = (args.get("file") or "").strip()
    if not audio_file:
        return False, "audio.play missing args.file"

    stop_existing = bool(args.get("stop_existing", True))
    if stop_existing:
        _ = exec_audio_stop(scanner, {})

    ao = (args.get("ao") or AUDIO_AO_DEFAULT).strip()
    audio_dev = (args.get("audio_device") or AUDIO_DEVICE_DEFAULT).strip()
    vol = int(args.get("volume") or AUDIO_VOLUME_DEFAULT)

    cmd = [
        MPV_BIN,
        f"--ao={ao}",
        f"--audio-device={audio_dev}",
        "--no-video",
        f"--volume={vol}",
        audio_file,
    ]

    try:
        p = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with open(AUDIO_PID_FILE, "w") as f:
            f.write(str(p.pid))
        return True, f"audio.play started pid={p.pid} file={audio_file}"
    except Exception as e:
        return False, f"audio.play exception: {type(e).__name__}: {e}"


def _read_pidfile(pidfile: str) -> int:
    try:
        with open(pidfile, "r") as f:
            return int((f.read() or "").strip())
    except Exception:
        return 0


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


def _remove_pidfile(pidfile: str) -> None:
    try:
        os.remove(pidfile)
    except Exception:
        pass


def exec_audio_stop(scanner: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    pid = _read_pidfile(AUDIO_PID_FILE)

    if pid <= 0:
        _remove_pidfile(AUDIO_PID_FILE)
        return True, "audio.stop ok (no pidfile / no pid)"

    if not _pid_exists(pid):
        _remove_pidfile(AUDIO_PID_FILE)
        return True, f"audio.stop ok (pid {pid} already exited)"

    try:
        os.kill(pid, 15)
    except ProcessLookupError:
        _remove_pidfile(AUDIO_PID_FILE)
        return True, f"audio.stop ok (pid {pid} already exited)"
    except Exception:
        pass

    time.sleep(0.3)
    if not _pid_exists(pid):
        _remove_pidfile(AUDIO_PID_FILE)
        return True, f"audio.stop ok (pid {pid} terminated by SIGTERM)"

    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        _remove_pidfile(AUDIO_PID_FILE)
        return True, f"audio.stop ok (pid {pid} already exited)"
    except Exception as e:
        return False, f"audio.stop failed: SIGKILL exception {type(e).__name__}: {e}"

    time.sleep(0.3)
    if not _pid_exists(pid):
        _remove_pidfile(AUDIO_PID_FILE)
        return True, f"audio.stop ok (pid {pid} killed by SIGKILL)"

    return False, f"audio.stop failed pid={pid} (still exists after SIGKILL)"


def exec_tts_say(scanner: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    text = (args.get("text") or "").strip()
    if not text:
        return False, "tts.say missing args.text"

    lead_ms = int(args.get("lead_silence_ms") or 300)
    vol = int(args.get("volume") or AUDIO_VOLUME_DEFAULT)

    try:
        cp = subprocess.run(
            ["/usr/bin/bash", TTS_SCRIPT, text, str(lead_ms), str(vol)],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        if cp.returncode == 0:
            return True, f"tts.say ok text_len={len(text)} lead_ms={lead_ms}"
        return False, f"tts.say rc={cp.returncode} stderr={(cp.stderr or '')[:200].strip()}"
    except Exception as e:
        return False, f"tts.say exception: {type(e).__name__}: {e}"
