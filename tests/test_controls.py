import unittest
import types

from bridge.controls import control_metadata, read_capture_area, write_control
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



if __name__ == '__main__':
    unittest.main()
