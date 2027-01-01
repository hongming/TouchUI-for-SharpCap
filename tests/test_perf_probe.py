"""Phase 05 host preview performance probe tests (simulated Gateway)."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tools import finder_perf_probe as probe

TOKEN = 'perf-probe-test-token-0123456789'
JPEG = b'\xff\xd8\xff\xe0phase05-sample\xff\xd9'


class FakeGatewayHandler(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *args):
        pass

    def _reply(self, code, payload_or_bytes, content_type='application/json', headers=None):
        data = (json.dumps(payload_or_bytes).encode('utf-8')
                if content_type == 'application/json' else payload_or_bytes)
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != '/api/command':
            return self._reply(404, {'error': 'not found'})
        length = int(self.headers.get('Content-Length', '0'))
        request = json.loads(self.rfile.read(length).decode('utf-8'))
        self.state.setdefault('auth', []).append(
            (self.headers.get('Authorization'), request.get('token')))
        command = request.get('command')
        params = request.get('params') or {}
        st = self.state
        if command == 'camera.get':
            return self._reply(200, {'ok': True, 'result': {
                'connected': True, 'camera': 'Test Camera',
                'is_test_camera': True, 'controls': {}}})
        if command == 'live_preview.status':
            return self._reply(200, {'ok': True, 'result': st.get('public', {'state': 'idle'})})
        if command == 'live_preview.start':
            st['start_params'] = dict(params)
            st['session'] = {'state': 'active', 'session_id': 'session-0001',
                             'camera': 'Test Camera', 'is_test_camera': True,
                             'max_edge': params.get('max_edge'),
                             'jpeg_quality': params.get('jpeg_quality')}
            st['calls'] = 0
            return self._reply(200, {'ok': True, 'result': dict(st['session'])})
        if command == 'live_preview.stop':
            st['stopped'] = params.get('session_id')
            st['session'] = None
            return self._reply(200, {'ok': True, 'result': {'state': 'stopped', 'stopped': True}})
        if command == 'live_preview.frame':
            st['calls'] = st.get('calls', 0) + 1
            call = st['calls']
            new_frame = call in (1, 3)
            result = {
                'session_id': params.get('session_id'),
                'state': 'live',
                'frame_end_utc': '2026-12-24T12:00:0%d.0000000Z' % (call // 2),
                'reused': not new_frame,
                'jpeg_bytes': 1000 + (st['start_params'].get('jpeg_quality', 0) * 10),
                'output_size': [st['start_params'].get('max_edge'), 360],
                'camera_frame_size': [960, 720],
                'camera': 'Test Camera', 'is_test_camera': True,
                'exposure_ms': 50.0, 'frame_age_ms': 40.0,
                'acquire_ms': 3.5, 'ui_acquire_ms': 2.5,
                'encode_ms': 8.0 if new_frame else 0.0,
                'total_ms': 12.0 if new_frame else 4.0,
            }
            return self._reply(200, {'ok': True, 'result': result})
        return self._reply(200, {'ok': False, 'error': {'code': 'unknown_command'}})

    def do_GET(self):
        if self.path != '/api/live/frame':
            return self._reply(404, {'error': 'not found'})
        if self.headers.get('X-Preview-Session') != 'session-0001':
            return self._reply(400, {'error': 'bad session'})
        return self._reply(200, JPEG, 'image/jpeg', {
            'X-Live-State': 'live', 'X-Frame-Age-Ms': '40',
            'X-Exposure-Ms': '50'})


class PerfProbeTests(unittest.TestCase):
    def setUp(self):
        FakeGatewayHandler.state = {'public': {'state': 'idle'}, 'auth': []}
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), FakeGatewayHandler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%s' % self.http.server_port

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()

    def test_token_loading_from_file_and_env_without_printing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'token')
            Path(path).write_text(TOKEN + '\n', encoding='utf-8')
            with mock.patch.dict(os.environ, {'POCKETHC_TOKEN': ''}, clear=False):
                self.assertEqual(probe.load_token(path), TOKEN)
            with mock.patch.dict(os.environ, {'POCKETHC_TOKEN': 'env-token-0123456789'}, clear=False):
                self.assertEqual(probe.load_token(path), 'env-token-0123456789')

    def test_config_parsing_defaults_and_rejections(self):
        self.assertEqual(probe.parse_configs('')['A'], (960, 72))
        self.assertEqual(probe.parse_configs('')['D'], (720, 55))
        self.assertEqual(probe.parse_configs('b,e'), {'B': (720, 72), 'E': (960, 60)})
        with self.assertRaises(ValueError):
            probe.parse_configs('Z')

    def test_summary_counts_new_and_reused_frames_and_saves_sample(self):
        samples = {'base': self.base, 'token': TOKEN}
        with tempfile.TemporaryDirectory() as directory:
            report = probe.summarize_config('C', 720, 65, 0.55, samples,
                                            save_dir=directory)
            saved = os.listdir(directory)
            self.assertEqual(len(saved), 1)
            self.assertEqual(Path(directory, saved[0]).read_bytes(), JPEG)
        self.assertEqual(report['max_edge'], 720)
        self.assertEqual(report['jpeg_quality'], 65)
        self.assertEqual(report['requests'], 3)
        self.assertEqual(report['new_frames'], 2)
        self.assertEqual(report['reused_frames'], 1)
        self.assertEqual(report['error'], None)
        self.assertEqual(report['state_counts'], {'live': 3})
        self.assertEqual(report['exposure_ms']['avg'], 50.0)
        self.assertEqual(report['jpeg_bytes']['avg'], 1650.0)
        self.assertEqual(report['encode_ms']['samples'], 2)
        self.assertEqual(report['sample']['bytes'], len(JPEG))
        self.assertEqual(FakeGatewayHandler.state['start_params']['max_edge'], 720)
        self.assertEqual(FakeGatewayHandler.state['stopped'], 'session-0001')
        # Token is sent in headers/body and never embedded in the report.
        for header, body_token in FakeGatewayHandler.state['auth']:
            self.assertEqual(header, 'Bearer ' + TOKEN)
            self.assertEqual(body_token, TOKEN)
        self.assertNotIn(TOKEN, json.dumps(report))

    def test_stop_active_and_camera_status_are_read_only_commands(self):
        FakeGatewayHandler.state['public'] = {'state': 'active', 'session_id': 'session-0001'}
        samples = {'base': self.base, 'token': TOKEN}
        probe.summarize_config('B', 720, 72, 0.25, samples, stop_active=True)
        self.assertEqual(FakeGatewayHandler.state['stopped'], 'session-0001')
        # The --camera path issues camera.get only (no preview start/stop).
        FakeGatewayHandler.state['start_params'] = None
        rc = probe.main(['--base', self.base, '--token-file', self._token_file(),
                         '--camera'])
        self.assertEqual(rc, 0)
        self.assertIsNone(FakeGatewayHandler.state['start_params'])

    def _token_file(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, 'token')
        Path(path).write_text(TOKEN, encoding='utf-8')
        return path


if __name__ == '__main__':
    unittest.main()
