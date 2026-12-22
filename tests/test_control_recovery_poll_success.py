"""Successful polls on another radio must not conceal control-link loss."""
import unittest
from unittest.mock import patch

import robot.network.wifi_recovery as recovery


class PollSuccessRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.logs = []
        for target, value in [('get_control_iface', 'wlan0')]:
            p = patch.object(recovery, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        driver = patch.object(recovery, 'control_selection', return_value={
            'driver': 'brcmfmac', 'interface': 'wlan0'})
        driver.start()
        self.addCleanup(driver.stop)
        self.agent = recovery.NetworkRecovery(self.logs.append, clock=lambda: self.now)
        self.agent.refresh_at = 999  # Link checks must not wait for cached context.
        for p in (patch.object(self.agent, 'restore_context'),
                  patch.object(recovery.os.path, 'exists', return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def test_repeated_successful_polls_still_recover_native_and_keep_backoff(self):
        with patch.object(recovery, 'wifi_state', return_value='disconnected') as state, \
                patch.object(recovery, 'run', return_value=(0, '')) as run:
            self.agent.nms_ok()
            self.assertEqual(self.agent.started, 0)
            run.assert_not_called()
            self.now = 10
            self.agent.nms_ok()
            run.assert_called_once_with(
                ['/usr/bin/sudo', '-n', '/usr/local/libexec/scanner-wifi-activate', '--native', 'auto'], 45)
            self.assertEqual(self.agent.started, 0)  # nmcli success is not health.
            self.now = 20
            self.agent.nms_ok()
            self.now = 30
            self.agent.nms_ok()
            self.assertEqual(run.call_count, 1)
            self.now = 40
            self.agent.nms_ok()
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(c.kwargs.get('iface') == 'wlan0' for c in state.call_args_list))

    def test_healthy_control_then_successful_poll_clears_outage_without_activation(self):
        self.agent.started = 0
        self.agent.tried['AP'] = 1
        with patch.object(recovery, 'wifi_state', return_value='connected'), \
                patch.object(recovery, 'run', return_value=(0, '')) as run, \
                patch.object(recovery, 'visible', return_value=[]):
            self.now = 10
            self.agent.nms_ok()
        self.assertIsNone(self.agent.started)
        self.assertEqual(self.agent.tried, {})
        self.assertFalse(any('/usr/bin/sudo' in c.args[0] for c in run.call_args_list))

    def test_unknown_or_unmanaged_does_not_reset_outage_or_force_activation(self):
        self.agent.started = 0
        with patch.object(recovery, 'wifi_state', return_value='unknown'), \
                patch.object(recovery, 'run') as run:
            self.now = 50
            self.agent.nms_ok()
        self.assertEqual(self.agent.started, 0)
        run.assert_not_called()

    def test_maintenance_pause_still_blocks_activation(self):
        with patch.object(recovery, 'wifi_state', return_value='disconnected'), \
                patch.object(recovery.os.path, 'exists', return_value=True), \
                patch.object(recovery, 'run') as run:
            for self.now in (0, 10, 40, 80):
                self.agent.nms_ok()
        run.assert_not_called()
        self.assertEqual(self.agent.started, 0)

    def test_dhcp_activation_grace_is_not_reset_by_successful_polls(self):
        self.agent.context = ('12345678-1234-1234-1234-123456789abc', 'WPA2', 'ssid')
        self.agent.cached = [('', 'AA:BB:CC:DD:EE:01', '80', 'WPA2', 'ssid')]
        self.agent.scan_at = 999
        with patch.object(recovery, 'wifi_state', return_value='no-ipv4'), \
                patch.object(recovery, 'visible', return_value=[]), \
                patch.object(recovery, 'run', return_value=(4, '')) as run:
            for self.now in (0, 10, 20, 30):
                self.agent.nms_ok()
            run.assert_not_called()
            self.now = 40
            self.agent.nms_ok()
            self.assertEqual(run.call_args.args[0][-1], 'activation-stalled')
            self.assertEqual(self.agent.started, 0)


if __name__ == '__main__':
    unittest.main()
