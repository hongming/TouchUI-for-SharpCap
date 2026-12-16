"""Explicit viewing-mode switch task contract (no .NET required)."""
import threading
import unittest
from pathlib import Path

from bridge.core import BridgeError
from bridge.mode import ModeController


class Binning:
    Available = Connected = ManualAvailable = True
    ReadOnly = AutoAvailable = Automatic = False

    def __init__(self, camera):
        self.camera = camera
        self.Value = '1'
        self.AvailableValues = ['1', '2']

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name == 'Value' and value in ('1', '2'):
            binning = int(value)
            resolution = getattr(self, 'camera', None) and self.camera.Resolution
            if resolution is not None:
                resolution.full = (3840 // binning, 2160 // binning)
                resolution.AvailableValues = ['%dx%d' % other for other in (
                    (3840, 2160), (1920, 1080), (1280, 720), (960, 540))]


class FullArea(object):
    def __init__(self, size):
        self.Width, self.Height = size


class Resolution:
    def __init__(self):
        self.full = (3840, 2160)
        self.Value = '3840x2160'
        self.AvailableValues = ['3840x2160', '1920x1080', '1280x720', '960x540']

    @property
    def FullArea(self):
        return FullArea(self.full)


class Camera:
    IsOpen = True
    Capturing = False

    def __init__(self):
        self.Resolution = Resolution()
        self.Binning = Binning(self)

    @property
    def Controls(self):
        return self


class Mounted(object):
    def __init__(self):
        self.camera = Camera()

    def snapshot(self):
        return {'controls': {'Binning': {'value': self.camera.Binning.Value}}}

    def frame(self):
        return {'available': True, 'width': 1280, 'height': 720,
                'binning': self.camera.Binning.Value, 'frame_index': 7}

    def controller(self, lock=None):
        return ModeController(lambda callback: callback(), lambda: self.camera,
                              self.snapshot, self.frame, lock or threading.RLock(),
                              lambda: False, lambda: False)


class ModeTests(unittest.TestCase):
    def test_switch_writes_binning_and_restores_full_area(self):
        mounted = Mounted()
        result = mounted.controller().start({'request_id': 'switch-0001', 'mode': 'smooth'})
        self.assertEqual(result['state'], 'written')
        self.assertEqual(mounted.camera.Binning.Value, '2')
        # The ASI-style fake reports FullArea in binned coordinates at
        # Binning 2; the Resolution control still needs the unbinned full-area
        # spelling 3840x2160 to deliver the full 1920x1080 binned frame.
        self.assertEqual(mounted.camera.Resolution.Value, '3840x2160')
        self.assertEqual(result['expected']['binning'], 2)
        self.assertEqual(result['expected']['width'], 1920)
        self.assertEqual(result['expected']['height'], 1080)
        self.assertTrue(result['capture_area']['ok'])

    def test_same_request_id_never_repeats_the_write(self):
        mounted = Mounted()
        controller = mounted.controller()
        first = controller.start({'request_id': 'switch-0002', 'mode': 'hd'})
        second = controller.start({'request_id': 'switch-0002', 'mode': 'hd'})
        self.assertEqual(first['started_utc'], second['started_utc'])
        self.assertEqual(second['steps'], first['steps'])
        self.assertEqual(second['state'], 'written')

    def test_other_request_id_is_refused_while_running(self):
        mounted = Mounted()
        controller = mounted.controller()
        controller.current = {'request_id': 'running-1', 'state': 'running'}
        with self.assertRaises(BridgeError) as error:
            controller.start({'request_id': 'switch-0003', 'mode': 'smooth'})
        self.assertEqual(error.exception.code, 'busy')

    def test_status_reports_unknown_request(self):
        status = Mounted().controller().status({'request_id': 'missing-01'})
        self.assertEqual(status['state'], 'unknown')

    def test_confirm_uses_real_frame_geometry(self):
        mounted = Mounted()
        controller = mounted.controller()
        controller.start({'request_id': 'switch-0004', 'mode': 'smooth'})
        done = controller.confirm({'request_id': 'switch-0004', 'width': 1920,
                                   'height': 1080, 'binning': 2})
        self.assertEqual(done['state'], 'done')
        with self.assertRaises(BridgeError):
            controller.confirm({'request_id': 'switch-0005', 'width': 1,
                                'height': 1, 'binning': 2})
        mounted2 = Mounted()
        controller2 = mounted2.controller()
        controller2.start({'request_id': 'switch-0006', 'mode': 'hd'})
        failed = controller2.confirm({'request_id': 'switch-0006', 'width': 1920,
                                      'height': 1080, 'binning': 2})
        self.assertEqual(failed['state'], 'failed')
        self.assertIn('frame_geometry', failed['error'])
        self.assertEqual(failed['confirmed'], {'width': 1920, 'height': 1080, 'binning': 2})

    def test_failure_records_actual_state_without_retry(self):
        mounted = Mounted()
        writes = []

        class Broken(Camera):
            IsOpen = True
            Res = None

        camera = Broken()
        camera.Binning = Binning(camera)
        camera.Binning.AvailableValues = []
        mounted.camera = camera
        controller = ModeController(lambda callback: callback(), lambda: camera,
                                    mounted.snapshot, mounted.frame, threading.RLock(),
                                    lambda: False, lambda: False)
        result = controller.start({'request_id': 'switch-0007', 'mode': 'smooth'})
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['error'])
        self.assertIsNotNone(result['after'])

    def test_control_write_does_not_restore_area(self):
        source = (Path(__file__).resolve().parents[1] / 'bridge' / 'sharpcap_control.py').read_text()
        start = source.index('def _set_control(')
        end = source.index('def reload_adapter(', start)
        block = source[start:end]
        self.assertIn('read_capture_area', block)
        self.assertNotIn('reset_capture_area', block)


if __name__ == '__main__':
    unittest.main()
