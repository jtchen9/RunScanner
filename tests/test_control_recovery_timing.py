"""Regression for Echo: HTTP waits must not delay known-disconnected recovery."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import config
import robot.network.wifi_recovery as policy
from robot.network.control_recovery import RecoveryWorker


class RecoveryTimingTests(unittest.TestCase):
    def test_nonconnected_states_never_wait_for_http(self):
        for state in ('disconnected', 'activating', 'no-ipv4', 'unknown'):
            with self.subTest(state=state):
                recovery=Mock(iface='wlan0')
                recovery.select_interface.return_value=True
                probe=Mock(side_effect=AssertionError('HTTP must not run'))
                worker=RecoveryWorker(Mock(),probe=probe,state_reader=lambda **kw:state)
                worker.check_once(recovery)
                probe.assert_not_called()
                recovery.failed.assert_called_once()
                recovery.nms_ok.assert_not_called()

    def test_connected_state_still_requires_bound_nms_health(self):
        recovery=Mock(iface='wlan0')
        recovery.select_interface.return_value=True
        probe=Mock(side_effect=[False,True])
        worker=RecoveryWorker(Mock(),probe=probe,state_reader=lambda **kw:'connected')
        worker.check_once(recovery)
        recovery.failed.assert_called_once()
        recovery.nms_ok.assert_not_called()
        worker.check_once(recovery)
        recovery.nms_ok.assert_called_once()

    def test_disconnected_recovery_requests_activation_at_existing_five_second_gate(self):
        now=[0.0]
        uuid='12345678-1234-1234-1234-123456789abc'
        bssid='AA:BB:CC:DD:EE:01'
        rows=[('',bssid,'80','WPA2','Demo')]
        with patch.object(policy,'get_control_iface',return_value='wlan0'), \
             patch.object(policy,'wifi_state',return_value='disconnected'), \
             patch.object(policy,'control_selection',return_value={'driver':'brcmfmac','interface':'wlan0'}), \
             patch.object(policy,'visible',return_value=rows), \
             patch.object(policy.os.path,'exists',return_value=False), \
             patch.object(policy,'run',return_value=(0,'')) as run:
            recovery=policy.NetworkRecovery(Mock(),clock=lambda:now[0])
            recovery.context=(uuid,'WPA2','Demo')
            recovery.cached=rows
            probe=Mock(side_effect=AssertionError('must not wait on HTTP'))
            worker=RecoveryWorker(Mock(),probe=probe,state_reader=lambda **kw:'disconnected')
            worker.check_once(recovery)
            run.assert_not_called()
            now[0]=5.0
            worker.check_once(recovery)
            activations=[c.args[0] for c in run.call_args_list if uuid in c.args[0]]
            self.assertEqual(activations,[['/usr/bin/sudo','-n',
                '/usr/local/libexec/scanner-wifi-activate','--native',uuid]])
            probe.assert_not_called()

    def test_unmanaged_interface_stays_unmanaged(self):
        with patch.object(policy,'get_control_iface',return_value='wlan0'), \
             patch.object(policy,'wifi_state',return_value='unknown'), \
             patch.object(policy.os.path,'exists',return_value=False), \
             patch.object(policy,'run') as run:
            now=[0]
            recovery=policy.NetworkRecovery(Mock(),clock=lambda:now[0])
            worker=RecoveryWorker(Mock(),probe=Mock(),state_reader=lambda **kw:'unknown')
            worker.check_once(recovery)
            now[0]=30
            worker.check_once(recovery)
            run.assert_not_called()
            worker.probe.assert_not_called()


class DiscoveryTimingTests(unittest.TestCase):
    def test_health_url_normalizes_trailing_slash(self):
        with patch('shared.control_http.shared_request') as request:
            request.return_value.__enter__.return_value.status_code=200
            self.assertTrue(config._probe_nms(config.FIXED_NMS_BASE+'/'))
            request.assert_called_once_with('GET', config.FIXED_NMS_BASE+'/health',
                                            timeout=config.NMS_TIMEOUT_SEC)

    def test_failed_cached_fixed_address_is_probed_once(self):
        with tempfile.TemporaryDirectory() as temp:
            cache=Path(temp)/'nms_base.txt'
            for suffix in ('','/'):
                cache.write_text(config.FIXED_NMS_BASE+suffix)
                with patch.object(config,'NMS_CACHE_FILE',cache), \
                     patch.object(config,'_probe_nms',return_value=False) as probe:
                    self.assertIsNone(config.discover_nms_base())
                    probe.assert_called_once_with(config.FIXED_NMS_BASE+suffix)

    def test_distinct_fallback_and_force_discovery_still_work(self):
        with tempfile.TemporaryDirectory() as temp:
            cache=Path(temp)/'nms_base.txt';cache.write_text('http://192.0.2.1:8000')
            with patch.object(config,'NMS_CACHE_FILE',cache), \
                 patch.object(config,'_probe_nms',side_effect=[False,True]) as probe:
                self.assertEqual(config.discover_nms_base(),config.FIXED_NMS_BASE)
                self.assertEqual(probe.call_count,2)
                self.assertEqual(cache.read_text(),config.FIXED_NMS_BASE)
            with patch.object(config,'NMS_CACHE_FILE',cache), \
                 patch.object(config,'_probe_nms',return_value=True) as probe:
                self.assertEqual(config.discover_nms_base(force=True),config.FIXED_NMS_BASE)
                probe.assert_called_once_with(config.FIXED_NMS_BASE)


if __name__=='__main__':unittest.main()
