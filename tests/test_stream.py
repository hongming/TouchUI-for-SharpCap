import base64
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from bridge.gateway import handler_for
from bridge.stream import LatestFrames, bridge_capture

JPEG = b'\xff\xd8test-binary-frame\xff\xd9'
TOKEN = 'stream-test-token-123456'


class StreamTests(unittest.TestCase):
    def test_reconnecting_viewer_waits_for_current_capture(self):
        release = threading.Event()
        counter = 0
        def capture():
            nonlocal counter
            counter += 1
            if counter > 1:
                release.wait(2)
            return JPEG, {'frame_identity': counter}
        frames = LatestFrames(capture, fps=1)
        try:
            with frames.subscribe():
                first = frames.wait(timeout=2)
            with frames.subscribe():
                self.assertIsNone(frames.wait(timeout=0.02))
                release.set()
                self.assertGreater(frames.wait(timeout=2)[0], first[0])
        finally:
            release.set()
            frames.stop()

    def test_slow_consumer_skips_to_latest_frame(self):
        counter = 0

        def capture():
            nonlocal counter
            counter += 1
            return JPEG, {'frame_identity': counter}
        frames = LatestFrames(capture, fps=100)
        try:
            with frames.subscribe():
                first = frames.wait(timeout=2)
                self.assertIsNotNone(first)
                latest = frames.wait(after=first[0] + 3, timeout=2)
                self.assertGreaterEqual(latest[0], first[0] + 4)
                self.assertEqual(frames.wait(after=first[0], timeout=0)[0], latest[0])
            self.assertEqual(frames.status()['viewers'], 0)
        finally:
            frames.stop()

    def test_viewer_limit_and_error_status(self):
        def fail():
            raise ValueError('camera disconnected')
        frames = LatestFrames(fail, fps=100, max_viewers=1)
        try:
            with frames.subscribe():
                with self.assertRaises(RuntimeError):
                    with frames.subscribe():
                        pass
                self.assertIsNone(frames.wait(timeout=0.1))
                self.assertEqual(frames.status()['error'], 'camera disconnected')
        finally:
            frames.stop()

    def test_last_viewer_clears_cached_frame_and_availability(self):
        frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1]}), fps=100)
        try:
            with frames.subscribe():
                self.assertIsNotNone(frames.wait(timeout=2))
                status = frames.status()
                self.assertIsNotNone(status['latest'])
                self.assertTrue(status['available'])
            time.sleep(0.05)
            status = frames.status()
            self.assertEqual(status['viewers'], 0)
            self.assertIsNone(status['latest'])
            self.assertFalse(status['available'])
        finally:
            frames.stop()

    def test_last_session_id_tracks_published_frame(self):
        frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1],
                                              'preview_session_id': 'session-a'}))
        try:
            with frames.subscribe():
                self.assertIsNotNone(frames.wait(timeout=2))
                self.assertEqual(frames.last_session_id(), 'session-a')
            self.assertEqual(frames.last_session_id(), 'session-a')
        finally:
            frames.stop()

    def test_capture_error_invalidates_cached_frame(self):
        state = {'fail': False, 'count': 0}

        def capture():
            state['count'] += 1
            if state['fail']:
                raise ValueError('camera disconnected')
            return JPEG, {'frame_identity': [state['count']]}
        frames = LatestFrames(capture, fps=100)
        try:
            with frames.subscribe():
                first = frames.wait(timeout=2)
                self.assertIsNotNone(first)
                state['fail'] = True
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and frames.failure() is None:
                    time.sleep(0.01)
                self.assertEqual(frames.failure(), 'camera disconnected')
                status = frames.status()
                self.assertIsNone(status['latest'])
                self.assertFalse(status['available'])
                self.assertIsNone(frames.wait(after=first[0], timeout=0.1))
                state['fail'] = False
                recovered = frames.wait(after=first[0], timeout=2)
                self.assertIsNotNone(recovered)
                self.assertGreater(recovered[0], first[0])
                self.assertTrue(frames.status()['available'])
        finally:
            frames.stop()

    def test_two_transport_timeouts_keep_the_stream_then_fail_bounded(self):
        calls = []
        block = threading.Event()

        def capture():
            n = len(calls)
            calls.append(n)
            if n == 0:
                return JPEG, {'frame_identity': 'first'}
            if n >= 3:
                block.wait(2)
            raise TimeoutError('timed out')
        frames = LatestFrames(capture, fps=50)
        try:
            with frames.subscribe():
                self.assertIsNotNone(frames.wait(timeout=2))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and len(calls) < 3:
                    time.sleep(0.01)
                # Two consecutive timeouts keep the last frame and the stream.
                self.assertIsNone(frames.failure())
                self.assertIsNotNone(frames.status()['latest'])
                block.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and frames.failure() is None:
                    time.sleep(0.01)
                self.assertIn('timed out', frames.failure())
                self.assertIsNone(frames.status()['latest'])
                self.assertIsNone(frames.wait(after=0, timeout=0.05))
        finally:
            block.set()
            frames.stop()

    def test_last_viewer_invokes_idle_callback_once(self):
        calls = []
        frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1]}), fps=100,
                              on_idle=lambda: calls.append(1))
        try:
            with frames.subscribe():
                self.assertIsNotNone(frames.wait(timeout=2))
            self.assertEqual(calls, [1])
            # The producer remains idle; no repeated callback without a new viewer.
            time.sleep(0.1)
            self.assertEqual(calls, [1])
        finally:
            frames.stop()

    def test_one_of_two_viewers_leaving_does_not_invoke_idle(self):
        calls = []
        frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1]}), fps=100,
                              on_idle=lambda: calls.append(1))
        try:
            first = frames.subscribe()
            second = frames.subscribe()
            first.__enter__(); second.__enter__()
            self.assertIsNotNone(frames.wait(timeout=2))
            first.__exit__(None, None, None)
            time.sleep(0.05)
            self.assertEqual(calls, [])
            self.assertEqual(frames.status()['viewers'], 1)
            second.__exit__(None, None, None)
            self.assertEqual(calls, [1])
        finally:
            frames.stop()

    def test_capture_rejects_unexpected_file_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'artifacts'
            root.mkdir()
            unexpected = Path(directory) / 'other.jpg'
            unexpected.write_bytes(JPEG)
            def rpc(*args, **kwargs):
                return {'ok': True, 'result': {'backend': 'GetDisplayedFrame',
                        'frame_identity': [1], 'path': str(unexpected),
                        'jpeg_bytes': len(JPEG)}}
            capture = bridge_capture(TOKEN, 8765, root, rpc)
            with self.assertRaisesRegex(ValueError, 'unexpected preview path'):
                capture()

    def test_capture_reads_returned_unique_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frames = root / 'frames'
            frames.mkdir()
            frame = frames / 'preview-abc.jpg'
            frame.write_bytes(JPEG)
            def rpc(*args, **kwargs):
                return {'ok': True, 'result': {'backend': 'GetDisplayedFrame',
                        'frame_identity': [1], 'path': str(frame),
                        'jpeg_bytes': len(JPEG)}}
            jpeg, metadata = bridge_capture(TOKEN, 8765, root, rpc)()
            self.assertEqual(jpeg, JPEG)
            self.assertEqual(metadata['frame_identity'], [1])

    def test_capture_rejects_size_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frame = root / 'preview-abc.jpg'
            frame.write_bytes(JPEG)
            def rpc(*args, **kwargs):
                return {'ok': True, 'result': {'backend': 'GetDisplayedFrame',
                        'frame_identity': [1], 'path': str(frame),
                        'jpeg_bytes': len(JPEG) + 1}}
            with self.assertRaisesRegex(ValueError, 'size does not match'):
                bridge_capture(TOKEN, 8765, root, rpc)()


class LiveViewTimingTests(unittest.TestCase):
    def test_latest_frames_poll_rate_is_configurable(self):
        frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1]}), fps=12)
        try:
            self.assertEqual(frames.status()['target_poll_fps'], 12)
        finally:
            frames.stop()

    def test_capture_records_stage_timings_and_same_host_frame_age(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frame = root / 'preview-timing.jpg'
            frame.write_bytes(JPEG)
            def rpc(*args, **kwargs):
                return {'ok': True, 'result': {'backend': 'GetDisplayedFrame',
                        'frame_identity': [1], 'path': str(frame),
                        'jpeg_bytes': len(JPEG),
                        'frame_end_utc': '2026-12-07T00:00:00.1234567Z'}}
            jpeg, metadata = bridge_capture(TOKEN, 8765, root, rpc)()
            self.assertEqual(jpeg, JPEG)
            for key in ('gateway_exchange_ms', 'gateway_read_ms',
                        'gateway_capture_ms', 'gateway_frame_age_ms'):
                self.assertIn(key, metadata)
            self.assertGreater(metadata['gateway_frame_age_ms'], 0)


class PreviewHTTPTests(unittest.TestCase):
    def setUp(self):
        self.frames = LatestFrames(lambda: (JPEG, {
            'frame_identity': [1], 'camera_frame_size': [3840, 2160],
            'output_size': [1280, 720], 'binning': '1'}))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(TOKEN, 0, self.frames))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:%s' % self.server.server_port

    def tearDown(self):
        self.frames.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path):
        return urllib.request.Request(self.url + path, headers={'Authorization': 'Bearer ' + TOKEN})

    def test_health_reports_gateway_build(self):
        with urllib.request.urlopen(self.url + '/health') as response:
            body = json.load(response)
        self.assertEqual(body['gateway'], 'up')
        self.assertTrue(body['build'])
        self.assertIn('nonblocking-admission', body['features'])

    def test_preview_requires_authentication(self):
        for path in ('/api/preview.jpg', '/api/preview.mjpeg', '/api/preview/status'):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(self.url + path)
            self.assertEqual(error.exception.code, 401)
        self.assertEqual(self.frames.status()['polls'], 0)

    def test_jpeg_and_mjpeg_preserve_binary_payload(self):
        with urllib.request.urlopen(self.request('/api/preview.jpg'), timeout=2) as response:
            self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
            self.assertEqual(response.read(), JPEG)
        with urllib.request.urlopen(self.request('/api/preview.mjpeg'), timeout=2) as response:
            # WebKit cancels multipart/x-mixed-replace fetch bodies; the page
            # parses the --frame boundaries, so a generic binary type is used.
            self.assertEqual(response.headers['Content-Type'], 'application/octet-stream')
            self.assertEqual(response.readline(), b'--frame\r\n')
            headers = {}
            while True:
                line = response.readline()
                if line == b'\r\n':
                    break
                key, value = line.decode().strip().split(': ', 1)
                headers[key] = value
            self.assertEqual(headers['X-Camera-Width'], '3840')
            self.assertEqual(headers['X-Camera-Height'], '2160')
            self.assertEqual(headers['X-Preview-Width'], '1280')
            self.assertEqual(headers['X-Preview-Height'], '720')
            self.assertEqual(headers['X-Camera-Binning'], '1')
            self.assertEqual(response.read(int(headers['Content-Length'])), JPEG)
        with urllib.request.urlopen(self.request('/api/preview/status')) as response:
            self.assertGreaterEqual(json.load(response)['sequence'], 1)


class StillHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.jpeg = self.root / 'still-full.jpg'
        self.jpeg.write_bytes(JPEG)
        self.frames = LatestFrames(lambda: (JPEG, {'frame_identity': [1]}))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0),
                                          handler_for(TOKEN, 8765, self.frames, self.root))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:%s/api/preview/still' % self.server.server_port

    def tearDown(self):
        self.frames.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def post(self):
        request = urllib.request.Request(self.url, data=b'{}', method='POST',
                                         headers={'Authorization': 'Bearer ' + TOKEN,
                                                  'Content-Type': 'application/json'})
        return urllib.request.urlopen(request, timeout=10)

    def result(self):
        return {'ok': True, 'result': {
            'path': str(self.jpeg), 'jpeg_bytes': len(JPEG), 'camera': 'ASI585',
            'frame_id': '["ASI585",42]', 'frame_index': 42,
            'camera_frame_size': [3840, 2160], 'saved_image_size': [3840, 2160],
            'output_size': [3840, 2160], 'binning': '1', 'full_resolution': True,
            'captured_utc': '2026-12-07T00:00:00Z'}}

    def test_still_requires_authentication(self):
        request = urllib.request.Request(self.url, data=b'{}', method='POST')
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(error.exception.code, 401)
        self.assertEqual(self.frames.status()['polls'], 0)

    def test_full_resolution_still_returns_image_and_metadata(self):
        with patch('bridge.gateway.exchange', return_value=self.result()) as exchange:
            with self.post() as response:
                self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                meta = json.loads(base64.b64decode(response.headers['X-Still-Meta']))
                self.assertEqual(response.read(), JPEG)
        self.assertTrue(meta['still'])
        self.assertTrue(meta['full_resolution'])
        self.assertEqual(meta['output_size'], [3840, 2160])
        self.assertEqual(meta['binning'], '1')
        self.assertEqual(exchange.call_args[0][2]['command'], 'preview.still')

    def test_still_stops_session_before_capture_even_with_a_viewer(self):
        with self.frames.subscribe():
            with patch('bridge.gateway.exchange', return_value=self.result()) as exchange:
                with self.post() as response:
                    self.assertEqual(response.read(), JPEG)
        commands = [call.args[2]['command'] for call in exchange.call_args_list]
        self.assertEqual(commands, ['preview.session.stop', 'preview.still'])

    def test_active_session_error_is_reported(self):
        with patch('bridge.gateway.exchange', return_value={
                'ok': False, 'error': {'code': 'preview_session_active',
                                       'message': 'Stop the live preview session'}}):
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.post()
        self.assertEqual(error.exception.code, 409)


if __name__ == '__main__':
    unittest.main()
