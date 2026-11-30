import importlib.util
import contextlib
import io
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('policy', Path(__file__).parents[1] / 'policy.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def sample(**changes):
    return dict(native='wlan1', payload='wlP1p1s0', ip='192.168.11.175',
                network='192.168.11.0/24', gateway='192.168.11.2', dns=[],
                nms='192.168.11.51', port=8000, **changes)


class PolicyTests(unittest.TestCase):
    def test_inspect_requests_json_from_iproute2(self):
        output = io.StringIO()
        def fake_run(args, **kwargs):
            text = '[{"priority":0,"table":"local"}]' if '-j' in args else '0: from all lookup local\n'
            return type('Result', (), {'stdout': text})()
        with patch.object(p, 'snapshot', return_value=sample()), \
             patch.object(p, 'run', side_effect=fake_run), \
             patch('sys.argv', ['policy.py']), contextlib.redirect_stdout(output):
            p.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result['snapshot']['ip'], '192.168.11.175')
        self.assertEqual(result['control_table'], 18100)

    @unittest.skipUnless(p.shutil.which('ip'), 'iproute2 is not installed')
    def test_rule_query_without_json_flag_returns_real_list(self):
        try:
            result = p.jrun(['ip', '-4', 'rule', 'show'])
        except RuntimeError as exc:
            if 'Cannot open netlink socket: Operation not permitted' in str(exc):
                self.skipTest('Execution environment blocks netlink; run on Echo')
            raise
        self.assertIsInstance(result, list)

    def test_nms_url_does_not_accept_credentials_hostnames_or_ipv6(self):
        for url in ('http://user:secret@192.168.11.51:8000', 'http://host:8000',
                    'http://[::1]:8000', 'file:///etc/passwd'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                p.endpoint(url)
        self.assertEqual(p.endpoint('http://192.168.11.51:8000\n'), ('192.168.11.51', 8000))
        self.assertEqual(p.endpoint('https://10.0.0.1'), ('10.0.0.1', 443))

    def test_dhcp_fields_are_selected_not_other_lease_metadata(self):
        options = p.parse_options('routers = 192.168.11.2\ndhcp_server_identifier = 192.168.11.254\n')
        self.assertEqual(options['routers'], '192.168.11.2')

    def test_snapshot_reads_echo_multiline_dhcp_fields(self):
        text = '''DHCP4.OPTION[4]:                        dhcp_server_identifier = 192.168.11.254
DHCP4.OPTION[6]:                        domain_name_servers = 192.168.11.2
DHCP4.OPTION[23]:                       requested_routers = 1
DHCP4.OPTION[28]:                       routers = 192.168.11.2
DHCP4.OPTION[29]:                       subnet_mask = 255.255.255.0
'''
        def fake_run(args, **kwargs):
            self.assertEqual(args, ['nmcli', '-m', 'multiline', '-f', 'DHCP4.OPTION',
                                    'device', 'show', 'wlan1'])
            return type('Result', (), {'stdout': text})()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'nms_base.txt').write_text('http://192.168.11.51:8000')
            addresses = [{'addr_info': [{'family': 'inet', 'scope': 'global',
                                         'local': '192.168.11.175', 'prefixlen': 24}]}]
            with patch.object(p, 'BASE', base), \
                 patch.object(p, 'device', side_effect=['wlan1', 'wlP1p1s0']), \
                 patch.object(p, 'jrun', return_value=addresses), \
                 patch.object(p, 'run', side_effect=fake_run):
                result = p.snapshot()
        self.assertEqual(result['gateway'], '192.168.11.2')
        self.assertEqual(result['dns'], ['192.168.11.2'])

    def test_missing_gateway_rejects_apply_before_any_command(self):
        s = sample()
        s['gateway'] = None
        with patch.object(p, 'run') as runner:
            with self.assertRaisesRegex(RuntimeError, 'gateway'):
                p.apply(s)
            runner.assert_not_called()

    def test_no_native_ip_retains_control_rule_and_does_not_match_all_sources(self):
        s = sample()
        s['ip'] = None
        rules = p.desired_rules(s)
        self.assertEqual(len(rules), 2)
        self.assertIn(['to', '192.168.11.51/32', 'ipproto', 'tcp', 'dport', '8000'], [r[1] for r in rules])
        self.assertFalse(any('from' in r[1] for r in rules))

    def test_source_rule_follows_new_dhcp_address(self):
        s = sample()
        s['ip'] = '192.168.11.176'
        rules = str(p.desired_rules(s))
        self.assertIn('192.168.11.176/32', rules)
        self.assertNotIn('192.168.11.175', rules)

    def test_guards_survive_no_association_and_do_not_override_ufw(self):
        s = sample()
        s['ip'] = None
        text = p.firewall(s)
        self.assertIn('tcp dport 8000 oifname != "wlan1" counter reject', text)
        self.assertIn('oifname "wlan1" counter reject', text)
        self.assertIn('ct direction reply tcp sport 22 accept', text)
        self.assertNotIn('flush ruleset', text)
        self.assertNotIn('ufw', text)
        self.assertNotIn('5201 accept', text)

    def test_syntax_check_failure_makes_no_mutation(self):
        seen = []
        def runner(args, **kwargs):
            seen.append(args)
            if '--check' in args:
                raise RuntimeError('invalid nft syntax')
            return type('P', (), {'returncode': 1})()
        with patch.object(p, 'assert_free'), patch.object(p.shutil, 'which', return_value='/bin/tool'), \
             patch.object(p, 'run', side_effect=runner), patch.object(p, 'write_state') as state:
            with self.assertRaises(RuntimeError):
                p.apply(sample())
            state.assert_not_called()
        self.assertFalse(any(cmd[0] == 'ip' for cmd in seen))
        self.assertFalse(any(cmd[:3] == ['nft', '-f', '-'] for cmd in seen))

    def test_apply_keeps_terminating_routes_when_native_has_no_ip(self):
        seen = []
        def runner(args, **kwargs):
            seen.append(args)
            return type('P', (), {'returncode': 1 if 'list' in args else 0})()
        s = sample()
        s.update(ip=None, gateway=None, network=None)
        with patch.object(p, 'assert_free'), patch.object(p.shutil, 'which', return_value='/bin/tool'), \
             patch.object(p, 'run', side_effect=runner), patch.object(p, 'owned', return_value={}), \
             patch.object(p, 'write_state'), patch.object(p, 'remove_rules'):
            p.apply(s)
        for family in ('-4', '-6'):
            self.assertIn(['ip', family, 'route', 'replace', 'unreachable', 'default',
                           'table', '18100', 'metric', '32760'], seen)
        self.assertFalse(any('via' in args for args in seen))
        self.assertFalse(any('main' in args or '52' in args for args in seen))


if __name__ == '__main__':
    unittest.main()
