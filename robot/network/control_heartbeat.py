"""Heartbeat during a sequential command batch; never fetches/executes commands."""
from contextlib import contextmanager
import threading
import time

from shared.control_http import request
from robot.status_report import build_status_report
from tools import mechanical_workload as workload


def send_heartbeat(base, scanner):
    status = build_status_report()
    status["mechanical_workload"] = workload.pending(scanner)
    with request('POST', f'{base}/cmd/heartbeat/{scanner}',
                 json={'status_report': status}, timeout=(3, 3)) as response:
        response.raise_for_status()
        payload = response.json()
        workload.acknowledge(payload.get("workload_ack"))
        if payload.get('protocol') != 'native-control-v1':
            raise RuntimeError('NMS heartbeat protocol missing; install NMS control patch first')


class BusyHeartbeat:
    def __init__(self, log, interval=10, sender=send_heartbeat):
        self.log, self.interval, self.sender = log, interval, sender
        self.condition = threading.Condition()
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

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopped or self.target is not None)
                if self.stopped:
                    return
                target = self.target
            started = time.monotonic()
            try:
                self.sender(*target)
            except Exception as exc:
                self.log(f'CONTROL_HEARTBEAT failed: {type(exc).__name__}: {exc}')
            with self.condition:
                if self.stopped:
                    return
                self.condition.wait(timeout=max(0, self.interval - (time.monotonic() - started)))
