"""Capture-area reset tests for the internal Observing viewing-mode task."""
import unittest
import types

from bridge.controls import read_capture_area
from bridge.mode import reset_capture_area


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
