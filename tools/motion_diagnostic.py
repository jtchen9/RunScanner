#!/usr/bin/env python3
"""Attended primitive tests only. No NMS positioning or registry edits."""
import csv
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


DIST_RE = re.compile(r"distance_m=([-+]?\d+(?:\.\d+)?)")
CRUISE_RE = re.compile(r"cruise_time=([-+]?\d+(?:\.\d+)?)")


def parse_distance(detail: str):
    m = DIST_RE.search(detail or "")
    if not m:
        return None
    return float(m.group(1))


def parse_cruise_time(detail: str):
    m = CRUISE_RE.search(detail or "")
    if not m:
        return None
    return float(m.group(1))


def run_move_calibration(distance_m: float,
                         trial: str = "",
                         rep: str = "",
                         move_profile: str = "default") -> dict:

    from robot.mobility.motion import move_forward, move_backward

    if distance_m == 0:
        return {
            "ok": False,
            "trial": trial,
            "rep": rep,
            "cmd_distance_m": distance_m,
            "direction": "none",
            "move_profile": move_profile,
            "reported_distance_m": None,
            "cruise_time_sec": None,
            "status": "BAD_COMMAND_ARGS",
            "detail": "distance_m cannot be 0",
            "time": datetime.now().strftime("%Y-%m-%d-%H:%M:%S"),
        }

    if distance_m > 0:
        direction = "forward"
        ok, detail = move_forward(abs(distance_m), move_profile=move_profile)
    else:
        direction = "backward"
        ok, detail = move_backward(abs(distance_m), move_profile=move_profile)

    reported_distance = parse_distance(detail)
    cruise_time = parse_cruise_time(detail)

    return {
        "ok": bool(ok),
        "trial": trial,
        "rep": rep,
        "cmd_distance_m": distance_m,
        "direction": direction,
        "move_profile": move_profile,
        "reported_distance_m": reported_distance,
        "cruise_time_sec": cruise_time,
        "status": "ok" if ok else "error",
        "detail": detail,
        "time": datetime.now().strftime("%Y-%m-%d-%H:%M:%S"),
    }


def move_brief(result: dict) -> None:
    print(
        f"trial={result.get('trial')} "
        f"rep={result.get('rep')} "
        f"cmd={result.get('cmd_distance_m'):.3f} "
        f"dir={result.get('direction')} "
        f"profile={result.get('move_profile')} "
        f"ok={result.get('ok')} "
        f"reported={result.get('reported_distance_m')} "
        f"cruise={result.get('cruise_time_sec')} "
        f"status={result.get('status')}"
    )


def move_csv(result: dict, header: bool = False) -> None:
    fields = [
        "trial",
        "rep",
        "cmd_distance_m",
        "direction",
        "move_profile",
        "ok",
        "reported_distance_m",
        "cruise_time_sec",
        "status",
        "detail",
        "time",
    ]

    writer = csv.DictWriter(
        sys.stdout,
        fieldnames=fields,
        extrasaction="ignore",
    )

    if header:
        writer.writeheader()

    writer.writerow(result)


MEASURED_RE = re.compile(r"measured_yaw_deg=([-+]?\d+(?:\.\d+)?)")


def parse_measured_yaw(detail: str):
    m = MEASURED_RE.search(detail or "")
    if not m:
        return None
    return float(m.group(1))


def run_turn_calibration(angle_deg: float, trial: str = "", rep: str = "") -> dict:
    """
    Command convention:
      +angle = left turn
      -angle = right turn

    Internal gyro convention in robot/mobility/motion.py:
      left turn produces negative measured_yaw_deg
      right turn produces positive measured_yaw_deg

    Therefore:
      actual_turn_deg = -measured_yaw_deg
    so that positive means left, negative means right.
    """

    from robot.mobility.motion import turn_left, turn_right

    if angle_deg == 0:
        return {
            "ok": False,
            "trial": trial,
            "rep": rep,
            "cmd_angle_deg": angle_deg,
            "direction": "none",
            "raw_measured_yaw_deg": None,
            "actual_turn_deg": None,
            "error_deg": None,
            "status": "BAD_COMMAND_ARGS",
            "detail": "angle_deg cannot be 0",
            "time": datetime.now().strftime("%Y-%m-%d-%H:%M:%S"),
        }

    if angle_deg > 0:
        direction = "left"
        ok, detail = turn_left(abs(angle_deg))
    else:
        direction = "right"
        ok, detail = turn_right(abs(angle_deg))

    raw_yaw = parse_measured_yaw(detail)

    if raw_yaw is None:
        actual_turn = None
        error = None
    else:
        actual_turn = -raw_yaw
        error = actual_turn - angle_deg

    return {
        "ok": bool(ok),
        "trial": trial,
        "rep": rep,
        "cmd_angle_deg": angle_deg,
        "direction": direction,
        "raw_measured_yaw_deg": raw_yaw,
        "actual_turn_deg": actual_turn,
        "error_deg": error,
        "status": "ok" if ok else "error",
        "detail": detail,
        "time": datetime.now().strftime("%Y-%m-%d-%H:%M:%S"),
    }


def turn_csv(result: dict, header: bool = False) -> None:
    fields = [
        "trial",
        "rep",
        "cmd_angle_deg",
        "direction",
        "ok",
        "raw_measured_yaw_deg",
        "actual_turn_deg",
        "error_deg",
        "status",
        "detail",
        "time",
    ]

    writer = csv.DictWriter(sys.stdout, fieldnames=fields, extrasaction="ignore")
    if header:
        writer.writeheader()
    writer.writerow(result)


def turn_brief(result: dict) -> None:
    print(
        f"trial={result.get('trial')} "
        f"rep={result.get('rep')} "
        f"cmd={result.get('cmd_angle_deg'):.1f} "
        f"dir={result.get('direction')} "
        f"ok={result.get('ok')} "
        f"raw_yaw={result.get('raw_measured_yaw_deg')} "
        f"actual={result.get('actual_turn_deg')} "
        f"err={result.get('error_deg')} "
        f"status={result.get('status')}"
    )


def run_turn(angle):
    if not angle:
        return True, dict(cmd_angle_deg=0.0, direction="none", raw_yaw_deg=0.0,
                          actual_turn_deg=0.0, error_deg=0.0, detail="turn_skipped")
    row = run_turn_calibration(angle)
    return row["ok"], dict(cmd_angle_deg=angle, direction=row["direction"],
                           raw_yaw_deg=row["raw_measured_yaw_deg"],
                           actual_turn_deg=row["actual_turn_deg"],
                           error_deg=row["error_deg"], detail=row["detail"])


def run_move(direction, distance_m, move_profile):
    signed = distance_m if direction == "forward" else -distance_m
    row = run_move_calibration(signed, move_profile=move_profile)
    return row["ok"], dict(direction=direction, distance_m=distance_m,
                           move_profile=move_profile, detail=row["detail"])


def run_tmt(pre_angle: float, distance_m: float, post_angle: float,
            direction: str, gap_sec: float, move_profile: str = "default"):
    result = {
        "ok": False,
        "time": datetime.now().strftime("%Y-%m-%d-%H:%M:%S"),
        "pre_angle_deg": pre_angle,
        "distance_m": distance_m,
        "post_angle_deg": post_angle,
        "direction": direction,
        "gap_sec": gap_sec,
        "move_profile": move_profile,
        "pre_turn": None,
        "move": None,
        "post_turn": None,
        "failed_stage": "",
        "status": "error",
    }

    ok_pre, pre = run_turn(pre_angle)
    result["pre_turn"] = pre
    if not ok_pre:
        result["failed_stage"] = "pre_turn"
        return result

    time.sleep(gap_sec)

    ok_move, move = run_move(direction, distance_m, move_profile=move_profile)
    result["move"] = move
    if not ok_move:
        result["failed_stage"] = "move"
        return result

    time.sleep(gap_sec)

    ok_post, post = run_turn(post_angle)
    result["post_turn"] = post
    if not ok_post:
        result["failed_stage"] = "post_turn"
        return result

    result["ok"] = True
    result["status"] = "ok"
    return result


def tmt_brief(r: dict):
    pre = r.get("pre_turn") or {}
    post = r.get("post_turn") or {}
    mv = r.get("move") or {}

    print(
        f"ok={r.get('ok')} "
        f"dir={r.get('direction')} "
        f"pre={r.get('pre_angle_deg')} "
        f"pre_actual={pre.get('actual_turn_deg')} "
        f"dist={r.get('distance_m')} "
        f"profile={r.get('move_profile')} "
        f"post={r.get('post_angle_deg')} "
        f"post_actual={post.get('actual_turn_deg')} "
        f"failed={r.get('failed_stage') or '-'}"
    )


def run(mode, *, distance, angle, pre, post, gap, profile, trial, rep, output, header):
    if mode not in ("move", "turn", "tmt"):
        raise ValueError("Select move, turn or tmt")
    if output not in ("brief", "json", "csv") or (mode == "tmt" and output == "csv"):
        raise ValueError("Use brief or json; csv is available for move and turn only")
    if profile not in ("default", "bump_crossing_up", "bump_crossing_down"):
        raise ValueError("Choose default or an explicit bump direction")
    if profile != "default" and (mode == "turn" or distance <= 0):
        raise ValueError("Bump profiles require forward travel")
    if mode != "turn" and not 0.01 <= abs(distance) <= 10:
        raise ValueError("Use a signed distance of 0.01 to 10 m in magnitude")
    if mode == "tmt" and (not math.isfinite(gap) or gap < 0):
        raise ValueError("Invalid inter-stage delay")
    angles = [angle] if mode == "turn" else [pre, post] if mode == "tmt" else []
    for value in angles:
        if mode == "tmt" and value == 0:
            continue
        if not 1 <= abs(value) <= 360:
            raise ValueError("Use 1 to 360 degrees in magnitude, or zero for an omitted leg")

    if mode == "turn":
        row = run_turn_calibration(angle, trial, rep)
    elif mode == "move":
        row = run_move_calibration(distance, trial, rep, profile)
    else:
        direction = "forward" if distance > 0 else "backward"
        row = run_tmt(pre, abs(distance), post, direction, gap, profile)
    if output == "json":
        print(json.dumps(row, ensure_ascii=False, indent=2))
    elif output == "csv":
        (turn_csv if mode == "turn" else move_csv)(row, header)
    else:
        {"move": move_brief, "turn": turn_brief, "tmt": tmt_brief}[mode](row)
    return 0 if row["ok"] else 1


if __name__ == "__main__":
    # VS Code: edit these values, then Run Python File on the idle Pi.
    MODE = None  # "move", "turn", "tmt" (turn, move, turn)
    DISTANCE_M = 0.0  # negative for backward
    ANGLE_DEG = 0.0  # positive left, negative right
    PRE_DEG, POST_DEG = 0.0, 0.0
    GAP_SEC = 0.3
    PROFILE = "default"  # or bump_crossing_up / bump_crossing_down
    TRIAL, REP = "", ""
    OUTPUT, HEADER = "json", False  # json, brief, or csv with optional header

    if len(sys.argv) > 1:
        # Preserve the three original SSH option sets at a single path.
        import argparse
        parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
        parser.add_argument("--angle", type=float)
        parser.add_argument("--distance", type=float)
        parser.add_argument("--pre", type=float)
        parser.add_argument("--post", type=float)
        parser.add_argument("--direction", choices=("forward", "backward"))
        parser.add_argument("--gap-sec", type=float, default=0.3)
        parser.add_argument("--move-profile", default="default",
                            choices=("default", "bump_crossing_up", "bump_crossing_down"))
        parser.add_argument("--trial", default="")
        parser.add_argument("--rep", default="")
        parser.add_argument("-b", "--brief", action="store_true")
        parser.add_argument("--csv", action="store_true")
        parser.add_argument("--header", action="store_true")
        args = parser.parse_args()
        if args.pre is not None or args.post is not None or args.direction is not None:
            if (args.angle is not None or args.pre is None or args.post is None
                    or args.distance is None or args.distance <= 0):
                parser.error("tmt requires --pre, positive --distance and --post; no --angle")
            MODE, PRE_DEG, POST_DEG = "tmt", args.pre, args.post
            DISTANCE_M = -args.distance if args.direction == "backward" else args.distance
        elif args.distance is not None and args.angle is None:
            MODE, DISTANCE_M = "move", args.distance
        elif args.angle is not None and args.distance is None:
            MODE, ANGLE_DEG = "turn", args.angle
        else:
            parser.error("Use --angle, --distance, or --pre/--distance/--post")
        GAP_SEC, PROFILE = args.gap_sec, args.move_profile
        TRIAL, REP = args.trial, args.rep
        OUTPUT, HEADER = "csv" if args.csv else "brief" if args.brief else "json", args.header
    elif MODE is None:
        print("Set MODE and parameters in __main__; no motion requested.")
        raise SystemExit(0)
    elif input(f"Run {MODE} on this robot? [y/N] ").strip().lower() != "y":
        raise SystemExit(0)
    try:
        raise SystemExit(run(MODE, distance=DISTANCE_M, angle=ANGLE_DEG,
                             pre=PRE_DEG, post=POST_DEG, gap=GAP_SEC,
                             profile=PROFILE, trial=TRIAL, rep=REP,
                             output=OUTPUT, header=HEADER))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
