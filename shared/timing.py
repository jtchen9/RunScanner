"""Absolute wall-clock slots. The caller serializes claims and waits relatively."""
import math
import time

STATUS_PERIOD_SEC = 10


class Slots:
    def __init__(self, period=STATUS_PERIOD_SEC, offset=0):
        if not (math.isfinite(period) and 0 <= offset < period):
            raise ValueError("require finite period and 0 <= offset < period")
        self.period, self.offset = period, offset
        self.last = None
        self.previous = None
        self.step = 0
        self.next_index = None
        self.skipped = 0

    def claim(self, wall=None, mono=None):
        """Return (timing, 0) or (None, seconds to wait). Never replay a slot."""
        wall = time.time() if wall is None else wall
        mono = time.monotonic() if mono is None else mono
        index = math.floor((wall - self.offset) / self.period)
        delta = wall - mono
        if self.previous is not None and abs(delta - self.previous) > 0.5:
            self.step += delta - self.previous
            self.next_index = None
        self.previous = delta
        if self.next_index is None:
            self.next_index = index + 1
        target = self.offset + self.next_index * self.period
        if wall < target:
            return None, min(0.5, target - wall)
        elapsed_slots = index - self.next_index + 1
        self.next_index = index + 1
        # A blocked worker skips elapsed boundaries instead of immediately
        # producing a second sample when it becomes available again.
        if wall - target >= min(1.0, self.period):
            self.skipped += elapsed_slots
            return None, 0
        repeated = self.last is not None and target <= self.last
        if not repeated:
            self.last = target
        evidence = dict(time_basis="epoch_seconds", period_sec=self.period,
                        scheduled_epoch=None if repeated else target,
                        clock_state="repeated_window" if repeated else "unknown",
                        clock_step_sec=self.step, skipped_slots=self.skipped)
        self.step = self.skipped = 0
        return evidence, 0


MINUTE_SEC = 60


def next_survey(previous=None):
    """Wait for a future minute, never launch a late catch-up after a survey."""
    clock = Slots(MINUTE_SEC)
    clock.last = previous
    while True:
        slot, delay = clock.claim()
        if slot is None:
            time.sleep(delay)
            continue
        target = slot["scheduled_epoch"]
        if target is None:  # Already measured before a backward clock step.
            continue
        if previous is not None:
            slot["skipped_slots"] = int((target - previous) // MINUTE_SEC) - 1
        return slot


if __name__ == "__main__":
    # Legacy iw loop holds the same singleton lock in the parent shell.
    import sys
    print(next_survey(int(sys.argv[1]) if sys.argv[1] else None)["scheduled_epoch"])
