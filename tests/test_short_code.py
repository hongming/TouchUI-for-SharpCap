"""Short login code contract for the local pages."""
from pathlib import Path
import unittest

from bridge.config import short_code, token_matches
from bridge.gateway import handler_for


class ShortCodeTests(unittest.TestCase):
    def setUp(self):
        self.token = '0123456789abcdef0123456789abcdef'

    def test_short_code_is_deterministic_six_digits(self):
        code = short_code(self.token)
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())
        self.assertEqual(code, short_code(self.token))
        self.assertNotEqual(code, short_code(self.token + 'x'))

    def test_short_code_or_full_token_matches(self):
        code = short_code(self.token)
        self.assertTrue(token_matches(self.token, self.token))
        self.assertTrue(token_matches(code, self.token))
        self.assertFalse(token_matches('000000', self.token))
        self.assertFalse(token_matches('', self.token))
        self.assertFalse(token_matches(None, self.token))

    def test_gateway_accepts_short_code_only_from_loopback(self):
        code = short_code(self.token)
        events = type('Events', (), {'log': lambda *args, **kwargs: None})()
        handler = handler_for(self.token, 8765, events=events)
        local = object.__new__(handler)
        local.client_address = ('127.0.0.1', 54321)
        self.assertTrue(local.credential_ok(code))
        self.assertTrue(local.credential_ok(self.token))
        self.assertFalse(local.credential_ok('000000'))
        remote = object.__new__(handler)
        remote.client_address = ('192.168.100.50', 54321)
        self.assertFalse(remote.credential_ok(code))
        self.assertTrue(remote.credential_ok(self.token))

    def test_gateway_rejects_short_code_from_cross_site_browser_origin(self):
        code = short_code(self.token)
        events = type('Events', (), {'log': lambda *args, **kwargs: None})()
        handler = handler_for(self.token, 8765, events=events)
        local = object.__new__(handler)
        local.client_address = ('127.0.0.1', 54321)
        local.headers = {'Origin': 'https://evil.example'}
        self.assertFalse(local.credential_ok(code))
        self.assertTrue(local.credential_ok(self.token))
        local.headers = {'Origin': 'http://127.0.0.1:18080'}
        self.assertTrue(local.credential_ok(code))
        local.headers = {}
        self.assertTrue(local.credential_ok(code))

    def test_gateway_forwards_full_token_after_short_code_login(self):
        text = Path(__file__).resolve().parents[1].joinpath(
            'bridge', 'gateway_core.py').read_text(encoding='utf-8')
        self.assertIn("forward['token'] = token", text)


if __name__ == '__main__':
    unittest.main()
