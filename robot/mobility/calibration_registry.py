#!/usr/bin/env python3
"""Load one robot's accepted mobility calibration safely.

The registry and identity are read for each requested snapshot.  A motion
primitive keeps the returned immutable values for its complete execution.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
ROBOT_ROOT = Path(__file__).resolve().parents[2]
SCANNER_NAME_PATH = ROBOT_ROOT / "scanner_name.txt"
REGISTRY_PATH = ROBOT_ROOT / "robot_mobility_calibration.json"
DEFAULT_TURN_STOP_MARGIN_DEG = 5.5
MAX_ABS_TURN_STOP_MARGIN_DEG = 30.0
DRIVETRAIN_MODEL_BALANCED_TIMED_V2 = "balanced_timed_v2"


@dataclass(frozen=True)
class MobilityCalibrationSnapshot:
    scanner: str
    gz_bias: float
    cmd_a: float
    cmd_b: float
    source: str
    kick_distance_m: float = 0.0
    skip_threshold_m: float = 0.0
    calibrated_at_utc: str = ""
    warning: str = ""
    bump_positive_y_distance_m: Optional[float] = None
    bump_negative_y_distance_m: Optional[float] = None
    bump_positive_y_gz_bias: Optional[float] = None
    bump_negative_y_gz_bias: Optional[float] = None
    forward_kick_right_speed: int = 40
    forward_kick_left_speed: int = 40
    turn_ccw_stop_margin_deg: float = DEFAULT_TURN_STOP_MARGIN_DEG
    turn_cw_stop_margin_deg: float = DEFAULT_TURN_STOP_MARGIN_DEG
    drivetrain_model: str = "legacy"
    forward_right_speed: Optional[int] = None
    forward_left_speed: Optional[int] = None
    forward_seconds_per_meter: Optional[float] = None
    minimum_move_distance_m: Optional[float] = None
    heading_hold_kp: Optional[float] = None
    heading_hold_deadband_deg: Optional[float] = None
    heading_hold_max_correction: Optional[float] = None
    turn_speed: Optional[int] = None
    bump_positive_y_seconds_per_meter: Optional[float] = None
    bump_negative_y_seconds_per_meter: Optional[float] = None
    bump_positive_y_right_speed: Optional[int] = None
    bump_positive_y_left_speed: Optional[int] = None
    bump_negative_y_right_speed: Optional[int] = None
    bump_negative_y_left_speed: Optional[int] = None

    travel_heading_offset_deg: float = 0.0  # wheel travel bearing minus camera heading

    @property
    def uses_balanced_timed_v2(self) -> bool:
        return self.drivetrain_model == DRIVETRAIN_MODEL_BALANCED_TIMED_V2

    def motor_distance(self, desired_distance_m: float) -> float:
        value = self.cmd_a * float(desired_distance_m) + self.cmd_b
        return max(0.0, value)

    def detail(self) -> str:
        detail = (
            f"calibration_source={self.source} "
            f"calibration_scanner={self.scanner or 'unknown'} "
            f"calibration_gz_bias={self.gz_bias:.9f} "
            f"calibration_cmd_a={self.cmd_a:.12f} "
            f"calibration_cmd_b={self.cmd_b:.12f} "
            f"calibration_kick_distance_m={self.kick_distance_m:.3f} "
            f"calibration_skip_threshold_m={self.skip_threshold_m:.3f} "
            f"calibration_forward_kick_right_speed={self.forward_kick_right_speed} "
            f"calibration_forward_kick_left_speed={self.forward_kick_left_speed} "
            f"calibration_turn_ccw_stop_margin_deg={self.turn_ccw_stop_margin_deg:.3f} "
            f"calibration_turn_cw_stop_margin_deg={self.turn_cw_stop_margin_deg:.3f}"
        )
        if self.warning:
            compact_warning = "_".join(self.warning.split())
            detail += f" calibration_warning={compact_warning}"
        if self.uses_balanced_timed_v2:
            detail += (
                f" calibration_drivetrain_model={self.drivetrain_model}"
                f" calibration_forward_right_speed={self.forward_right_speed}"
                f" calibration_forward_left_speed={self.forward_left_speed}"
                f" calibration_forward_seconds_per_meter="
                f"{self.forward_seconds_per_meter:.6f}"
                f" calibration_turn_speed={self.turn_speed}"
                f" calibration_bump_positive_y_speeds="
                f"{self.bump_positive_y_right_speed}/{self.bump_positive_y_left_speed}"
                f" calibration_bump_negative_y_speeds="
                f"{self.bump_negative_y_right_speed}/{self.bump_negative_y_left_speed}"
            )
        return detail

    def move_speeds(self, move_profile: str) -> tuple[int, int]:
        if not self.uses_balanced_timed_v2:
            raise MobilityCalibrationError("legacy calibration has no v2 move speeds")
        if move_profile == "bump_crossing_up":
            values = (
                self.bump_positive_y_right_speed,
                self.bump_positive_y_left_speed,
            )
        elif move_profile == "bump_crossing_down":
            values = (
                self.bump_negative_y_right_speed,
                self.bump_negative_y_left_speed,
            )
        else:
            values = (self.forward_right_speed, self.forward_left_speed)
        if values[0] is None or values[1] is None:
            raise MobilityCalibrationError(
                f"v2 move speeds are missing for {move_profile}"
            )
        return values[0], values[1]

    def move_seconds_per_meter(self, move_profile: str) -> float:
        if not self.uses_balanced_timed_v2:
            raise MobilityCalibrationError("legacy calibration has no v2 timing model")
        if move_profile == "bump_crossing_up":
            value = self.bump_positive_y_seconds_per_meter
        elif move_profile == "bump_crossing_down":
            value = self.bump_negative_y_seconds_per_meter
        else:
            value = self.forward_seconds_per_meter
        if value is None:
            raise MobilityCalibrationError(
                f"v2 seconds-per-meter calibration is missing for {move_profile}"
            )
        return value

    def bump_crossing_distance(self, direction: str) -> float:
        values = {
            "positive_y": self.bump_positive_y_distance_m,
            "negative_y": self.bump_negative_y_distance_m,
        }
        if direction not in values:
            raise MobilityCalibrationError(
                f"unsupported bump-crossing direction: {direction}"
            )
        value = values[direction]
        if value is None:
            raise MobilityCalibrationError(
                f"bump-crossing calibration is missing for {direction}"
            )
        return value

    def move_gz_bias(self, move_profile: str) -> float:
        values = {
            "bump_crossing_up": self.bump_positive_y_gz_bias,
            "bump_crossing_down": self.bump_negative_y_gz_bias,
        }
        value = values.get(move_profile)
        return self.gz_bias if value is None else value


class MobilityCalibrationError(RuntimeError):
    """Production movement cannot start without valid robot calibration."""


def _finite_number(value: object, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} is not numeric") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} is not finite")
    return result


def load_mobility_calibration(
    *,
    scanner_name_path: Path = SCANNER_NAME_PATH,
    registry_path: Path = REGISTRY_PATH,
) -> MobilityCalibrationSnapshot:
    """Return the named robot's valid entry or fail closed before movement."""
    try:
        scanner = scanner_name_path.read_text(encoding="utf-8").strip()
        if not scanner:
            raise ValueError("robot identity is empty")

        document = json.loads(registry_path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("schema_version") != 1:
            raise ValueError("unsupported calibration registry schema")
        robots = document.get("robots")
        if not isinstance(robots, dict):
            raise ValueError("calibration registry has no robots object")
        entry = robots.get(scanner)
        if not isinstance(entry, dict):
            raise ValueError(f"no calibration for {scanner}")
        if entry.get("production_loader_enabled") is not True:
            raise ValueError(f"production calibration for {scanner} is not enabled")

        model = entry.get("distance_model")
        if not isinstance(model, dict):
            raise ValueError("distance_model is missing")
        gz_bias = _finite_number(entry.get("gz_bias"), "gz_bias")
        cmd_a = _finite_number(model.get("cmd_a"), "cmd_a")
        cmd_b = _finite_number(model.get("cmd_b"), "cmd_b")
        if cmd_a <= 0.0:
            raise ValueError("cmd_a must be positive")

        short_move = entry.get("short_move")
        if short_move is None:
            kick_distance_m = 0.0
            skip_threshold_m = 0.0
        elif isinstance(short_move, dict):
            kick_distance_m = _finite_number(
                short_move.get("kick_distance_m"),
                "kick_distance_m",
            )
            skip_threshold_m = _finite_number(
                short_move.get("skip_threshold_m"),
                "skip_threshold_m",
            )
            if kick_distance_m < 0.0:
                raise ValueError("kick_distance_m must not be negative")
            if skip_threshold_m < 0.0:
                raise ValueError("skip_threshold_m must not be negative")
            if skip_threshold_m > kick_distance_m:
                raise ValueError("skip_threshold_m must not exceed kick_distance_m")
        else:
            raise ValueError("short_move must be an object")

        bump_crossing = entry.get("bump_crossing")
        bump_positive_y_distance_m: Optional[float] = None
        bump_negative_y_distance_m: Optional[float] = None
        bump_positive_y_gz_bias: Optional[float] = None
        bump_negative_y_gz_bias: Optional[float] = None
        if bump_crossing is not None:
            if not isinstance(bump_crossing, dict):
                raise ValueError("bump_crossing must be an object")
            positive_y = bump_crossing.get("positive_y")
            negative_y = bump_crossing.get("negative_y")
            if not isinstance(positive_y, dict) or not isinstance(negative_y, dict):
                raise ValueError("bump_crossing must contain positive_y and negative_y")
            bump_positive_y_distance_m = _finite_number(
                positive_y.get("command_distance_m"),
                "bump_crossing.positive_y.command_distance_m",
            )
            bump_negative_y_distance_m = _finite_number(
                negative_y.get("command_distance_m"),
                "bump_crossing.negative_y.command_distance_m",
            )
            if bump_positive_y_distance_m <= 0.0 or bump_negative_y_distance_m <= 0.0:
                raise ValueError("bump-crossing command distances must be positive")
            if positive_y.get("gz_bias") is not None:
                bump_positive_y_gz_bias = _finite_number(
                    positive_y.get("gz_bias"),
                    "bump_crossing.positive_y.gz_bias",
                )
            if negative_y.get("gz_bias") is not None:
                bump_negative_y_gz_bias = _finite_number(
                    negative_y.get("gz_bias"),
                    "bump_crossing.negative_y.gz_bias",
                )

        move_startup = entry.get("move_startup")
        forward_kick_right_speed = 40
        forward_kick_left_speed = 40
        if move_startup is not None:
            if not isinstance(move_startup, dict):
                raise ValueError("move_startup must be an object")
            forward_startup = move_startup.get("forward")
            if not isinstance(forward_startup, dict):
                raise ValueError("move_startup.forward must be an object")
            right_value = _finite_number(
                forward_startup.get("right_kick_speed"),
                "move_startup.forward.right_kick_speed",
            )
            left_value = _finite_number(
                forward_startup.get("left_kick_speed"),
                "move_startup.forward.left_kick_speed",
            )
            if not right_value.is_integer() or not left_value.is_integer():
                raise ValueError("forward kick speeds must be integers")
            forward_kick_right_speed = int(right_value)
            forward_kick_left_speed = int(left_value)
            if not (0 <= forward_kick_right_speed <= 100):
                raise ValueError("right_kick_speed must be between 0 and 100")
            if not (0 <= forward_kick_left_speed <= 100):
                raise ValueError("left_kick_speed must be between 0 and 100")

        turning = entry.get("turning")
        turn_ccw_stop_margin_deg = DEFAULT_TURN_STOP_MARGIN_DEG
        turn_cw_stop_margin_deg = DEFAULT_TURN_STOP_MARGIN_DEG
        if turning is not None:
            if not isinstance(turning, dict):
                raise ValueError("turning must be an object")
            legacy_margin = turning.get("stop_margin_deg")
            for field_name, attribute_name in (
                ("ccw_stop_margin_deg", "turn_ccw_stop_margin_deg"),
                ("cw_stop_margin_deg", "turn_cw_stop_margin_deg"),
            ):
                raw_value = turning.get(field_name, legacy_margin)
                if raw_value is None:
                    value = DEFAULT_TURN_STOP_MARGIN_DEG
                else:
                    value = _finite_number(raw_value, f"turning.{field_name}")
                if abs(value) > MAX_ABS_TURN_STOP_MARGIN_DEG:
                    raise ValueError(
                        f"turning.{field_name} magnitude must not exceed "
                        f"{MAX_ABS_TURN_STOP_MARGIN_DEG:.1f} degrees"
                    )
                if attribute_name == "turn_ccw_stop_margin_deg":
                    turn_ccw_stop_margin_deg = value
                else:
                    turn_cw_stop_margin_deg = value

        drivetrain_model = "legacy"
        forward_right_speed: Optional[int] = None
        forward_left_speed: Optional[int] = None
        forward_seconds_per_meter: Optional[float] = None
        minimum_move_distance_m: Optional[float] = None
        heading_hold_kp: Optional[float] = None
        heading_hold_deadband_deg: Optional[float] = None
        heading_hold_max_correction: Optional[float] = None
        turn_speed: Optional[int] = None
        bump_positive_y_seconds_per_meter: Optional[float] = None
        bump_negative_y_seconds_per_meter: Optional[float] = None
        bump_positive_y_right_speed: Optional[int] = None
        bump_positive_y_left_speed: Optional[int] = None
        bump_negative_y_right_speed: Optional[int] = None
        bump_negative_y_left_speed: Optional[int] = None

        drivetrain = entry.get("drivetrain")
        if drivetrain is not None:
            if not isinstance(drivetrain, dict):
                raise ValueError("drivetrain must be an object")
            drivetrain_model = str(drivetrain.get("model") or "").strip()
            if drivetrain_model != DRIVETRAIN_MODEL_BALANCED_TIMED_V2:
                raise ValueError(f"unsupported drivetrain model: {drivetrain_model}")

            forward = drivetrain.get("forward")
            heading_hold = drivetrain.get("heading_hold")
            v2_turning = drivetrain.get("turning")
            v2_bump = drivetrain.get("bump_crossing")
            if not isinstance(forward, dict):
                raise ValueError("drivetrain.forward must be an object")
            if not isinstance(heading_hold, dict):
                raise ValueError("drivetrain.heading_hold must be an object")
            if not isinstance(v2_turning, dict):
                raise ValueError("drivetrain.turning must be an object")
            if not isinstance(v2_bump, dict):
                raise ValueError("drivetrain.bump_crossing must be an object")

            def v2_speed(value: object, name: str) -> int:
                number = _finite_number(value, name)
                if not number.is_integer() or not 1 <= number <= 100:
                    raise ValueError(f"{name} must be an integer from 1 through 100")
                return int(number)

            def v2_positive(value: object, name: str) -> float:
                number = _finite_number(value, name)
                if number <= 0.0:
                    raise ValueError(f"{name} must be positive")
                return number

            forward_right_speed = v2_speed(
                forward.get("right_speed"), "drivetrain.forward.right_speed"
            )
            forward_left_speed = v2_speed(
                forward.get("left_speed"), "drivetrain.forward.left_speed"
            )
            forward_seconds_per_meter = v2_positive(
                forward.get("seconds_per_meter"),
                "drivetrain.forward.seconds_per_meter",
            )
            minimum_move_distance_m = v2_positive(
                forward.get("minimum_distance_m"),
                "drivetrain.forward.minimum_distance_m",
            )
            if minimum_move_distance_m > 1.0:
                raise ValueError("drivetrain.forward.minimum_distance_m is too large")

            heading_hold_kp = _finite_number(
                heading_hold.get("kp"), "drivetrain.heading_hold.kp"
            )
            heading_hold_deadband_deg = _finite_number(
                heading_hold.get("deadband_deg"),
                "drivetrain.heading_hold.deadband_deg",
            )
            heading_hold_max_correction = _finite_number(
                heading_hold.get("max_correction"),
                "drivetrain.heading_hold.max_correction",
            )
            if heading_hold_kp < 0.0:
                raise ValueError("drivetrain.heading_hold.kp must not be negative")
            if heading_hold_deadband_deg < 0.0:
                raise ValueError(
                    "drivetrain.heading_hold.deadband_deg must not be negative"
                )
            if not 0.0 <= heading_hold_max_correction <= 20.0:
                raise ValueError(
                    "drivetrain.heading_hold.max_correction must be from 0 through 20"
                )

            turn_speed = v2_speed(
                v2_turning.get("speed"), "drivetrain.turning.speed"
            )
            turn_ccw_stop_margin_deg = _finite_number(
                v2_turning.get("ccw_stop_margin_deg"),
                "drivetrain.turning.ccw_stop_margin_deg",
            )
            turn_cw_stop_margin_deg = _finite_number(
                v2_turning.get("cw_stop_margin_deg"),
                "drivetrain.turning.cw_stop_margin_deg",
            )
            if max(abs(turn_ccw_stop_margin_deg), abs(turn_cw_stop_margin_deg)) > MAX_ABS_TURN_STOP_MARGIN_DEG:
                raise ValueError("drivetrain turning margin magnitude is too large")

            positive_y = v2_bump.get("positive_y")
            negative_y = v2_bump.get("negative_y")
            if not isinstance(positive_y, dict) or not isinstance(negative_y, dict):
                raise ValueError(
                    "drivetrain.bump_crossing must contain positive_y and negative_y"
                )
            bump_positive_y_distance_m = v2_positive(
                positive_y.get("distance_m"),
                "drivetrain.bump_crossing.positive_y.distance_m",
            )
            bump_negative_y_distance_m = v2_positive(
                negative_y.get("distance_m"),
                "drivetrain.bump_crossing.negative_y.distance_m",
            )
            bump_positive_y_seconds_per_meter = v2_positive(
                positive_y.get("seconds_per_meter"),
                "drivetrain.bump_crossing.positive_y.seconds_per_meter",
            )
            bump_negative_y_seconds_per_meter = v2_positive(
                negative_y.get("seconds_per_meter"),
                "drivetrain.bump_crossing.negative_y.seconds_per_meter",
            )
            bump_positive_y_right_speed = v2_speed(
                positive_y.get("right_speed"),
                "drivetrain.bump_crossing.positive_y.right_speed",
            )
            bump_positive_y_left_speed = v2_speed(
                positive_y.get("left_speed"),
                "drivetrain.bump_crossing.positive_y.left_speed",
            )
            bump_negative_y_right_speed = v2_speed(
                negative_y.get("right_speed"),
                "drivetrain.bump_crossing.negative_y.right_speed",
            )
            bump_negative_y_left_speed = v2_speed(
                negative_y.get("left_speed"),
                "drivetrain.bump_crossing.negative_y.left_speed",
            )

        return MobilityCalibrationSnapshot(
            scanner=scanner,
            gz_bias=gz_bias,
            cmd_a=cmd_a,
            cmd_b=cmd_b,
            source="registry",
            kick_distance_m=kick_distance_m,
            skip_threshold_m=skip_threshold_m,
            calibrated_at_utc=str(entry.get("calibrated_at_utc") or ""),
            bump_positive_y_distance_m=bump_positive_y_distance_m,
            bump_negative_y_distance_m=bump_negative_y_distance_m,
            bump_positive_y_gz_bias=bump_positive_y_gz_bias,
            bump_negative_y_gz_bias=bump_negative_y_gz_bias,
            forward_kick_right_speed=forward_kick_right_speed,
            forward_kick_left_speed=forward_kick_left_speed,
            turn_ccw_stop_margin_deg=turn_ccw_stop_margin_deg,
            turn_cw_stop_margin_deg=turn_cw_stop_margin_deg,
            travel_heading_offset_deg=(
                _finite_number(drivetrain.get("travel_heading_offset_deg", 0.0),
                               "drivetrain.travel_heading_offset_deg")
                if drivetrain is not None else 0.0
            ),
            drivetrain_model=drivetrain_model,
            forward_right_speed=forward_right_speed,
            forward_left_speed=forward_left_speed,
            forward_seconds_per_meter=forward_seconds_per_meter,
            minimum_move_distance_m=minimum_move_distance_m,
            heading_hold_kp=heading_hold_kp,
            heading_hold_deadband_deg=heading_hold_deadband_deg,
            heading_hold_max_correction=heading_hold_max_correction,
            turn_speed=turn_speed,
            bump_positive_y_seconds_per_meter=bump_positive_y_seconds_per_meter,
            bump_negative_y_seconds_per_meter=bump_negative_y_seconds_per_meter,
            bump_positive_y_right_speed=bump_positive_y_right_speed,
            bump_positive_y_left_speed=bump_positive_y_left_speed,
            bump_negative_y_right_speed=bump_negative_y_right_speed,
            bump_negative_y_left_speed=bump_negative_y_left_speed,
        )
    except MobilityCalibrationError:
        raise
    except Exception as exc:
        raise MobilityCalibrationError(f"{type(exc).__name__}: {exc}") from exc
