"""Unit tests for capability-gated camera temperature/cooling controls."""
import unittest

from bridge.core import BridgeError
from bridge.thermal import read_thermal_status, set_cooler_on, set_target_temperature


class FakeControl:
    def __init__(self, value, available=True, read_only=False, connected=True,
                 manual_available=True, automatic=False, auto_available=False,
                 minimum=None, maximum=None, step=None, choices=None,
                 ignore_write=False, write_error=False):
        self._value = value
        self.Available = available
        self.ReadOnly = read_only
        self.Connected = connected
        self.ManualAvailable = manual_available
        self.Automatic = automatic
        self.AutoAvailable = auto_available
        self.ignore_write = ignore_write
        self.write_error = write_error
        self.writes = []
        if minimum is not None:
            self.Minimum = minimum
        if maximum is not None:
            self.Maximum = maximum
        if step is not None:
            self.Step = step
        if choices is not None:
            self.AvailableValues = list(choices)

    @property
    def Value(self):
        return self._value

    @Value.setter
    def Value(self, value):
        self.writes.append(value)
        if self.write_error:
            raise RuntimeError('driver write failed')
        if not self.ignore_write:
            self._value = value


class FakeControls:
    def __init__(self, **controls):
        self._by_name = dict(controls)
        self.named = {}
        for key, value in controls.items():
            setattr(self, key, value)


class FindOnlyControls:
    def __init__(self, mapping):
        self.mapping = mapping
        self.lookups = []

    def FindByName(self, name):
        self.lookups.append(name)
        return self.mapping.get(name)


class FakeCamera:
    def __init__(self, controls):
        self.Controls = controls


def cooled_controls(**overrides):
    values = {
        'Temperature': FakeControl(18.25, read_only=True),
        'HeatSinkTemperature': FakeControl(22.0, read_only=True),
        'CoolerOnOff': FakeControl('Off', choices=['Off', 'On']),
        'CoolerPower': FakeControl(0.0, read_only=True),
        'TargetTemperature': FakeControl(5.0, minimum=-10.0, maximum=30.0, step=0.5),
    }
    values.update(overrides)
    return FakeControls(**values)


class ThermalStatusTests(unittest.TestCase):
    def test_uncooled_camera_is_detected_and_cooling_is_never_written(self):
        temp = FakeControl(24.5, read_only=True)
        camera = FakeCamera(FakeControls(Temperature=temp))
        status = read_thermal_status(camera)
        self.assertTrue(status['available'])
        self.assertFalse(status['cooling_supported'])
        self.assertTrue(status['temperature_available'])
        self.assertEqual(status['temperature_c'], 24.5)
        self.assertFalse(status['target_temperature_controllable'])
        self.assertFalse(status['cooler_on_controllable'])
        self.assertEqual(status['reason'], 'cooling_unsupported')
        for call in (lambda: set_target_temperature(camera, 0.0),
                     lambda: set_cooler_on(camera, True)):
            with self.assertRaises(BridgeError) as caught:
                call()
            self.assertEqual(caught.exception.code, 'unsupported')
        self.assertEqual(temp.writes, [])
        self.assertNotIn('TargetTemperature', vars(camera.Controls))
        self.assertNotIn('CoolerOnOff', vars(camera.Controls))

    def test_camera_without_thermal_controls_reports_unavailable(self):
        camera = FakeCamera(FakeControls())
        status = read_thermal_status(camera)
        self.assertFalse(status['available'])
        self.assertFalse(status['cooling_supported'])
        self.assertEqual(status['reason'], 'no_thermal_controls')
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'unsupported')
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(camera, 1.0)
        self.assertEqual(caught.exception.code, 'unsupported')

    def test_missing_or_unavailable_controls_are_skipped(self):
        off = FakeControl(1.0, available=False)
        camera = FakeCamera(FakeControls(Temperature=FakeControl(20.0), CoolerOnOff=off,
                                         TargetTemperature=FakeControl(5.0, available=False)))
        status = read_thermal_status(camera)
        self.assertTrue(status['temperature_available'])
        self.assertFalse(status['cooling_supported'])
        self.assertEqual(off.writes, [])
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'unsupported')
        self.assertEqual(off.writes, [])

    def test_find_by_name_fallback_reads_and_writes(self):
        temp = FakeControl(17.0)
        target = FakeControl(4.0, minimum=-20.0, maximum=20.0)
        controls = FindOnlyControls({'Temperature': temp,
                                     'Target Temperature': target})
        camera = FakeCamera(controls)
        status = read_thermal_status(camera)
        self.assertTrue(status['temperature_available'])
        self.assertEqual(status['temperature_c'], 17.0)
        self.assertTrue(status['target_temperature_controllable'])
        self.assertEqual(status['target_temperature_c'], 4.0)
        result = set_target_temperature(camera, 2.0)
        self.assertTrue(result['confirmed'])
        self.assertEqual(target.Value, 2.0)
        self.assertIn('Temperature', controls.lookups)
        self.assertIn('Target Temperature', controls.lookups)

    def test_cooled_camera_status_reports_all_readable_values(self):
        status = read_thermal_status(FakeCamera(cooled_controls()))
        self.assertTrue(status['available'])
        self.assertTrue(status['cooling_supported'])
        self.assertEqual(status['temperature_c'], 18.25)
        self.assertEqual(status['heat_sink_temperature_c'], 22.0)
        self.assertFalse(status['cooler_on'])
        self.assertEqual(status['cooler_power_percent'], 0.0)
        self.assertEqual(status['target_temperature_c'], 5.0)
        self.assertEqual(status['target_min_c'], -10.0)
        self.assertEqual(status['target_max_c'], 30.0)
        self.assertEqual(status['target_step_c'], 0.5)
        self.assertTrue(status['target_temperature_controllable'])
        self.assertTrue(status['cooler_on_controllable'])
        self.assertIsNone(status['reason'])
        self.assertEqual(status['errors'], {})

    def test_no_camera_is_unavailable(self):
        status = read_thermal_status(None)
        self.assertFalse(status['available'])
        self.assertEqual(status['reason'], 'no_camera')
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(None, 1.0)
        self.assertEqual(caught.exception.code, 'no_camera')


class ThermalWriteTests(unittest.TestCase):
    def test_target_temperature_validates_range_and_confirms_readback(self):
        controls = cooled_controls()
        camera = FakeCamera(controls)
        result = set_target_temperature(camera, 0.5)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['requested_temperature_c'], 0.5)
        self.assertEqual(result['before_temperature_c'], 5.0)
        self.assertEqual(result['readback_temperature_c'], 0.5)
        self.assertEqual(controls.TargetTemperature.Value, 0.5)
        self.assertEqual(controls.TargetTemperature.writes, [0.5])
        self.assertEqual(controls.TargetTemperature.Value, result['thermal']['target_temperature_c'])

        for bad in (100.0, -11.0):
            with self.assertRaises(BridgeError) as caught:
                set_target_temperature(camera, bad)
            self.assertEqual(caught.exception.code, 'out_of_range')
        for bad in (True, '3', None, float('inf'), float('nan'), 10 ** 400):
            with self.assertRaises(BridgeError) as caught:
                set_target_temperature(camera, bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        self.assertEqual(controls.TargetTemperature.writes, [0.5])

    def test_cooler_on_off_maps_discrete_value_and_confirms(self):
        controls = cooled_controls()
        camera = FakeCamera(controls)
        on = set_cooler_on(camera, True)
        self.assertTrue(on['confirmed'])
        self.assertFalse(on['before_cooler_on'])
        self.assertTrue(on['readback_cooler_on'])
        self.assertEqual(controls.CoolerOnOff.Value, 'On')
        self.assertTrue(on['thermal']['cooler_on'])
        off = set_cooler_on(camera, False)
        self.assertTrue(off['confirmed'])
        self.assertEqual(controls.CoolerOnOff.Value, 'Off')
        self.assertFalse(off['thermal']['cooler_on'])
        for bad in (1, 'true', None):
            with self.assertRaises(BridgeError) as caught:
                set_cooler_on(camera, bad)
            self.assertEqual(caught.exception.code, 'invalid_params')

    def test_boolean_and_option_cooler_values(self):
        for initial, expected in ((False, True), (0, 1), (0.0, 1.0)):
            control = FakeControl(initial)
            camera = FakeCamera(FakeControls(CoolerOnOff=control))
            result = set_cooler_on(camera, True)
            self.assertTrue(result['confirmed'], (initial, result))
            self.assertEqual(control.Value, expected)
        for options, desired, expected in ((['Off', 'On'], True, 'On'),
                                           (['disabled', 'enabled'], True, 'enabled')):
            control = FakeControl(options[0], choices=options)
            camera = FakeCamera(FakeControls(CoolerOnOff=control))
            result = set_cooler_on(camera, desired)
            self.assertTrue(result['confirmed'])
            self.assertEqual(control.Value, expected)

    def test_unrecognized_cooler_value_is_refused_without_writing(self):
        control = FakeControl('Warm', choices=['Warm', 'Cool'])
        camera = FakeCamera(FakeControls(CoolerOnOff=control))
        status = read_thermal_status(camera)
        self.assertTrue(status['cooling_supported'])
        self.assertFalse(status['cooler_on_controllable'])
        self.assertIn('cooler_on', status['errors'])
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'unsupported')
        self.assertEqual(control.writes, [])

    def test_unconfirmed_readback_is_reported_not_claimed(self):
        controls = cooled_controls(
            CoolerOnOff=FakeControl('Off', choices=['Off', 'On'], ignore_write=True),
            TargetTemperature=FakeControl(5.0, minimum=-10.0, maximum=30.0,
                                          ignore_write=True))
        camera = FakeCamera(controls)
        target = set_target_temperature(camera, 0.0)
        self.assertFalse(target['confirmed'])
        self.assertEqual(target['readback_temperature_c'], 5.0)
        cooler = set_cooler_on(camera, True)
        self.assertFalse(cooler['confirmed'])
        self.assertFalse(cooler['readback_cooler_on'])

    def test_driver_write_errors_are_structured(self):
        controls = cooled_controls(
            CoolerOnOff=FakeControl('Off', choices=['Off', 'On'], write_error=True),
            TargetTemperature=FakeControl(5.0, minimum=-10.0, maximum=30.0,
                                          write_error=True))
        camera = FakeCamera(controls)
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(camera, 0.0)
        self.assertEqual(caught.exception.code, 'thermal_write_failed')
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'thermal_write_failed')

    def test_read_only_and_automatic_controls_refuse_writes(self):
        controls = cooled_controls(
            CoolerOnOff=FakeControl('Off', read_only=True, choices=['Off', 'On']),
            TargetTemperature=FakeControl(5.0, minimum=-10.0, maximum=30.0,
                                          read_only=True))
        camera = FakeCamera(controls)
        status = read_thermal_status(camera)
        self.assertTrue(status['cooling_supported'])
        self.assertFalse(status['cooler_on_controllable'])
        self.assertFalse(status['target_temperature_controllable'])
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'read_only')
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(camera, 0.0)
        self.assertEqual(caught.exception.code, 'read_only')
        self.assertEqual(controls.CoolerOnOff.writes, [])
        self.assertEqual(controls.TargetTemperature.writes, [])

        auto_controls = cooled_controls(
            CoolerOnOff=FakeControl('Off', choices=['Off', 'On'],
                                    auto_available=True, automatic=True),
            TargetTemperature=FakeControl(5.0, minimum=-10.0, maximum=30.0,
                                          auto_available=True, automatic=True))
        camera = FakeCamera(auto_controls)
        status = read_thermal_status(camera)
        self.assertFalse(status['cooler_on_controllable'])
        self.assertFalse(status['target_temperature_controllable'])
        with self.assertRaises(BridgeError) as caught:
            set_cooler_on(camera, True)
        self.assertEqual(caught.exception.code, 'auto_enabled')
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(camera, 0.0)
        self.assertEqual(caught.exception.code, 'auto_enabled')

    def test_target_without_valid_range_is_not_controllable(self):
        control = FakeControl(5.0)
        camera = FakeCamera(FakeControls(TargetTemperature=control))
        status = read_thermal_status(camera)
        self.assertTrue(status['cooling_supported'])
        self.assertFalse(status['target_temperature_controllable'])
        self.assertIsNone(status['target_min_c'])
        with self.assertRaises(BridgeError) as caught:
            set_target_temperature(camera, 5.0)
        self.assertEqual(caught.exception.code, 'unsupported')
        self.assertEqual(control.writes, [])

    def test_non_finite_status_values_are_not_exposed_as_numbers(self):
        camera = FakeCamera(FakeControls(Temperature=FakeControl(float('nan'))))
        status = read_thermal_status(camera)
        self.assertFalse(status['temperature_available'])
        self.assertIsNone(status['temperature_c'])
        self.assertIn('temperature', status['errors'])


if __name__ == '__main__':
    unittest.main()
