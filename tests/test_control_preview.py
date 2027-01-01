"""Phase 1 controlled minimal live preview tests."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.control_preview import (ControlLivePreviewHTTPExtension,
                                    ControlPreviewController, classify_preview_state,
                                    validate_live_params)
from bridge.core import BridgeError, Router, Server
from bridge.gateway_control import handler_for as control_handler_for

TOKEN = 'live-preview-test-token-0123456789'
SESSION = '12345678-1234-4234-8234-123456789abc'
JPEG = b'\xff\xd8\xff\xe0fake-jpeg-body\xff\xd9'


class FakeSolves(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.active = False

    def is_active(self):
        return self.active


class FakeCamera(object):
    def __init__(self, name='Test Camera'):
        self.name = name
        self.IsOpen = True
        self.Capturing = False
        self.IsTestCamera = False

    def __str__(self):
        return self.name


class FakeAdapter(object):
    name = 'fake'

    def __init__(self, artifact_directory):
        self.artifact_directory = artifact_directory
        self.preview_lock = threading.Lock()
        self.control_priority = threading.Event()
        self.solves = FakeSolves()
        self._device_state = {'open': True, 'camera': 'Test Camera', 'generation': 1}
        self.camera_obj = FakeCamera()
        self.capture_busy_flag = False

    def capture_busy(self):
        return self.capture_busy_flag

    def camera(self):
        if self.camera_obj is None:
            raise BridgeError('no_camera', 'No camera selected')
        if not self.camera_obj.IsOpen:
            raise BridgeError('camera_disconnected', 'Selected camera is not open')
        return self.camera_obj

    def _note_device(self, camera):
        self._device_state['camera'] = str(camera)

    def invoke(self, callback):
        return callback()


class FakeFrameAdapter(FakeAdapter):
    def __init__(self, artifact_directory):
        super().__init__(artifact_directory)
        self.frame_directory = os.path.join(artifact_directory, 'frames')
        os.makedirs(self.frame_directory)
        self.frame_path = os.path.join(self.frame_directory, 'frame.jpg')
        with open(self.frame_path, 'wb') as stream:
            stream.write(JPEG)
        self.frame_error = None
        self.frame_result = None
        self.frame_calls = 0
        self.command_handlers = {
            name: (lambda params, name=name: {'command': name, 'params': params or {}})
            for name in CONTROL_ADAPTER_COMMANDS
        }

        def live_frame(params):
            self.frame_calls += 1
            if self.frame_error is not None:
                raise self.frame_error
            if self.frame_result is not None:
                return dict(self.frame_result)
            return {
                'path': self.frame_path,
                'jpeg_bytes': len(JPEG),
                'state': 'live',
                'frame_age_ms': 120,
                'exposure_ms': 500,
                'frames_remaining': 7,
                'reused': False,
                'frame_end_utc': '2026-12-24T12:00:00.0000000Z',
                'output_size': [640, 360],
            }

        self.command_handlers['live_preview.frame'] = live_frame

    def snapshot(self):
        return {'connected': True, 'camera': 'Test Camera', 'controls': {}}

    def set_control(self, name, value):
        return self.snapshot()

    def describe(self, root):
        return {'root': root, 'members': []}


class ParameterTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        self.assertEqual(validate_live_params({}), {
            'max_frames': 240, 'max_seconds': 60.0,
            'max_edge': 960, 'jpeg_quality': 72, 'auto_stretch': False})
        self.assertEqual(validate_live_params({'max_frames': 1, 'max_seconds': 1,
                                               'max_edge': 1280,
                                               'jpeg_quality': 85})['max_edge'], 1280)
        # Phase 05 comparison set uses 720 px at several JPEG qualities.
        self.assertEqual(validate_live_params({'max_edge': 720, 'jpeg_quality': 65}),
                         {'max_frames': 240, 'max_seconds': 60.0,
                          'max_edge': 720, 'jpeg_quality': 65,
                          'auto_stretch': False})
        self.assertTrue(validate_live_params({'auto_stretch': True})['auto_stretch'])
        for bad in ({'unknown': 1}, {'max_frames': 0}, {'max_frames': 601},
                    {'max_frames': True}, {'max_seconds': 0}, {'max_seconds': 121},
                    {'max_edge': 800}, {'jpeg_quality': 49}, {'jpeg_quality': 86},
                    {'jpeg_quality': True}, {'auto_stretch': 1}, {'auto_stretch': 'yes'}):
            with self.assertRaises(BridgeError) as caught:
                validate_live_params(bad)
            self.assertEqual(caught.exception.code, 'invalid_params', bad)
        with self.assertRaises(BridgeError):
            validate_live_params([])
        # Phase 12B: optional preview-session owner (non-secret client tag).
        named = validate_live_params({'owner': 'touchui-finder'})
        self.assertEqual(named['owner'], 'touchui-finder')
        self.assertEqual(validate_live_params({'owner': 'host:ui_1'})['owner'], 'host:ui_1')
        for bad in ({'owner': None}, {'owner': ''}, {'owner': 'x' * 65},
                    {'owner': 'bad owner'}, {'owner': 'bad/owner'},
                    {'owner': 5}, {'owner': True}, {'owner': ['a']}):
            with self.assertRaises(BridgeError) as caught:
                validate_live_params(bad)
            self.assertEqual(caught.exception.code, 'invalid_params', bad)

    def test_state_classification(self):
        self.assertEqual(classify_preview_state(100, 100), 'live')
        self.assertEqual(classify_preview_state(0, None), 'live')
        self.assertEqual(classify_preview_state(None, 100), 'unknown')
        self.assertEqual(classify_preview_state(10000, None), 'waiting')
        self.assertEqual(classify_preview_state(40000, None), 'stalled')
        # Long exposure: 2 s exposure still live at 2.9 s, waiting (not
        # stalled) through the bounded 15 s wait window, stalled only past it.
        self.assertEqual(classify_preview_state(2900, 2000), 'live')
        self.assertEqual(classify_preview_state(5900, 2000), 'waiting')
        self.assertEqual(classify_preview_state(15000, 2000), 'waiting')
        self.assertEqual(classify_preview_state(15001, 2000), 'stalled')
        self.assertEqual(classify_preview_state(29000, 30000), 'live')


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.adapter = FakeAdapter(self.temp.name)
        self.controller = ControlPreviewController(self.adapter)

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def test_start_status_join_stop_lifecycle(self):
        started = self.controller.start({'max_frames': 5, 'max_seconds': 10})
        self.assertEqual(started['state'], 'active')
        self.assertEqual(started['frames_remaining'], 5)
        self.assertEqual(started['camera'], 'Test Camera')
        joined = self.controller.start({'max_frames': 50, 'max_seconds': 50})
        self.assertEqual(joined['session_id'], started['session_id'])
        self.assertEqual(joined['frames_remaining'], 5)
        self.assertEqual(joined['max_frames'], 5)
        self.assertTrue(self.controller.session_active())
        self.assertEqual(self.controller.status({})['state'], 'active')
        with self.assertRaises(BridgeError) as caught:
            self.controller.stop({'session_id': 'different-session'})
        self.assertEqual(caught.exception.code, 'session_not_found')
        stopped = self.controller.stop({'session_id': started['session_id']})
        self.assertTrue(stopped['stopped'])
        self.assertEqual(self.controller.status({}), {'state': 'idle'})
        self.assertFalse(self.controller.session_active())

    def test_preview_session_ownership(self):
        self._attach_fake_capture()
        # Started by the finder device: it owns its session.
        started = self.controller.start({'max_seconds': 30, 'max_frames': 10,
                                         'owner': 'touchui-finder'})
        self.assertTrue(started['owned'])
        session_id = started['session_id']
        # Another client joining sees the same session but never owns it.
        other = self.controller.start({'max_seconds': 30, 'owner': 'browser'})
        self.assertEqual(other['session_id'], session_id)
        self.assertFalse(other['owned'])
        legacy = self.controller.start({'max_seconds': 30})
        self.assertEqual(legacy['session_id'], session_id)
        self.assertFalse(legacy['owned'])
        # A non-owner cannot stop (or hijack) the finder's preview session;
        # legacy ownerless stop calls cannot either.
        for owner in ('browser', 'other-client', None):
            params = {'session_id': session_id}
            if owner is not None:
                params['owner'] = owner
            with self.assertRaises(BridgeError) as caught:
                self.controller.stop(params)
            self.assertEqual(caught.exception.code, 'not_owner')
            self.assertTrue(self.controller.session_active())
        # The finder can only stop with its own owner tag, then the session
        # really ends; no other client's session is left behind.
        stopped = self.controller.stop({'session_id': session_id,
                                        'owner': 'touchui-finder'})
        self.assertTrue(stopped['stopped'])
        self.assertFalse(self.controller.session_active())
        # A session started by another client cannot be stopped by the finder.
        browser = self.controller.start({'max_seconds': 30, 'owner': 'browser'})
        self.assertTrue(browser['owned'])
        for owner in ('touchui-finder', None):
            params = {'session_id': browser['session_id']}
            if owner is not None:
                params['owner'] = owner
            with self.assertRaises(BridgeError) as caught:
                self.controller.stop(params)
            self.assertEqual(caught.exception.code, 'not_owner')
            self.assertTrue(self.controller.session_active())
        # The owning client can stop it; legacy no-owner callers keep working.
        self.controller.stop({'session_id': browser['session_id'], 'owner': 'browser'})
        self.assertFalse(self.controller.session_active())
        legacy_session = self.controller.start({'max_seconds': 30})
        self.assertTrue(legacy_session['owned'])
        self.controller.stop({'session_id': legacy_session['session_id']})
        self.assertFalse(self.controller.session_active())

    def test_start_auto_stretch_opt_in_hook(self):
        calls = []
        self.adapter._enable_continuous_auto_stretch_native = lambda: calls.append(True)
        self.controller.start({'max_seconds': 10})
        self.assertEqual(calls, [])
        self.controller.stop({})
        self.controller.start({'max_seconds': 10, 'auto_stretch': True})
        self.assertEqual(calls, [True])
        self.controller.stop({})

    def test_start_admission_refusals(self):
        self.adapter.control_priority.set()
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'control_priority')
        self.adapter.control_priority.clear()
        self.adapter.solves.lock.acquire()
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'busy')
        self.adapter.solves.lock.release()
        self.adapter.camera_obj.IsOpen = False
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'camera_disconnected')
        self.adapter.camera_obj.IsOpen = True
        self.adapter.camera_obj.Capturing = True
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'busy')
        self.adapter.camera_obj.Capturing = False
        self.adapter.capture_busy_flag = True
        with self.assertRaises(BridgeError) as caught:
            self.controller.start({})
        self.assertEqual(caught.exception.code, 'busy')
        self.adapter.capture_busy_flag = False

    def test_join_is_camera_and_generation_scoped(self):
        first = self.controller.start({})
        self.adapter.camera_obj.name = 'Other Camera'
        second = self.controller.start({})
        self.assertNotEqual(first['session_id'], second['session_id'])
        self.adapter._device_state['generation'] += 1
        third = self.controller.start({})
        self.assertNotEqual(second['session_id'], third['session_id'])

    def _attach_fake_capture(self):
        def capture(camera_name, generation, max_edge, jpeg_quality):
            path = os.path.join(self.temp.name, 'frames', 'x.jpg')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as stream:
                stream.write(JPEG)
            return {'cached_result': {
                'path': path, 'jpeg_bytes': len(JPEG),
                'camera': camera_name, 'output_size': [640, 360],
                'frame_age_ms': 50, 'exposure_ms': 100,
                'reused': False}}
        self.controller._acquire_native = capture

    def test_frame_budget_expiry_and_session_validation(self):
        self._attach_fake_capture()
        with self.assertRaises(BridgeError) as caught:
            self.controller.frame({'session_id': SESSION})
        self.assertEqual(caught.exception.code, 'preview_not_active')
        started = self.controller.start({'max_frames': 1, 'max_seconds': 10})
        with self.assertRaises(BridgeError) as caught:
            self.controller.frame({'session_id': SESSION})
        self.assertEqual(caught.exception.code, 'session_not_found')
        frame = self.controller.frame({'session_id': started['session_id']})
        self.assertEqual(frame['frames_remaining'], 0)
        self.assertEqual(frame['state'], 'live')
        self.assertEqual(frame['session_id'], started['session_id'])
        # Host monotonic timing fields are added for Phase 05 diagnostics;
        # reused cached frames have no encode time.
        for key in ('acquire_ms', 'total_ms', 'encode_ms'):
            self.assertIsInstance(frame[key], (int, float))
            self.assertGreaterEqual(frame[key], 0.0)
        with self.assertRaises(BridgeError) as caught:
            self.controller.frame({'session_id': started['session_id']})
        self.assertEqual(caught.exception.code, 'preview_session_exhausted')
        self.assertEqual(self.controller.status({})['state'], 'idle')

        started = self.controller.start({'max_frames': 5, 'max_seconds': 10})
        self.controller.session['deadline'] = time.monotonic() - 1
        with self.assertRaises(BridgeError) as caught:
            self.controller.frame({'session_id': started['session_id']})
        self.assertEqual(caught.exception.code, 'preview_session_expired')

    def test_frame_camera_generation_and_lock_checks(self):
        self._attach_fake_capture()
        started = self.controller.start({'max_frames': 5})
        self.adapter._device_state['generation'] += 1
        with self.assertRaises(BridgeError) as caught:
            self.controller.frame({'session_id': started['session_id']})
        self.assertEqual(caught.exception.code, 'camera_reconnected')
        started = self.controller.start({'max_frames': 5})
        self.adapter.preview_lock.acquire()
        try:
            with self.assertRaises(BridgeError) as caught:
                self.controller.frame({'session_id': started['session_id']})
            self.assertEqual(caught.exception.code, 'busy')
        finally:
            self.adapter.preview_lock.release()

    def test_session_active_tracks_start_stop_for_reload_guard(self):
        started = self.controller.start({})
        self.assertTrue(self.controller.session_active())
        self.controller.stop({'session_id': started['session_id']})
        self.assertFalse(self.controller.session_active())


class NativeExportTests(unittest.TestCase):
    def test_native_capture_scales_saves_caches_and_cleans_files(self):
        import bridge.control_preview as preview_module
        from unittest.mock import patch

        class FakeBitmap(object):
            def __init__(self, width=8, height=6, source=None):
                self.Width = width
                self.Height = height
                self.source = source
                self.disposed = False
                self.pixel_format = 'Format24bppRgb'

            def Clone(self):
                return FakeBitmap(self.Width, self.Height, self)

            def Dispose(self):
                self.disposed = True

        class FakeGraphics(object):
            def __init__(self):
                self.InterpolationMode = None
                self.disposed = False

            def DrawImage(self, source, x, y, width, height):
                self.drawn = (source, x, y, width, height)

            def Dispose(self):
                self.disposed = True

            @staticmethod
            def FromImage(image):
                return FakeGraphics()

        class FakeImageFormat(object):
            class Jpeg(object):
                Guid = 'jpeg-guid'

        class FakePixelFormat(object):
            Format24bppRgb = 'Format24bppRgb'

        end_stamp = type('EndStamp', (), {
            'ToUniversalTime': lambda self: self,
            'ToString': lambda self, fmt: '2026-12-15T12:00:00.0000000Z',
        })()

        class FakeNow(object):
            def __sub__(self, other):
                return type('Delta', (), {'TotalMilliseconds': 42.0})()

        class FakeDateTime(object):
            UtcNow = FakeNow()

        class FakeSystem(object):
            DateTime = FakeDateTime

        saved = []
        def fake_save_jpeg(image, path, quality, image_format):
            saved.append({'width': image.Width, 'height': image.Height,
                          'quality': quality})
            with open(path, 'wb') as stream:
                stream.write(JPEG)

        class FrameInfo(object):
            Width = 1280
            Height = 720
            ExposureMs = 500.0
            BitDepth = 16
            EffectiveBitDepth = 12
            ColourSpaceName = 'Raw16'
            EndTimeStamp = end_stamp

        class Frame(object):
            def __init__(self, index=7):
                self.Info = FrameInfo()
                self.Index = index
                self.Flags = 'None'

            def GetFrameBitmap(self):
                return FakeBitmap(1280, 720)

        class Reference(object):
            def __init__(self, index=7):
                self.Frame = Frame(index)
                self.disposed = False

            def Dispose(self):
                self.disposed = True

        class Value(object):
            def __init__(self, value):
                self.Value = value
                self.Available = True

        class Camera(FakeCamera):
            def __init__(self):
                super().__init__()
                self.Controls = type('Controls', (), {
                    'Binning': Value(1),
                    'DisplayBlackLevel': Value(0.0),
                    'DisplayMidLevel': Value(0.5),
                    'DisplayWhiteLevel': Value(1.0),
                    'DisplayStretchEnable': Value(1),
                })()
                self.index = 7
                self.references = []

            def GetDisplayedFrame(self):
                reference = Reference(self.index)
                self.references.append(reference)
                return reference

        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeAdapter(directory)
            adapter.camera_obj = Camera()
            controller = ControlPreviewController(adapter)
            def capture(max_edge, quality):
                acquired = controller._acquire_native('Test Camera', 1, max_edge, quality)
                if 'cached_result' in acquired:
                    return acquired['cached_result']
                return controller._encode_native(acquired)

            with patch.dict('sys.modules', {'System': FakeSystem()}), \
                 patch.object(preview_module, 'load_drawing',
                              return_value=(FakeBitmap, FakeGraphics,
                                            FakeImageFormat, FakePixelFormat)), \
                 patch.object(preview_module, 'interpolation_mode',
                              return_value=None), \
                 patch.object(preview_module, 'save_jpeg', fake_save_jpeg):
                first = capture(640, 72)
            self.assertEqual(first['output_size'], [640, 360])
            self.assertEqual(first['camera_frame_size'], [1280, 720])
            self.assertEqual(first['frame_age_ms'], 42.0)
            self.assertEqual(first['frame_index'], 7)
            self.assertEqual(first['binning'], 1)
            self.assertEqual(first['jpeg_bytes'], len(JPEG))
            self.assertFalse(first['reused'])
            self.assertTrue(os.path.isfile(first['path']))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]['width'], 640)
            self.assertEqual(saved[0]['quality'], 72)
            with patch.dict('sys.modules', {'System': FakeSystem()}), \
                 patch.object(preview_module, 'load_drawing',
                              return_value=(FakeBitmap, FakeGraphics,
                                            FakeImageFormat, FakePixelFormat)), \
                 patch.object(preview_module, 'interpolation_mode',
                              return_value=None), \
                 patch.object(preview_module, 'save_jpeg', fake_save_jpeg):
                reused = capture(640, 72)
            self.assertTrue(reused['reused'])
            self.assertEqual(reused['path'], first['path'])
            self.assertEqual(len(saved), 1)
            adapter.camera_obj.index = 8
            with patch.dict('sys.modules', {'System': FakeSystem()}), \
                 patch.object(preview_module, 'load_drawing',
                              return_value=(FakeBitmap, FakeGraphics,
                                            FakeImageFormat, FakePixelFormat)), \
                 patch.object(preview_module, 'interpolation_mode',
                              return_value=None), \
                 patch.object(preview_module, 'save_jpeg', fake_save_jpeg):
                second = capture(1280, 72)
            self.assertFalse(second['reused'])
            self.assertNotEqual(second['path'], first['path'])
            self.assertEqual(second['output_size'], [1280, 720])
            self.assertEqual(len(saved), 2)
            self.assertTrue(all(ref.disposed for ref in adapter.camera_obj.references))
            # Bounded published-file history removes the oldest files.
            old_paths = []
            for index in range(121):
                path = os.path.join(directory, 'frames', 'old-%d.jpg' % index)
                with open(path, 'wb') as stream:
                    stream.write(JPEG)
                old_paths.append(path)
                controller._remember_path(path)
            self.assertFalse(os.path.isfile(old_paths[0]))
            self.assertTrue(os.path.isfile(old_paths[-1]))


class GatewayExtensionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.adapter = FakeFrameAdapter(self.temp.name)
        self.bridge = Server(Router(TOKEN, self.adapter,
                                    allowed_commands=CONTROL_ALLOWED_COMMANDS),
                             port=0).start()
        self.http = ThreadingHTTPServer(
            ('127.0.0.1', 0),
            control_handler_for(TOKEN, self.bridge.port,
                                artifact_directory=self.temp.name))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%s' % self.http.server_port

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.bridge.stop()
        self.temp.cleanup()

    def request(self, path, bearer=None, session=None):
        headers = {}
        if bearer is not None:
            headers['Authorization'] = 'Bearer ' + bearer
        if session is not None:
            headers['X-Preview-Session'] = session
        request = urllib.request.Request(self.base + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read()

    def test_frame_route_auth_headers_and_jpeg(self):
        status, _, body = self.request('/api/live/frame')
        self.assertEqual(status, 401)
        status, _, body = self.request('/api/live/frame', bearer=TOKEN)
        self.assertEqual(status, 400)
        status, _, body = self.request('/api/live/frame', bearer=TOKEN,
                                       session=SESSION)
        self.assertEqual(status, 200, body)
        self.assertEqual(body, JPEG)
        _, headers, _ = self.request('/api/live/frame', bearer=TOKEN, session=SESSION)
        self.assertEqual(headers.get('Content-Type'), 'image/jpeg')
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        self.assertEqual(headers.get('X-Live-State'), 'live')
        self.assertEqual(headers.get('X-Frame-Age-Ms'), '120')
        self.assertEqual(headers.get('X-Exposure-Ms'), '500')
        self.assertEqual(headers.get('X-Frames-Remaining'), '7')
        self.assertEqual(headers.get('X-Preview-Width'), '640')
        self.assertEqual(headers.get('X-Preview-Height'), '360')
        self.assertEqual(headers.get('X-Frame-End-Utc'), '2026-12-24T12:00:00.0000000Z')
        self.assertEqual(headers.get('X-Live-Reused'), '0')
        self.assertEqual(self.adapter.frame_calls, 2)

    def test_frame_route_camera_geometry_headers(self):
        self.adapter.frame_result = {
            'path': self.adapter.frame_path,
            'jpeg_bytes': len(JPEG),
            'state': 'live',
            'frame_age_ms': 80,
            'exposure_ms': 500,
            'frames_remaining': 5,
            'reused': True,
            'frame_end_utc': '2026-12-24T12:00:00.0000000Z',
            'frame_index': 42,
            'output_size': [720, 540],
            'camera_frame_size': [1280, 960],
            'binning': 2,
            'crop': [32, 16, 1280, 960],
        }
        self.adapter.command_handlers['live_preview.frame'] = (
            lambda params: dict(self.adapter.frame_result))
        status, headers, _ = self.request('/api/live/frame', bearer=TOKEN,
                                          session=SESSION)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('X-Camera-Frame-Width'), '1280')
        self.assertEqual(headers.get('X-Camera-Frame-Height'), '960')
        self.assertEqual(headers.get('X-Camera-Binning'), '2')
        self.assertEqual(headers.get('X-Camera-Crop'), '32,16,1280,960')
        self.assertEqual(headers.get('X-Frame-Index'), '42')

    def test_frame_route_maps_errors_and_rejects_bad_files(self):
        with tempfile.NamedTemporaryFile(delete=False) as outside:
            outside.write(JPEG)
            outside_path = outside.name
        self.addCleanup(lambda: os.path.isfile(outside_path) and os.remove(outside_path))
        bad_cases = [
            (BridgeError('preview_session_expired', 'Expired'), 410),
            (BridgeError('preview_session_exhausted', 'Exhausted'), 410),
            (BridgeError('session_not_found', 'Missing'), 404),
            (BridgeError('busy', 'Busy'), 429),
            (BridgeError('not_owner', 'Not owner'), 429),
            (BridgeError('camera_disconnected', 'Camera'), 503),
            (BridgeError('preview_failed', 'Failed'), 502),
        ]
        for error, expected in bad_cases:
            self.adapter.frame_error = error
            status, headers, body = self.request('/api/live/frame', bearer=TOKEN,
                                                 session=SESSION)
            self.assertEqual(status, expected, error.code)
            self.assertEqual(json.loads(body.decode('utf-8'))['code'], error.code)
        self.adapter.frame_error = None
        self.adapter.frame_result = {'path': outside_path, 'jpeg_bytes': len(JPEG)}
        status, _, body = self.request('/api/live/frame', bearer=TOKEN, session=SESSION)
        self.assertEqual(status, 502)
        bad_path = os.path.join(self.adapter.frame_directory, 'bad.jpg')
        with open(bad_path, 'wb') as stream:
            stream.write(b'not-a-jpeg')
        self.adapter.frame_result = {'path': bad_path, 'jpeg_bytes': 10}
        status, _, body = self.request('/api/live/frame', bearer=TOKEN, session=SESSION)
        self.assertEqual(status, 502)
        self.adapter.frame_result = {'path': self.adapter.frame_path,
                                     'jpeg_bytes': len(JPEG) + 1}
        status, _, body = self.request('/api/live/frame', bearer=TOKEN, session=SESSION)
        self.assertEqual(status, 502)
        log = (Path(self.temp.name) / 'gateway-events.log')
        if log.exists():
            self.assertNotIn(TOKEN, log.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
