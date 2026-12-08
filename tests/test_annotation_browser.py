"""Same-frame JPEG + annotation HTTP transaction tests (CPython, no .NET)."""
import base64
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from bridge.gateway import AnnotationHTTPError, capture_annotation_frame, handler_for

JPEG = b'\xff\xd8same-frame-jpeg\xff\xd9'
TOKEN = 'annotation-browser-token-123456'
FRAME_ID = '["Test Cameras::Test Camera 1 (Deep Sky)",42,"2026-12-07T00:00:00Z",1280,960,8,"RGB24",null]'


class AnnotationCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'frames').mkdir()
        self.jpeg = self.root / 'frames' / 'preview-test.jpg'
        self.jpeg.write_bytes(JPEG)
        self.requests = []

    def tearDown(self):
        self.temp.cleanup()

    def rpc(self, overlay_frame_id=FRAME_ID, overlay_stale=False, frame_id=FRAME_ID,
            preview_ok=True):
        def exchange(host, port, request):
            self.requests.append(request)
            if request['command'] == 'preview.snapshot':
                if not preview_ok:
                    return {'ok': False, 'error': {'code': 'preview_suspended',
                                                   'message': 'Preview suspended'}}
                return {'ok': True, 'result': {
                    'path': str(self.jpeg), 'jpeg_bytes': len(JPEG), 'frame_id': frame_id,
                    'camera': 'Test Cameras::Test Camera 1 (Deep Sky)', 'frame_index': 42,
                    'frame_end_utc': '2026-12-07T00:00:00Z',
                    'camera_frame_size': [1280, 960], 'output_size': [1280, 960],
                    'reused': False}}
            if request['command'] == 'annotation.overlay':
                return {'ok': True, 'result': {
                    'stale': overlay_stale, 'reason': 'frame_changed' if overlay_stale else None,
                    'frame_id': overlay_frame_id, 'frame_after_id': overlay_frame_id,
                    'targets': [] if overlay_stale else [{
                        'id': 'm42', 'name': 'M42', 'pixel': {'x': 707.7, 'y': 471.4},
                        'inside': True, 'tan_error_px': 0.04}],
                    'target_count': 1, 'calibration': {'can_map_pixel': True,
                                                       'calibration_id': 'cal-test'}}}
            raise AssertionError('unexpected command %s' % request['command'])
        return exchange

    def test_same_frame_returns_jpeg_and_overlay(self):
        result = capture_annotation_frame(TOKEN, 8765, [{'id': 'm42', 'ra_deg': 83.8,
                                                          'dec_deg': -5.4}], self.root,
                                          exchange_fn=self.rpc())
        self.assertEqual(result['frame_id'], FRAME_ID)
        self.assertEqual(result['overlay_frame_id'], FRAME_ID)
        self.assertEqual(base64.b64decode(result['image_base64']), JPEG)
        self.assertEqual(result['annotation']['targets'][0]['pixel'], {'x': 707.7, 'y': 471.4})
        self.assertEqual([request['command'] for request in self.requests],
                         ['preview.snapshot', 'annotation.overlay'])
        self.assertEqual(self.requests[1]['params']['frame_id'], FRAME_ID)

    def test_overlay_frame_mismatch_is_stale_and_hides_targets(self):
        result = capture_annotation_frame(
            TOKEN, 8765, [{'id': 'm42', 'ra_deg': 83.8, 'dec_deg': -5.4}], self.root,
            exchange_fn=self.rpc(overlay_frame_id=FRAME_ID + '-new'))
        self.assertTrue(result['annotation']['stale'])
        self.assertEqual(result['annotation']['reason'], 'frame_changed')
        self.assertEqual(result['annotation']['targets'], [])

    def test_preview_suspended_does_not_return_an_image(self):
        with self.assertRaises(AnnotationHTTPError) as raised:
            capture_annotation_frame(TOKEN, 8765, [], self.root,
                                     exchange_fn=self.rpc(preview_ok=False))
        self.assertEqual(raised.exception.status, 503)
        self.assertEqual(raised.exception.code, 'preview_suspended')
        self.assertEqual(len(self.requests), 1)

    def test_preview_path_outside_artifact_root_is_rejected(self):
        outside = Path(self.temp.name).parent / 'outside-frame.jpg'
        outside.write_bytes(JPEG)
        def exchange(host, port, request):
            return {'ok': True, 'result': {'path': str(outside), 'jpeg_bytes': len(JPEG),
                                           'frame_id': FRAME_ID}}
        with self.assertRaises(AnnotationHTTPError) as raised:
            capture_annotation_frame(TOKEN, 8765, [], self.root, exchange_fn=exchange)
        self.assertEqual(raised.exception.code, 'invalid_preview_path')


class AnnotationHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'frames').mkdir()
        self.jpeg = self.root / 'frames' / 'preview-test.jpg'
        self.jpeg.write_bytes(JPEG)
        self.exchange_calls = []
        self.server = ThreadingHTTPServer(
            ('127.0.0.1', 0), handler_for(TOKEN, 0, None, self.root))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:%s' % self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def fake_exchange(self, host, port, request):
        self.exchange_calls.append(request)
        if request['command'] == 'preview.snapshot':
            return {'ok': True, 'result': {
                'path': str(self.jpeg), 'jpeg_bytes': len(JPEG), 'frame_id': FRAME_ID,
                'camera': 'Test Cameras::Test Camera 1 (Deep Sky)', 'frame_index': 42,
                'frame_end_utc': '2026-12-07T00:00:00Z',
                'camera_frame_size': [1280, 960], 'output_size': [1280, 960], 'reused': False}}
        return {'ok': True, 'result': {
            'stale': False, 'reason': None, 'frame_id': FRAME_ID, 'frame_after_id': FRAME_ID,
            'targets': [{'id': 'm42', 'pixel': {'x': 10, 'y': 20}, 'inside': True}],
            'target_count': 1, 'calibration': {'can_map_pixel': True}}}

    def test_annotation_page_is_served_without_a_token(self):
        with urllib.request.urlopen(self.url + '/annotation') as response:
            self.assertIn('text/html', response.headers['Content-Type'])
            body = response.read().decode()
        self.assertIn('同帧实时标注', body)
        self.assertIn('/api/annotation/frame', body)

    def test_annotation_endpoint_requires_bearer_authentication(self):
        request = urllib.request.Request(
            self.url + '/api/annotation/frame', data=b'{"targets":[]}', method='POST',
            headers={'Content-Type': 'application/json'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 401)

    def test_annotation_endpoint_returns_same_frame_transaction(self):
        with patch('bridge.gateway.exchange', side_effect=self.fake_exchange):
            request = urllib.request.Request(
                self.url + '/api/annotation/frame',
                data=json.dumps({'targets': [{'id': 'm42', 'ra_deg': 83.8, 'dec_deg': -5.4}]}).encode(),
                method='POST',
                headers={'Content-Type': 'application/json',
                         'Authorization': 'Bearer ' + TOKEN})
            with urllib.request.urlopen(request, timeout=5) as response:
                result = json.load(response)
        self.assertTrue(result['ok'])
        self.assertEqual(result['frame_id'], FRAME_ID)
        self.assertEqual(base64.b64decode(result['image_base64']), JPEG)
        self.assertEqual(result['annotation']['targets'][0]['pixel'], {'x': 10, 'y': 20})
        self.assertEqual([call['command'] for call in self.exchange_calls],
                         ['preview.snapshot', 'annotation.overlay'])


if __name__ == '__main__':
    unittest.main()
