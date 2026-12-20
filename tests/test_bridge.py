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
        self.assertEqual(response['error']['code'], 'unknown_command')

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


    def test_solar_catalog_forwards_to_adapter_with_solar_kind_and_returns_j2000_targets(self):
        captured = []

        def fake_exchange(host, port, request, timeout=5.0):
            captured.append(request)
            return {'id': request.get('id'), 'ok': True, 'result': {
                'catalog': 'SharpCap solar system', 'dynamic': True,
                'position_time_utc': '2026-12-15T12:00:00Z',
                'targets': [{'id': 'Mars', 'name': 'Mars', 'kind': 'solar-system',
                             'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
                             'dynamic': True,
                             'position_time_utc': '2026-12-15T12:00:00Z'}]}}

        with patch('bridge.gateway.exchange', side_effect=fake_exchange):
            response = self.command('catalog.query',
                                    {'q': 'Mars', 'kinds': ['solar-system'], 'limit': 5})
        self.assertTrue(response['ok'])
        self.assertEqual([target['id'] for target in response['result']['targets']],
                         ['Mars'])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]['command'], 'catalog.query')
        self.assertEqual(captured[0]['params']['kinds'], ['solar-system'])
        self.assertEqual(captured[0]['params']['q'], 'Mars')

    def test_all_text_search_merges_static_and_solar_and_tolerates_adapter_failure(self):
        solar_result = {'id': 'test', 'ok': True, 'result': {
            'catalog': 'SharpCap solar system', 'dynamic': True,
            'position_time_utc': '2026-12-15T12:00:00Z',
            'targets': [{'id': 'Mars', 'name': 'Mars', 'kind': 'solar-system',
                         'type': 'Planet', 'ra_deg': 180.0, 'dec_deg': -5.0,
                         'epoch': 'J2000', 'dynamic': True}]}}

        with patch('bridge.gateway.exchange', return_value=solar_result) as mocked:
            response = self.command('catalog.query', {'q': 'Mars', 'limit': 10})
        self.assertTrue(response['ok'])
        targets = response['result']['targets']
        self.assertIn('Mars', [target['id'] for target in targets])
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(mocked.call_args.args[2]['params']['kinds'], ['solar-system'])

        with patch('bridge.gateway.exchange', side_effect=OSError('bridge down')):
            fallback = self.command('catalog.query',
                                    {'q': 'M42', 'kinds': ['messier', 'solar-system']})
        self.assertTrue(fallback['ok'])
        self.assertEqual([target['id'] for target in fallback['result']['targets']], ['M42'])
        self.assertEqual(fallback['result']['dynamic_error']['code'], 'bridge_unavailable')

        with patch('bridge.gateway.exchange',
                   return_value={'ok': False, 'error': {'code': 'unsupported',
                                                        'message': 'no catalog'}}):
            failed = self.command('catalog.query',
                                  {'q': 'M42', 'kinds': ['messier', 'solar-system']})
        self.assertTrue(failed['ok'])
        self.assertEqual([target['id'] for target in failed['result']['targets']], ['M42'])
        self.assertEqual(failed['result']['dynamic_error']['code'], 'unsupported')

    def test_unknown_catalog_kind_is_rejected_before_adapter_forwarding(self):
        with patch('bridge.gateway.exchange',
                   side_effect=AssertionError('invalid kind must not forward')):
            response = self.command('catalog.query',
                                    {'q': 'Mars', 'kinds': ['solar-system', 'planet']})
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_params')

    def test_messier_list_with_altitude_uses_exact_mount_visibility(self):
        calls = []

        def fake_exchange(host, port, request, timeout=5.0):
            calls.append(request)
            if request.get('command') != 'mount.status':
                raise AssertionError('list altitude must only ask mount.status')
            requested = request['params']['visibility_targets']
            items = []
            for index, item in enumerate(requested):
                altitude = 55.0 if index == 0 else 12.0
                items.append({'id': item['id'], 'altitude_deg': altitude,
                              'minimum_altitude_deg': 30.0,
                              'above_min_altitude': altitude >= 30.0})
            return {'id': request.get('id'), 'ok': True, 'result': {
                'state': 'idle', 'mount': {'selected': True, 'state': {}}, 'jog': {},
                'visibility': {
                    'available': True, 'minimum_altitude_deg': 30.0,
                    'latitude_deg': 31.215, 'longitude_deg': 121.39,
                    'sidereal_time_hours': 1.5, 'site_source': 'ascom-mount',
                    'sidereal_time_source': 'mount', 'targets': items}}}

        with patch('bridge.gateway.exchange', side_effect=fake_exchange):
            response = self.command('catalog.query',
                                    {'kinds': ['messier'], 'limit': 200,
                                     'with_altitude': True})
        self.assertTrue(response['ok'])
        result = response['result']
        self.assertEqual(result['count'], 110)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['command'], 'mount.status')
        self.assertEqual(len(calls[0]['params']['visibility_targets']), 110)
        first, second = result['targets'][0], result['targets'][1]
        self.assertEqual(first['altitude_deg'], 55.0)
        self.assertEqual(first['minimum_altitude_deg'], 30.0)
        self.assertTrue(first['above_min_altitude'])
        self.assertEqual(second['altitude_deg'], 12.0)
        self.assertFalse(second['above_min_altitude'])
        self.assertTrue(result['visibility']['available'])
        self.assertEqual(result['visibility']['latitude_deg'], 31.215)

    def test_solar_list_with_altitude_strips_helper_param_and_enriches_dynamic_targets(self):
        calls = []

        def fake_exchange(host, port, request, timeout=5.0):
            calls.append(request)
            if request.get('command') == 'mount.status':
                requested = request['params']['visibility_targets']
                items = []
                for index, item in enumerate(requested):
                    altitude = 55.0 if index == 0 else 9.5
                    items.append({'id': item['id'], 'altitude_deg': altitude,
                                  'minimum_altitude_deg': 30.0,
                                  'above_min_altitude': altitude >= 30.0})
                return {'id': request.get('id'), 'ok': True, 'result': {
                    'state': 'idle', 'mount': {'selected': True, 'state': {}}, 'jog': {},
                    'visibility': {'available': True, 'minimum_altitude_deg': 30.0,
                                   'latitude_deg': 31.215, 'longitude_deg': 121.39,
                                   'sidereal_time_hours': 1.5,
                                   'site_source': 'ascom-mount',
                                   'sidereal_time_source': 'mount', 'targets': items}}}
            self.assertEqual(request.get('command'), 'catalog.query')
            self.assertNotIn('with_altitude', request['params'])
            self.assertEqual(request['params']['kinds'], ['solar-system'])
            self.assertEqual(request['params']['q'], '')
            return {'id': request.get('id'), 'ok': True, 'result': {
                'catalog': 'SharpCap solar system', 'dynamic': True,
                'position_time_utc': '2026-12-15T12:00:00Z',
                'targets': [
                    {'id': 'Mars', 'name': 'Mars', 'kind': 'solar-system',
                     'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
                     'dynamic': True,
                     'position_time_utc': '2026-12-15T12:00:00Z'},
                    {'id': 'Jupiter', 'name': 'Jupiter', 'kind': 'solar-system',
                     'ra_deg': 45.0, 'dec_deg': 20.0, 'epoch': 'J2000',
                     'dynamic': True,
                     'position_time_utc': '2026-12-15T12:00:00Z'}]}}

        with patch('bridge.gateway.exchange', side_effect=fake_exchange):
            response = self.command('catalog.query',
                                    {'q': '', 'kinds': ['solar-system'], 'limit': 100,
                                     'with_altitude': True})
        self.assertTrue(response['ok'])
        targets = response['result']['targets']
        self.assertEqual([target['id'] for target in targets], ['Mars', 'Jupiter'])
        self.assertEqual(targets[0]['altitude_deg'], 55.0)
        self.assertTrue(targets[0]['above_min_altitude'])
        self.assertEqual(targets[1]['altitude_deg'], 9.5)
        self.assertFalse(targets[1]['above_min_altitude'])
        self.assertEqual([call['command'] for call in calls],
                         ['catalog.query', 'mount.status'])

    def test_direct_deep_sky_list_chunks_visibility_and_preserves_number_order(self):
        from bridge.mount import MAX_VISIBILITY_TARGETS
        calls = []

        def fake_exchange(host, port, request, timeout=5.0):
            calls.append(request)
            self.assertEqual(request.get('command'), 'mount.status')
            requested = request['params']['visibility_targets']
            self.assertLessEqual(len(requested), MAX_VISIBILITY_TARGETS)
            items = []
            for index, item in enumerate(requested):
                altitude = 50.0 if index % 2 == 0 else 12.5
                items.append({'id': item['id'], 'altitude_deg': altitude,
                              'minimum_altitude_deg': 30.0,
                              'above_min_altitude': altitude >= 30.0})
            return {'id': request.get('id'), 'ok': True, 'result': {
                'state': 'idle', 'mount': {'selected': True, 'state': {}}, 'jog': {},
                'visibility': {
                    'available': True, 'minimum_altitude_deg': 30.0,
                    'latitude_deg': 31.215, 'longitude_deg': 121.39,
                    'sidereal_time_hours': 1.5, 'site_source': 'ascom-mount',
                    'sidereal_time_source': 'mount', 'targets': items}}}

        with patch('bridge.gateway.exchange', side_effect=fake_exchange):
            response = self.command('catalog.query',
                                    {'q': '', 'kinds': ['deep-sky'], 'limit': 20000,
                                     'with_altitude': True})
        self.assertTrue(response['ok'])
        result = response['result']
        self.assertEqual(result['count'], 13262)
        self.assertEqual(result['targets'][0]['id'], 'NGC1')
        self.assertEqual(result['targets'][0]['designation'], 'NGC1')
        self.assertEqual(result['targets'][1]['id'], 'NGC2')
        self.assertTrue(result['targets'][0]['above_min_altitude'])
        self.assertFalse(result['targets'][1]['above_min_altitude'])
        self.assertTrue(result['visibility']['available'])
        total = sum(len(call['params']['visibility_targets']) for call in calls)
        self.assertEqual(total, 13262)
        self.assertEqual(len(calls), -(-13262 // MAX_VISIBILITY_TARGETS))
        self.assertTrue(all(call['command'] == 'mount.status' for call in calls))

    def test_with_altitude_unavailable_keeps_static_results_but_marks_unselectable(self):
        with patch('bridge.gateway.exchange',
                   side_effect=OSError('mount bridge down')):
            response = self.command('catalog.query',
                                    {'q': 'M42', 'kinds': ['messier'],
                                     'with_altitude': True})
        self.assertTrue(response['ok'])
        target = response['result']['targets'][0]
        self.assertEqual(target['id'], 'M42')
        self.assertIsNone(target['altitude_deg'])
        self.assertFalse(target['above_min_altitude'])
        self.assertFalse(response['result']['visibility']['available'])
        self.assertEqual(response['result']['visibility']['error']['code'],
                         'bridge_unavailable')

    def test_with_altitude_must_be_boolean(self):
        with patch('bridge.gateway.exchange',
                   side_effect=AssertionError('invalid option must not forward')):
            response = self.command('catalog.query',
                                    {'q': 'M42', 'with_altitude': 'yes'})
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_params')

    def test_control_page_is_served_without_image_assets(self):
        url = 'http://127.0.0.1:%s/control' % self.http.server_port
        with urllib.request.urlopen(url) as response:
            body = response.read().decode('utf-8')
        self.assertIn('id="app"', body)
        self.assertIn('在浏览器中控制 SharpCap，照片保存在电脑上', body)
        self.assertNotIn('/api/preview', body)
        self.assertIn('/api/live/frame', body)
        self.assertIn('<img id="livePreviewImage"', body)

    def test_health_advertises_control_panel(self):
        url = 'http://127.0.0.1:%s/health' % self.http.server_port
        with urllib.request.urlopen(url) as response:
            body = json.load(response)
        self.assertIn('control-panel', body['features'])


class CommandTimeoutTests(unittest.TestCase):
    def test_control_writes_get_the_longer_camera_budget(self):
        for command in ('camera.set', 'camera.format.set', 'camera.output_format.set',
                        'camera.capture.still', 'camera.capture.cancel',
                        'camera.recording.start', 'camera.recording.stop',
                        'camera.select', 'display.set', 'display.stretch'):
            self.assertEqual(command_timeout(command), 45.0, command)
        self.assertEqual(command_timeout('mount.connection.set'), 20.0)

    def test_other_commands_and_invalid_names_keep_the_short_budget(self):
        for command in ('camera.get', 'preview.snapshot', 'mount.connection.set',
                        None, ['solve.start']):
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
