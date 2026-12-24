"""Synthetic wall and monotonic clocks; no device access."""
import unittest
from unittest.mock import patch, Mock

from shared.timing import Slots
from robot.network.control_heartbeat import BusyHeartbeat, send_heartbeat
from shared.nms import fetch_commands
from robot.status_report import observe_status


class StatusSlots(unittest.TestCase):
    def test_two_rollovers_and_busy_handoff(self):
        worker = BusyHeartbeat(Mock())
        clock = worker.slots
        self.assertIsNone(clock.claim(7, 0)[0])
        seen = []
        for boundary in range(10, 141, 10):
            with patch("shared.timing.time.time", return_value=boundary + .013), \
                 patch("shared.timing.time.monotonic", return_value=boundary - 7):
                if 40 <= boundary <= 90:
                    with worker.during("base", "echo"):
                        slot, _ = clock.claim()
                else:
                    slot = worker.wait_for_poll(urgent=True)
                seen.append(slot["scheduled_epoch"])
                self.assertIsNone(worker.wait_for_poll(urgent=True))
        self.assertEqual(seen, list(range(10, 141, 10)))

    def test_overrun_and_clock_steps(self):
        c = Slots()
        c.claim(7, 0)
        self.assertEqual(c.claim(10, 3)[0]["scheduled_epoch"], 10)
        self.assertIsNone(c.claim(37, 30)[0])
        self.assertEqual(c.claim(40, 33)[0]["skipped_slots"], 2)
        self.assertIsNone(c.claim(19, 34)[0])
        repeated = c.claim(20, 35)[0]
        self.assertIsNone(repeated["scheduled_epoch"])
        self.assertEqual(repeated["clock_state"], "repeated_window")
        self.assertIsNone(c.claim(129, 36)[0])
        self.assertEqual(c.claim(130, 37)[0]["scheduled_epoch"], 130)

    @patch("robot.status_report.build_status_report", side_effect=lambda: {"wifi_status": {}})
    def test_both_transports_stamp_actual_send(self, build):
        slot = {"scheduled_epoch": 10}
        with patch("shared.nms.control_request") as post:
            post.return_value.status_code = 200
            fetch_commands("base", "echo", 20, 10,
                           status_report=observe_status("echo", slot, "poll"))
            poll = post.call_args.kwargs["json"]["status_report"]["status_timing"]
        with patch("robot.network.control_heartbeat.request") as post, \
             patch("robot.network.control_heartbeat.workload"):
            post.return_value.__enter__.return_value.json.return_value = {
                "protocol": "native-control-v1"}
            send_heartbeat("base", "echo", {"scheduled_epoch": 20})
            busy = post.call_args.kwargs["json"]["status_report"]["status_timing"]
        self.assertNotEqual(poll["report_id"], busy["report_id"])
        for timing, source in ((poll, "poll"), (busy, "heartbeat")):
            self.assertEqual(timing["source"], source)
            stamps = [timing[k] for k in ("scheduled_epoch", "started_epoch",
                      "completed_epoch", "generated_epoch", "send_attempt_epoch")]
            self.assertEqual(stamps, sorted(stamps))
