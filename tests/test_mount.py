"""ASCOM/ASCOM Alpaca mount guard, coordinate conversion, and task lifecycle tests."""
import sys
import threading
import time
import types
import unittest

import bridge.mount as mount_module
from bridge.core import BridgeError


class FakeEpoch(object):
    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


class FakeEpochType(object):
    J2000 = FakeEpoch('J2000')
    JNOW = FakeEpoch('JNOW')


class FakePosition(object):
    adjustments = []

    def __init__(self, ra, dec, epoch, normalize):
        self.RightAscension = ra
        self.Declination = dec
        self.Epoch = epoch
        self.normalize = normalize

    def AdjustToEpoch(self, epoch, normalize):
        FakePosition.adjustments.append((self.Epoch, epoch))
        return FakePosition(self.RightAscension + 0.5, self.Declination + 0.5, epoch, normalize)


class FakeType(object):
    def __str__(self):
        return 'SharpCap.MountProxy.ASCOM.MountInterceptionProxy'


class FakeAscom(object):
    def __init__(self, **overrides):
        self.Name = 'Alpaca Telescope Simulator'
        self.Description = 'Software Telescope Simulator for ASCOM'
        self.DriverInfo = 'TelescopeSimulator, Version=0.5.0.0, Culture=neutral, PublicKeyToken=null'
        self.DriverVersion = '0.5'
        self.Connected = True
        self.CanSlewAsync = True
        self.CanSync = True
        self.CanSetTracking = True
        self.EquatorialSystem = 'Topocentric'
        self.AlignmentMode = 'GermanPolar'
        self.SiteLatitude = 0.0
        self.SiteLongitude = 0.0
        for key, value in overrides.items():
            setattr(self, key, value)

    def GetType(self):
        return FakeType()


class FakeTask(object):
    def __init__(self):
        self.IsCompleted = False
        self.IsCanceled = False
        self.IsFaulted = False
        self.Exception = None
        self.done = threading.Event()
        self.wait_called = False
        self.wait_returned = False

    def Wait(self):
        self.wait_called = True
        self.done.wait(2.0)
        self.wait_returned = True

    def succeed(self):
        self.IsCompleted = True
        self.done.set()

    def cancel(self):
        self.IsCompleted = True
        self.IsCanceled = True
        self.done.set()

    def fail(self, message):
        self.IsCompleted = True
        self.IsFaulted = True
        self.Exception = FakeException(message)
        self.done.set()


class FakeException(Exception):
    def GetBaseException(self):
        return self


class FakeSource(object):
    def __init__(self):
        self.IsCancellationRequested = False
        self.Token = object()
        self.task = None
        self.disposed = False

    def CancelAfter(self, milliseconds):
        self.cancel_after = milliseconds

    def Cancel(self):
        self.IsCancellationRequested = True
        if self.task is not None:
            self.task.cancel()

    def Dispose(self):
        self.disposed = True


class FakeCancellationTokenSource(object):
    last = None

    def __init__(self):
        self.source = FakeSource()
        FakeCancellationTokenSource.last = self.source

    def __getattr__(self, name):
        return getattr(self.source, name)


class FakeRate(object):
    def __init__(self, rate):
        self.Rate = rate
        self.MultipleOfSidereal = rate
        self.DegreesPerSecond = rate

    def __str__(self):
        return '%s deg/s' % self.Rate


class FakeMount(object):
    def __init__(self, name='ASCOM OmniSim Telescope', ascom=None):
        self.Name = name
        self.MountType = 'Equatorial'
        self.HardwareType = 'Telescope'
        self.AscomMount = ascom or FakeAscom()
        self.Connected = True
        self.RA = 16.5
        self.Dec = -19.8
        self.SiderealTime = 6.0
        self.Epoch = FakeEpochType.JNOW
        self.Parked = False
        self.Tracking = True
        self.Slewing = False
        self.CanGoto = True
        self.CanSync = True
        self.CanParkUnpark = True
        self.start_calls = []
        self.stop_calls = 0
        self.sync_calls = []
        self.task = None
        self.CanMoveAxis = True
        self.slew_rates = [FakeRate(0.25), FakeRate(1.0), FakeRate(4.0)]
        self.move_axis_calls = []

    def GetSlewRates(self):
        return list(self.slew_rates)

    def MoveAxis(self, axis, rate):
        self.move_axis_calls.append((axis, rate))
        self.Slewing = rate != 0

    def StartSlewToAsync(self, position, token):
        self.start_calls.append((position, token))
        self.task = FakeTask()
        self.Slewing = True
        FakeCancellationTokenSource.last.task = self.task
        return self.task

    def Stop(self):
        self.stop_calls += 1
        self.Slewing = False

    def SyncTo(self, position):
        self.sync_calls.append(position)
        self.RA = position.RightAscension
        self.Dec = position.Declination


class FakeMounts(object):
    def __init__(self, mount, items=None):
        self.SelectedMount = mount
        self._items = list(items) if items is not None else None

    @property
    def Count(self):
        if self._items is None:
            raise AttributeError('Count')
        return len(self._items)

    def __getitem__(self, index):
        if self._items is None:
            raise TypeError('Mount collection is not indexable')
        return self._items[index]


class ConnectableMount(FakeMount):
    """Mount proxy whose Connected setter updates both proxy and driver flags."""

    def __init__(self, name='ASCOM OmniSim Telescope', connected=True,
                 tracking=False, slewing=False, ascom=None):
        self._connected = bool(connected)
        self._initialized = False
        self.connect_calls = []
        self.fail_on_set = None
        self.apply_on_set = True
        self.connected_readable = True
        super(ConnectableMount, self).__init__(
            name=name, ascom=ascom or FakeAscom(Connected=connected))
        self._connected = bool(connected)
        self.AscomMount.Connected = bool(connected)
        self.Tracking = bool(tracking)
        self.Slewing = bool(slewing)
        self.connect_calls = []
        self._initialized = True

    @property
    def Connected(self):
        if not self.connected_readable:
            raise RuntimeError('Connected state is unreadable')
        return self._connected

    @Connected.setter
    def Connected(self, value):
        if not getattr(self, '_initialized', False):
            self._connected = bool(value)
            return
        self.connect_calls.append(bool(value))
        if self.fail_on_set is not None:
            raise self.fail_on_set
        if self.apply_on_set:
            self._connected = bool(value)
            if self.AscomMount is not None:
                self.AscomMount.Connected = bool(value)


class FakeApplication(object):
    def __init__(self, mount):
        self.Mounts = FakeMounts(mount)


class MountTests(unittest.TestCase):
    def setUp(self):
        self._saved = (mount_module._epoch_type, mount_module._position_type)
        mount_module._epoch_type = lambda: FakeEpochType
        mount_module._position_type = lambda: FakePosition
        FakePosition.adjustments = []
        self._saved_modules = (sys.modules.get('System'), sys.modules.get('System.Threading'))
        system = types.ModuleType('System')
        system_threading = types.ModuleType('System.Threading')
        system_threading.CancellationTokenSource = FakeCancellationTokenSource
        system.Threading = system_threading
        sys.modules['System'] = system
        sys.modules['System.Threading'] = system_threading

    def tearDown(self):
        mount_module._epoch_type, mount_module._position_type = self._saved
        for name, module in zip(('System', 'System.Threading'), self._saved_modules):
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def controller(self, mount=None):
        mount = mount or FakeMount()
        return mount_module.MountController(FakeApplication(mount), lambda callback: callback()), mount

    def test_stop_restores_tracking_that_driver_cleared(self):
        class TrackingLosingMount(FakeMount):
            def Stop(self):
                super(TrackingLosingMount, self).Stop()
                self.Tracking = False
        controller, mount = self.controller(TrackingLosingMount())
        mount.Tracking = True
        controller.jog_start({'axis': 'ra', 'direction': 1,
                              'rate_index': 1, 'lease_seconds': 0.5})
        controller.close()
        self.assertTrue(mount.Tracking)

    def test_close_stops_watchdog_and_active_jog(self):
        controller, mount = self.controller()
        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 1, 'lease_seconds': 0.5})
        self.assertTrue(controller.has_active_jog())
        watchdog = controller._jog_watchdog
        self.assertTrue(watchdog.is_alive())
        controller.close()
        self.assertFalse(controller.has_active_jog())
        self.assertFalse(watchdog.is_alive())
        self.assertEqual(mount.move_axis_calls[-1][1], 0.0)
        self.assertGreaterEqual(mount.stop_calls, 1)
        self.assertEqual(started['state'], 'moving')

    def test_guard_accepts_connected_ascom_and_requires_connection(self):
        mount = FakeMount()
        controller, _ = self.controller(mount)
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'omnisim')

        # Unknown connected ASCOM / ASCOM Alpaca drivers use the generic profile.
        mount.AscomMount.Name = 'Telescope Simulator'
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'ascom')
        self.assertEqual(identity['jog_axis_sign'], 1.0)
        self.assertEqual(identity['jog_axis_signs'], [1.0, 1.0])
        self.assertEqual(identity['jog_rate_mode'], 'degrees_per_second')
        self.assertAlmostEqual(identity['jog_rate_scale'], 239.344, places=2)
        self.assertTrue(mount_module.guarded_mount(controller.application)[1]['allowed'])

        mount.AscomMount.Name = 'Alpaca Telescope Simulator'
        mount.AscomMount.DriverInfo = 'TelescopeSimulator, Version=9.9.9.9'
        self.assertTrue(mount_module.mount_identity(mount)['allowed'])

        mount.AscomMount.DriverInfo = 'TelescopeSimulator, Version=0.5.0.0, Culture=neutral'
        mount.AscomMount.Connected = False
        mount.Connected = False
        with self.assertRaises(BridgeError) as raised:
            mount_module.guarded_mount(controller.application)
        self.assertEqual(raised.exception.code, 'mount_not_allowed')
        self.assertIn('not connected', str(raised.exception))
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.stop_calls, 0)

        # A mount without an ASCOM/ASCOM Alpaca interface remains unsupported.
        non_ascom = FakeMount()
        non_ascom.AscomMount = None
        identity = mount_module.mount_identity(non_ascom)
        self.assertFalse(identity['allowed'])
        with self.assertRaises(BridgeError) as raised:
            mount_module.guarded_mount(FakeApplication(non_ascom))
        self.assertEqual(raised.exception.code, 'mount_not_allowed')

    def test_known_simulator_override_is_exact_not_substring(self):
        ascom = FakeAscom(Name='Mount Sky Simulator for ALPACA',
                          Description='Sky simulator mount.',
                          DriverInfo='Sky simulator mount.')
        mount = FakeMount(name='Mount Sky Simulator for ALPACA', ascom=ascom)
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'sky_simulator_alpaca')
        self.assertEqual(identity['jog_axis_sign'], -1.0)
        self.assertEqual(identity['jog_rate_mode'], 'degrees_per_second')

        # Similar identities still work as generic ASCOM mounts, but must not
        # inherit the measured Sky Simulator override.
        ascom.Description = 'Some other simulator'
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'ascom')

        ascom.Description = 'Sky simulator mount.'
        ascom.DriverInfo = 'OtherDriver, Version=1.0'
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'ascom')
        self.assertTrue(mount_module.guarded_mount(FakeApplication(mount))[1]['allowed'])

    def test_sky_simulator_jog_uses_own_sign_and_degrees_per_second(self):
        ascom = FakeAscom(Name='Mount Sky Simulator for ALPACA',
                          Description='Sky simulator mount.',
                          DriverInfo='Sky simulator mount.')
        mount = FakeMount(name='Mount Sky Simulator for ALPACA', ascom=ascom)
        controller, _ = self.controller(mount)
        rates = controller.jog_rates({})
        self.assertEqual(rates['rate_mode'], 'degrees_per_second')
        self.assertEqual(rates['rates'][1]['degrees_per_second'], 1.0)
        started = controller.jog_start({'axis': 'dec', 'direction': 1,
                                        'rate_index': 1, 'lease_seconds': 1.0})
        self.assertAlmostEqual(mount.move_axis_calls[0][1], -239.344, places=2)
        self.assertAlmostEqual(started['command_rate'], 239.344, places=2)
        controller.jog_stop({'lease_id': started['lease_id']})
        self.assertEqual(mount.move_axis_calls[-1], (1, 0.0))

    def test_generic_ascom_driver_uses_standard_positive_jog_directions(self):
        ascom = FakeAscom(Name='iOptron CEM120 Driver',
                          Description='iOptron CEM120 Driver',
                          DriverInfo='iOptron CEM120 Driver V10.02')
        mount = FakeMount(name='iOptron CEM120', ascom=ascom)
        controller, _ = self.controller(mount)
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'ascom')
        self.assertEqual(identity['jog_axis_sign'], 1.0)
        self.assertEqual(identity['jog_axis_signs'], [1.0, 1.0])
        self.assertEqual(identity['jog_rate_mode'], 'degrees_per_second')
        self.assertEqual(controller.status({})['mount']['identity']['allowed'], True)
        rates = controller.jog_rates({})
        self.assertTrue(rates['available'])
        self.assertEqual(rates['rate_mode'], 'degrees_per_second')
        started = controller.jog_start({'axis': 'dec', 'direction': 1,
                                        'rate_index': 1, 'lease_seconds': 1.0})
        self.assertAlmostEqual(mount.move_axis_calls[0][1], 239.344, places=2)
        controller.jog_stop({'lease_id': started['lease_id']})
        self.assertEqual(mount.move_axis_calls[-1], (1, 0.0))
        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 0, 'lease_seconds': 1.0})
        self.assertAlmostEqual(mount.move_axis_calls[-1][1], 59.836, places=2)
        controller.jog_stop({'lease_id': started['lease_id']})

    def test_ioptron_altaz_driver_signs_match_verified_arrow_directions(self):
        # Real identity observed on 2026-12-17: iOptron HAE 29C EC in AltAz/AA
        # mode with the unified iOptron ASCOM driver V10.02.  Vertical arrows
        # use positive axis 1; horizontal arrows use negative axis 0.
        name = ('iOptron CEM120,70,40,26, GEM, HEM, HAE, HAZ series and '
                'SkyHunter Mount')
        ascom = FakeAscom(Name=name, Description=name,
                          DriverInfo=name + ' Driver V10.02',
                          DriverVersion='10.02', AlignmentMode='AltAz')
        mount = FakeMount(name=name, ascom=ascom)
        mount.MountType = 'AltAz'
        controller, _ = self.controller(mount)
        identity = mount_module.mount_identity(mount)
        self.assertTrue(identity['allowed'])
        self.assertEqual(identity['driver_key'], 'ioptron_ascom')
        self.assertEqual(identity['jog_axis_signs'], [-1.0, 1.0])
        self.assertIsNone(identity['jog_axis_sign'])
        calls = []
        for axis, direction, expected_axis, expected_sign in (
                ('dec', 1, 1, 1.0), ('dec', -1, 1, -1.0),
                ('ra', 1, 0, -1.0), ('ra', -1, 0, 1.0)):
            started = controller.jog_start({
                'axis': axis, 'direction': direction,
                'rate_index': 1, 'lease_seconds': 1.0})
            command = mount.move_axis_calls[-1]
            calls.append(command)
            self.assertEqual(command[0], expected_axis)
            self.assertAlmostEqual(command[1],
                                   expected_sign * 239.344, places=2)
            controller.jog_stop({'lease_id': started['lease_id']})
            self.assertEqual(mount.move_axis_calls[-1], (expected_axis, 0.0))
        self.assertEqual([c[1] > 0 for c in calls],
                         [True, False, False, True])

    def test_empty_driver_rates_use_labelled_fallback_only_for_deg_s_driver(self):
        class NoRatesMount(FakeMount):
            def GetSlewRates(self):
                return []
        ascom = FakeAscom(Name='Mount Sky Simulator for ALPACA',
                          Description='Sky simulator mount.',
                          DriverInfo='Sky simulator mount.')
        mount = NoRatesMount(name='Mount Sky Simulator for ALPACA', ascom=ascom)
        controller, _ = self.controller(mount)
        rates = controller.jog_rates({})
        self.assertTrue(rates['available'])
        self.assertFalse(rates['driver_rates_available'])
        self.assertEqual(rates['rate_source'], 'fallback')
        self.assertEqual(len(rates['rates']), 2)
        self.assertEqual(rates['rates'][0]['rate_deg_s'], 0.05)
        self.assertEqual(rates['rates'][1]['rate_deg_s'], 0.2)
        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 0, 'lease_seconds': 0.5})
        self.assertAlmostEqual(mount.move_axis_calls[0][1], -11.967, places=2)
        self.assertEqual(started['rate_source'], 'fallback')
        self.assertFalse(started['driver_rates_available'])
        controller.jog_stop({'lease_id': started['lease_id']})

    def test_unimplemented_alignment_mode_is_structured_not_guessed(self):
        class NoAlignmentAscom(FakeAscom):
            @property
            def AlignmentMode(self):
                raise RuntimeError('Property or method not implemented')

            @AlignmentMode.setter
            def AlignmentMode(self, value):
                pass

        mount = FakeMount(ascom=NoAlignmentAscom())
        controller, _ = self.controller(mount)
        status = controller.status({})
        state = status['mount']['state']
        self.assertIsNone(state['alignment_mode'])
        self.assertFalse(state['alignment_mode_available'])
        self.assertIn('not implemented', state['alignment_mode_error'])
        self.assertTrue(state['can_move_axis'])
        self.assertTrue(state['can_stop'])
        self.assertTrue(state['can_set_tracking'])

    def test_invalid_coordinates_are_rejected_before_driver_call(self):
        controller, mount = self.controller()
        for params, code in (
                ({'ra_hours': 24, 'dec_deg': 0}, 'out_of_range'),
                ({'ra_hours': -0.1, 'dec_deg': 0}, 'out_of_range'),
                ({'ra_hours': 12, 'dec_deg': 90.1}, 'out_of_range'),
                ({'ra_hours': float('nan'), 'dec_deg': 0}, 'invalid_params'),
                ({'ra_hours': 12, 'dec_deg': float('inf')}, 'invalid_params'),
                ({'ra_hours': '12', 'dec_deg': 0}, 'invalid_params'),
                ({'ra_hours': 12}, 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                controller.start(params)
            self.assertEqual(raised.exception.code, code, params)
        self.assertEqual(mount.start_calls, [])

    def test_set_tracking_is_explicit_and_verified(self):
        controller, mount = self.controller()
        mount.Tracking = True
        result = controller.set_tracking({'tracking': False})
        self.assertTrue(result['changed'])
        self.assertTrue(result['before']['tracking'])
        self.assertFalse(result['after']['tracking'])
        self.assertFalse(mount.Tracking)
        result = controller.set_tracking({'tracking': True})
        self.assertTrue(result['changed'])
        self.assertTrue(result['after']['tracking'])
        self.assertTrue(mount.Tracking)
        noop = controller.set_tracking({'tracking': True})
        self.assertFalse(noop['changed'])
        self.assertTrue(mount.Tracking)
        for params in ({}, {'tracking': 'true'}, {'tracking': 1},
                       {'tracking': None}, {'tracking': True, 'extra': 1}):
            with self.assertRaises(BridgeError) as raised:
                controller.set_tracking(params)
            self.assertEqual(raised.exception.code, 'invalid_params', params)

    def test_set_tracking_supports_generic_ascom_and_refuses_non_ascom(self):
        ascom = FakeAscom(CanSetTracking=False)
        mount = FakeMount(ascom=ascom)
        controller, _ = self.controller(mount)
        with self.assertRaises(BridgeError) as raised:
            controller.set_tracking({'tracking': False})
        self.assertEqual(raised.exception.code, 'capability_unavailable')
        self.assertTrue(mount.Tracking)
        ascom.CanSetTracking = True
        ascom.Name = 'Some Other Driver'
        result = controller.set_tracking({'tracking': False})
        self.assertTrue(result['changed'])
        self.assertFalse(mount.Tracking)
        mount.Tracking = True
        mount.AscomMount = None
        with self.assertRaises(BridgeError) as raised:
            controller.set_tracking({'tracking': False})
        self.assertEqual(raised.exception.code, 'mount_not_allowed')
        self.assertTrue(mount.Tracking)

    def test_set_tracking_refuses_jog_and_slew(self):
        controller, mount = self.controller()
        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 1, 'lease_seconds': 5.0})
        with self.assertRaises(BridgeError) as raised:
            controller.set_tracking({'tracking': False})
        self.assertEqual(raised.exception.code, 'busy')
        controller.jog_stop({'lease_id': started['lease_id']})
        mount.Slewing = True
        with self.assertRaises(BridgeError) as raised:
            controller.set_tracking({'tracking': False})
        self.assertEqual(raised.exception.code, 'busy')
        self.assertTrue(mount.Tracking)

    def test_tracking_off_is_refused_before_driver_call(self):
        controller, mount = self.controller()
        mount.Tracking = False
        with self.assertRaises(BridgeError) as raised:
            controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        self.assertEqual(raised.exception.code, 'tracking_required')
        with self.assertRaises(BridgeError) as raised:
            controller.sync({'ra_hours': 5.5, 'dec_deg': -5.25})
        self.assertEqual(raised.exception.code, 'tracking_required')
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.sync_calls, [])
        self.assertFalse(mount.Tracking)

    def test_invalid_coordinates_take_precedence_over_tracking(self):
        controller, mount = self.controller()
        mount.Tracking = False
        with self.assertRaises(BridgeError) as raised:
            controller.start({'ra_hours': 24.0, 'dec_deg': 0.0})
        self.assertEqual(raised.exception.code, 'out_of_range')
        with self.assertRaises(BridgeError) as raised:
            controller.sync({'ra_hours': 1.0, 'dec_deg': -91.0})
        self.assertEqual(raised.exception.code, 'out_of_range')
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.sync_calls, [])

    def test_target_altitude_formula_at_known_geometry(self):
        self.assertAlmostEqual(mount_module.target_altitude_deg(0, 0, 0, 0), 90.0, places=6)
        self.assertAlmostEqual(mount_module.target_altitude_deg(6, 0, 0, 0), 0.0, places=6)
        self.assertAlmostEqual(mount_module.target_altitude_deg(12, 0, 0, 0), -90.0, places=6)
        self.assertAlmostEqual(mount_module.target_altitude_deg(0, 45, 45, 0), 90.0, places=6)

    def test_below_horizon_goto_is_refused_before_driver_call(self):
        controller, mount = self.controller()
        mount.SiderealTime = 6.0
        with self.assertRaises(BridgeError) as raised:
            controller.start({'ra_hours': 12.0, 'dec_deg': 0.0, 'epoch': 'JNOW'})
        self.assertEqual(raised.exception.code, 'below_horizon')
        self.assertIn('30', str(raised.exception))
        self.assertEqual(mount.start_calls, [])
        self.assertFalse(mount.Slewing)
        self.assertTrue(mount.Tracking)
        self.assertEqual(controller.status({})['state'], 'idle')

    def test_goto_refuses_missing_or_invalid_site_location(self):
        for override in ({'SiteLatitude': None}, {'SiteLongitude': None},
                         {'SiteLatitude': 91.0}, {'SiteLongitude': -181.0},
                         {'SiteLatitude': float('nan')}):
            mount = FakeMount(ascom=FakeAscom(**override))
            controller, _ = self.controller(mount)
            with self.assertRaises(BridgeError) as raised:
                controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
            self.assertEqual(raised.exception.code, 'site_unavailable', override)
            self.assertEqual(mount.start_calls, [])

    def test_goto_refuses_missing_or_invalid_sidereal_time(self):
        for value in (None, -0.1, 24.1, float('nan')):
            mount = FakeMount()
            mount.SiderealTime = value
            controller, _ = self.controller(mount)
            with self.assertRaises(BridgeError) as raised:
                controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
            self.assertEqual(raised.exception.code, 'site_unavailable', value)
            self.assertEqual(mount.start_calls, [])

    def test_goto_preflight_accepts_application_sidereal_time_fallback(self):
        mount = FakeMount()
        mount.SiderealTime = None
        controller, mount = self.controller(mount)
        controller.application.SiderealTime = 6.0
        started = controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        self.assertEqual(started['preflight']['sidereal_time_source'], 'application')
        self.assertGreater(started['preflight']['target_altitude_deg'], 80.0)

    def test_goto_preflight_accepts_mount_proxy_site_fallback(self):
        ascom = FakeAscom(SiteLatitude=None, SiteLongitude=None)
        mount = FakeMount(ascom=ascom)
        mount.Latitude = 0.0
        mount.Longitude = 0.0
        controller, _ = self.controller(mount)
        started = controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        self.assertEqual(started['preflight']['site_source'], 'mount-proxy')
        self.assertEqual(started['preflight']['site_latitude_deg'], 0.0)

    def test_status_includes_read_only_site_location(self):
        mount = FakeMount(ascom=FakeAscom(SiteLatitude=31.215, SiteLongitude=121.39))
        controller, _ = self.controller(mount)
        status = controller.status({})
        site = status['mount']['site']
        self.assertTrue(site['selected'])
        self.assertTrue(site['available'])
        self.assertEqual(site['latitude_deg'], 31.215)
        self.assertEqual(site['longitude_deg'], 121.39)
        self.assertEqual(site['site_source'], 'ascom-mount')
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.sync_calls, [])
        self.assertEqual(mount.stop_calls, 0)
        self.assertEqual(mount.move_axis_calls, [])
        self.assertTrue(mount.Tracking)
        self.assertFalse(mount.Slewing)

    def test_site_location_falls_back_to_mount_proxy_without_motion(self):
        mount = FakeMount(ascom=FakeAscom(SiteLatitude=None, SiteLongitude=None))
        mount.Latitude = -33.8688
        mount.Longitude = 151.2093
        site = mount_module.read_mount_snapshot(FakeApplication(mount))['site']
        self.assertTrue(site['available'])
        self.assertEqual(site['latitude_deg'], -33.8688)
        self.assertEqual(site['longitude_deg'], 151.2093)
        self.assertEqual(site['site_source'], 'mount-proxy')
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.move_axis_calls, [])
        self.assertTrue(mount.Tracking)

    def test_site_location_unavailable_does_not_break_mount_status(self):
        for override in ({'SiteLatitude': None}, {'SiteLatitude': 91.0},
                         {'SiteLongitude': float('nan')}):
            mount = FakeMount(ascom=FakeAscom(**override))
            controller, _ = self.controller(mount)
            status = controller.status({})
            site = status['mount']['site']
            self.assertTrue(site['selected'])
            self.assertFalse(site['available'], override)
            self.assertEqual(site['error'], 'site_unavailable')
            self.assertEqual(status['state'], 'idle')
            self.assertEqual(status['mount']['state']['epoch'], 'JNOW')
            self.assertEqual(mount.start_calls, [])
            self.assertEqual(mount.stop_calls, 0)

    def test_site_location_without_selected_mount_is_unavailable(self):
        snapshot = mount_module.read_mount_snapshot(FakeApplication(None))
        self.assertFalse(snapshot['selected'])
        self.assertFalse(snapshot['site']['selected'])
        self.assertFalse(snapshot['site']['available'])
        self.assertEqual(snapshot['site']['error'], 'mount_not_selected')

    def test_status_visibility_matches_goto_preflight_conversion(self):
        controller, mount = self.controller()
        status = controller.status({'visibility_targets': [
            {'id': 'up', 'ra_hours': 5.5, 'dec_deg': -5.25},
            {'id': 'down', 'ra_hours': 17.5, 'dec_deg': 0.0},
        ]})
        visibility = status['visibility']
        self.assertTrue(visibility['available'])
        self.assertEqual(visibility['minimum_altitude_deg'], 30.0)
        self.assertEqual(visibility['site_source'], 'ascom-mount')
        self.assertEqual(visibility['sidereal_time_source'], 'mount')
        up, down = visibility['targets']
        # FakePosition.AdjustToEpoch adds 0.5h/0.5deg: (6.0h, -4.75deg).
        expected_up = mount_module.target_altitude_deg(6.0, -4.75, 0.0, 6.0)
        self.assertAlmostEqual(up['altitude_deg'], round(expected_up, 3), places=3)
        self.assertGreater(up['altitude_deg'], 30.0)
        self.assertTrue(up['above_min_altitude'])
        self.assertLess(down['altitude_deg'], 30.0)
        self.assertFalse(down['above_min_altitude'])
        self.assertEqual(mount.start_calls, [])
        self.assertEqual(mount.sync_calls, [])
        self.assertEqual(mount.stop_calls, 0)
        self.assertEqual(mount.move_axis_calls, [])

    def test_visibility_reads_mount_epoch_once_and_keeps_exact_altitudes(self):
        class CountingMount(FakeMount):
            def __init__(self):
                object.__setattr__(self, '_epoch_reads', 0)
                super(CountingMount, self).__init__()

            def __getattribute__(self, name):
                if name == 'Epoch':
                    reads = object.__getattribute__(self, '_epoch_reads')
                    object.__setattr__(self, '_epoch_reads', reads + 1)
                return super(CountingMount, self).__getattribute__(name)

        mount = CountingMount()
        targets = [
            {'id': 't%02d' % index, 'ra_hours': (index % 24) + 0.25,
             'dec_deg': -50.0 + index * 2.5}
            for index in range(50)
        ]
        result = mount_module.targets_visibility(FakeApplication(mount), mount, targets)
        self.assertTrue(result['available'])
        self.assertEqual(mount._epoch_reads, 1)
        self.assertEqual(len(result['targets']), len(targets))
        for source, computed in zip(targets, result['targets']):
            # FakePosition.AdjustToEpoch adds 0.5h / 0.5deg for J2000->JNOW.
            expected = mount_module.target_altitude_deg(
                (source['ra_hours'] + 0.5) % 24.0, source['dec_deg'] + 0.5, 0.0, 6.0)
            self.assertEqual(computed['id'], source['id'])
            self.assertEqual(computed['altitude_deg'], round(expected, 3))
            self.assertEqual(computed['above_min_altitude'], expected >= 30.0)

    def test_status_visibility_reports_unavailable_site_without_failing(self):
        mount = FakeMount(ascom=FakeAscom(SiteLatitude=None, SiteLongitude=None))
        mount.SiderealTime = None
        controller, _ = self.controller(mount)
        status = controller.status({'visibility_targets': [
            {'id': 'M42', 'ra_hours': 5.5, 'dec_deg': -5.4}]})
        self.assertEqual(status['state'], 'idle')
        visibility = status['visibility']
        self.assertFalse(visibility['available'])
        self.assertEqual(visibility['error']['code'], 'site_unavailable')
        self.assertFalse(visibility['targets'][0]['above_min_altitude'])
        self.assertIsNone(visibility['targets'][0]['altitude_deg'])
        self.assertEqual(mount.start_calls, [])

    def test_status_visibility_rejects_invalid_targets(self):
        controller, _ = self.controller()
        for targets, code in (
                ({'id': 'bad'}, 'invalid_params'),
                ([{'ra_hours': 24.0, 'dec_deg': 0.0}], 'out_of_range'),
                ([{'ra_hours': 1.0, 'dec_deg': 0.0, 'extra': 1}], 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                controller.status({'visibility_targets': targets})
            self.assertEqual(raised.exception.code, code, targets)

    def test_status_with_unknown_job_is_not_found(self):
        controller, _ = self.controller()
        with self.assertRaises(BridgeError) as raised:
            controller.status({'job_id': 'missing'})
        self.assertEqual(raised.exception.code, 'job_not_found')

    def test_async_goto_converts_j2000_to_mount_epoch_and_settles(self):
        controller, mount = self.controller()
        started = controller.start({'ra_hours': 5.5, 'dec_deg': -5.25, 'timeout_seconds': 30})
        self.assertEqual(started['state'], 'running')
        self.assertEqual(started['target']['input_epoch'], 'J2000')
        self.assertEqual(started['target']['mount_epoch'], 'JNOW')
        self.assertEqual(started['target']['epoch'], 'JNOW')
        self.assertEqual(len(FakePosition.adjustments), 1)
        self.assertEqual(mount.start_calls[0][0].RightAscension, 6.0)
        self.assertGreater(started['preflight']['target_altitude_deg'], 80.0)
        self.assertEqual(started['preflight']['minimum_altitude_deg'], 30.0)
        self.assertEqual(started['preflight']['site_source'], 'ascom-mount')
        self.assertEqual(started['preflight']['sidereal_time_source'], 'mount')
        self.assertEqual(started['preflight']['site_latitude_deg'], 0.0)
        self.assertEqual(started['preflight']['site_longitude_deg'], 0.0)

        # A completed native task is not completion while the mount still says
        # it is slewing.
        mount.task.succeed()
        status = controller.status({})
        self.assertEqual(status['state'], 'settling')
        self.assertTrue(status['mount']['state']['slewing'])

        mount.Slewing = False
        status = controller.status({})
        self.assertEqual(status['state'], 'succeeded')
        self.assertIsNotNone(status['after'])

        # A terminal task can be replaced by another one.
        second = controller.start({'ra_hours': 5.6, 'dec_deg': -5.3, 'epoch': 'JNOW'})
        self.assertEqual(second['state'], 'running')
        self.assertEqual(second['target']['input_epoch'], 'JNOW')

    def test_overlapping_goto_is_busy_and_sync_is_separate(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        started = time.monotonic()
        with self.assertRaises(BridgeError) as raised:
            controller.start({'ra_hours': 6.0, 'dec_deg': -6.0})
        self.assertEqual(raised.exception.code, 'busy')
        self.assertLess(time.monotonic() - started, 0.5)
        with self.assertRaises(BridgeError) as raised:
            controller.sync({'ra_hours': 6.0, 'dec_deg': -6.0})
        self.assertEqual(raised.exception.code, 'busy')
        self.assertEqual(mount.sync_calls, [])

        mount.task.succeed()
        mount.Slewing = False
        controller.status({})
        synced = controller.sync({'ra_hours': 6.0, 'dec_deg': -6.0, 'epoch': 'J2000'})
        self.assertEqual(len(mount.sync_calls), 1)
        self.assertEqual(synced['target']['input_epoch'], 'J2000')
        self.assertEqual(synced['after']['ra_hours'], 6.5)
        self.assertEqual(synced['after']['dec_deg'], -5.5)

    def test_stop_bypasses_task_lock_and_observes_slewing_false(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        controller.lock.acquire()
        try:
            started = time.monotonic()
            result = controller.stop({})
            elapsed = time.monotonic() - started
        finally:
            controller.lock.release()
        self.assertLess(elapsed, 0.5)
        self.assertTrue(result['stopped'])
        self.assertEqual(result['state'], 'cancelled')
        self.assertEqual(mount.stop_calls, 1)
        self.assertFalse(mount.Slewing)
        status = controller.status({})
        self.assertEqual(status['state'], 'cancelled')
        self.assertEqual(status['task_state'], 'cancelled')

    def test_device_change_invalidates_old_task_and_stop(self):
        controller, old_mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        job_id = controller.current['id']
        new_mount = FakeMount(name='A different selected mount')
        controller.application.Mounts.SelectedMount = new_mount

        status = controller.status({})
        self.assertEqual(status['state'], 'failed')
        self.assertIn('mount_changed', status['error'])
        self.assertEqual(status['invalidated'], 'mount_changed')
        self.assertEqual(old_mount.stop_calls, 0)

        with self.assertRaises(BridgeError) as raised:
            controller.stop({'job_id': job_id})
        self.assertEqual(raised.exception.code, 'mount_changed')
        self.assertEqual(new_mount.stop_calls, 0)

    def test_failed_native_task_is_observed_and_controller_reusable(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        task = mount.task
        task.fail('simulated driver failure')
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not task.wait_returned:
            time.sleep(0.01)
        self.assertTrue(task.wait_called)
        self.assertTrue(task.wait_returned)

        status = controller.status({})
        self.assertTrue(status['watcher_done'])
        self.assertEqual(status['state'], 'failed')
        self.assertIn('simulated driver failure', status['error'])
        self.assertEqual(status['task_state'], 'failed')
        self.assertTrue(FakeCancellationTokenSource.last.disposed)

        # The failed task is terminal, and a later task can use the same
        # simulated device.  There must be no leftover watcher blocking it.
        second = controller.start({'ra_hours': 5.6, 'dec_deg': -5.3})
        self.assertEqual(second['state'], 'running')
        second_task = mount.task
        self.assertIsNot(second_task, task)
        second_task.succeed()
        mount.Slewing = False
        second_status = controller.status({})
        self.assertEqual(second_status['state'], 'succeeded')
        self.assertTrue(second_task.wait_called)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not second_status['watcher_done']:
            time.sleep(0.01)
            second_status = controller.status({})
        self.assertTrue(second_status['watcher_done'])

    def test_disconnected_task_and_stop_do_not_touch_device(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        mount.AscomMount.Connected = False
        mount.Connected = False
        status = controller.status({})
        self.assertEqual(status['state'], 'failed')
        self.assertIn('mount_disconnected', status['error'])
        with self.assertRaises(BridgeError) as raised:
            controller.stop({})
        self.assertEqual(raised.exception.code, 'mount_disconnected')
        self.assertEqual(mount.stop_calls, 0)

    def test_stop_observes_disconnect_without_prior_status(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        mount.AscomMount.Connected = False
        mount.Connected = False
        with self.assertRaises(BridgeError) as raised:
            controller.stop({})
        self.assertEqual(raised.exception.code, 'mount_disconnected')
        self.assertEqual(mount.stop_calls, 0)
        status = controller.status({})
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['invalidated'], 'mount_disconnected')

    def test_jog_rates_and_hold_release_use_move_axis(self):
        controller, mount = self.controller()
        rates = controller.jog_rates({})
        self.assertTrue(rates['available'])
        self.assertEqual([entry['index'] for entry in rates['rates']], [0, 1, 2])
        self.assertEqual(rates['rates'][1]['rate_deg_s'], 1.0)

        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 1, 'lease_seconds': 1.0})
        self.assertEqual(started['state'], 'moving')
        self.assertEqual(mount.move_axis_calls, [(0, -1.0)])
        lease_id = started['lease_id']

        with self.assertRaises(BridgeError) as raised:
            controller.jog_start({'axis': 'dec', 'direction': -1,
                                  'rate_index': 0, 'lease_seconds': 1.0})
        self.assertEqual(raised.exception.code, 'busy')

        heartbeat = controller.jog_heartbeat({'lease_id': lease_id, 'lease_seconds': 1.0})
        self.assertEqual(heartbeat['state'], 'moving')
        stopped = controller.jog_stop({'lease_id': lease_id})
        self.assertTrue(stopped['stopped'])
        self.assertEqual(mount.move_axis_calls[-1], (0, 0.0))
        self.assertFalse(mount.Slewing)

    def test_jog_lease_expires_and_watchdog_stops_axis(self):
        controller, mount = self.controller()
        started = controller.jog_start({'axis': 'dec', 'direction': -1,
                                        'rate_index': 2, 'lease_seconds': 0.5})
        self.assertEqual(started['state'], 'moving')
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and controller.jog is not None:
            time.sleep(0.02)
        self.assertIsNone(controller.jog)
        self.assertEqual(mount.move_axis_calls[-1], (1, 0.0))
        self.assertFalse(mount.Slewing)

    def test_mount_stop_clears_jog_and_stops_axis(self):
        controller, mount = self.controller()
        controller.jog_start({'axis': 'ra', 'direction': -1,
                              'rate_index': 0, 'lease_seconds': 2.0})
        controller.stop({})
        self.assertIsNone(controller.jog)
        self.assertEqual(mount.move_axis_calls[-1], (0, 0.0))

    def test_reconnected_device_cannot_be_operated_by_stale_task(self):
        controller, mount = self.controller()
        controller.start({'ra_hours': 5.5, 'dec_deg': -5.25})
        mount.AscomMount.Connected = False
        mount.Connected = False
        status = controller.status({})
        self.assertEqual(status['state'], 'failed')
        self.assertIn('mount_disconnected', status['error'])
        self.assertEqual(status['invalidated'], 'mount_disconnected')

        # Reconnect the same simulator object.  The old task must remain dead
        # and Stop must not send a command to the reconnected device.
        mount.AscomMount.Connected = True
        mount.Connected = True
        with self.assertRaises(BridgeError) as raised:
            controller.stop({})
        self.assertEqual(raised.exception.code, 'mount_disconnected')
        self.assertEqual(mount.stop_calls, 0)
        status = controller.status({})
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['invalidated'], 'mount_disconnected')
        self.assertIn('mount_disconnected', status['error'])

        # A new task is allowed after reconnection and can be stopped normally.
        started = controller.start({'ra_hours': 5.6, 'dec_deg': -5.3})
        self.assertEqual(started['state'], 'running')
        stopped = controller.stop({})
        self.assertTrue(stopped['stopped'])
        self.assertEqual(mount.stop_calls, 1)


    # --- Round 15: mount disconnect must not lose the stop obligation. ---

    def _wait_for(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def _pending_controller(self):
        controller, mount = self.controller()
        started = controller.jog_start({'axis': 'dec', 'direction': -1,
                                        'rate_index': 0, 'lease_seconds': 0.5})
        self.assertEqual(started['state'], 'moving')
        mount.AscomMount.Connected = False
        mount.Connected = False
        self.assertTrue(self._wait_for(
            lambda: controller.jog is not None and
            controller.jog.get('state') == 'stop_pending'))
        return controller, mount

    def test_disconnect_during_jog_retains_stop_obligation(self):
        controller, mount = self._pending_controller()
        self.assertIsNotNone(controller.jog)
        self.assertEqual(controller.jog['state'], 'stop_pending')
        # No command may be sent while the device is unavailable.
        self.assertEqual(mount.move_axis_calls, [(1, 0.25)])

    def test_pending_stop_cancels_axis_after_same_simulator_reconnect(self):
        controller, old_mount = self._pending_controller()
        application = controller.application
        calls_before = list(old_mount.move_axis_calls)
        reconnected = FakeMount(name=old_mount.Name,
                                ascom=FakeAscom(Name=old_mount.AscomMount.Name,
                                                Description=old_mount.AscomMount.Description,
                                                DriverInfo=old_mount.AscomMount.DriverInfo,
                                                DriverVersion=old_mount.AscomMount.DriverVersion))
        application.Mounts.SelectedMount = reconnected
        self.assertTrue(self._wait_for(lambda: controller.jog is None))
        self.assertIn((1, 0.0), reconnected.move_axis_calls)
        self.assertGreaterEqual(reconnected.stop_calls, 1)
        self.assertTrue(reconnected.Tracking)
        self.assertEqual(old_mount.move_axis_calls, calls_before)
        last = controller.jog_status({})['last_stop']
        self.assertTrue(last['reconnected'])
        status = controller.status({})
        self.assertEqual(status['jog']['state'], 'idle')
        self.assertTrue(status['jog']['last_stop']['reconnected'])

    def test_pending_stop_never_commands_a_different_device(self):
        controller, _ = self._pending_controller()
        other = FakeMount(name='ASCOM OmniSim Telescope B')
        controller.application.Mounts.SelectedMount = other
        self.assertFalse(self._wait_for(lambda: controller.jog is None, timeout=1.5))
        self.assertEqual(other.move_axis_calls, [])
        self.assertEqual(other.stop_calls, 0)
        with self.assertRaises(BridgeError) as raised:
            controller.stop({})
        self.assertEqual(raised.exception.code, 'jog_stop_pending')
        self.assertIn('mount_changed', str(raised.exception))
        self.assertEqual(other.move_axis_calls, [])
        self.assertEqual(controller.jog['state'], 'stop_pending')

    def test_explicit_stop_cancels_pending_jog_after_reconnect(self):
        controller, old_mount = self._pending_controller()
        reconnected = FakeMount(name=old_mount.Name)
        controller.application.Mounts.SelectedMount = reconnected
        # Keep the watchdog from racing the explicit stop.
        controller.jog['next_stop_attempt'] = time.monotonic() + 60.0
        result = controller.stop({})
        self.assertTrue(result['stopped'])
        self.assertTrue(result['jog_stop']['reconnected'])
        self.assertIsNone(controller.jog)
        self.assertIn((1, 0.0), reconnected.move_axis_calls)
        self.assertGreaterEqual(reconnected.stop_calls, 1)

    def test_heartbeat_cannot_renew_a_pending_stop_lease(self):
        controller, _ = self._pending_controller()
        lease_id = controller.jog['lease_id']
        deadline = controller.jog['deadline']
        with self.assertRaises(BridgeError) as raised:
            controller.jog_heartbeat({'lease_id': lease_id, 'lease_seconds': 5.0})
        self.assertEqual(raised.exception.code, 'jog_stop_pending')
        self.assertEqual(controller.jog['deadline'], deadline)

    def test_heartbeats_cannot_hide_a_disconnected_mount(self):
        controller, old_mount = self.controller()
        started = controller.jog_start({'axis': 'dec', 'direction': -1,
                                        'rate_index': 0, 'lease_seconds': 5.0})
        lease_id = started['lease_id']
        old_mount.AscomMount.Connected = False
        old_mount.Connected = False
        # Keep renewing the lease as a still-open page would.  The watchdog
        # must still notice the lost device instead of letting the lease run.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and controller.jog is not None and                 controller.jog.get('state') == 'moving':
            try:
                controller.jog_heartbeat({'lease_id': lease_id, 'lease_seconds': 5.0})
            except BridgeError:
                break
            time.sleep(0.2)
        self.assertIsNotNone(controller.jog)
        self.assertEqual(controller.jog['state'], 'stop_pending')
        with self.assertRaises(BridgeError) as raised:
            controller.jog_heartbeat({'lease_id': lease_id, 'lease_seconds': 5.0})
        self.assertEqual(raised.exception.code, 'jog_stop_pending')

        reconnected = FakeMount(name=old_mount.Name)
        controller.application.Mounts.SelectedMount = reconnected
        self.assertTrue(self._wait_for(lambda: controller.jog is None))
        self.assertIn((1, 0.0), reconnected.move_axis_calls)


    def test_failed_axis_cancel_keeps_retrying_until_it_succeeds(self):
        class ZeroFailingMount(FakeMount):
            def __init__(self):
                super(ZeroFailingMount, self).__init__()
                self.reject_zero = False

            def MoveAxis(self, axis, rate):
                if rate == 0.0 and self.reject_zero:
                    raise RuntimeError('axis cancel refused')
                super(ZeroFailingMount, self).MoveAxis(axis, rate)

        mount = ZeroFailingMount()
        controller, _ = self.controller(mount)
        started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                        'rate_index': 0, 'lease_seconds': 2.0})
        mount.reject_zero = True
        with self.assertRaises(BridgeError) as raised:
            controller.jog_stop({'lease_id': started['lease_id']})
        self.assertEqual(raised.exception.code, 'jog_stop_pending')
        self.assertIsNotNone(controller.jog)
        self.assertEqual(controller.jog['state'], 'stop_pending')
        self.assertNotIn((0, 0.0), mount.move_axis_calls)

        mount.reject_zero = False
        self.assertTrue(self._wait_for(lambda: controller.jog is None))
        self.assertIn((0, 0.0), mount.move_axis_calls)
        self.assertGreaterEqual(mount.stop_calls, 1)


    def test_concurrent_stop_and_jog_stop_do_not_deadlock_ui_dispatcher(self):
        """mount.stop must not take jog_lock inside the SharpCap UI callback.

        Reproduction of the real deadlock: jog_stop holds jog_lock while
        waiting for the single UI dispatcher, while mount.stop's callback runs
        on that dispatcher and used to acquire jog_lock in _clear_jog().
        """
        import queue

        class SingleThreadDispatcher(object):
            def __init__(self):
                self.requests = queue.Queue()
                self.condition = threading.Condition()
                self.enqueued = 0
                self.thread = threading.Thread(
                    target=self._run, name='fake-sharpcap-dispatcher', daemon=True)
                self.thread.start()

            def _run(self):
                while True:
                    item = self.requests.get()
                    if item is None:
                        return
                    callback, done = item
                    try:
                        done['result'] = callback()
                    except BaseException as error:
                        done['error'] = error
                    finally:
                        done['event'].set()

            def count(self):
                with self.condition:
                    return self.enqueued

            def wait_for_count(self, expected, timeout=1.0):
                with self.condition:
                    return self.condition.wait_for(
                        lambda: self.enqueued >= expected, timeout)

            def invoke(self, callback):
                done = {'event': threading.Event()}
                with self.condition:
                    self.enqueued += 1
                    self.condition.notify_all()
                self.requests.put((callback, done))
                if not done['event'].wait(2.0):
                    raise TimeoutError('SharpCap dispatcher invoke timed out')
                if 'error' in done:
                    raise done['error']
                return done['result']

            def shutdown(self):
                self.requests.put(None)
                self.thread.join(timeout=2.0)

        dispatcher = SingleThreadDispatcher()
        controller_box = {}
        result = {}
        jog_stop_done = threading.Event()
        hook_state = {'fired': False}
        lease_box = {}

        class CoordinatedMount(FakeMount):
            def Stop(self):
                super(CoordinatedMount, self).Stop()
                if hook_state['fired']:
                    return
                hook_state['fired'] = True
                controller = controller_box['controller']
                lease_id = lease_box['lease_id']
                started_at = dispatcher.count()

                def run_jog_stop():
                    try:
                        result['jog_stop'] = controller.jog_stop({'lease_id': lease_id})
                    except BaseException as error:
                        result['jog_stop_error'] = error
                    finally:
                        jog_stop_done.set()

                threading.Thread(target=run_jog_stop,
                                 name='test-jog-stop', daemon=True).start()
                if not dispatcher.wait_for_count(started_at + 1, timeout=1.0):
                    raise RuntimeError('jog_stop did not reach the dispatcher')

        mount = CoordinatedMount()
        controller = mount_module.MountController(
            FakeApplication(mount), dispatcher.invoke)
        controller_box['controller'] = controller
        try:
            started = controller.jog_start({'axis': 'ra', 'direction': 1,
                                            'rate_index': 0, 'lease_seconds': 5.0})
            lease_box['lease_id'] = started['lease_id']
            # Keep the lease watchdog out of this deterministic interleaving.
            with controller.jog_lock:
                controller.jog['deadline'] = time.monotonic() + 60.0
                controller.jog['next_health_check'] = time.monotonic() + 60.0
            stopped = controller.stop({})
            self.assertTrue(stopped['stopped'])
            self.assertTrue(jog_stop_done.wait(2.0), 'jog_stop did not finish')
            self.assertNotIn('jog_stop_error', result)
            self.assertTrue(result['jog_stop']['stopped'])
            self.assertIsNone(controller.jog)
            self.assertEqual(mount.move_axis_calls[-1], (0, 0.0))
        finally:
            controller.close()
            dispatcher.shutdown()


    def test_mount_list_is_read_only_and_reports_selection(self):
        first = ConnectableMount(name='Mount A')
        second = ConnectableMount(name='Mount B', connected=False)
        controller, _ = self.controller(first)
        controller.application.Mounts = FakeMounts(second, [first, second])
        result = controller.list_mounts({})
        self.assertTrue(result['available'])
        self.assertEqual(result['selected_index'], 1)
        self.assertEqual([entry['name'] for entry in result['mounts']],
                         ['Mount A', 'Mount B'])
        self.assertEqual([entry['connected'] for entry in result['mounts']],
                         [True, False])
        self.assertEqual([entry['selected'] for entry in result['mounts']],
                         [False, True])
        self.assertTrue(all(entry['ascom'] for entry in result['mounts']))
        self.assertEqual(controller.list_mounts.__self__, controller)
        with self.assertRaises(BridgeError) as raised:
            controller.list_mounts({'x': 1})
        self.assertEqual(raised.exception.code, 'invalid_params')
        del controller.application.Mounts
        self.assertFalse(controller.list_mounts({})['available'])
        self.assertFalse(hasattr(controller, 'connection_set'))
        self.assertFalse(hasattr(mount_module, 'CONNECTION_IDENTITY_FIELDS'))


if __name__ == '__main__':
    unittest.main()
