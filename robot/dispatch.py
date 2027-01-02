#!/usr/bin/env python3
from typing import Any, Dict, Tuple

from shared.nms import parse_args_json
from robot.handlers.scan import (
    exec_scan_start,
    exec_scan_stop,
    exec_scan_once,
)
from robot.handlers.av import (
    exec_av_stream_start,
    exec_av_stream_stop,
    exec_audio_play,
    exec_audio_stop,
    exec_tts_say,
)
from robot.handlers.voice import (
    exec_voice_start_local,
    exec_voice_stop_local,
    exec_voice_mode_set_local,
    exec_voice_script_set_local,
)
from robot.mobility.handlers import (
    exec_mobility_turn,
    exec_mobility_turn_move_turn_forward,
    exec_mobility_turn_move_turn_backward,
    exec_mobility_report_location,
)
from shared.bundle_manager import apply_bundle, report_installed_bundle
from voice.voice_agent_api import exec_voice_llm_config_set


def dispatch(
    nms_base: str,
    scanner: str,
    cmd_fields: Dict[str, Any],
    http_timeout_sec: int,
    log_func,
) -> Tuple[str, str]:
    """
    Execute one command.
    Returns (status, detail) where status in {'ok','error'}.
    """
    category = (cmd_fields.get("category") or "").strip()
    action = (cmd_fields.get("action") or "").strip()

    if category == "system" and action == "system.shutdown":
        category, action = "sta", "sta.shutdown"

    if category == "sta" and action in ("sta.ap.associate", "sta.ap.disassociate"):
        from robot.network.sta_wifi import execute
        return execute(action, cmd_fields.get("args_json"))

    if category == "sta":
        if action not in ("sta.shutdown", "sta.reboot"):
            return "error", f"unknown sta action: {action}"
        operation = "reboot" if action == "sta.reboot" else "poweroff"
        import json
        import subprocess
        raw = cmd_fields.get("args_json")
        supplied = {}
        if raw not in (None, ""):
            try:
                supplied = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                return "error", f"{action} requires a JSON object"
        # _experiment is NMS bookkeeping, not a public command argument.
        if not isinstance(supplied, dict) or supplied.keys() - {"time_to_wait", "_experiment"}:
            return "error", f"{action} accepts only optional time_to_wait"
        if "_experiment" in supplied and not isinstance(supplied["_experiment"], dict):
            return "error", f"{action} _experiment metadata must be an object"
        time_to_wait = supplied.get("time_to_wait", 60)
        if type(time_to_wait) is not int or time_to_wait <= 0:
            return "error", f"{action} time_to_wait must be a positive integer in seconds"
        try:
            # systemd owns the countdown. Wait only for scheduling to finish,
            # never for the power transition; scanner-agent must keep polling afterwards.
            # --when supports seconds (systemd >= 254), unlike shutdown +m.
            result = subprocess.run(
                ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", operation,
                 f"--when=+{time_to_wait}s"],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "error", f"{operation} scheduling failed: {exc}"
        if result.returncode:
            return "error", result.stderr.strip() or f"{operation} scheduling failed"
        return "ok", f"{operation} scheduled in {time_to_wait} seconds"

    args = parse_args_json(cmd_fields.get("args_json") or "")

    if category and category not in ("scan", "av", "voice", "mobility", "health", "traffic"):
        return "error", f"unsupported category={category}"

    if action in ("traffic.session.start", "traffic.session.stop"):
        from robot.handlers.traffic import start_session, stop_session
        if action == "traffic.session.start":
            execution = cmd_fields.get("traffic_execution_id") or cmd_fields.get("cmd_id", "")
            ok, detail = start_session(scanner, args, execution,
                                       target=cmd_fields.get("traffic_target_epoch"),
                                       grace=cmd_fields.get("traffic_grace_sec", 2),
                                       validation=cmd_fields.get("udp_validation") == "1",
                                       nms_base=nms_base)
        else:
            ok, detail = stop_session(scanner, args)
        return ("ok" if ok else "error"), detail

    if category == "health":
        if action == "health.check.static":
            from robot.health_check import check_static
            return check_static(args)
        if action == "health.check.ax210_profiles":
            from robot.health_check import check_ax210_profiles
            return check_ax210_profiles(args)
        if action == "health.check.cameras":
            from robot.health_check import check_cameras
            return check_cameras(args)
        return "error", f"unknown health action: {action}"

    # =====================
    # scan
    # =====================
    if action == "scan.start":
        ok, detail = exec_scan_start()
        return ("ok" if ok else "error"), detail

    if action == "scan.stop":
        ok, detail = exec_scan_stop()
        return ("ok" if ok else "error"), detail

    if action == "scan.once":
        if not isinstance(args, dict):
            return "error", "scan.once requires an argument object"
        ok, detail = exec_scan_once(args.get("purpose", "measurement"))
        return ("ok" if ok else "error"), detail

    # ======================
    # bundle
    # ======================
    if action == "bundle.apply":
        bundle_id = (args.get("bundle_id") or "").strip() or (cmd_fields.get("bundle_id") or "").strip()
        url = (args.get("url") or "").strip() or (cmd_fields.get("url") or "").strip()

        if not bundle_id:
            return "error", "bundle.apply missing bundle_id"

        if not url:
            url = f"{nms_base}/bootstrap/bundle/{bundle_id}"

        ok, detail = apply_bundle(bundle_id, url)
        status = "ok" if ok else "error"

        if ok:
            report_installed_bundle(
                nms_base=nms_base,
                scanner=scanner,
                installed_version=bundle_id,
                http_timeout_sec=http_timeout_sec,
                log_func=log_func,
            )

        return status, detail

    # ===================
    # av
    # ===================
    if action == "av.stream.start":
        ok, detail = exec_av_stream_start(scanner, args)
        return ("ok" if ok else "error"), detail

    if action == "av.stream.stop":
        ok, detail = exec_av_stream_stop()
        return ("ok" if ok else "error"), detail

    # ===================
    # audio / tts
    # ===================
    if action == "audio.play":
        ok, detail = exec_audio_play(scanner, args)
        return ("ok" if ok else "error"), detail

    if action == "audio.stop":
        ok, detail = exec_audio_stop(scanner, args)
        return ("ok" if ok else "error"), detail

    if action == "tts.say":
        ok, detail = exec_tts_say(scanner, args)
        return ("ok" if ok else "error"), detail

    # ===================
    # mobility
    # ===================
    if category == "mobility":
        from tools.mechanical_workload import command
        from robot.mobility.handlers import inline_context
        args = {k: v for k, v in args.items() if k not in ("_m2s_capture", "_m2s_token", "_m2s_c5")}
        if cmd_fields.get("m2s_token"):
            args = dict(args, _m2s_token=cmd_fields["m2s_token"],
                        _m2s_capture=cmd_fields.get("m2s_capture") == "1")
        with command(scanner, cmd_fields), inline_context(action, args):
            if action == "mobility.turn":
                ok, detail = exec_mobility_turn(args)
                return ("ok" if ok else "error"), detail

            if action == "mobility.turn_move_turn.forward":
                ok, detail = exec_mobility_turn_move_turn_forward(args, c5=cmd_fields.get("m2s_c5"))
                return ("ok" if ok else "error"), detail

            if action == "mobility.turn_move_turn.backward":
                ok, detail = exec_mobility_turn_move_turn_backward(args)
                return ("ok" if ok else "error"), detail

            if action == "mobility.report.location":
                ok, detail = exec_mobility_report_location(args, c5=cmd_fields.get("m2s_c5"))
                return ("ok" if ok else "error"), detail

            return "error", f"unknown mobility action: {action}"


    # ====================
    # voice
    # ====================
    if category == "voice":
        if action == "voice.start":
            ok, detail = exec_voice_start_local(args)
            return ("ok" if ok else "error"), detail

        if action == "voice.stop":
            ok, detail = exec_voice_stop_local()
            return ("ok" if ok else "error"), detail

        if action == "voice.mode.set":
            ok, detail = exec_voice_mode_set_local(args)
            return ("ok" if ok else "error"), detail

        if action == "voice.script.set":
            ok, detail = exec_voice_script_set_local(args)
            return ("ok" if ok else "error"), detail

        if action == "voice.llm.config.set":
            ok, detail = exec_voice_llm_config_set(args)
            return ("ok" if ok else "error"), detail

        return "error", f"unknown voice action: {action}"

    return "error", f"unknown action={action}"
