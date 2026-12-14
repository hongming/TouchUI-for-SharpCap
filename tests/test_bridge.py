import contextlib
import json
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from bridge.core import Router, Server
from bridge.gateway import command_timeout, exchange, handler_for
from bridge.mock import MockAdapter

TOKEN = 'local-test-token-123456'


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Server(Router(TOKEN, MockAdapter()), port=0).start()
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(TOKEN, self.bridge.port))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.bridge.stop()

    def command(self, command, params=None, token=TOKEN):
        payload = {'id': 'test', 'token': token, 'command': command, 'params': params or {}}
        request = urllib.request.Request('http://127.0.0.1:%s/api/command' % self.http.server_port,
                                         data=json.dumps(payload).encode())
        with urllib.request.urlopen(request) as response:
            return json.load(response)

    def test_roundtrip_and_persistent_control(self):
        self.assertEqual(self.command('ping')['result']['backend'], 'mock')
        self.assertTrue(self.command('camera.set', {'name': 'Exposure', 'value': 250})['ok'])
        self.assertEqual(self.command('camera.get')['result']['controls']['Exposure']['value'], 250)

    def test_auth_at_both_boundaries(self):
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.command('ping', token='wrong')
        self.assertEqual(error.exception.code, 401)
        response = exchange('127.0.0.1', self.bridge.port, {'command': 'ping', 'token': 'wrong'})
        self.assertEqual(response['error']['code'], 'unauthorized')

    def test_device_limits_and_readonly(self):
        for params, code in [({'name': 'Gain', 'value': 900}, 'out_of_range'),
                             ({'name': 'Binning', 'value': 1}, 'read_only'),
                             ({'name': 'Gain', 'value': True}, 'invalid_params')]:
            self.assertEqual(self.command('camera.set', params)['error']['code'], code)
        self.assertEqual(self.command('camera.get')['result']['controls']['Gain']['value'], 100)

    def test_no_arbitrary_execution_or_reflection(self):
        self.assertEqual(self.command('exec', {'script': 'anything'})['error']['code'], 'unknown_command')
        self.assertEqual(self.command('api.describe', {'root': '__class__'})['error']['code'], 'invalid_params')

    def test_mock_does_not_claim_to_export_real_images(self):
        response = self.command('preview.snapshot')
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'unsupported')

    def test_reload_does_not_accept_script_or_module_parameters(self):
        response = self.command('bridge.reload_adapter', {'module': 'anything'})
        self.assertEqual(response['error']['code'], 'invalid_params')
        self.assertEqual(self.command('bridge.reload_adapter')['error']['code'], 'unsupported')

    def test_reload_switches_to_the_returned_adapter(self):
        replacement = MockAdapter()
        replacement.controls['Gain']['value'] = 42

        class Reloadable(MockAdapter):
            def reload_adapter(self):
                return replacement

        self.bridge.router.adapter = Reloadable()
        self.assertTrue(self.command('bridge.reload_adapter')['result']['reloaded'])
        self.assertEqual(self.command('camera.get')['result']['controls']['Gain']['value'], 42)

    def test_adapter_commands_are_explicit_and_authenticated(self):
        self.bridge.router.adapter.command_handlers = {'test.echo': lambda params: {'value': params['value']}}
        self.assertIn('test.echo', self.command('ping')['result']['adapter_commands'])
        self.assertEqual(self.command('test.echo', {'value': 42})['result'], {'value': 42})
        self.assertEqual(self.command('test.__class__')['error']['code'], 'unknown_command')
        with self.assertRaises(urllib.error.HTTPError):
            self.command('test.echo', {'value': 42}, token='wrong')

    def test_non_string_command_is_rejected(self):
        self.assertEqual(self.command(['solve.start'])['error']['code'], 'invalid_request')

    def test_malformed_tcp_request_does_not_break_server(self):
        import socket
        with socket.create_connection(('127.0.0.1', self.bridge.port)) as connection:
            connection.sendall(b'not-json\n')
            self.assertEqual(json.loads(connection.recv(4096))['error']['code'], 'invalid_json')
        self.assertTrue(self.command('ping')['ok'])

    def test_static_catalog_is_served_locally_by_gateway(self):
        with patch('bridge.gateway.exchange',
                   side_effect=AssertionError('catalog query must stay local')):
            response = self.command('catalog.query',
                                    {'q': 'M42', 'kinds': ['messier'], 'limit': 5})
            bad = self.command('catalog.query', {'q': 'M42', 'kinds': ['planet']})
        self.assertTrue(response['ok'])
        self.assertEqual([target['id'] for target in response['result']['targets']],
                         ['M42'])
        self.assertEqual(response['id'], 'test')
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['error']['code'], 'invalid_params')

    def test_control_page_is_served_without_image_assets(self):
        url = 'http://127.0.0.1:%s/control' % self.http.server_port
        with urllib.request.urlopen(url) as response:
            body = response.read().decode('utf-8')
        self.assertIn('id="app"', body)
        self.assertIn('不传输图像', body)
        self.assertNotIn('/api/preview', body)
        self.assertNotIn('<img', body)

    def test_health_advertises_control_panel(self):
        url = 'http://127.0.0.1:%s/health' % self.http.server_port
        with urllib.request.urlopen(url) as response:
            body = json.load(response)
        self.assertIn('control-panel', body['features'])


class CommandTimeoutTests(unittest.TestCase):
    def test_control_writes_get_the_longer_camera_budget(self):
        for command in ('camera.set', 'camera.format.set', 'display.set', 'display.stretch'):
            self.assertEqual(command_timeout(command), 45.0, command)

    def test_other_commands_and_invalid_names_keep_the_short_budget(self):
        for command in ('camera.get', 'preview.snapshot', None, ['solve.start']):
            self.assertEqual(command_timeout(command), 20.0, command)


class FakeFrames:
    def __init__(self):
        self.viewers = 0
        self.closed = False
        self.waits = 0

    @contextlib.contextmanager
    def subscribe(self):
        self.viewers += 1
        try:
            yield self
        finally:
            self.viewers -= 1

    def wait(self, after=0, timeout=5):
        self.waits += 1
        time.sleep(min(float(timeout), 0.01))
        return None

    def status(self):
        return {'viewers': self.viewers}

    def failure(self):
        return 'no_frame: camera is reconfiguring'


class FirstFrameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.frames = FakeFrames()
        self.http = ThreadingHTTPServer(
            ('127.0.0.1', 0),
            handler_for(TOKEN, 9, self.frames, self.temp.name))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_first_frame_wait_is_bounded_and_reports_the_producer_error(self):
        request = urllib.request.Request(
            'http://127.0.0.1:%s/api/preview.mjpeg' % self.http.server_port,
            headers={'Authorization': 'Bearer ' + TOKEN})
        with patch('bridge.gateway.FIRST_FRAME_TIMEOUT', 0.2):
            started = time.monotonic()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.code, 503)
        body = json.load(caught.exception)
        self.assertEqual(body['code'], 'first_frame_timeout')
        self.assertGreaterEqual(body['waited_ms'], 150)
        self.assertEqual(body['producer_error'], 'no_frame: camera is reconfiguring')
        self.assertGreaterEqual(self.frames.waits, 2)
        self.assertLess(elapsed, 3.0)
        log = Path(self.temp.name) / 'gateway-events.log'
        text = log.read_text(encoding='utf-8')
        self.assertIn('first_frame_timeout', text)
        self.assertNotIn(TOKEN, text)


if __name__ == '__main__':
    unittest.main()
