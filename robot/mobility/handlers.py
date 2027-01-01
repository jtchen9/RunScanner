#!/usr/bin/env python3
import json
import math
import re
import subprocess
import threading
from contextlib import contextmanager
import time
from pathlib import Path
from typing import Any, Dict, Tuple

from robot.mobility import motion, motion_io
from robot.mobility.motion import (
    motor_stop_confirmed,
    reset_stop_evidence,
    move_forward,
    move_backward,
    turn_signed,
)
from robot.mobility.calibration_registry import (
    MobilityCalibrationError,
    load_mobility_calibration,
)

PYTHON = "/usr/bin/python3"
LOCATION_CAPTURE_SCRIPT = str(Path(__file__).resolve().with_name("location_capture.py"))

STATE_PATH = Path("/tmp/mobility_state.json")
EVENT_LOG_PATH = Path("/tmp/mobility_event_log.jsonl")

_LOCK = threading.Lock()

# Small settle gap between consecutive sub-actions in turn-move-turn
TURN_MOVE_TURN_GAP_SEC = 0.2

ANGLE_EPS_DEG = 0.1

def get_mobility_report_payload():
    """
    Return one-shot mobility report payload for command poller.
    Option B: if pending_report is false or file missing, return {}.
    """
    try:
        if not STATE_PATH.exists():
            return {}

        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return {}

        if not state.get("pending_report", False):
            return {}

        return {
            **({"move2scan": state["move2scan"]} if state.get("move2scan") else {}),
            **({"motion_io": state["motion_io"]} if state.get("motion_io") else {}),
            "motor_stop_confirmed": state.get("motor_stop_confirmed") is True,
            "last_command": state.get("last_command", ""),
            "last_command_args": state.get("last_command_args", {}),
            "last_command_received_ts": state.get("last_command_received_ts", 0.0),
            "last_command_finished_ts": state.get("last_command_finished_ts", 0.0),
            "last_exec_status": state.get("last_exec_status", ""),
            "last_error_code": state.get("last_error_code", ""),
            "last_error_detail": state.get("last_error_detail", ""),
            "last_location_result": state.get("last_location_result", None),
        }
    except Exception:
        return {}


def mark_mobility_report_sent():
    """
    Option B: clear pending_report after successful fetch_commands().
    """
    try:
        if not STATE_PATH.exists():
            return

        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return

        state["pending_report"] = False
        state.pop("motion_io", None)
        state.pop("move2scan", None)
        STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _now_ts() -> float:
    return time.time()


def _default_state() -> Dict[str, Any]:
    return {
        "busy": False,
        "last_command": "",
        "last_command_args": {},
        "last_command_received_ts": 0.0,
        "last_command_finished_ts": 0.0,
        "last_exec_status": "",
        "last_error_code": "",
        "last_error_detail": "",
        "last_location_result": None,
        "pending_report": False,
    }


def _load_state() -> Dict[str, Any]:
    try:
        if STATE_PATH.exists():
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return _default_state()


def _save_state(state: Dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _append_event(event: str, data: Dict[str, Any]) -> None:
    try:
        row = {
            "ts": _now_ts(),
            "event": event,
            **data,
        }
        EVENT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with EVENT_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _set_busy(command: str, args: Dict[str, Any]) -> None:
    state = _load_state()
    _inline.args = args
    state.pop("motion_io", None)
    _inline.result = None
    state.pop("move2scan", None)
    if command != "mobility.report.location":
        reset_stop_evidence()
        state["motor_stop_confirmed"] = False
    state["busy"] = True
    state["last_command"] = command
    state["last_command_args"] = args
    state["last_command_received_ts"] = _now_ts()
    state["last_exec_status"] = "accepted"
    state["last_error_code"] = ""
    state["last_error_detail"] = ""
    state["last_location_result"] = None
    state["pending_report"] = False
    _save_state(state)

    _append_event(
        "command_accepted",
        {
            "command": command,
            "args": args,
        },
    )


def _finish_state(
    exec_status: str,
    error_code: str,
    error_detail: str,
    location_result: Dict[str, Any] | None,
) -> None:
    state = _load_state()
    if state.get("last_command") != "mobility.report.location" or motion_io.stats().get("stationary_short_move"):
        state["motion_io"] = motion_io.stats()
        state["motor_stop_confirmed"] = motor_stop_confirmed()
    state["busy"] = False
    state["last_command_finished_ts"] = _now_ts()
    state["last_exec_status"] = exec_status
    state["last_error_code"] = error_code
    state["last_error_detail"] = error_detail
    state["last_location_result"] = location_result
    state["pending_report"] = True
    extra = getattr(_inline, "result", None)
    if extra is not None:
        state["move2scan"] = extra
        _inline.result = None
    _save_state(state)

    _append_event(
        "command_finished",
        {
            "command": state.get("last_command", ""),
            "args": state.get("last_command_args", {}),
            "exec_status": exec_status,
            "error_code": error_code,
            "error_detail": error_detail,
            "motion_io": state.get("motion_io"),
        },
    )


def _fail_immediate(error_code: str, error_detail: str) -> Tuple[bool, str]:
    state = _load_state()
    state["motor_stop_confirmed"] = False
    state.pop("motion_io", None)  # No execution evidence for immediate rejection.
    pending = getattr(_inline, "pending", None)
    if pending:
        action, args, received = pending
        state.update(last_command=action, last_command_args=args,
                     last_command_received_ts=received, last_command_finished_ts=_now_ts(),
                     last_location_result=None)
        state.pop("move2scan", None)
    state["last_exec_status"] = "error"
    state["last_error_code"] = error_code
    state["last_error_detail"] = error_detail
    state["pending_report"] = True
    _save_state(state)
    return False, f"{error_code} {error_detail}"


def _is_busy() -> bool:
    return bool(_load_state().get("busy", False))


def _run_location_capture() -> Tuple[bool, Dict[str, Any]]:
    cp = subprocess.run(
        [PYTHON, LOCATION_CAPTURE_SCRIPT],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )

    raw = (cp.stdout or "").strip()
    err = (cp.stderr or "").strip()

    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {
            "ok": False,
            "error": "location_capture_output_not_json",
            "raw_stdout": raw,
            "raw_stderr": err,
        }

    if cp.returncode != 0:
        if "error" not in data:
            data["error"] = err or raw or "location_capture_failed"
        return False, data

    return bool(data.get("ok", False)), data


def _parse_distance(args: Dict[str, Any]) -> Tuple[bool, float, str]:
    try:
        distance_m = float(args.get("distance_m"))
        return True, distance_m, ""
    except Exception:
        return False, 0.0, "BAD_COMMAND_ARGS missing_or_invalid distance_m"


def _parse_signed_angle(args: Dict[str, Any], field_name: str) -> Tuple[bool, float, str]:
    try:
        angle_deg = float(args.get(field_name))
        return True, angle_deg, ""
    except Exception:
        return False, 0.0, f"BAD_COMMAND_ARGS missing_or_invalid {field_name}"


def _parse_move_profile(args: Dict[str, Any]) -> Tuple[bool, str, str]:
    profile = str(args.get("move_profile") or "default").strip().lower()
    if not profile:
        profile = "default"

    if profile not in {"default", "bump_crossing_up", "bump_crossing_down"}:
        return False, "default", f"BAD_COMMAND_ARGS unsupported move_profile={profile}"

    return True, profile, ""


def _zero_small_angle(angle_deg: float) -> float:
    try:
        a = float(angle_deg)
    except Exception:
        return 0.0
    return 0.0 if abs(a) < ANGLE_EPS_DEG else a


def _run_signed_turn(angle_deg: float, stage: str = "turn") -> Tuple[bool, str]:
    """
    Positive angle => left turn
    Negative angle => right turn
    Near-zero angle => no-op success
    """
    angle_deg = _zero_small_angle(angle_deg)

    if angle_deg == 0.0:
        return True, "turn_noop near_zero_angle"

    # Direct/composite selection belongs to the robot motion layer.  The
    # command handler passes through the original signed request unchanged.
    with motion_io.turn_stage(stage):
        return turn_signed(angle_deg)


def _run_move_direction(
    forward: bool,
    distance_m: float,
    move_profile: str = "default",
) -> Tuple[bool, str]:
    if forward:
        return move_forward(distance_m, move_profile=move_profile)
    return move_backward(distance_m, move_profile=move_profile)


_inline = threading.local()


@contextmanager
def inline_context(action, args):
    # Preserve identity even if calibration or argument checks fail before _set_busy.
    _inline.pending = (action, args, _now_ts()) if args.get("_m2s_token") else None
    try:
        yield
    finally:
        _inline.pending = _inline.result = None
        _inline.args = {}


def _finalize_with_location(movement=None) -> Tuple[bool, str]:
    # A location-only retry echoes the token but does not rescan.
    args = getattr(_inline, "args", {})
    if args.get("_m2s_capture"):
        stopped = time.time()
        try:
            from tools.move2scan import capture
            _inline.result = capture()
        except Exception as exc:
            # Even a missing scan dependency must leave the pose path usable.
            _inline.result = dict(motion_finished_epoch=stopped, status="failed",
                                  detail=f"{type(exc).__name__}: {exc}"[:200])
        _inline.result["camera_requested_epoch"] = time.time()
    ok_loc, loc_data = _run_location_capture()
    if movement is not None and isinstance(loc_data, dict):
        loc_data["movement_evidence"] = movement
    if not ok_loc:
        _finish_state(
            exec_status="error",
            error_code="LOCATION_CAPTURE_FAIL",
            error_detail=loc_data.get("error", "location_capture_failed"),
            location_result=loc_data,
        )
        return False, f"LOCATION_CAPTURE_FAIL {loc_data.get('error', '')}".strip()

    apriltag = loc_data.get("apriltag") or {}
    if apriltag.get("ok") and int(apriltag.get("count", 0)) == 0:
        _finish_state(
            exec_status="error",
            error_code="NO_TAG_VISIBLE",
            error_detail="apriltag count=0",
            location_result=loc_data,
        )
        return False, "NO_TAG_VISIBLE apriltag count=0"

    _finish_state(
        exec_status="completed",
        error_code="",
        error_detail="",
        location_result=loc_data,
    )
    return True, "location_capture_done"


@motion_io.command_scope
def _execute_turn_only(
    command_name: str,
    args: Dict[str, Any],
    angle_deg: float,
) -> Tuple[bool, str]:
    with _LOCK:
        if _is_busy():
            return _fail_immediate("MOBILITY_BUSY", f"{command_name} ignored while busy")
        _set_busy(command_name, args)

    try:
        ok_turn, turn_detail = _run_signed_turn(angle_deg)
        if not ok_turn:
            _finish_state(
                exec_status="error",
                error_code="TURN_EXEC_FAIL",
                error_detail=turn_detail,
                location_result=None,
            )
            return False, turn_detail

        ok_final, final_detail = _finalize_with_location({"pre_deg": angle_deg, "pre_kind": _turn_kind(turn_detail)})
        if not ok_final:
            return False, final_detail

        return True, turn_detail

    except Exception as e:
        _finish_state(
            exec_status="error",
            error_code="UNEXPECTED_EXCEPTION",
            error_detail=str(e),
            location_result=None,
        )
        return False, f"UNEXPECTED_EXCEPTION {e}"


def _turn_kind(detail):
    if detail.startswith(("turn_noop", "turn_skipped")):
        return "none"
    for kind in ("direct", "composite"):
        if detail.startswith("signed_turn_attempt1_done plan_kind=" + kind + " "):
            return kind
    return "other"  # including residual retries


@motion_io.command_scope
def _execute_turn_move_turn(
    command_name: str,
    args: Dict[str, Any],
    forward: bool,
    pre_angle: float,
    distance_m: float,
    post_angle: float,
    move_profile: str = "default",
    short_turn=None,
) -> Tuple[bool, str]:
    with _LOCK:
        if _is_busy():
            return _fail_immediate("MOBILITY_BUSY", f"{command_name} ignored while busy")
        _set_busy(command_name, args)

    try:
        if short_turn is not None:
            if not short_turn:
                motion_io.stats()["stationary_short_move"] = True
            if short_turn:
                ok, detail = _run_signed_turn(short_turn, "combined")
            else:
                # No drive writes. Obtain fresh two-channel STOP evidence for S3.
                ok, detail = motion.confirm_stationary_stop()
                if ok:
                    detail = "turn_noop stationary"
            if not ok or not motor_stop_confirmed():
                error = detail if not ok else "C5 stop unconfirmed"
                _finish_state(exec_status="error", error_code="TURN_EXEC_FAIL",
                              error_detail=error, location_result=None)
                return False, error
            return _finalize_with_location({
                "c5": "combined" if short_turn else "stationary",
                "requested_pre_deg": pre_angle, "requested_post_deg": post_angle,
                "pre_deg": short_turn, "pre_kind": _turn_kind(detail),
                "post_deg": 0.0, "post_kind": "none", "max_move_yaw_deg": None,
                "distance_m": distance_m, "skipped": True,
            })

        # 1) pre-turn
        ok_pre, pre_detail = _run_signed_turn(pre_angle, "pre")
        if not ok_pre:
            _finish_state(
                exec_status="error",
                error_code="TURN_EXEC_FAIL",
                error_detail=f"pre_turn_failed: {pre_detail}",
                location_result=None,
            )
            return False, f"pre_turn_failed: {pre_detail}"

        time.sleep(TURN_MOVE_TURN_GAP_SEC)

        # 2) move
        ok_move, move_detail = _run_move_direction(
            forward=forward,
            distance_m=distance_m,
            move_profile=move_profile,
        )       
        if not ok_move:
            if move_detail.startswith("FORWARD_YAW_EXCEEDED"):
                err_code = "FORWARD_YAW_EXCEEDED"
            elif move_detail.startswith("COLLISION_BLOCKED_AT_START"):
                err_code = "COLLISION_BLOCKED_AT_START"
            elif move_detail.startswith("COLLISION_STOP_DURING_MOVE"):
                err_code = "COLLISION_STOP_DURING_MOVE"
            elif move_detail.startswith("TOF_SENSOR_FAIL"):
                err_code = "TOF_SENSOR_FAIL"
            else:
                err_code = "MOVE_EXEC_FAIL"

            if err_code.startswith("COLLISION_"):
                from tools.mechanical_workload import record
                record(collision_count=1)
            _finish_state(
                exec_status="error",
                error_code=err_code,
                error_detail=move_detail,
                location_result=None,
            )
            return False, move_detail


        time.sleep(TURN_MOVE_TURN_GAP_SEC)

        # 3) post-turn
        ok_post, post_detail = _run_signed_turn(post_angle, "post")
        if not ok_post:
            _finish_state(
                exec_status="error",
                error_code="TURN_EXEC_FAIL",
                error_detail=f"post_turn_failed: {post_detail}",
                location_result=None,
            )
            return False, f"post_turn_failed: {post_detail}"

        # 4) one location capture at the very end
        yaw_match = re.search(r"\bmax_abs_yaw_deg=([-+0-9.]+)", move_detail)
        ok_final, final_detail = _finalize_with_location({
            "max_move_yaw_deg": float(yaw_match.group(1)) if yaw_match else None,
            "pre_deg": pre_angle, "pre_kind": _turn_kind(pre_detail),
            "post_deg": post_angle, "post_kind": _turn_kind(post_detail),
            "distance_m": distance_m, "skipped": move_detail.startswith("move_skipped"),
        })
        if not ok_final:
            return False, final_detail

        direction = "forward" if forward else "backward"
        return True, (
            f"turn_move_turn_{direction}_done "
            f"pre_angle={pre_angle:.3f} "
            f"distance_m={distance_m:.3f} "
            f"post_angle={post_angle:.3f} "
            f"move_profile={move_profile}"
        )

    except Exception as e:
        _finish_state(
            exec_status="error",
            error_code="UNEXPECTED_EXCEPTION",
            error_detail=str(e),
            location_result=None,
        )
        return False, f"UNEXPECTED_EXCEPTION {e}"


def exec_mobility_turn(args: Dict[str, Any]) -> Tuple[bool, str]:
    ok, angle_deg, detail = _parse_signed_angle(args, "angle_deg")
    if not ok:
        return _fail_immediate("BAD_COMMAND_ARGS", detail)

    return _execute_turn_only(
        command_name="mobility.turn",
        args=args,
        angle_deg=angle_deg,
    )


def exec_mobility_turn_move_turn_forward(args: Dict[str, Any], *, c5=None) -> Tuple[bool, str]:
    ok_pre, pre_angle, detail_pre = _parse_signed_angle(args, "pre_angle")
    if not ok_pre:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_pre)

    ok_dist, distance_m, detail_dist = _parse_distance(args)
    if not ok_dist:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_dist)

    ok_post, post_angle, detail_post = _parse_signed_angle(args, "post_angle")
    if not ok_post:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_post)

    ok_profile, move_profile, detail_profile = _parse_move_profile(args)
    if not ok_profile:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_profile)

    try:
        profile = load_mobility_calibration()
    except MobilityCalibrationError as exc:
        return _fail_immediate("MOBILITY_CALIBRATION_FAIL", str(exc))
    # The issued distance remains the physical target, including at the bump.
    # Offset is applied locally only to an actual forward translation.
    if not all(math.isfinite(v) for v in (pre_angle, post_angle, distance_m)) or max(abs(pre_angle), abs(post_angle)) > 360:
        return _fail_immediate("BAD_COMMAND_ARGS", "invalid forward motion geometry")
    short_turn = None
    if (c5 in ("stationary", "hold", "combine") and args.get("_m2s_token") and args.get("_m2s_capture") is True
            and move_profile == "default" and profile.uses_balanced_timed_v2
            and motion.MIN_MOVE_DISTANCE_M <= distance_m < profile.minimum_move_distance_m
            and distance_m <= motion.MAX_MOVE_DISTANCE_M):
        net = (pre_angle + post_angle + 180) % 360 - 180

        def cost(angle):
            return sum(map(abs, motion._signed_turn_plan(angle)))

        if c5 == "stationary" or (c5 == "hold" and abs(net) < 30):
            short_turn = 0.0
        elif cost(net) <= cost(pre_angle) + cost(post_angle):
            short_turn = net if cost(net) else 0.0

    if profile.uses_balanced_timed_v2 and distance_m >= profile.minimum_move_distance_m:
        offset = profile.travel_heading_offset_deg
        if offset:
            pre_angle = (pre_angle - offset + 180) % 360 - 180
            post_angle = (post_angle + offset + 180) % 360 - 180

    pre_angle = _zero_small_angle(pre_angle)
    post_angle = _zero_small_angle(post_angle)

    return _execute_turn_move_turn(
        command_name="mobility.turn_move_turn.forward",
        args=args,
        forward=True,
        short_turn=short_turn,
        pre_angle=pre_angle,
        distance_m=distance_m,
        post_angle=post_angle,
        move_profile=move_profile,
    )


def exec_mobility_turn_move_turn_backward(args: Dict[str, Any]) -> Tuple[bool, str]:
    ok_pre, pre_angle, detail_pre = _parse_signed_angle(args, "pre_angle")
    if not ok_pre:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_pre)

    ok_dist, distance_m, detail_dist = _parse_distance(args)
    if not ok_dist:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_dist)

    ok_post, post_angle, detail_post = _parse_signed_angle(args, "post_angle")
    if not ok_post:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_post)

    ok_profile, move_profile, detail_profile = _parse_move_profile(args)
    if not ok_profile:
        return _fail_immediate("BAD_COMMAND_ARGS", detail_profile)
    if move_profile != "default":
        return _fail_immediate(
            "BAD_COMMAND_ARGS",
            "bump-crossing profiles require mobility.turn_move_turn.forward",
        )

    pre_angle = _zero_small_angle(pre_angle)
    post_angle = _zero_small_angle(post_angle)

    return _execute_turn_move_turn(
        command_name="mobility.turn_move_turn.backward",
        args=args,
        forward=False,
        pre_angle=pre_angle,
        distance_m=distance_m,
        post_angle=post_angle,
        move_profile=move_profile,
    )


@motion_io.command_scope
def exec_mobility_report_location(args: Dict[str, Any], *, c5=None) -> Tuple[bool, str]:
    with _LOCK:
        if _is_busy():
            return _fail_immediate("MOBILITY_BUSY", "mobility.report.location ignored while busy")
        _set_busy("mobility.report.location", args)

    try:
        if c5 == "stationary" and args.get("_m2s_token") and args.get("_m2s_capture") is True:
            # An NMS-side zero-distance scan also needs current STOP evidence.
            motion_io.stats()["stationary_short_move"] = True
            reset_stop_evidence()
            ok, detail = motion.confirm_stationary_stop()
            if not ok or not motor_stop_confirmed():
                _finish_state("error", "STATIONARY_STOP_UNCONFIRMED", detail, None)
                return False, detail
        ok_final, final_detail = _finalize_with_location()
        if not ok_final:
            return False, final_detail
        return True, "location_report_done"

    except Exception as e:
        _finish_state(
            exec_status="error",
            error_code="UNEXPECTED_EXCEPTION",
            error_detail=str(e),
            location_result=None,
        )
        return False, f"UNEXPECTED_EXCEPTION {e}"
