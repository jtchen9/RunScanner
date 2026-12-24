"""Heartbeat during a sequential command batch; never fetches/executes commands."""
from contextlib import contextmanager
import threading
import time

from shared.control_http import request
from robot.status_report import observe_status
from shared.timing import Slots, STATUS_PERIOD_SEC
from tools import mechanical_workload as workload


def send_heartbeat(base, scanner, slot):
    status = observe_status(scanner, slot, "heartbeat")
    status["mechanical_workload"] = workload.pending(scanner)
    status["status_timing"]["send_attempt_epoch"] = time.time()
    with request('POST', f'{base}/cmd/heartbeat/{scanner}',
                 json={'status_report': status}, timeout=(3, 3)) as response:
        response.raise_for_status()
        payload = response.json()
        workload.acknowledge(payload.get("workload_ack"))
        if payload.get('protocol') != 'native-control-v1':
            raise RuntimeError('NMS heartbeat protocol missing; install NMS control patch first')


class BusyHeartbeat:
    def __init__(self, log, interval=STATUS_PERIOD_SEC, sender=None):
        self.log, self.interval, self.sender = log, interval, sender
        self.condition = threading.Condition()
        self.slots = Slots(interval)
        self.sending = False
        self.target = None
        self.stopped = False
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.run, name='busy-heartbeat', daemon=True)
        self.thread.start()
        return self

    def stop(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()
        if self.thread:
            self.thread.join(timeout=2)

    @contextmanager
    def during(self, base, scanner):
        with self.condition:
            self.target = (base, scanner)
            self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self.target = None
                self.condition.notify_all()

    def wait_for_poll(self, urgent=False):
        with self.condition:
            while True:
                if self.sending:
                    if urgent:
                        return None
                    self.condition.wait()
                    continue
                slot, delay = self.slots.claim()
                if slot or urgent:
                    return slot
                self.condition.wait(delay)

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopped or self.target is not None)
                if self.stopped:
                    return
                slot, delay = self.slots.claim()
                if not slot:
                    self.condition.wait(delay)
                    continue
                target = self.target
                self.sending = True
            try:
                if self.sender is None:
                    send_heartbeat(*target, slot)
                else:
                    self.sender(*target)
            except Exception as exc:
                self.log(f'CONTROL_HEARTBEAT failed: {type(exc).__name__}: {exc}')
            finally:
                with self.condition:
                    self.sending = False
                    self.condition.notify_all()
