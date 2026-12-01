"""Real loopback HTTP plus injected device errors; no robot networking changed."""
import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import threading
import unittest
from unittest.mock import patch

import requests
import control_http as transport
from tools import scanner_control_wifi as selector

ROOT = Path(__file__).resolve().parents[1]


class Handler(BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        self.hits.append(self.path)
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/ok')
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'ok')

    def log_message(self, *args):
        pass


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Handler.hits.clear()
        self.selection = patch.object(selector, 'control_selection', return_value={
            'interface': 'lo', 'driver': 'brcmfmac', 'error': ''})
        self.selection.start()
        self.addCleanup(self.selection.stop)

    def test_real_bound_http_redirect_and_stream(self):
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}):
            with transport.request('GET', self.base + '/redirect', timeout=1, stream=True) as response:
                self.assertEqual(b''.join(response.iter_content()), b'ok')
        self.assertEqual(Handler.hits, ['/redirect', '/ok'])

    def test_socket_binding_applied_before_connect(self):
        original = socket.socket.setsockopt
        options = []
        def record(sock, level, option, value):
            if option == socket.SO_BINDTODEVICE:
                options.append(value)
            return original(sock, level, option, value)
        with patch.object(socket.socket, 'setsockopt', record):
            with transport.request('GET', self.base + '/ok', timeout=1) as response:
                self.assertEqual(response.status_code, 200)
        self.assertEqual(options, [b'lo\0'])

    def test_missing_selection_never_creates_session(self):
        with patch.object(selector, 'control_selection', return_value={'interface': None, 'error': 'ambiguous'}):
            with patch.object(transport.requests, 'Session') as session:
                with self.assertRaises(transport.ControlUnavailable):
                    transport.request('GET', self.base)
                session.assert_not_called()

    def test_permission_failure_does_not_retry_unbound(self):
        original = socket.socket.setsockopt
        def deny(sock, level, option, value):
            if option == socket.SO_BINDTODEVICE:
                raise PermissionError('binding denied')
            return original(sock, level, option, value)
        with patch.object(socket.socket, 'setsockopt', deny):
            with self.assertRaises(requests.exceptions.ConnectionError):
                transport.request('GET', self.base + '/ok', timeout=1)
        self.assertEqual(Handler.hits, [])

    def test_removed_device_cannot_use_working_default_route(self):
        with patch.object(selector, 'control_selection', return_value={'interface': 'absent-test0', 'error': ''}):
            with self.assertRaises(requests.exceptions.ConnectionError):
                transport.request('GET', self.base + '/ok', timeout=1)
        self.assertEqual(Handler.hits, [])
        # Next request rediscovers the device instead of reusing a stale pool.
        with transport.request('GET', self.base + '/ok', timeout=1) as response:
            self.assertEqual(response.text, 'ok')

    def test_explicit_proxy_rejected(self):
        with self.assertRaises(transport.ControlUnavailable):
            transport.request('GET', self.base, proxies={'http': self.base})
        self.assertEqual(Handler.hits, [])

    def test_hostname_does_not_leak_to_system_dns(self):
        with patch.object(socket, 'getaddrinfo') as dns:
            with self.assertRaises(transport.ControlUnavailable):
                transport.request('GET', 'http://nms.example/health', timeout=1)
            dns.assert_not_called()

    def test_ap_shared_path_does_not_select_robot_device(self):
        with patch.object(transport.Path, 'exists', return_value=True), \
             patch.object(transport.requests, 'request', return_value='AP') as send, \
             patch.object(transport, 'request') as robot:
            self.assertEqual(transport.shared_request('POST', 'http://nms', json={}), 'AP')
            send.assert_called_once()
            robot.assert_not_called()

    def test_all_identified_control_callers_use_transport(self):
        for name in ('common_nms.py', 'common_register.py', 'robot_uploader.py',
                     'robot_agent_handlers.py', 'bundle_manager.py'):
            source = (ROOT / name).read_text()
            self.assertIn('control_request(', source, name)
            tree = ast.parse(source)
            unbound = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                       and n.func.value.id == 'requests' and n.func.attr in ('post', 'get', 'request')]
            self.assertFalse(unbound, name)
        source = (ROOT / 'config.py').read_text()
        probe = source[source.index('def _probe_nms'):source.index('def _get_local_ip')]
        self.assertIn('shared_request', probe)
        self.assertNotIn('urlopen', probe)

    def test_poll_reports_bind_failure_as_transport_failure(self):
        from common_nms import fetch_commands
        with patch('common_nms.control_request', side_effect=transport.ControlUnavailable('native unavailable')):
            ok, result = fetch_commands(self.base, 'robot', 20, 3)
        self.assertFalse(ok)
        self.assertTrue(result['transport_failure'])

    def test_server_error_is_not_a_binding_error(self):
        from common_nms import fetch_commands
        from unittest.mock import Mock
        with patch('common_nms.control_request', return_value=Mock(status_code=503, text='busy')):
            ok, result = fetch_commands(self.base, 'robot', 20, 3)
        self.assertFalse(ok)
        self.assertNotIn('transport_failure', result)


if __name__ == '__main__':
    unittest.main()
