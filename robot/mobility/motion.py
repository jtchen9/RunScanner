#!/usr/bin/env python3
import sys
from tools import mechanical_workload as workload
import time
from collections import deque
from dataclasses import replace
from typing import Deque, NamedTuple, Optional, Tuple

from robot.mobility import motion_io as io
from robot.mobility.motor_driver import MotorWriteFailure, DFRobot_DC_Motor_IIC, all_channels_stopped, reset_stop_evidence
from icm20948 import ICM20948
from smbus2 import SMBus as GyroSMBus
from robot.mobility.vl53l1x import check_blocked
from robot.mobility.calibration_registry import (
    MobilityCalibrationSnapshot,
    load_mobility_calibration,
)

TOF_STOP_THRESHOLD_MM = 300
MOVE_DT_SEC = 0.05
FORWARD_YAW_WARNING_DEG = 10.0
FORWARD_YAW_STOP_DEG = 25.0


class ForwardYawExceeded(RuntimeError):
    """Abort the drive before another speed write. STOP runs in finally."""


def _observe_forward_yaw(record, yaw, elapsed, saturated):
    import math
    if not math.isfinite(yaw):
        io.stats()["gyro_integration_valid"] = False
        raise RuntimeError("invalid forward yaw")
    if record.pop("_saturated", False):
        record["saturated_s"] += max(0., elapsed - record["elapsed_s"])
    record.update(elapsed_s=elapsed, signed_deg=yaw,
                  peak_deg=max(record["peak_deg"], abs(yaw)))
    if abs(yaw) >= FORWARD_YAW_WARNING_DEG:
        record.setdefault("warning_at_s", elapsed)
    if abs(yaw) >= FORWARD_YAW_STOP_DEG:
        record["aborted"] = True
        raise ForwardYawExceeded
    record["_saturated"] = saturated

TOF_FAIL_CONSEC_LIMIT = 3
TOF_RECOVERY_SLEEP_SEC = 0.25
# =========================================================
# Hardware setup constants
# =========================================================
ADDR = 0x10
BUS = 1

STOP_SLOTS_MS = (0, 3, 10, 25, 50, 100, 200, 300, 400, 500, 600, 700, 800, 825)

# Set only after every direct and reinitialized stop attempt fails.  This
# prevents this Python process from issuing another movement command after it
# has lost the ability to stop the drivetrain reliably.
_MOTOR_STOP_FAILURE_LATCHED = False

# =========================================================
# Robot-specific direction mapping
# =========================================================
# Verified earlier:
# M1 = right side
#   CCW = forward
#   CW  = backward
#
# M2 = left side
#   CW  = forward
#   CCW = backward
#
# Turning motor/gyro primitives:
# _run_turn(left=True) and _run_turn(left=False) are low-level motor/gyro
# patterns. On this robot's current wiring/motor-driver convention, the public
# physical names are opposite to the primitive's left flag.
#
# Important:
# - Keep GZ_BIAS unchanged. GZ_BIAS is the stationary sensor offset.
# - Do not change the gyro integration or target-yaw logic here.
# - Public turn_left()/turn_right() below adapt the physical command convention
#   expected by NMS/world geometry.
#
# Public command convention expected by NMS/world geometry:
# positive angle_deg => physical left / CCW turn
# negative angle_deg => physical right / CW turn

# =========================================================
# Forward/backward calibration placeholders
# Replace after your real calibration
# =========================================================
MOVE_KICK_SPEED = 50
MOVE_CRUISE_SPEED = 40
MOVE_BUMP_CROSSING_CRUISE_SPEED = 50
MOVE_KICK_TIME_SEC = 0.35

MOVE_PROFILE_DEFAULT = "default"
MOVE_PROFILE_BUMP_CROSSING_UP = "bump_crossing_up"
MOVE_PROFILE_BUMP_CROSSING_DOWN = "bump_crossing_down"
SUPPORTED_MOVE_PROFILES = {
    MOVE_PROFILE_DEFAULT,
    MOVE_PROFILE_BUMP_CROSSING_UP,
    MOVE_PROFILE_BUMP_CROSSING_DOWN,
}

# placeholder: 10 sec per meter at current cruise speed
MOVE_SEC_PER_METER = 8.0 / 1.0

HEADING_HOLD_ENABLED = True
HEADING_HOLD_REQUIRE_IMU = True
HEADING_HOLD_KP = 0.8
HEADING_HOLD_MAX_CORRECTION = 8
HEADING_HOLD_DEADBAND_DEG = 0.5

# =========================================================
# Turn parameters (gyro-based)
# =========================================================
TURN_KICK_SPEED = 50
TURN_CRUISE_SPEED = 40
TURN_KICK_TIME_SEC = 0.3
TURN_DT = 0.02
TURN_TIMEOUT_SEC = 30.0
TURN_PROGRESS_WINDOW_SEC = 2.0
TURN_MIN_PROGRESS_DEG = 3.0

# Direct turns smaller than this threshold are dominated by the fixed kick.
# Build those turns from two calibrated large turns instead.
SMALL_TURN_COMPOSITE_THRESHOLD_DEG = 30.0
SMALL_TURN_COMPOSITE_ANCHOR_DEG = 90.0
SMALL_TURN_BETWEEN_LEGS_SEC = 1.0
SMALL_TURN_FINAL_SETTLE_SEC = 0.5

# Measured stationary bias of gz
# GZ_BIAS = 0.41616  # Charlie
GZ_BIAS = 0.3 # Delta, 9.0V

# =========================================================
# Limits / guards
# =========================================================
MIN_MOVE_DISTANCE_M = 0.01
MAX_MOVE_DISTANCE_M = 10.0

MIN_TURN_ANGLE_DEG = 1.0
MAX_TURN_ANGLE_DEG = 360.0


class _TurnExecution(NamedTuple):
    ok: bool
    detail: str
    measured_yaw_deg: float
    recoverable: bool = False


class _TurnPlanExecution(NamedTuple):
    ok: bool
    detail: str
    measured_yaw_deg: float


class DelayedStop(RuntimeError):
    """STOP confirmed after the trajectory timing budget expired."""


class MotorStopFailure(RuntimeError):
    """Raised when no stop command can be delivered to the motor HAT."""


def _close_bus(owner):
    """Release an owned bus; cleanup errors must not hide a stop failure."""
    if owner is None:
        return
    bus = getattr(owner, "_bus", None)
    if bus is not None:
        try:
            bus.close()
            owner._bus = None
        except Exception as exc:
            print(f"I2C_CLOSE_FAILED: {exc}", file=sys.stderr, flush=True)


def _stop_and_close(m, imu=None):
    try:
        if not _MOTOR_STOP_FAILURE_LATCHED:
            _safe_stop(m)
    finally:
        _close_bus(imu)
        _close_bus(m)


def _motor_begin() -> Tuple[bool, object, str]:
    if _MOTOR_STOP_FAILURE_LATCHED:
        io.fault("stop_latched")
        return False, None, "motor_start_blocked_after_critical_stop_failure"
    reset_stop_evidence()
    m = None
    try:
        m = DFRobot_DC_Motor_IIC(BUS, ADDR)
        for attempt in range(2):
            m.read_error = None
            try:
                st = m.begin()
                if st != m.STA_OK:
                    raise m.read_error or RuntimeError(f"motor begin status={st}")
                return True, m, f"begin status={st}"
            except OSError as exc:
                if attempt or exc.errno != 121:
                    raise
                _safe_stop(m)
                io.stats()['motor_init_retry'] = str(exc)
    except BaseException as e:
        if not isinstance(e, MotorStopFailure):
            io.fault("motor_init", e)
        try:
            if m is not None and not _MOTOR_STOP_FAILURE_LATCHED:
                _safe_stop(m)
        finally:
            _close_bus(m)
        if not isinstance(e, Exception) or isinstance(e, MotorStopFailure):
            raise
        return False, None, f"motor_begin_exception: {e}"


def _imu_begin() -> Tuple[bool, object, str]:
    bus = None
    try:
        bus = GyroSMBus(BUS)
        imu = ICM20948(i2c_bus=bus)
        io.prepare(imu)
        return True, imu, "imu ok"
    except BaseException as e:
        io.fault("gyro_init", e)
        if bus is not None:
            try:
                bus.close()
            except Exception as close_error:
                print(f"I2C_CLOSE_FAILED: {close_error}", file=sys.stderr, flush=True)
        if not isinstance(e, Exception):
            raise
        import traceback
        print("IMU initialization failed:", file=sys.stderr, flush=True)
        traceback.print_exc()
        return False, None, f"imu_begin_exception: {e}"


def motor_stop_confirmed() -> bool:
    return not _MOTOR_STOP_FAILURE_LATCHED and all_channels_stopped()


def _safe_stop(m) -> Tuple[bool, str]:
    """STOP only. Slots are retry targets, never a bound on blocking kernel I/O."""
    global _MOTOR_STOP_FAILURE_LATCHED
    reset_stop_evidence()
    start = time.monotonic()
    fresh = None
    last_stop_error = None
    tried_open = False
    record = dict(attempts=0, reopened=False, failures=[])
    previous_slow = False
    try:
        for slot in STOP_SLOTS_MS:
            now = time.monotonic()
            target = start + slot / 1000
            if slot and now > target and not previous_slow and slot != STOP_SLOTS_MS[-1]:
                continue
            if slot and now > start + STOP_SLOTS_MS[-1] / 1000:
                break
            if now < target:
                time.sleep(target - now)
            if not tried_open and (slot >= 400 or time.monotonic() - start >= .400):
                tried_open = True
                try:
                    fresh = DFRobot_DC_Motor_IIC(BUS, ADDR)
                    record['reopened'] = True
                except Exception as exc:
                    record['open_error'] = str(exc)
            motor = fresh if fresh is not None else m
            before = time.monotonic()
            record['attempts'] += 1
            try:
                motor.motor_stop(motor.ALL)
                if not all_channels_stopped():
                    raise OSError("Missing two-channel stop evidence")
            except Exception as exc:
                last_stop_error = exc
                previous_slow = time.monotonic() - before >= .025
                record['failures'].append(dict(errno=getattr(exc, 'errno', None),
                                               channels=getattr(exc, 'channels', [])))
                continue
            record['ok'] = True
            if record['attempts'] > 1:
                print(f"WARNING_MOTOR_STOP_RECOVERED attempt={record['attempts']}",
                      file=sys.stderr, flush=True)
            return True, f"motor_stop_ok attempt={record['attempts']}"
        _MOTOR_STOP_FAILURE_LATCHED = True
        record['ok'] = False
        io.fault("motor_stop", last_stop_error)
        raise MotorStopFailure("CRITICAL_MOTOR_STOP_FAILED: cut motor power immediately")
    finally:
        record['elapsed_ms'] = round((time.monotonic() - start) * 1000, 3)
        io.stats()['motor_stops'].append(record)
        _close_bus(fresh)
        if not record.get('ok'):
            _MOTOR_STOP_FAILURE_LATCHED = True
            print(f"CRITICAL_MOTOR_STOP_FAILED: cut motor power immediately {record}",
                  file=sys.stderr, flush=True)


def confirm_stationary_stop() -> Tuple[bool, str]:
    """Use the R04 STOP path without drive initialization or speed writes."""
    if _MOTOR_STOP_FAILURE_LATCHED:
        return False, "motor_start_blocked_after_critical_stop_failure"
    motor = DFRobot_DC_Motor_IIC(BUS, ADDR)
    try:
        return _safe_stop(motor)
    finally:
        _close_bus(motor)


def _drive_error(exc, phase):
    if isinstance(exc, MotorWriteFailure):
        io.fault("motor_write", exc)
        io.stats().update(motor_error_phase=phase, motor_error_errno=exc.errno,
                          motor_error_channel=exc.channel, motor_register=exc.register,
                          motor_error_operation=exc.operation, motor_requested_value=exc.requested)
    return str(exc)


def _sleep_checked(sec: float) -> None:
    if sec > 0:
        time.sleep(sec)


def _production_calibration_snapshot() -> MobilityCalibrationSnapshot:
    return load_mobility_calibration()


def _clamp_speed(v: float) -> int:
    return int(max(0, min(100, round(v))))


def _normalize_move_profile(move_profile: str | None) -> Tuple[bool, str, str]:
    profile = str(move_profile or MOVE_PROFILE_DEFAULT).strip().lower()
    if not profile:
        profile = MOVE_PROFILE_DEFAULT

    if profile not in SUPPORTED_MOVE_PROFILES:
        return False, MOVE_PROFILE_DEFAULT, f"BAD_COMMAND_ARGS unsupported move_profile={profile}"

    return True, profile, ""


def _move_cruise_speed_for_profile(move_profile: str) -> int:
    if move_profile in {
        MOVE_PROFILE_BUMP_CROSSING_UP,
        MOVE_PROFILE_BUMP_CROSSING_DOWN,
    }:
        return MOVE_BUMP_CROSSING_CRUISE_SPEED
    return MOVE_CRUISE_SPEED


@io.command_scope
def _run_forward_startup_trial(
    right_kick_speed: int,
    left_kick_speed: int,
) -> Tuple[bool, str]:
    """Run only the open-loop forward kick used for startup calibration."""
    if not (0 <= right_kick_speed <= 100 and 0 <= left_kick_speed <= 100):
        return False, (
            "BAD_COMMAND_ARGS startup kick speeds must be between 0 and 100"
        )

    ok, m, detail = _motor_begin()
    if not ok:
        return False, detail

    try:
        _safe_stop(m)
        _sleep_checked(0.2)
        m.motor_movement([m.M1], m.CCW, int(right_kick_speed))
        m.motor_movement([m.M2], m.CW, int(left_kick_speed))
        _sleep_checked(MOVE_KICK_TIME_SEC)
        return True, (
            "forward_startup_trial_done "
            f"right_kick_speed={right_kick_speed} "
            f"left_kick_speed={left_kick_speed} "
            f"kick_time={MOVE_KICK_TIME_SEC:.3f}"
        )
    except Exception as exc:
        return False, f"MOVE_STARTUP_CALIBRATION_FAIL {exc}"
    finally:
        _stop_and_close(m)


@io.command_scope
def _run_move(
    forward: bool,
    distance_m: float,
    move_profile: str | None = None,
    *,
    calibration: Optional[MobilityCalibrationSnapshot] = None,
    calibration_gz_bias: Optional[float] = None,
    motor_distance_override: Optional[float] = None,
) -> Tuple[bool, str]:
    if distance_m < MIN_MOVE_DISTANCE_M or distance_m > MAX_MOVE_DISTANCE_M:
        return False, f"BAD_COMMAND_ARGS distance_m={distance_m}"

    ok_profile, profile, profile_detail = _normalize_move_profile(move_profile)
    if not ok_profile:
        return False, profile_detail

    calibration = calibration or _production_calibration_snapshot()
    effective_gz_bias = (
        float(calibration_gz_bias)
        if calibration_gz_bias is not None
        else calibration.move_gz_bias(profile)
    )
    if effective_gz_bias != calibration.gz_bias or motor_distance_override is not None:
        calibration = replace(
            calibration,
            gz_bias=effective_gz_bias,
            source="calibration_override",
        )

    if (
        calibration.uses_balanced_timed_v2
        and distance_m < float(calibration.minimum_move_distance_m or 0.0)
    ):
        return True, (
            "move_skipped "
            f"distance_m={distance_m:.3f} "
            f"minimum_distance_m={calibration.minimum_move_distance_m:.3f} "
            f"{calibration.detail()}"
        )

    ok, m, detail = _motor_begin()
    if not ok:
        return False, detail

    phase = "initialization"
    drive_start = None
    completed = False
    imu = None
    try:
        if calibration.uses_balanced_timed_v2:
            right_cruise_speed, left_cruise_speed = calibration.move_speeds(profile)
            motor_distance_m = (
                distance_m
                if motor_distance_override is None
                else max(0.0, float(motor_distance_override))
            )
            cruise_time = motor_distance_m * calibration.move_seconds_per_meter(profile)
            kick_time_sec = 0.0
            heading_hold_kp = float(calibration.heading_hold_kp or 0.0)
            heading_hold_deadband_deg = float(
                calibration.heading_hold_deadband_deg or 0.0
            )
            heading_hold_max_correction = float(
                calibration.heading_hold_max_correction or 0.0
            )
        else:
            cruise_speed = _move_cruise_speed_for_profile(profile)
            right_cruise_speed = cruise_speed
            left_cruise_speed = cruise_speed
            motor_distance_m = (
                calibration.motor_distance(distance_m)
                if motor_distance_override is None
                else max(0.0, float(motor_distance_override))
            )
            cruise_time = motor_distance_m * MOVE_SEC_PER_METER
            kick_time_sec = MOVE_KICK_TIME_SEC
            heading_hold_kp = HEADING_HOLD_KP
            heading_hold_deadband_deg = HEADING_HOLD_DEADBAND_DEG
            heading_hold_max_correction = HEADING_HOLD_MAX_CORRECTION
    
        yaw_deg = 0.0
        max_abs_yaw_deg = 0.0
    
        _safe_stop(m)
        _sleep_checked(0.2)

        ok_i, imu, detail_i = _imu_begin() if forward else (False, None, "")
        if forward and HEADING_HOLD_ENABLED and not ok_i and HEADING_HOLD_REQUIRE_IMU:
            _safe_stop(m)
            io.stats()["gyro_integration_valid"] = False
            return False, f"IMU_HEADING_HOLD_FAIL {detail_i}"

        guard = None
        if forward and profile == MOVE_PROFILE_DEFAULT:
            guard = dict(requested_m=distance_m, elapsed_s=0., peak_deg=0.,
                         saturated_s=0., aborted=False)
            io.stats()["forward_yaw"] = guard
        sampler = io.Yaw(imu, calibration.gz_bias) if ok_i else None
        phase = 'forward_kick' if forward else 'backward_kick'

        def apply_forward_heading_hold(
            right_base_speed: int,
            left_base_speed: int,
            step: float,
        ):
            nonlocal yaw_deg, max_abs_yaw_deg, drive_start

            if not (forward and HEADING_HOLD_ENABLED and ok_i):
                if drive_start is None:
                    drive_start = time.monotonic()
                m.motor_movement([m.M1], m.CCW, right_base_speed)
                m.motor_movement([m.M2], m.CW,  left_base_speed)
                return

            delta, _ = sampler.sample(phase, retry_allowed=step > .005)
            yaw_deg += delta
            max_abs_yaw_deg = max(max_abs_yaw_deg, abs(yaw_deg))

            err = yaw_deg
            if abs(err) < heading_hold_deadband_deg:
                corr = 0.0
            else:
                corr = heading_hold_kp * err
                corr = max(
                    -heading_hold_max_correction,
                    min(heading_hold_max_correction, corr),
                )

            if guard is not None:
                elapsed_drive = 0. if drive_start is None else time.monotonic() - drive_start
                _observe_forward_yaw(guard, yaw_deg, elapsed_drive,
                                     0 < heading_hold_max_correction <= abs(corr))

            # Positive yaw = robot turned right.
            # Correct by turning left: right wheel faster, left wheel slower.
            right_speed = _clamp_speed(right_base_speed + corr)
            left_speed  = _clamp_speed(left_base_speed - corr)

            if drive_start is None:
                drive_start = time.monotonic()
            m.motor_movement([m.M1], m.CCW, right_speed)
            m.motor_movement([m.M2], m.CW,  left_speed)

        # -------------------------------------------------
        # Kick phase
        # -------------------------------------------------
        if not forward:
            drive_start = time.monotonic()
        if forward:
            elapsed = 0.0

            while elapsed < kick_time_sec:
                step = min(MOVE_DT_SEC, kick_time_sec - elapsed)

                apply_forward_heading_hold(
                    calibration.forward_kick_right_speed,
                    calibration.forward_kick_left_speed,
                    step,
                )

                time.sleep(max(0., step - (sampler.overhead if sampler else 0.)))
                elapsed += step

        else:
            if kick_time_sec > 0.0:
                m.motor_movement([m.M1], m.CW,  MOVE_KICK_SPEED)
                m.motor_movement([m.M2], m.CCW, MOVE_KICK_SPEED)
                _sleep_checked(kick_time_sec)

        # -------------------------------------------------
        # Cruise phase
        # -------------------------------------------------
        phase = 'forward_cruise' if forward else 'backward_cruise'
        if forward:
            elapsed = 0.0

            while elapsed < cruise_time:
                step = min(MOVE_DT_SEC, cruise_time - elapsed)

                apply_forward_heading_hold(
                    right_cruise_speed,
                    left_cruise_speed,
                    step,
                )

                time.sleep(max(0., step - (sampler.overhead if sampler else 0.)))
                elapsed += step

        else:
            m.motor_movement([m.M1], m.CW,  right_cruise_speed)
            m.motor_movement([m.M2], m.CCW, left_cruise_speed)
            _sleep_checked(cruise_time)

        completed = True
        direction = "forward" if forward else "backward"
        return True, (
            f"{direction}_done "
            f"distance_m={distance_m:.3f} "
            f"motor_distance_m={motor_distance_m:.3f} "
            f"kick_time={kick_time_sec:.3f} "
            f"forward_kick_right_speed={calibration.forward_kick_right_speed} "
            f"forward_kick_left_speed={calibration.forward_kick_left_speed} "
            f"cruise_time={cruise_time:.3f} "
            f"move_profile={profile} "
            f"move_gz_bias={calibration.gz_bias:.9f} "
            f"cruise_speed={right_cruise_speed} "
            f"right_cruise_speed={right_cruise_speed} "
            f"left_cruise_speed={left_cruise_speed} "
            f"heading_hold_enabled={HEADING_HOLD_ENABLED} "
            f"final_yaw_deg={yaw_deg:.3f} "
            f"max_abs_yaw_deg={max_abs_yaw_deg:.3f} "
            f"{calibration.detail()}"
        )

    except ForwardYawExceeded:
        return False, f"FORWARD_YAW_EXCEEDED signed_deg={yaw_deg:.3f}"
    except Exception as e:
        return False, "MOVE_EXEC_FAIL " + _drive_error(e, phase)

    finally:
        # Calibration is interactive, so Ctrl+C or another Python-level exit
        # must not leave forward or backward motor drive active.
        try:
            _stop_and_close(m, imu)
            stop = io.stats()['motor_stops'][-1]
            evidence = io.stats().get("forward_yaw", {})
            evidence.pop("_saturated", None)
            if (completed or evidence.get("aborted")) and stop['elapsed_ms'] > 60:
                completed = False
                io.fault("motor_stop_delayed")
                raise DelayedStop("MOTOR_STOP_DELAYED: position uncertain")
        finally:
            ended = time.monotonic()
            if drive_start is not None:
                elapsed_sec = max(0.0, ended - drive_start)
                duration = kick_time_sec + cruise_time
                fraction = 1.0 if completed else min(1.0, elapsed_sec / max(duration, 1e-6))
                workload.record(
                    forward_m=distance_m * fraction if forward else 0,
                    backward_m=0 if forward else distance_m * fraction,
                    move_count=1, move_motor_sec=elapsed_sec,
                    move_failure_count=int(not completed or _MOTOR_STOP_FAILURE_LATCHED),
                    bump_in2out_count=int(profile == MOVE_PROFILE_BUMP_CROSSING_UP),
                    bump_out2in_count=int(profile == MOVE_PROFILE_BUMP_CROSSING_DOWN),
                )


@io.command_scope
def _run_turn_measured(
    left: bool,
    angle_deg: float,
    *,
    calibration: Optional[MobilityCalibrationSnapshot] = None,
    attempt: int = 1,
    leg_index: int = 1,
) -> _TurnExecution:
    requested = -abs(angle_deg) if left else abs(angle_deg)
    with io.turn_leg(requested, attempt, leg_index) as leg:
        result = _turn_impl(left, angle_deg, calibration, leg)
        if result.ok:
            leg["outcome"] = "completed"
        return result


def _turn_impl(left, angle_deg, calibration, leg) -> _TurnExecution:
    if angle_deg < MIN_TURN_ANGLE_DEG or angle_deg > MAX_TURN_ANGLE_DEG:
        return _TurnExecution(False, f"BAD_COMMAND_ARGS angle_deg={angle_deg}", 0.0)

    calibration = calibration or _production_calibration_snapshot()
    if calibration.uses_balanced_timed_v2:
        assert calibration.turn_speed is not None
        turn_kick_speed = calibration.turn_speed
        turn_cruise_speed = calibration.turn_speed
        turn_kick_time_sec = 0.0
    else:
        turn_kick_speed = TURN_KICK_SPEED
        turn_cruise_speed = TURN_CRUISE_SPEED
        turn_kick_time_sec = TURN_KICK_TIME_SEC

    ok_m, m, detail_m = _motor_begin()
    if not ok_m:
        return _TurnExecution(False, detail_m, 0.0)

    phase = "initialization"
    drive_start = None
    completed = False
    imu = None
    yaw_deg = 0.0
    try:
        ok_i, imu, detail_i = _imu_begin()
        if not ok_i:
            io.stats()["gyro_integration_valid"] = False
            _safe_stop(m)
            return _TurnExecution(False, detail_i, 0.0)
    
        target_yaw = -abs(angle_deg) if left else abs(angle_deg)
        yaw_deg = 0.0
    
        _safe_stop(m)
        _sleep_checked(0.2)

        # zero angle and timer BEFORE moving
        yaw_deg = 0.0
        turn_started_at = time.monotonic()
        sampler = io.Yaw(imu, calibration.gz_bias, turning=True)
        progress_history: Deque[Tuple[float, float]] = deque(
            [(turn_started_at, 0.0)]
        )

        # The low-level left flag is opposite to the public physical direction:
        # left=False is physical left/CCW; left=True is physical right/CW.
        stop_margin_deg = (
            calibration.turn_cw_stop_margin_deg
            if left
            else calibration.turn_ccw_stop_margin_deg
        )

        def target_reached() -> bool:
            if left:
                return yaw_deg <= (target_yaw + stop_margin_deg)
            return yaw_deg >= (target_yaw - stop_margin_deg)

        def check_stall(t_now: float) -> Tuple[bool, float, float]:
            directed_progress = -yaw_deg if target_yaw < 0.0 else yaw_deg
            progress_history.append((t_now, directed_progress))
            cutoff = t_now - TURN_PROGRESS_WINDOW_SEC
            # Keep the newest sample at or before the rolling-window cutoff.
            while len(progress_history) >= 2 and progress_history[1][0] <= cutoff:
                progress_history.popleft()
            oldest_time, oldest_progress = progress_history[0]
            window_sec = t_now - oldest_time
            window_progress = directed_progress - oldest_progress
            return (
                window_sec >= TURN_PROGRESS_WINDOW_SEC
                and window_progress < TURN_MIN_PROGRESS_DEG,
                window_progress,
                window_sec,
            )

        def fail_detail(
            code: str,
            phase: str,
            elapsed_sec: float,
            window_progress: Optional[float] = None,
            window_sec: Optional[float] = None,
        ) -> str:
            leg["outcome"] = code.lower()
            detail = (
                f"{code} phase={phase} "
                f"angle_deg={angle_deg:.3f} "
                f"target_yaw_deg={target_yaw:.3f} "
                f"measured_yaw_deg={yaw_deg:.3f} "
                f"elapsed_sec={elapsed_sec:.3f} "
                f"timeout_sec={TURN_TIMEOUT_SEC:.3f}"
            )
            if window_progress is not None and window_sec is not None:
                detail += (
                    f" progress_window_deg={window_progress:.3f} "
                    f"progress_window_sec={window_sec:.3f} "
                    f"minimum_progress_deg={TURN_MIN_PROGRESS_DEG:.3f}"
                )
            return f"{detail} {calibration.detail()}"

        # Legacy drivetrains retain their stronger fixed kick.  The balanced
        # timed drivetrain starts directly at its calibrated turn speed.
        drive_start = time.monotonic()
        phase = 'turn_kick'
        if turn_kick_time_sec > 0.0:
            if left:
                m.motor_movement([m.M1], m.CCW, turn_kick_speed)
                m.motor_movement([m.M2], m.CCW, turn_kick_speed)
            else:
                m.motor_movement([m.M1], m.CW, turn_kick_speed)
                m.motor_movement([m.M2], m.CW, turn_kick_speed)

            t_kick_start = turn_started_at
            while True:
                delta, t_now = sampler.sample(
                    phase, abs(target_yaw - yaw_deg) - stop_margin_deg,
                    turn_started_at + TURN_TIMEOUT_SEC)
                yaw_deg += delta
                elapsed_sec = t_now - turn_started_at
                if target_reached():
                    completed = True
                    direction = "turn_left" if left else "turn_right"
                    return _TurnExecution(
                        True,
                        (
                            f"{direction}_done angle_deg={angle_deg:.3f} "
                            f"measured_yaw_deg={yaw_deg:.3f} "
                            f"{calibration.detail()}"
                        ),
                        yaw_deg,
                    )
                if elapsed_sec >= TURN_TIMEOUT_SEC:
                    return _TurnExecution(
                        False,
                        fail_detail("TURN_TIMEOUT", "kick", elapsed_sec),
                        yaw_deg, recoverable=True,
                    )
                is_stalled, window_progress, window_sec = check_stall(t_now)
                if is_stalled:
                    return _TurnExecution(
                        False,
                        fail_detail(
                            "TURN_STALL",
                            "kick",
                            elapsed_sec,
                            window_progress,
                            window_sec,
                        ),
                        yaw_deg, recoverable=True,
                    )

                if (t_now - t_kick_start) >= turn_kick_time_sec:
                    break

                time.sleep(TURN_DT)

        phase = 'turn_cruise'
        if left:
            m.motor_movement([m.M1], m.CCW, turn_cruise_speed)
            m.motor_movement([m.M2], m.CCW, turn_cruise_speed)
        else:
            m.motor_movement([m.M1], m.CW, turn_cruise_speed)
            m.motor_movement([m.M2], m.CW, turn_cruise_speed)

        while True:
            delta, t_now = sampler.sample(
                phase, abs(target_yaw - yaw_deg) - stop_margin_deg,
                turn_started_at + TURN_TIMEOUT_SEC)
            yaw_deg += delta
            elapsed_sec = t_now - turn_started_at
            # Completion takes precedence over timeout or stall at a boundary.
            if target_reached():
                break
            if elapsed_sec >= TURN_TIMEOUT_SEC:
                return _TurnExecution(
                    False,
                    fail_detail("TURN_TIMEOUT", "cruise", elapsed_sec),
                    yaw_deg, recoverable=True,
                )
            is_stalled, window_progress, window_sec = check_stall(t_now)
            if is_stalled:
                return _TurnExecution(
                    False,
                    fail_detail(
                        "TURN_STALL",
                        "cruise",
                        elapsed_sec,
                        window_progress,
                        window_sec,
                    ),
                    yaw_deg, recoverable=True,
                )

            time.sleep(TURN_DT)

        completed = True
        direction = "turn_left" if left else "turn_right"
        return _TurnExecution(
            True,
            (
                f"{direction}_done angle_deg={angle_deg:.3f} "
                f"measured_yaw_deg={yaw_deg:.3f} "
                f"{calibration.detail()}"
            ),
            yaw_deg,
        )

    except Exception as e:
        return _TurnExecution(False, "TURN_EXEC_FAIL " + _drive_error(e, phase), yaw_deg)

    finally:
        # Every exit path—including timeout, sensor exception, or normal
        # completion—must remove motor drive before returning to the agent.
        try:
            _stop_and_close(m, imu)
            stop = io.stats()['motor_stops'][-1]
            if completed and stop['elapsed_ms'] > 30:
                completed = False
                io.stats()['gyro_integration_valid'] = False
                io.fault("motor_stop_delayed")
                raise DelayedStop("MOTOR_STOP_DELAYED: angle uncertain")
        finally:
            ended = time.monotonic()
            if drive_start is not None:
                leg["measured_deg"] = yaw_deg
                # The primitive left flag is inverted relative to physical CCW.
                workload.record(turn_count=1, turn_motor_sec=max(0.0, ended - drive_start),
                                cw_deg=abs(yaw_deg) if left else 0,
                                ccw_deg=0 if left else abs(yaw_deg),
                                turn_failure_count=int(not completed or _MOTOR_STOP_FAILURE_LATCHED))


def _run_turn(
    left: bool,
    angle_deg: float,
    *,
    calibration: Optional[MobilityCalibrationSnapshot] = None,
) -> Tuple[bool, str]:
    """Backward-compatible two-value wrapper around the measured primitive."""
    result = _run_turn_measured(
        left=left,
        angle_deg=angle_deg,
        calibration=calibration,
    )
    return result.ok, result.detail


def move_forward(distance_m: float, move_profile: str | None = None) -> Tuple[bool, str]:
    try:
        return _run_move(forward=True, distance_m=distance_m, move_profile=move_profile)
    except DelayedStop as exc:
        return False, f"MOVE_EXEC_FAIL {exc}"


def move_backward(distance_m: float, move_profile: str | None = None) -> Tuple[bool, str]:
    try:
        return _run_move(forward=False, distance_m=distance_m, move_profile=move_profile)
    except DelayedStop as exc:
        return False, f"MOVE_EXEC_FAIL {exc}"


def turn_left(
    angle_deg: float,
    *,
    calibration: Optional[MobilityCalibrationSnapshot] = None,
) -> Tuple[bool, str]:
    """Physical left / CCW turn.

    The low-level _run_turn(left=...) primitive is opposite to the public
    physical direction on this robot wiring, so use left=False here.

    This preserves the NMS/world convention:
        positive signed command angle => physical left / CCW.
    """
    ok, detail = _run_turn(
        left=False,
        angle_deg=angle_deg,
        calibration=calibration,
    )
    return ok, f"physical_turn_left_ccw {detail}"


def turn_right(
    angle_deg: float,
    *,
    calibration: Optional[MobilityCalibrationSnapshot] = None,
) -> Tuple[bool, str]:
    """Physical right / CW turn.

    The low-level _run_turn(left=...) primitive is opposite to the public
    physical direction on this robot wiring, so use left=True here.

    This preserves the NMS/world convention:
        negative signed command angle => physical right / CW.
    """
    ok, detail = _run_turn(
        left=True,
        angle_deg=angle_deg,
        calibration=calibration,
    )
    return ok, f"physical_turn_right_cw {detail}"


def _signed_turn_plan(angle_deg: float) -> Tuple[float, ...]:
    """Return the physical signed legs for one requested logical angle."""
    requested_abs = abs(angle_deg)
    if requested_abs < MIN_TURN_ANGLE_DEG:
        return ()
    if requested_abs >= SMALL_TURN_COMPOSITE_THRESHOLD_DEG:
        return (angle_deg,)

    second_leg_abs = SMALL_TURN_COMPOSITE_ANCHOR_DEG - requested_abs
    if second_leg_abs < MIN_TURN_ANGLE_DEG:
        raise ValueError(
            "COMPOSITE_TURN_CONFIG_FAIL "
            f"angle_deg={angle_deg:.3f} "
            f"anchor_deg={SMALL_TURN_COMPOSITE_ANCHOR_DEG:.3f} "
            f"second_leg_deg={second_leg_abs:.3f}"
        )
    if angle_deg > 0.0:
        return (SMALL_TURN_COMPOSITE_ANCHOR_DEG, -second_leg_abs)
    return (-SMALL_TURN_COMPOSITE_ANCHOR_DEG, second_leg_abs)


def _execute_signed_leg(
    signed_angle_deg: float,
    *,
    attempt: int = 1,
    leg_index: int = 1,
    calibration: MobilityCalibrationSnapshot,
) -> _TurnExecution:
    """Execute one physical leg while retaining partial measured yaw."""
    if signed_angle_deg > 0.0:
        result = _run_turn_measured(
            left=False,
            angle_deg=abs(signed_angle_deg),
            attempt=attempt, leg_index=leg_index,
            calibration=calibration,
        )
        prefix = "physical_turn_left_ccw"
    else:
        result = _run_turn_measured(
            left=True,
            angle_deg=abs(signed_angle_deg),
            attempt=attempt, leg_index=leg_index,
            calibration=calibration,
        )
        prefix = "physical_turn_right_cw"
    return _TurnExecution(
        result.ok,
        f"{prefix} {result.detail}",
        result.measured_yaw_deg,
        result.recoverable,
    )


def _execute_plan_without_retry(
    legs: Tuple[float, ...],
    *,
    calibration: MobilityCalibrationSnapshot,
) -> _TurnPlanExecution:
    """Execute attempt 2 once, with no nested recovery for any leg."""
    measured_total = 0.0
    details = []
    for leg_index, leg_angle in enumerate(legs, start=1):
        result = _execute_signed_leg(leg_angle, calibration=calibration,
                                     attempt=2, leg_index=leg_index)
        measured_total += result.measured_yaw_deg
        details.append(
            f"leg{leg_index}_requested_deg={leg_angle:.3f} "
            f"leg{leg_index}_measured_deg={result.measured_yaw_deg:.3f} "
            f"leg{leg_index}_detail=({result.detail})"
        )
        if not result.ok:
            return _TurnPlanExecution(
                False,
                f"ATTEMPT2_RESIDUAL_LEG{leg_index}_FAIL " + " ".join(details),
                measured_total,
            )
        if leg_index < len(legs):
            _sleep_checked(SMALL_TURN_BETWEEN_LEGS_SEC)
    return _TurnPlanExecution(
        True,
        "ATTEMPT2_RESIDUAL_DONE " + " ".join(details),
        measured_total,
    )


@io.command_scope
def _run_signed_turn_with_recovery(angle_deg: float) -> Tuple[bool, str]:
    """Reach one final orientation with at most one residual-yaw recovery.

    Only measured stall/timeout failures permit recovery. The remaining
    original legs are abandoned, and attempt 2 is replanned directly to the
    original logical target.  Attempt 2 may be composite but is never retried.
    """
    calibration = _production_calibration_snapshot()
    original_legs = _signed_turn_plan(angle_deg)
    measured_total = 0.0
    attempt1_details = []

    for leg_index, leg_angle in enumerate(original_legs, start=1):
        result = _execute_signed_leg(leg_angle, calibration=calibration,
                                     attempt=1, leg_index=leg_index)
        measured_total += result.measured_yaw_deg
        attempt1_details.append(
            f"attempt1_leg{leg_index}_requested_deg={leg_angle:.3f} "
            f"attempt1_leg{leg_index}_measured_deg={result.measured_yaw_deg:.3f} "
            f"attempt1_leg{leg_index}_detail=({result.detail})"
        )

        if result.ok:
            if leg_index < len(original_legs):
                _sleep_checked(SMALL_TURN_BETWEEN_LEGS_SEC)
            continue

        # Only a measured mechanical shortfall may enter residual recovery.
        if (not result.recoverable or not motor_stop_confirmed()
                or not io.stats()['gyro_integration_valid']
                or io.stats()['motor_stops'][-1]['attempts'] != 1):
            return False, "TURN_EXEC_FAIL " + " ".join(attempt1_details)
        residual_angle = angle_deg - measured_total
        if abs(residual_angle) < MIN_TURN_ANGLE_DEG:
            _sleep_checked(SMALL_TURN_FINAL_SETTLE_SEC)
            return True, (
                "signed_turn_recovered_within_tolerance "
                f"requested_angle_deg={angle_deg:.3f} "
                f"attempt1_measured_total_deg={measured_total:.3f} "
                f"residual_angle_deg={residual_angle:.3f} "
                + " ".join(attempt1_details)
            )

        try:
            recovery_legs = _signed_turn_plan(residual_angle)
        except ValueError as exc:
            return False, (
                "SIGNED_TURN_RECOVERY_PLAN_FAIL "
                f"requested_angle_deg={angle_deg:.3f} "
                f"attempt1_measured_total_deg={measured_total:.3f} "
                f"residual_angle_deg={residual_angle:.3f} detail={exc} "
                + " ".join(attempt1_details)
            )

        _sleep_checked(SMALL_TURN_BETWEEN_LEGS_SEC)
        recovery = _execute_plan_without_retry(
            recovery_legs,
            calibration=calibration,
        )
        final_measured_total = measured_total + recovery.measured_yaw_deg
        final_residual = angle_deg - final_measured_total
        if not recovery.ok:
            return False, (
                "SIGNED_TURN_ATTEMPT2_FAIL "
                f"requested_angle_deg={angle_deg:.3f} "
                f"attempt1_measured_total_deg={measured_total:.3f} "
                f"attempt2_requested_residual_deg={residual_angle:.3f} "
                f"attempt2_measured_deg={recovery.measured_yaw_deg:.3f} "
                f"final_measured_total_deg={final_measured_total:.3f} "
                f"final_residual_deg={final_residual:.3f} "
                + " ".join(attempt1_details)
                + f" attempt2_detail=({recovery.detail})"
            )

        _sleep_checked(SMALL_TURN_FINAL_SETTLE_SEC)
        return True, (
            "signed_turn_attempt2_recovered "
            f"requested_angle_deg={angle_deg:.3f} "
            f"attempt1_measured_total_deg={measured_total:.3f} "
            f"attempt2_requested_residual_deg={residual_angle:.3f} "
            f"attempt2_measured_deg={recovery.measured_yaw_deg:.3f} "
            f"final_measured_total_deg={final_measured_total:.3f} "
            f"final_residual_deg={final_residual:.3f} "
            + " ".join(attempt1_details)
            + f" attempt2_detail=({recovery.detail})"
        )

    _sleep_checked(SMALL_TURN_FINAL_SETTLE_SEC)
    plan_kind = "composite" if len(original_legs) > 1 else "direct"
    return True, (
        "signed_turn_attempt1_done "
        f"plan_kind={plan_kind} requested_angle_deg={angle_deg:.3f} "
        f"measured_total_deg={measured_total:.3f} "
        + " ".join(attempt1_details)
    )


def turn_signed(angle_deg: float) -> Tuple[bool, str]:
    """Turn using the NMS/world signed-angle convention.

    Public command convention:
        +angle_deg  => physical left / CCW turn
        -angle_deg  => physical right / CW turn

    Keep GZ_BIAS unchanged. The gyro bias is a stationary sensor offset; the
    sign difference is only the command convention.

    Robot command dispatchers for mobility.turn should call this function
    instead of manually mapping positive angles to turn_right().
    """
    try:
        angle = float(angle_deg)
    except Exception:
        return False, f"BAD_COMMAND_ARGS angle_deg={angle_deg}"

    if abs(angle) < MIN_TURN_ANGLE_DEG:
        return True, f"turn_skipped angle_deg={angle:.3f} below MIN_TURN_ANGLE_DEG={MIN_TURN_ANGLE_DEG:.3f}"

    if abs(angle) > MAX_TURN_ANGLE_DEG:
        return False, f"BAD_COMMAND_ARGS angle_deg={angle}"

    try:
        return _run_signed_turn_with_recovery(angle)
    except Exception as exc:
        return False, f"TURN_EXEC_FAIL {type(exc).__name__}: {exc}"


# Backward-compatible alias for command dispatch code that prefers a more
# explicit verb.
def turn_by_signed_angle(angle_deg: float) -> Tuple[bool, str]:
    return turn_signed(angle_deg)
