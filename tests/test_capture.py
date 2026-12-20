import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from bridge.capture import CaptureController, _native_snapshot, parse_output_format
from bridge.core import BridgeError


class FakeTask(object):
    def __init__(self):
        self.IsCompleted = False
        self.IsCanceled = False
        self.IsFaulted = False
        self.Exception = None


class FakeSource(object):
    def __init__(self):
        self.IsCancellationRequested = False
        self.disposed = False
        self.token = object()

    def Cancel(self):
        self.IsCancellationRequested = True

    def Dispose(self):
        self.disposed = True


class FakeControl(object):
    def __init__(self, value):
        self.Value = value


class FakeControls(object):
    def __init__(self, output_format):
        self.OutputFormat = FakeControl(output_format)


class FakeLimitType(object):
    TimeLimited = 'time-limited'


class FakeConfig(object):
    def __init__(self, reject_limit=False):
        self.CaptureLimitType = None
        self.CaptureLimitTime = None
        self.reject_limit = reject_limit

    def set_limit_type(self):
        pass


class FakeCamera(object):
    def __init__(self, output_format='PNG files (*.png)'):
        self.IsOpen = True
        self.Capturing = False
        self.CapturingSingleFrame = False
        self.CanStillCapture = True
        self.CanCapture = True
        self.CapturedFrameCount = 0
        self.CaptureStatus = 'Idle'
        self.DeviceName = 'Test Camera'
        self.VideoDeviceId = None
        self.Controls = FakeControls(output_format)
        self.CaptureConfig = FakeConfig()
        self.prepared = 0
        self.ran = 0
        self.stopped = 0
        self.cancelled = 0
        self.fail_prepare = None
        self.fail_run = None
        self.stop_keeps_capturing = False
        self.last_filename = None
        self.still_calls = []
        self.still_task = None
        self.still_source = None
        self.sync_still = None

    def CaptureSingleFrameToAsync(self, path, token_or_previous, previous=None):
        self.still_calls.append((path, previous if previous is not None else token_or_previous))
        self.still_task = FakeTask()
        self.still_source = FakeSource()
        return self.still_task

    def PrepareToCapture(self):
        if self.fail_prepare:
            raise RuntimeError(self.fail_prepare)
        self.prepared += 1

    def RunCapture(self):
        if self.fail_run:
            raise RuntimeError(self.fail_run)
        self.ran += 1
        self.Capturing = True
        self.last_filename = os.path.join('C:\\Captures', 'recording.avi')

    def StopCapture(self):
        self.stopped += 1
        if not self.stop_keeps_capturing:
            self.Capturing = False

    def CancelCapture(self):
        self.cancelled += 1
        self.Capturing = False

    def GetLastCaptureFilename(self):
        return self.last_filename


class FakeApplication(object):
    def __init__(self, camera, folder):
        self.SelectedCamera = camera
        self.CaptureFolder = folder

    def GetLastCaptureFilename(self):
        return self.SelectedCamera.last_filename


class Clock(object):
    def __init__(self, start=100.0):
        self.value = start

    def __call__(self):
        return self.value


class FakeDispatcher(object):
    """Run invoke callbacks synchronously like the adapter's callback helper."""

    def __call__(self, callback):
        return callback()


class GatedDispatcher(object):
    """First invoke blocks; a second thread can still call busy()/other paths."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.first = True

    def __call__(self, callback):
        if self.first:
            self.first = False
            self.entered.set()
            self.release.wait(2.0)
        return callback()


class StaleReadDispatcher(object):
    """Return a caller-supplied stale snapshot for the first native read."""

    def __init__(self, stale):
        self.stale = stale
        self.entered = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.calls = 0

    def __call__(self, callback):
        with self.lock:
            self.calls += 1
            index = self.calls
        if index == 1:
            self.entered.set()
            self.release.wait(2.0)
            return self.stale
        return callback()


class CaptureFormatTests(unittest.TestCase):
    def test_parse_output_format(self):
        self.assertEqual(parse_output_format('PNG files (*.png)')['kind'], 'still')
        self.assertEqual(parse_output_format('PNG files (*.png)')['format'], 'PNG')
        self.assertEqual(parse_output_format('FITS files (*.fits)')['extension'], '.fits')
        self.assertEqual(parse_output_format('AVI files (*.avi)')['kind'], 'video')
        self.assertEqual(parse_output_format('SER files (*.ser)')['format'], 'SER')
        self.assertIsNone(parse_output_format('JPEG files (*.jpg)')['kind'])
        self.assertIsNone(parse_output_format(None)['kind'])


class CaptureControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.camera = FakeCamera()
        self.app = FakeApplication(self.camera, self.temp.name)
        self.clock = Clock()
        def fake_still_start(camera, path):
            camera.still_calls.append((path, False))
            camera.still_task = FakeTask()
            camera.still_source = FakeSource()
            return camera.still_task, camera.still_source

        self.controller = CaptureController(
            self.app, FakeDispatcher(), clock=self.clock,
            still_starter=fake_still_start,
            limit_type_resolver=lambda: FakeLimitType,
            time_span_factory=lambda seconds: ('seconds', seconds))

    def tearDown(self):
        self.temp.cleanup()

    def assert_error(self, code, func, *args):
        with self.assertRaises(BridgeError) as ctx:
            func(*args)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

    def complete_still(self, size=12, cancel=False, fault=False):
        task = self.camera.still_task
        task.IsCompleted = True
        if cancel:
            task.IsCanceled = True
            return
        if fault:
            task.IsFaulted = True
            task.Exception = RuntimeError('sensor error')
            return
        path = self.camera.still_calls[-1][0]
        with open(path, 'wb') as handle:
            handle.write(b'x' * size)

    def test_still_async_saved_with_readback_path(self):
        result = self.controller.start_still({})
        self.assertEqual(result['still']['state'], 'capturing')
        self.assertEqual(result['still']['format'], 'PNG')
        self.assertTrue(result['still']['path'].startswith(self.temp.name))
        self.assertTrue(result['still']['path'].endswith('.png'))
        self.assertEqual(self.camera.still_calls[-1][1], False)
        self.assertTrue(self.controller.busy())
        self.complete_still(size=42)
        status = self.controller.status({})
        self.assertEqual(status['still']['state'], 'saved')
        self.assertTrue(status['still']['saved'])
        self.assertEqual(status['still']['file_size'], 42)
        self.assertTrue(status['native']['output_format_kind'] == 'still')
        self.assertFalse(self.controller.busy())
        self.assertTrue(self.camera.still_source.disposed)

    def test_still_missing_file_is_failed_not_saved(self):
        self.controller.start_still({})
        self.camera.still_task.IsCompleted = True
        status = self.controller.status({})
        self.assertEqual(status['still']['state'], 'failed')
        self.assertFalse(status['still']['saved'])
        self.assertEqual(status['still']['error'], 'capture_file_missing')

    def test_still_empty_file_is_failed(self):
        self.controller.start_still({})
        self.complete_still(size=0)
        status = self.controller.status({})
        self.assertEqual(status['still']['state'], 'failed')
        self.assertEqual(status['still']['error'], 'capture_file_empty')

    def test_still_cancel_request_is_tracked(self):
        started = self.controller.start_still({})
        capture_id = started['still']['capture_id']
        cancelled = self.controller.cancel_still({'capture_id': capture_id})
        self.assertEqual(cancelled['still']['state'], 'cancelling')
        self.assertTrue(cancelled['still']['cancelling'])
        self.assertTrue(self.camera.still_source.IsCancellationRequested)
        self.complete_still(cancel=True)
        status = self.controller.status({})
        self.assertEqual(status['still']['state'], 'cancelled')
        self.assertTrue(status['still']['cancelled'])
        self.assertFalse(status['still']['saved'])
        self.assert_error('capture_not_found', self.controller.cancel_still,
                          {'capture_id': 'missing'})

    def test_still_fault_reports_error(self):
        self.controller.start_still({})
        self.complete_still(fault=True)
        status = self.controller.status({})
        self.assertEqual(status['still']['state'], 'failed')
        self.assertIn('sensor error', status['still']['error'])

    def test_still_rejects_video_and_unknown_formats(self):
        for output in ('AVI files (*.avi)', 'SER files (*.ser)', 'JPEG files (*.jpg)'):
            self.camera.Controls.OutputFormat.Value = output
            error = self.assert_error('capture_format_unsupported', self.controller.start_still, {})
        self.camera.Controls.OutputFormat.Value = 'FITS files (*.fits)'
        started = self.controller.start_still({})
        self.assertTrue(started['still']['path'].endswith('.fits'))

    def test_still_refuses_when_camera_busy(self):
        self.camera.Capturing = True
        error = self.assert_error('busy', self.controller.start_still, {})
        self.camera.Capturing = False
        self.camera.CapturingSingleFrame = True
        error = self.assert_error('busy', self.controller.start_still, {})
        self.camera.CapturingSingleFrame = False
        self.camera.CanStillCapture = False
        error = self.assert_error('capability_unavailable', self.controller.start_still, {})

    def test_still_refuses_second_job_while_active(self):
        self.controller.start_still({})
        error = self.assert_error('busy', self.controller.start_still, {})

    def test_recording_start_stop_confirmed_time_limited(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        result = self.controller.start_recording({'duration_seconds': 30})
        self.assertEqual(result['recording']['state'], 'recording')
        self.assertTrue(result['recording']['active'])
        self.assertEqual(result['recording']['duration_seconds'], 30.0)
        self.assertEqual(result['recording']['format'], 'AVI')
        self.assertEqual(self.camera.prepared, 1)
        self.assertEqual(self.camera.ran, 1)
        self.assertEqual(self.camera.CaptureConfig.CaptureLimitType, 'time-limited')
        self.assertEqual(self.camera.CaptureConfig.CaptureLimitTime, ('seconds', 30.0))
        self.assertTrue(self.controller.busy())
        error = self.assert_error('busy', self.controller.start_recording, {'duration_seconds': 5})
        self.camera.CapturedFrameCount = 120
        self.clock.value += 5
        status = self.controller.status({})
        self.assertEqual(status['recording']['frame_count'], 120)
        self.assertEqual(status['recording']['elapsed_seconds'], 5.0)
        self.assertEqual(status['recording']['remaining_seconds'], 25.0)
        stopped = self.controller.stop_recording({})
        self.assertEqual(stopped['recording']['state'], 'stopped')
        self.assertTrue(stopped['recording']['stop_confirmed'])
        self.assertTrue(stopped['recording']['stop_requested'])
        self.assertEqual(self.camera.stopped, 1)
        self.assertFalse(self.controller.busy())
        self.assertEqual(stopped['recording']['last_filename'],
                         os.path.join('C:\\Captures', 'recording.avi'))

    def test_recording_ser_and_duration_validation(self):
        self.camera.Controls.OutputFormat.Value = 'SER files (*.ser)'
        for bad in (0, 3601, True, False, '10', None):
            error = self.assert_error('invalid_params', self.controller.start_recording, {'duration_seconds': bad})
        error = self.assert_error('invalid_params', self.controller.start_recording, {})
        started = self.controller.start_recording({'duration_seconds': 3600})
        self.assertEqual(started['recording']['format'], 'SER')

    def test_recording_rejects_still_format(self):
        error = self.assert_error('capture_format_unsupported', self.controller.start_recording, {'duration_seconds': 10})
        self.camera.Controls.OutputFormat.Value = 'FITS files (*.fits)'
        error = self.assert_error('capture_format_unsupported', self.controller.start_recording, {'duration_seconds': 10})

    def test_recording_start_failure_cleans_up_prepared_capture(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.fail_run = 'device lost'
        error = self.assert_error('recording_start_failed', self.controller.start_recording, {'duration_seconds': 10})
        self.assertIn('device lost', str(error))
        self.assertEqual(self.camera.cancelled, 1)
        self.assertFalse(self.controller.busy())
        self.assertIsNone(self.controller.recording)

    def test_recording_prepare_failure_reports_prepare(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.fail_prepare = 'busy writing'
        error = self.assert_error('recording_prepare_failed', self.controller.start_recording, {'duration_seconds': 10})
        self.assertEqual(self.camera.ran, 0)

    def test_recording_refuses_when_sharpcap_already_capturing(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.Capturing = True
        error = self.assert_error('busy', self.controller.start_recording, {'duration_seconds': 10})
        status = self.controller.status({})
        self.assertTrue(status['recording']['external'])
        self.assertEqual(status['recording']['state'], 'recording')
        self.assertTrue(status['recording']['active'])
        self.assertIs(status['recording']['capturing'], True)
        self.assertTrue(self.controller.busy())
        self.assertIs(status['native']['capturing'], True)

    def test_recording_stop_unconfirmed_stays_stopping(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.controller.start_recording({'duration_seconds': 10})
        self.camera.stop_keeps_capturing = True

        def advance(seconds):
            self.clock.value += seconds

        with mock.patch('bridge.capture.time.sleep', side_effect=advance):
            result = self.controller.stop_recording({})
        self.assertEqual(result['recording']['state'], 'stopping')
        self.assertEqual(result['recording']['stop_confirmed'], False)
        self.assertTrue(result['recording']['stop_requested'])
        self.assertTrue(result['recording']['active'])
        self.assertTrue(self.controller.busy())
        self.camera.Capturing = False
        status = self.controller.status({})
        self.assertEqual(status['recording']['state'], 'stopped')
        self.assertTrue(status['recording']['stop_confirmed'])

    def test_recording_does_not_claim_start_before_readback(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        original_run = self.camera.RunCapture

        def delayed_run():
            original_run()
            self.camera.Capturing = False

        self.camera.RunCapture = delayed_run
        result = self.controller.start_recording({'duration_seconds': 10})
        self.assertEqual(result['recording']['state'], 'starting')
        self.assertFalse(result['recording']['confirmed'])
        self.assertTrue(result['recording']['active'])
        self.clock.value += 3
        delayed = self.controller.status({})
        self.assertEqual(delayed['recording']['state'], 'start_unconfirmed')
        self.assertTrue(delayed['recording']['active'])
        self.assertTrue(delayed['recording']['start_unconfirmed'])
        self.assertTrue(self.controller.busy())
        self.camera.Capturing = True
        confirmed = self.controller.status({})
        self.assertEqual(confirmed['recording']['state'], 'recording')
        self.assertTrue(confirmed['recording']['confirmed'])
        self.assertTrue(confirmed['recording']['active'])
        self.assertFalse(confirmed['recording']['start_unconfirmed'])
        stopping = self.controller.stop_recording({})
        self.assertEqual(stopping['recording']['state'], 'stopped')
        self.assertTrue(stopping['recording']['stop_confirmed'])

    def test_recording_camera_switch_does_not_confirm_stop(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.DeviceName = 'Camera A'
        self.camera.VideoDeviceId = 'cam-a'
        self.controller.start_recording({'duration_seconds': 10})
        other = FakeCamera('AVI files (*.avi)')
        other.DeviceName = 'Camera B'
        other.VideoDeviceId = 'cam-b'
        other.Capturing = False
        self.app.SelectedCamera = other
        status = self.controller.status({})
        recording = status['recording']
        self.assertTrue(recording['active'])
        self.assertEqual(recording['state'], 'recording')
        self.assertTrue(recording['camera_changed'])
        self.assertIsNone(recording['capturing'])
        self.assertTrue(self.controller.busy())
        self.assert_error('camera_changed', self.controller.stop_recording, {})
        self.assertEqual(other.stopped, 0)
        self.assertTrue(self.controller.recording['state'] in ('starting', 'recording', 'stopping'))
        # Returning to the original camera lets its own readback confirm stop.
        self.app.SelectedCamera = self.camera
        stopped = self.controller.stop_recording({})
        self.assertEqual(stopped['recording']['state'], 'stopped')
        self.assertTrue(stopped['recording']['stop_confirmed'])
        self.assertEqual(self.camera.stopped, 1)
        self.assertFalse(self.controller.busy())

    def test_recording_same_name_replacement_is_not_the_same_camera(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.DeviceName = 'Same Name'
        self.controller.start_recording({'duration_seconds': 10})
        replacement = FakeCamera('AVI files (*.avi)')
        replacement.DeviceName = 'Same Name'
        replacement.Capturing = False
        self.app.SelectedCamera = replacement
        status = self.controller.status({})
        self.assertEqual(status['recording']['state'], 'recording')
        self.assertTrue(status['recording']['active'])
        self.assertTrue(status['recording']['camera_changed'])
        self.assert_error('camera_changed', self.controller.stop_recording, {})
        self.assertEqual(replacement.stopped, 0)

    def test_delayed_start_unconfirmed_remains_busy_until_timeout(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        original_run = self.camera.RunCapture

        def delayed_run():
            original_run()
            self.camera.Capturing = False

        self.camera.RunCapture = delayed_run
        self.controller.start_recording({'duration_seconds': 10})
        self.clock.value += 3
        status = self.controller.status({})
        self.assertEqual(status['recording']['state'], 'start_unconfirmed')
        self.assertTrue(status['recording']['active'])
        self.assertTrue(self.controller.busy())
        self.clock.value += 31
        expired = self.controller.status({})
        self.assertEqual(expired['recording']['state'], 'failed')
        self.assertFalse(expired['recording']['active'])
        self.assertFalse(self.controller.busy())

    def test_status_does_not_hold_state_lock_while_dispatcher_is_blocked(self):
        dispatcher = GatedDispatcher()
        controller = CaptureController(
            self.app, dispatcher, clock=self.clock,
            still_starter=lambda camera, path: (None, None),
            limit_type_resolver=lambda: FakeLimitType,
            time_span_factory=lambda seconds: ('seconds', seconds))
        status_result, busy_result = [], []

        def run_status():
            status_result.append(controller.status({}))

        status_thread = threading.Thread(target=run_status)
        status_thread.start()
        self.assertTrue(dispatcher.entered.wait(2.0))
        def run_busy():
            busy_result.append(controller.busy())

        busy_thread = threading.Thread(target=run_busy)
        busy_thread.start()
        busy_thread.join(1.0)
        try:
            self.assertFalse(busy_thread.is_alive(),
                             'capture.busy() deadlocked behind dispatcher invoke')
            self.assertEqual(busy_result, [False])
        finally:
            dispatcher.release.set()
            status_thread.join(2.0)
        self.assertFalse(status_thread.is_alive())
        self.assertEqual(len(status_result), 1)

    def test_stale_native_read_cannot_resurrect_stopped_recording(self):
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        self.camera.Capturing = True
        stale = _native_snapshot(self.camera, self.app)
        stale['capturing'] = True
        dispatcher = StaleReadDispatcher(stale)
        controller = CaptureController(
            self.app, dispatcher, clock=self.clock,
            limit_type_resolver=lambda: FakeLimitType,
            time_span_factory=lambda seconds: ('seconds', seconds))
        status_result = []

        def run_status():
            status_result.append(controller.status({}))

        status_thread = threading.Thread(target=run_status)
        status_thread.start()
        self.assertTrue(dispatcher.entered.wait(2.0))
        stopped = controller.stop_recording({})
        self.assertEqual(stopped['recording']['state'], 'stopped')
        self.assertTrue(stopped['recording']['stop_confirmed'])
        dispatcher.release.set()
        status_thread.join(2.0)
        self.assertFalse(status_thread.is_alive())
        self.assertEqual(len(status_result), 1)
        final = status_result[0]
        self.assertFalse(final['recording']['active'])
        self.assertEqual(final['recording']['state'], 'stopped')
        self.assertFalse(controller.busy())

    def test_stop_external_native_recording(self):
        self.camera.Controls.OutputFormat.Value = 'SER files (*.ser)'
        self.camera.Capturing = True
        result = self.controller.stop_recording({})
        self.assertEqual(result['recording']['state'], 'stopped')
        self.assertTrue(result['recording']['external'])
        self.assertTrue(result['recording']['stop_confirmed'])
        self.assertEqual(self.camera.stopped, 1)

    def test_still_and_recording_mutually_exclusive(self):
        self.controller.start_still({})
        self.camera.Controls.OutputFormat.Value = 'AVI files (*.avi)'
        error = self.assert_error('busy', self.controller.start_recording, {'duration_seconds': 10})
        self.complete_still()
        self.controller.status({})
        self.controller.recording = None
        started = self.controller.start_recording({'duration_seconds': 10})
        self.assertEqual(started['recording']['state'], 'recording')
        error = self.assert_error('busy', self.controller.start_still, {})

    def test_close_cancels_still_and_stops_recording(self):
        self.controller.start_still({})
        self.controller.close()
        self.assertTrue(self.camera.still_source.IsCancellationRequested)

    def test_sync_fallback_finishes_immediately(self):
        def sync_starter(camera, path):
            with open(path, 'wb') as handle:
                handle.write(b'abc')
            return None, None

        controller = CaptureController(
            self.app, FakeDispatcher(), clock=self.clock,
            still_starter=sync_starter)

        def sync(path, previous=False):
            with open(path, 'wb') as handle:
                handle.write(b'abc')

        self.camera.CaptureSingleFrameTo = sync
        started = controller.start_still({})
        self.assertEqual(started['still']['state'], 'saved')
        self.assertEqual(started['still']['file_size'], 3)

    def test_missing_capture_folder(self):
        self.app.CaptureFolder = ''
        error = self.assert_error('capture_folder_unavailable', self.controller.start_still, {})


if __name__ == '__main__':
    unittest.main()
