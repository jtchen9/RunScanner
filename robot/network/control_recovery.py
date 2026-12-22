"""One paced recovery owner, independent of registration and command execution.

The systemd RuntimeDirectory is shared by the registration worker and agent.
An advisory lock prevents overlapping owners during startup handoff/restarts.
Only the configured control device is eligible for recovery.
"""
import fcntl
from pathlib import Path
import signal
import sys
import threading

# register_until_ok.sh launches this file directly before agent.py starts.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config import get_nms_base
from robot.network.wifi_recovery import NetworkRecovery, wifi_state

LOCK = Path('/run/scanner-agent/control-recovery.lock')


class RecoveryWorker:
    def __init__(self, log, interval=5, lock_path=LOCK, probe=get_nms_base,
                 factory=NetworkRecovery, state_reader=wifi_state):
        self.log, self.interval = log, interval
        self.lock_path, self.probe, self.factory = Path(lock_path), probe, factory
        self.state_reader = state_reader
        self.last_state = None
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.run, name='control-recovery', daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def check_once(self, recovery):
        if not recovery.select_interface():
            return
        state = self.state_reader(iface=recovery.iface)
        observed = (recovery.iface, state)
        if observed != self.last_state:
            self.log(f'CONTROL_RECOVERY interface={recovery.iface} state={state}')
            self.last_state = observed
        if state != 'connected':
            # Do not spend HTTP timeout budgets on an interface already known
            # to be disconnected or awaiting an IP. The existing recovery
            # policy owns pacing, activation grace and unmanaged/pause guards.
            recovery.failed(f'control interface {recovery.iface} state={state}')
            return
        # A connected interface may still have lost its AP/backhaul path.
        # Keep the bound NMS probe for that case and retain its normal timeout.
        if self.probe():
            recovery.nms_ok()
        else:
            recovery.failed('control-bound NMS health probe failed')

    def run(self):
        # Retry lock acquisition: a registration worker may still be unwinding.
        while not self.stop_event.is_set():
            try:
                with self.lock_path.open('a') as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.stop_event.wait(self.interval)
                        continue
                    self.log('CONTROL_RECOVERY owner acquired')
                    recovery = self.factory(self.log)
                    while not self.stop_event.is_set():
                        try:
                            self.check_once(recovery)
                        except Exception as exc:
                            self.log(f'CONTROL_RECOVERY probe error: {type(exc).__name__}: {exc}')
                            recovery.failed('control health inspection failed')
                        self.stop_event.wait(self.interval)
            except Exception as exc:
                self.log(f'CONTROL_RECOVERY worker error: {type(exc).__name__}: {exc}')
                self.stop_event.wait(self.interval)


def main():
    worker = RecoveryWorker(lambda msg: print(msg, flush=True))
    # CLI runs the owner loop in the main thread so TERM also interrupts waits
    # during the registration->agent handoff. The runtime agent uses start().
    def terminate(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    worker.run()


if __name__ == '__main__':
    main()
