"""Per-command diagnostics and bounded Z-axis sampling for synchronous motion."""
from contextlib import contextmanager
import functools
import threading
import time

_local = threading.local()


def stats():
    if not hasattr(_local, 'data'):
        _local.data = dict(gyro_retry_count=0, gyro_recovered_count=0,
                           gyro_max_read_ms=0., gyro_max_sample_gap_ms=0.,
                           gyro_integration_valid=True, motor_stops=[])
    return _local.data


@contextmanager
def turn_stage(stage):
    previous = getattr(_local, "stage", "turn")
    _local.stage = stage
    try:
        yield
    finally:
        _local.stage = previous


def fault(source, exc=None):
    """Keep the primary fault even if emergency STOP subsequently fails."""
    data = stats()
    code = getattr(exc, "errno", None)
    item = dict(source=source, errno=code)
    leg = getattr(_local, "leg", None)
    if leg is not None:
        item.update(stage=leg["stage"], attempt=leg["attempt"], leg=leg["leg"])
        leg.setdefault("outcome", source)
        leg.setdefault("errno", code)
    data.setdefault("faults", []).append(item)


@contextmanager
def turn_leg(requested, attempt, index):
    """One physical turn. Never feed diagnostics back into the controller."""
    data = stats()
    leg = dict(stage=getattr(_local, "stage", "turn"), attempt=attempt, leg=index,
               requested_deg=requested, valid_samples=0, measured_deg=None)
    data.setdefault("turn_legs", []).append(leg)
    first_stop = len(data["motor_stops"])
    _local.leg = leg
    try:
        yield leg
    finally:
        _local.leg = None
        leg.setdefault("outcome", "execution_error")
        stops = data["motor_stops"][first_stop:]
        leg["stop_start_index"] = first_stop
        leg["stop_count"] = len(stops)
        leg["stop_confirmed"] = bool(stops and stops[-1].get("ok"))
        if not leg["valid_samples"]:
            leg["measurement_status"] = "unavailable"
            leg["measured_deg"] = None
        elif (leg["outcome"] in ("completed", "turn_stall", "turn_timeout")
              and not leg.get("deadline_exceeded")
              and leg["stop_confirmed"] and stops[-1]["elapsed_ms"] <= 30
              and stops[-1]["attempts"] == 1):
            leg["measurement_status"] = "valid"
        else:
            leg["measurement_status"] = "partial"


def command_scope(fn):
    """Share one retry across all legs, including a mechanical correction."""
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        if getattr(_local, 'active', False):
            return fn(*args, **kwargs)
        _local.active = True
        if hasattr(_local, "data"):
            del _local.data
        try:
            stats()
            return fn(*args, **kwargs)
        finally:
            _local.active = False
    return wrapped


def prepare(imu):
    # Same range and register layout as the validated ICM20948 diagnostic.
    imu._bank = -1  # force selection rather than trusting the library cache
    imu.bank(2)
    if imu.read(0x01) & 6:
        raise ValueError("Expected 250 dps gyro range")
    imu.bank(0)
    if imu.read(0x00) != 0xea:
        raise ValueError("Unexpected IMU identity or register bank")


class Yaw:
    def __init__(self, imu, bias, turning=False):
        self.imu, self.bias = imu, bias
        self.leg = getattr(_local, "leg", None) if turning else None
        self.previous = time.monotonic() if turning else None
        self.limit = .030 if turning else .060
        self.overhead = 0.

    def sample(self, phase, remaining=None, deadline=None, retry_allowed=True):
        data = stats()
        start = time.monotonic()
        self.overhead = 0.
        attempt = start
        failure_source = "gyro_read"
        retry = False
        try:
            while True:
                if getattr(self.imu, '_bank', None) != 0:
                    raise ValueError("Lost gyro bank selection")
                attempt = time.monotonic()
                if retry and attempt - start >= .005:
                    raise TimeoutError("Retry window expired")
                try:
                    raw = self.imu.read_bytes(0x37, 2)
                    break
                except OSError as exc:
                    data['gyro_error_errno'] = exc.errno
                    now = time.monotonic()
                    if self.leg is not None:
                        self.leg.setdefault("read_errors", []).append(exc.errno)
                    # Reserve the whole read window at the full-scale rate.
                    if (not retry_allowed or exc.errno != 121 or data['gyro_retry_count']
                            or now - start >= .003
                            or (deadline is not None and start + .005 >= deadline)
                            or (self.previous is not None and
                                start + .005 - self.previous >= self.limit)
                            or (remaining is not None and
                                remaining <= (250 + abs(self.bias)) *
                                (start + .005 - self.previous))):
                        raise
                    data['gyro_retry_count'] += 1
                    retry = True
                    time.sleep(.002)
            end = time.monotonic()
            stamp = (attempt + end) / 2
            dt = 0. if self.previous is None else stamp - self.previous
            data['gyro_max_sample_gap_ms'] = max(data['gyro_max_sample_gap_ms'], dt * 1000)
            if (len(raw) != 2 or end - start > .005 or dt > self.limit
                    or (deadline is not None and end >= deadline)):
                if (self.leg is not None and deadline is not None and end >= deadline
                        and len(raw) == 2 and end - start <= .005 and dt <= self.limit):
                    failure_source = "turn_timeout"
                    self.leg["deadline_exceeded"] = True
                raise RuntimeError("Invalid or late gyro sample")
            rate = int.from_bytes(bytes(raw), 'big', signed=True) / 131.0 - self.bias
            self.previous = stamp
            if retry:
                self.overhead = attempt - start
                data['gyro_recovered_count'] += 1
            if self.leg is not None:
                self.leg["valid_samples"] += 1
            return rate * dt, end
        except Exception as exc:
            fault(failure_source, exc)
            self.imu._bank = -1
            data.update(gyro_integration_valid=False, gyro_failure_phase=phase)
            raise RuntimeError(f"GYRO_INVALID phase={phase} {exc}") from exc
        finally:
            data['gyro_max_read_ms'] = max(data['gyro_max_read_ms'],
                                            (time.monotonic() - start) * 1000)
