"""Offline tests: python tests/test_registration_site_policy.py. No hardware."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

SOURCE=Path(__file__).resolve().parents[1]/'shared/registration.py'


class SitePolicyTests(unittest.TestCase):
    def setUp(self):
        tree=ast.parse(SOURCE.read_text())
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='registration_location_required']
        self.request=Mock()
        self.env={'control_request':self.request}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(SOURCE),'exec'),self.env)

    def check(self,data,status=200):
        self.request.return_value=SimpleNamespace(status_code=status,json=lambda:data)
        return self.env['registration_location_required']('http://nms',6)

    def test_explicit_false_skips_capture(self):
        self.assertFalse(self.check({'status':'ok','registration':{'location_required':False}}))
        self.request.assert_called_once_with('GET','http://nms/health',timeout=6)

    def test_true_and_legacy_health_keep_capture(self):
        for data in ({'status':'ok'}, {'status':'ok','registration':{'location_required':True}}):
            self.assertTrue(self.check(data))

    def test_malformed_or_error_response_keeps_capture(self):
        for data in (None, [], {'status':'error','registration':{'location_required':False}},
                     {'status':'ok','registration':{'location_required':'false'}},
                     {'status':'ok','registration':{'location_required':0}}):
            self.assertTrue(self.check(data))
        self.assertTrue(self.check({'status':'ok','registration':{'location_required':False}},503))

    def test_network_failure_keeps_capture(self):
        self.request.side_effect=OSError('offline')
        self.assertTrue(self.env['registration_location_required']('http://nms',6))


if __name__=='__main__':
    unittest.main(verbosity=2)
