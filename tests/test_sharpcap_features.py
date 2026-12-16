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


class ReticuleItem(object):
    def __init__(self, name):
        self.Name = name


class Reticules(object):
    def __init__(self, names=('No Reticule', 'Circle', 'Alternative Crosshair',
                              'Single Crosshair'), selected='Circle'):
        self.items = [ReticuleItem(name) for name in names]
        self.Count = len(self.items)
        self._selected = self.by_name(selected)
        self.IsVisible = self._selected.Name != 'No Reticule'

    def by_name(self, name):
        for item in self.items:
            if item.Name == name:
                return item
        return None

    def __getitem__(self, index):
        return self.items[index]

    @property
    def SelectedReticule(self):
        return self._selected

    @SelectedReticule.setter
    def SelectedReticule(self, item):
        if self.allow_select is False:
            return
        self._selected = item
        self.IsVisible = item.Name != 'No Reticule'


class Application(object):
    def __init__(self):
        self.SelectedCamera = object()
        self.DeepSkyAnnotation = Annotation()
        self.PixelPositionProvider = Provider()
        self.Reticules = Reticules()
        # Fakes mirror SharpCap's public reticule collection so the controller
        # can be tested without touching SharpCap or any mount.
        self.Reticules.allow_select = True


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

    def test_reticule_status_reads_without_changing_selection(self):
        controller, app = self.controller()
        status = controller.reticule_status({})
        self.assertTrue(status['available'])
        self.assertFalse(status['active'])
        self.assertEqual(status['selected'], 'Circle')
        self.assertTrue(status['visible'])
        self.assertTrue(status['crosshair_available'])
        self.assertTrue(status['no_reticule_available'])
        self.assertEqual(app.Reticules.SelectedReticule.Name, 'Circle')
        self.assertFalse(hasattr(app, 'Mounts'))

    def test_reticule_toggle_enables_alternative_crosshair_and_restores_no_reticule(self):
        controller, app = self.controller()
        enabled = controller.reticule_set({'enabled': True})
        self.assertTrue(enabled['active'])
        self.assertEqual(enabled['selected'], 'Alternative Crosshair')
        self.assertTrue(enabled['visible'])
        self.assertEqual(app.Reticules.SelectedReticule.Name, 'Alternative Crosshair')
        self.assertFalse(hasattr(app, 'Mounts'))

        disabled = controller.reticule_set({'enabled': False})
        self.assertFalse(disabled['active'])
        self.assertEqual(disabled['selected'], 'No Reticule')
        self.assertFalse(disabled['visible'])
        self.assertEqual(app.Reticules.SelectedReticule.Name, 'No Reticule')
        self.assertFalse(hasattr(app, 'Mounts'))

    def test_reticule_status_reports_active_only_for_visible_alternative_crosshair(self):
        controller, app = self.controller()
        app.Reticules.SelectedReticule = app.Reticules.by_name('Single Crosshair')
        self.assertFalse(controller.reticule_status({})['active'])
        app.Reticules.SelectedReticule = app.Reticules.by_name('Alternative Crosshair')
        self.assertTrue(controller.reticule_status({})['active'])
        app.Reticules.IsVisible = False
        self.assertFalse(controller.reticule_status({})['active'])

    def test_reticule_set_rejects_bad_parameters(self):
        controller, app = self.controller()
        for params in ({}, {'enabled': 1}, {'enabled': 'true'},
                       {'enabled': True, 'mode': 'Alternative Crosshair'}):
            with self.assertRaises(BridgeError) as caught:
                controller.reticule_set(params)
            self.assertEqual(caught.exception.code, 'invalid_params', params)
        with self.assertRaises(BridgeError) as caught:
            controller.reticule_status({'enabled': True})
        self.assertEqual(caught.exception.code, 'invalid_params')
        self.assertEqual(app.Reticules.SelectedReticule.Name, 'Circle')

    def test_reticule_commands_report_unavailable_without_reticules(self):
        app = Application()
        app.Reticules = None
        controller, _ = self.controller(app)
        status = controller.reticule_status({})
        self.assertFalse(status['available'])
        self.assertFalse(status['active'])
        with self.assertRaises(BridgeError) as caught:
            controller.reticule_set({'enabled': True})
        self.assertEqual(caught.exception.code, 'unsupported')

    def test_reticule_set_requires_both_alternative_crosshair_and_no_reticule(self):
        for names, selected, enabled in (
                (('Circle', 'Single Crosshair'), 'Circle', False),
                (('Alternative Crosshair',), 'Alternative Crosshair', False),
                (('No Reticule',), 'No Reticule', True)):
            app = Application()
            app.Reticules = Reticules(names=names, selected=selected)
            app.Reticules.allow_select = True
            controller, _ = self.controller(app)
            self.assertFalse(controller.reticule_status({})['available'])
            with self.assertRaises(BridgeError) as caught:
                controller.reticule_set({'enabled': enabled})
            self.assertEqual(caught.exception.code, 'unsupported')
            self.assertEqual(app.Reticules.SelectedReticule.Name, selected)

    def test_reticule_set_verifies_sharpcap_actually_switched(self):
        controller, app = self.controller()
        app.Reticules.allow_select = False
        with self.assertRaises(BridgeError) as caught:
            controller.reticule_set({'enabled': True})
        self.assertEqual(caught.exception.code, 'reticule_failed')
        self.assertEqual(app.Reticules.SelectedReticule.Name, 'Circle')


if __name__ == '__main__':
    unittest.main()
