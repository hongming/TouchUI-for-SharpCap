import unittest
import types

from bridge.controls import (control_metadata, read_capture_area,
                            reset_capture_area, write_control)
from bridge.core import BridgeError


class Control:
    Available = Connected = ManualAvailable = True
    ReadOnly = AutoAvailable = Automatic = False
    Value = 12.5
    Minimum, Maximum, Step = 0, 100, 1
    GainType = 'TestGain'
    ExposureMs, MinExposureMs, MaxExposureMs, ResolutionMs = 8000, 1, 10000, 0.1


class ControlTests(unittest.TestCase):
    def test_exposure_uses_ms_instead_of_raw_driver_units(self):
        control = Control()
        self.assertEqual(control_metadata('Exposure', control)['value'], 8000)
        write_control('Exposure', control, 1000)
        self.assertEqual(control.ExposureMs, 1000)
        self.assertEqual(control.Value, 12.5)

    def test_gain_uses_native_value(self):
        control = Control()
        write_control('Gain', control, 25)
        self.assertEqual(control_metadata('Gain', control)['value'], 25)

    def test_rejects_unavailable_disconnected_readonly_and_automatic(self):
        for attr, value, code in [('Available', False, 'unsupported'),
                                  ('Connected', False, 'unsupported'),
                                  ('ReadOnly', True, 'read_only'),
                                  ('ManualAvailable', False, 'read_only'),
                                  ('Automatic', True, 'auto_enabled')]:
            control = Control()
            control.AutoAvailable = True
            setattr(control, attr, value)
            with self.assertRaises(BridgeError) as error:
                write_control('Gain', control, 25)
            self.assertEqual(error.exception.code, code)
            self.assertEqual(control.Value, 12.5)

    def test_rejects_out_of_range_and_unmapped_enums(self):
        control = Control()
        with self.assertRaises(BridgeError):
            write_control('Gain', control, 101)
        control.Value = '1x1'
        control.AvailableValues = ['1x1', '2x2']
        with self.assertRaises(BridgeError):
            write_control('Binning', control, 2)

    def test_discrete_binning_does_not_access_numeric_range(self):
        class Discrete(Control):
            Value = '1'
            AvailableValues = ['1', '2', '3', '4']
            @property
            def Minimum(self):
                raise RuntimeError('Driver proxy has no Minimum')
        metadata = control_metadata('Binning', Discrete())
        self.assertEqual(metadata['available_values'], ['1', '2', '3', '4'])
        self.assertTrue(metadata['numeric_write_supported'])
        control = Discrete()
        write_control('Binning', control, 2)
        self.assertEqual(control.Value, '2')
        for value in (0, 5, 1.5, True, float('nan')):
            with self.assertRaises(BridgeError):
                write_control('Binning', control, value)
        self.assertEqual(control.Value, '2')

    def test_colour_space_requires_an_advertised_string(self):
        control = Control()
        control.AvailableValues = ['RAW8', 'RAW16', 'RGB24']
        control.Value = 'RGB24'
        write_control('ColourSpace', control, 'RAW16')
        self.assertEqual(control.Value, 'RAW16')
        for value in ('unknown', 1, None):
            with self.assertRaises(BridgeError):
                write_control('ColourSpace', control, value)
        self.assertEqual(control.Value, 'RAW16')


class Area:
    def __init__(self, width, height):
        self.Width, self.Height = width, height


class Resolution:
    def __init__(self, value, full, values=None):
        self.Value = value
        self.FullArea = full
        self.AvailableValues = values if values is not None else [
            '%dx%d' % (full.Width, full.Height)]


class Camera:
    class Controls:
        pass

    def __init__(self, resolution):
        self.Controls.Resolution = resolution


class CaptureAreaTests(unittest.TestCase):
    def test_resets_capture_area_to_the_advertised_full_size(self):
        resolution = Resolution('1920x1080', Area(3840, 2160),
                                ['3840x2160', '1920x1080'])
        report = reset_capture_area(Camera(resolution))
        self.assertTrue(report['ok'])
        self.assertTrue(report['changed'])
        self.assertEqual(report['previous'], '1920x1080')
        self.assertEqual(resolution.Value, '3840x2160')

    def test_binned_full_area_uses_unbinned_advertised_size(self):
        # The ASI585 reports FullArea 1920x1080 at Binning 2 while the
        # Resolution control still accepts 3840x2160 for the full binned frame.
        resolution = Resolution('1920x1080', Area(1920, 1080),
                                ['3840x2160', '1920x1080'])
        camera = Camera(resolution)
        camera.Controls.Binning = types.SimpleNamespace(Value='2')
        report = reset_capture_area(camera)
        self.assertTrue(report['ok'])
        self.assertEqual(resolution.Value, '3840x2160')
        self.assertEqual(report['target'], '3840x2160')
        self.assertEqual(report['full_width'], 1920)
        area = read_capture_area(camera)
        self.assertEqual(area['full'], '1920x1080')
        self.assertEqual(area['full_width'], 1920)

    def test_full_area_is_not_rewritten_when_already_full(self):
        resolution = Resolution('3840x2160', Area(3840, 2160))
        report = reset_capture_area(Camera(resolution))
        self.assertTrue(report['ok'])
        self.assertFalse(report['changed'])
        self.assertEqual(resolution.Value, '3840x2160')

    def test_missing_resolution_control_is_reported_as_unavailable(self):
        class Empty:
            class Controls:
                pass
        self.assertEqual(reset_capture_area(Empty()), {'ok': True, 'available': False})

    def test_unrecognised_advertised_formats_are_left_alone(self):
        resolution = Resolution('1920x1080', Area(3840, 2160), ['Full', '1920x1080'])
        report = reset_capture_area(Camera(resolution))
        self.assertTrue(report['ok'])
        self.assertFalse(report['changed'])
        self.assertEqual(report['skipped'], 'full area not in an advertised WxH form')
        self.assertEqual(resolution.Value, '1920x1080')

    def test_equivalent_spelling_is_used_when_advertised(self):
        resolution = Resolution('1920x1080', Area(3840, 2160),
                                ['3840 × 2160', '1920x1080'])
        report = reset_capture_area(Camera(resolution))
        self.assertTrue(report['ok'])
        self.assertTrue(report['changed'])
        self.assertEqual(resolution.Value, '3840 × 2160')

    def test_full_area_failure_is_reported_without_raising(self):
        class Broken:
            Value = '1920x1080'
            AvailableValues = ['3840x2160', '1920x1080']

            @property
            def FullArea(self):
                raise RuntimeError('no area')
        report = reset_capture_area(Camera(Broken()))
        self.assertFalse(report['ok'])
        self.assertIn('full area unavailable', report['error'])


if __name__ == '__main__':
    unittest.main()
