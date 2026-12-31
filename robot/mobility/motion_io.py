"""Per-command diagnostics and bounded Z-axis sampling for synchronous motion."""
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
        self.previous = time.monotonic() if turning else None
        self.limit = .030 if turning else .060
        self.overhead = 0.

    def sample(self, phase, remaining=None, deadline=None, retry_allowed=True):
        data = stats()
        start = time.monotonic()
        self.overhead = 0.
        attempt = start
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
                raise RuntimeError("Invalid or late gyro sample")
            rate = int.from_bytes(bytes(raw), 'big', signed=True) / 131.0 - self.bias
            self.previous = stamp
            if retry:
                self.overhead = attempt - start
                data['gyro_recovered_count'] += 1
            return rate * dt, end
        except Exception as exc:
            self.imu._bank = -1
            data.update(gyro_integration_valid=False, gyro_failure_phase=phase)
            raise RuntimeError(f"GYRO_INVALID phase={phase} {exc}") from exc
        finally:
            data['gyro_max_read_ms'] = max(data['gyro_max_read_ms'],
                                            (time.monotonic() - start) * 1000)
