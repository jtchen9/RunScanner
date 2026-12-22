"""Bounded worker/lifecycle tests with fake recovery and HTTP, never real radios."""
import ast
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from robot.network.control_recovery import RecoveryWorker
from robot.network.control_heartbeat import BusyHeartbeat

ROOT = Path(__file__).resolve().parents[1]


class WorkerTests(unittest.TestCase):
    def test_recovery_continues_while_registration_or_command_is_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            recovery = Mock()
            recovered = threading.Event()
            recovery.failed.side_effect = lambda reason: recovered.set()
            worker = RecoveryWorker(Mock(), interval=.01, lock_path=Path(temp)/'lock',
                                    probe=lambda: False, factory=lambda log: recovery,
                                    state_reader=lambda **kw: 'connected').start()
            try:
                self.assertTrue(recovered.wait(1))
                recovery.failed.assert_called()
                recovery.nms_ok.assert_not_called()
            finally:
                worker.stop()

    def test_one_owner_and_startup_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            first_probe, second_probe = threading.Event(), threading.Event()
            first = RecoveryWorker(Mock(), interval=.01, lock_path=Path(temp)/'lock',
                                   probe=lambda: first_probe.set() or True, factory=lambda log: Mock(),
                                   state_reader=lambda **kw: 'connected').start()
            second = RecoveryWorker(Mock(), interval=.01, lock_path=Path(temp)/'lock',
                                    probe=lambda: second_probe.set() or True, factory=lambda log: Mock(),
                                    state_reader=lambda **kw: 'connected')
            try:
                self.assertTrue(first_probe.wait(1))
                second.start()
                self.assertFalse(second_probe.wait(.05))
                first.stop()
                self.assertTrue(second_probe.wait(1))
            finally:
                first.stop()
                second.stop()

    def test_long_command_has_heartbeats_and_remains_single_execution(self):
        sent, executed = [], []
        ready = threading.Event()
        def send(base, scanner):
            sent.append((base, scanner))
            if len(sent) >= 2:
                ready.set()
        heartbeat = BusyHeartbeat(Mock(), interval=.02, sender=send).start()
        try:
            with heartbeat.during('http://nms', 'robot'):
                executed.append('command')
                self.assertTrue(ready.wait(1))
            self.assertEqual(executed, ['command'])
            self.assertTrue(all(x == ('http://nms', 'robot') for x in sent))
        finally:
            heartbeat.stop()
        count = len(sent)
        time.sleep(.03)
        self.assertEqual(len(sent), count)

    def test_heartbeat_failure_does_not_replay_or_interrupt_command(self):
        log, command = Mock(), Mock()
        attempted = threading.Event()
        def fail(*args):
            attempted.set()
            raise OSError('native down')
        worker = BusyHeartbeat(log, interval=.02, sender=fail).start()
        try:
            with worker.during('http://nms', 'robot'):
                command()
                self.assertTrue(attempted.wait(1))
        finally:
            worker.stop()
        command.assert_called_once()
        log.assert_called()

    def test_startup_starts_and_reaps_recovery_and_runtime_has_no_second_owner(self):
        shell = (ROOT/'register_until_ok.sh').read_text()
        self.assertLess(shell.index('robot/network/control_recovery.py &'), shell.index('while true; do'))
        self.assertIn('trap stop_control_recovery EXIT', shell)
        self.assertIn('wait "$CONTROL_RECOVERY_PID"', shell)
        agent = (ROOT/'robot/agent.py').read_text()
        self.assertNotIn('NetworkRecovery(', agent)
        self.assertNotIn('recovery.nms_ok()', agent)
        tree = ast.parse(agent)
        run_loop = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_loop')
        scopes = [n for n in ast.walk(run_loop) if isinstance(n, ast.With)
                  and 'heartbeat.during' in ast.unparse(n.items[0].context_expr)]
        self.assertEqual(len(scopes), 1)
        self.assertIsInstance(scopes[0].body[0], ast.For)


if __name__ == '__main__':
    unittest.main()
