"""Unit tests for SharpCap-native annotation controls.

These run in CPython with fakes; the real IronPython calls are exercised on the
Windows host.  The important contract is that the controller never moves the
mount or changes Tracking.
"""
import unittest

from bridge.core import BridgeError
from bridge.sharpcap_features import SharpCapFeatureController


class Annotation(object):
    def __init__(self):
        self.HasPlateSolveInfo = True
        self.IsActive = False
        self.activations = 0
        self.deactivations = 0
        self.nearby = 0
        self.glob = 0

    def Activate(self):
        self.activations += 1
        self.IsActive = True

    def Deactivate(self):
        self.deactivations += 1
        self.IsActive = False

    def StartPlateSolveNearby(self):
        self.nearby += 1

    def StartPlateSolveGlobal(self):
        self.glob += 1


class Provider(object):
    def __init__(self):
        self.FailureMessage = None

    def CanMapPixel(self):
        return True

    def CanGoto(self):
        return True

    def DescribePlateSolveInfo(self):
        return 'M42 solved'


class Application(object):
    def __init__(self):
        self.SelectedCamera = object()
        self.DeepSkyAnnotation = Annotation()
        self.PixelPositionProvider = Provider()


class SharpCapFeatureTests(unittest.TestCase):
    def controller(self, app=None):
        app = app or Application()
        return SharpCapFeatureController(app, lambda callback: callback()), app

    def test_status_reports_native_annotation_and_mapping(self):
        controller, app = self.controller()
        status = controller.status({})
        self.assertTrue(status['available'])
        self.assertFalse(status['active'])
        self.assertTrue(status['has_plate_solve_info'])
        self.assertTrue(status['can_map_pixel'])
        self.assertTrue(status['can_goto'])
        self.assertEqual(status['describe'], 'M42 solved')

    def test_start_nearby_triggers_sharpcap_and_never_touches_mount(self):
        controller, app = self.controller()
        result = controller.start({'mode': 'nearby'})
        self.assertTrue(result['started'])
        self.assertEqual(result['mode'], 'nearby')
        self.assertEqual(app.DeepSkyAnnotation.nearby, 1)
        self.assertEqual(app.DeepSkyAnnotation.glob, 0)
        self.assertEqual(app.DeepSkyAnnotation.activations, 1)
        self.assertTrue(result['status']['active'])
        self.assertFalse(hasattr(app, 'Mounts'))

    def test_start_global_triggers_global_solve(self):
        controller, app = self.controller()
        controller.start({'mode': 'global'})
        self.assertEqual(app.DeepSkyAnnotation.glob, 1)
        self.assertEqual(app.DeepSkyAnnotation.nearby, 0)

    def test_stop_closes_annotation_without_touching_mount(self):
        controller, app = self.controller()
        controller.start({'mode': 'nearby'})
        self.assertTrue(controller.status({})['active'])
        result = controller.stop({})
        self.assertTrue(result['closed'])
        self.assertFalse(result['status']['active'])
        self.assertEqual(app.DeepSkyAnnotation.deactivations, 1)
        self.assertFalse(hasattr(app, 'Mounts'))

    def test_start_still_solves_when_activate_is_not_exposed(self):
        app = Application()
        app.DeepSkyAnnotation.Activate = None
        controller, _ = self.controller(app)
        result = controller.start({'mode': 'nearby'})
        self.assertTrue(result['started'])
        self.assertEqual(app.DeepSkyAnnotation.nearby, 1)

    def test_start_requires_camera_and_annotation(self):
        controller, app = self.controller()
        app.SelectedCamera = None
        with self.assertRaises(BridgeError) as caught:
            controller.start({'mode': 'nearby'})
        self.assertEqual(caught.exception.code, 'no_camera')

        app = Application()
        app.DeepSkyAnnotation = None
        controller, _ = self.controller(app)
        with self.assertRaises(BridgeError) as caught:
            controller.start({'mode': 'nearby'})
        self.assertEqual(caught.exception.code, 'annotation_unavailable')

    def test_start_rejects_unknown_parameters(self):
        controller, _ = self.controller()
        with self.assertRaises(BridgeError) as caught:
            controller.start({'mode': 'nearby', 'goto': True})
        self.assertEqual(caught.exception.code, 'invalid_params')
        with self.assertRaises(BridgeError) as caught:
            controller.start({'mode': 'sideways'})
        self.assertEqual(caught.exception.code, 'invalid_params')


if __name__ == '__main__':
    unittest.main()
