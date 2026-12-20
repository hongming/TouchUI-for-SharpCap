"""Unit tests for capability-gated electric focuser control."""
import threading
import time
import unittest

from bridge.core import BridgeError
from bridge.focuser import FocuserController


class FakeFocuser:
    def __init__(self):
        self.Name = 'ZWO EAF'
        self.Connected = True
        self.Position = 1200
        self.IsMoving = False
        self.Temperature = 18.5
        self.MaxStep = 50000
        self.StepSize = 2.0
        self.Absolute = True
        self.move_calls = []
        self.halt_calls = 0
        self.move_error = None
        self.halt_error = None
        self.on_move = None
        self.on_halt = None

    def Move(self, position):
        self.move_calls.append(position)
        if self.move_error is not None:
            raise RuntimeError(self.move_error)
        if self.on_move is not None:
            self.on_move(self, position)
        else:
            self.Position = position
            self.IsMoving = True

    def Halt(self):
        self.halt_calls += 1
        if self.halt_error is not None:
            raise RuntimeError(self.halt_error)
        if self.on_halt is not None:
            self.on_halt(self)
        else:
            self.IsMoving = False


class FakeAscomFocuser:
    def __init__(self, wrapper):
        self.wrapper = wrapper
        self.MaxStep = 10000
        self.Absolute = True
        self.Temperature = 17.25
        self.IsMoving = False
        self.halt_calls = 0

    def Halt(self):
        self.halt_calls += 1
        self.IsMoving = False
        self.wrapper.IsMoving = False


class FakeCollection:
    def __init__(self, selected=None):
        self.SelectedFocuser = selected


class FakeApplication:
    def __init__(self, selected=None, has_collection=True):
        if has_collection:
            self.Focusers = FakeCollection(selected)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def make_controller(focuser=None, app=None, clock=None):
    if app is None:
        app = FakeApplication(focuser)
    return FocuserController(app, clock=clock)


class FocuserCapabilityTests(unittest.TestCase):
    def assert_error(self, code, call):
        with self.assertRaises(BridgeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_no_focuser_or_collection_is_unavailable(self):
        for app in (FakeApplication(None), FakeApplication(has_collection=False)):
            controller = make_controller(app=app)
            status = controller.status()
            self.assertFalse(status['available'])
            self.assertEqual(status['reason'], 'no_focuser')
            self.assertFalse(status['can_move'])
            self.assertFalse(status['can_stop'])
            self.assert_error('no_focuser', lambda: controller.move(100))
            self.assert_error('no_focuser', controller.stop)

    def test_connected_focuser_reports_all_capabilities(self):
        focuser = FakeFocuser()
        status = make_controller(focuser).status()
        self.assertTrue(status['available'])
        self.assertEqual(status['name'], 'ZWO EAF')
        self.assertTrue(status['connected'])
        self.assertEqual(status['position'], 1200)
        self.assertFalse(status['is_moving'])
        self.assertFalse(status['raw_is_moving'])
        self.assertFalse(status['move_pending'])
        self.assertTrue(status['temperature_available'])
        self.assertEqual(status['temperature_c'], 18.5)
        self.assertEqual(status['min_position'], 0)
        self.assertEqual(status['max_step'], 50000)
        self.assertEqual(status['step_size_um'], 2.0)
        self.assertTrue(status['absolute_supported'])
        self.assertTrue(status['can_move'])
        self.assertTrue(status['can_stop'])
        self.assertEqual(status['stop_method'], 'Halt')
        self.assertIsNone(status['move_reason'])
        self.assertIsNone(status['reason'])
        self.assertEqual(status['errors'], {})

    def test_ascom_fallback_reads_range_temperature_motion_and_stop(self):
        focuser = FakeFocuser()
        focuser.MaxStep = None
        focuser.Temperature = None
        focuser.IsMoving = None
        focuser.Absolute = None
        focuser.Halt = None
        ascom = FakeAscomFocuser(focuser)
        focuser.AscomFocuser = ascom
        controller = make_controller(focuser)
        status = controller.status()
        self.assertEqual(status['max_step'], 10000)
        self.assertEqual(status['temperature_c'], 17.25)
        self.assertFalse(status['is_moving'])
        self.assertTrue(status['can_move'])
        self.assertTrue(status['can_stop'])
        self.assertEqual(status['stop_method'], 'AscomFocuser.Halt')
        stopped = controller.stop()
        self.assertTrue(stopped['confirmed'])
        self.assertEqual(ascom.halt_calls, 1)

    def test_disconnected_focuser_is_read_only(self):
        focuser = FakeFocuser()
        focuser.Connected = False
        controller = make_controller(focuser)
        status = controller.status()
        self.assertTrue(status['available'])
        self.assertFalse(status['connected'])
        self.assertFalse(status['can_move'])
        self.assertFalse(status['can_stop'])
        self.assertEqual(status['move_reason'], 'disconnected')
        self.assert_error('focuser_disconnected', lambda: controller.move(100))
        self.assert_error('focuser_disconnected', controller.stop)
        self.assertEqual(focuser.move_calls, [])
        self.assertEqual(focuser.halt_calls, 0)

    def test_missing_capabilities_are_reported_and_refused(self):
        cases = (
            ('Move', 'move_unavailable'),
            ('Position', 'position_unavailable'),
            ('MaxStep', 'range_unavailable'),
            ('IsMoving', 'motion_state_unavailable'),
        )
        for attribute, reason in cases:
            focuser = FakeFocuser()
            setattr(focuser, attribute, None)
            controller = make_controller(focuser)
            status = controller.status()
            self.assertFalse(status['can_move'], attribute)
            self.assertEqual(status['move_reason'], reason, attribute)
            self.assert_error('unsupported', lambda: controller.move(1500))
            self.assertEqual(focuser.move_calls, [], attribute)
        relative = FakeFocuser()
        relative.Absolute = False
        controller = make_controller(relative)
        status = controller.status()
        self.assertFalse(status['can_move'])
        self.assertEqual(status['move_reason'], 'relative_only')
        self.assert_error('unsupported', lambda: controller.move(1500))
        self.assertEqual(relative.move_calls, [])

    def test_zero_temperature_and_missing_temperature(self):
        focuser = FakeFocuser()
        focuser.Temperature = 0.0
        status = make_controller(focuser).status()
        self.assertTrue(status['temperature_available'])
        self.assertEqual(status['temperature_c'], 0.0)
        focuser.Temperature = None
        status = make_controller(focuser).status()
        self.assertFalse(status['temperature_available'])
        self.assertIsNone(status['temperature_c'])

    def test_read_errors_are_collected_without_crashing_status(self):
        class RaisingFocuser(FakeFocuser):
            @property
            def Position(self):
                raise RuntimeError('position read failed')
            @Position.setter
            def Position(self, value):
                pass

        focuser = RaisingFocuser()
        controller = make_controller(focuser)
        status = controller.status()
        self.assertTrue(status['available'])
        self.assertIsNone(status['position'])
        self.assertIn('position', status['errors'])
        self.assertFalse(status['can_move'])


class FocuserMoveTests(unittest.TestCase):
    def assert_error(self, code, call):
        with self.assertRaises(BridgeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_invalid_and_out_of_range_positions_are_refused(self):
        focuser = FakeFocuser()
        controller = make_controller(focuser)
        for bad in (True, '1200', 1200.5, None):
            self.assert_error('invalid_params', lambda: controller.move(bad))
        for bad in (-1, 50001):
            self.assert_error('out_of_range', lambda: controller.move(bad))
        self.assertEqual(focuser.move_calls, [])
        self.assertEqual(focuser.IsMoving, False)

    def test_move_to_current_position_is_a_confirmed_noop(self):
        focuser = FakeFocuser()
        controller = make_controller(focuser)
        result = controller.move(1200)
        self.assertTrue(result['accepted'])
        self.assertTrue(result['arrived'])
        self.assertFalse(result['changed'])
        self.assertEqual(focuser.move_calls, [])

    def test_move_tracks_pending_until_readback_confirms_arrival(self):
        focuser = FakeFocuser()
        controller = make_controller(focuser)
        result = controller.move(1500)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['arrived'])
        self.assertTrue(result['moving'])
        self.assertEqual(focuser.move_calls, [1500])
        self.assertEqual(result['focuser']['target_position'], 1500)
        self.assertTrue(result['focuser']['move_pending'])
        self.assertTrue(result['focuser']['is_moving'])
        self.assert_error('busy', lambda: controller.move(1600))
        self.assertEqual(focuser.move_calls, [1500])
        focuser.IsMoving = False
        status = controller.status()
        self.assertFalse(status['move_pending'])
        self.assertFalse(status['is_moving'])
        self.assertIsNone(status['target_position'])
        self.assertFalse(status['move_unconfirmed'])

    def test_immediate_arrival_is_confirmed_from_readback(self):
        focuser = FakeFocuser()
        focuser.IsMoving = False
        focuser.on_move = lambda obj, pos: setattr(obj, 'Position', pos)
        controller = make_controller(focuser)
        result = controller.move(1500)
        self.assertTrue(result['arrived'])
        self.assertTrue(result['accepted'])
        self.assertTrue(result['changed'])
        self.assertFalse(result['focuser']['move_pending'])
        self.assertEqual(result['readback_position'], 1500)

    def test_premature_not_moving_is_treated_as_pending_then_unconfirmed(self):
        focuser = FakeFocuser()
        # Simulates SharpCap's overshoot/backlash window: IsMoving briefly false
        # while Position has not reached the requested target yet.
        focuser.on_move = lambda obj, pos: None
        clock = FakeClock()
        controller = make_controller(focuser, clock=clock)
        result = controller.move(1500)
        self.assertFalse(result['arrived'])
        self.assertTrue(result['focuser']['move_pending'])
        self.assertTrue(result['focuser']['is_moving'])
        clock.now += 10.0
        status = controller.status()
        self.assertTrue(status['move_pending'])
        self.assertTrue(status['is_moving'])
        self.assert_error('busy', lambda: controller.move(1700))
        clock.now += 25.0
        status = controller.status()
        self.assertFalse(status['move_pending'])
        self.assertFalse(status['is_moving'])
        self.assertTrue(status['move_unconfirmed'])
        self.assertEqual(status['last_requested_position'], 1500)
        focuser.on_move = None
        moved = controller.move(1700)
        self.assertTrue(moved['accepted'])
        self.assertFalse(moved['focuser']['move_unconfirmed'])

    def test_late_arrival_clears_unconfirmed_without_new_move(self):
        focuser = FakeFocuser()
        focuser.on_move = lambda obj, pos: None
        clock = FakeClock()
        controller = make_controller(focuser, clock=clock)
        controller.move(1500)
        clock.now += 31.0
        status = controller.status()
        self.assertTrue(status['move_unconfirmed'])
        focuser.Position = 1500
        status = controller.status()
        self.assertFalse(status['move_unconfirmed'])
        self.assertIsNone(status['last_requested_position'])

    def test_driver_move_error_is_structured_and_leaves_no_pending_move(self):
        focuser = FakeFocuser()
        focuser.move_error = 'driver rejected move'
        controller = make_controller(focuser)
        self.assert_error('focuser_move_failed', lambda: controller.move(1500))
        status = controller.status()
        self.assertFalse(status['move_pending'])
        self.assertFalse(status['is_moving'])
        focuser.move_error = None
        self.assertTrue(controller.move(1500)['accepted'])

    def test_focuser_change_or_disconnect_preserves_unconfirmed_target(self):
        focuser = FakeFocuser()
        app = FakeApplication(focuser)
        controller = make_controller(app=app)
        controller.move(1500)
        self.assertTrue(controller.status()['move_pending'])
        app.Focusers.SelectedFocuser = FakeFocuser()
        changed = controller.status()
        self.assertFalse(changed['move_pending'])
        self.assertTrue(changed['move_unconfirmed'])
        self.assertEqual(changed['last_requested_position'], 1500)
        replacement = app.Focusers.SelectedFocuser
        controller.move(1800)
        self.assertTrue(controller.status()['move_pending'])
        replacement.Connected = False
        status = controller.status()
        self.assertFalse(status['move_pending'])
        self.assertTrue(status['move_unconfirmed'])
        self.assertEqual(status['last_requested_position'], 1800)
        replacement.Connected = True
        replacement.Position = 1800
        replacement.IsMoving = False
        cleared = controller.status()
        self.assertFalse(cleared['move_unconfirmed'])
        self.assertIsNone(cleared['last_requested_position'])

    def test_move_refused_while_raw_motion_is_reported(self):
        focuser = FakeFocuser()
        focuser.IsMoving = True
        controller = make_controller(focuser)
        self.assert_error('busy', lambda: controller.move(1500))
        self.assertEqual(focuser.move_calls, [])

    def test_blocking_driver_move_defers_stop_until_driver_returns(self):
        """S11: a blocking Move delays stop; stop is reachable once Move returns."""
        focuser = FakeFocuser()
        entered = threading.Event()
        release = threading.Event()

        def blocked_move(f, position):
            entered.set()
            release.wait(3)
            f.Position = position
            f.IsMoving = True

        focuser.on_move = blocked_move
        controller = make_controller(focuser)
        outcome = {}

        def do_move():
            try:
                outcome['move'] = controller.move(1500)
            except Exception as error:
                outcome['move_error'] = error

        mover = threading.Thread(target=do_move)
        mover.start()
        self.assertTrue(entered.wait(1.0), 'driver Move did not start')

        stop_started = threading.Event()

        def do_stop():
            stop_started.set()
            try:
                outcome['stop'] = controller.stop()
            except Exception as error:
                outcome['stop_error'] = error

        stopper = threading.Thread(target=do_stop)
        stopper.start()
        self.assertTrue(stop_started.wait(1.0))
        time.sleep(0.1)
        self.assertEqual(focuser.halt_calls, 0)
        self.assertTrue(stopper.is_alive())

        release.set()
        mover.join(2.0)
        stopper.join(2.0)
        self.assertFalse(mover.is_alive())
        self.assertFalse(stopper.is_alive())
        self.assertNotIn('move_error', outcome)
        self.assertNotIn('stop_error', outcome)
        self.assertTrue(outcome['move']['moving'])
        self.assertTrue(outcome['stop']['confirmed'])
        self.assertEqual(focuser.halt_calls, 1)


class FocuserIdentityAndStopTests(unittest.TestCase):
    def assert_error(self, code, call):
        with self.assertRaises(BridgeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_unknown_motion_state_does_not_confirm_arrival(self):
        focuser = FakeFocuser()
        focuser.on_move = lambda obj, pos: None
        clock = FakeClock()
        controller = make_controller(focuser, clock=clock)

        def move_with_unknown_state(obj, pos):
            obj.Position = pos
            obj.IsMoving = None

        focuser.on_move = move_with_unknown_state
        result = controller.move(1500)
        self.assertFalse(result['arrived'])
        self.assertTrue(result['focuser']['move_pending'])
        self.assertIsNone(result['focuser']['raw_is_moving'])
        status = controller.status()
        self.assertTrue(status['move_pending'])
        self.assertFalse(status['move_unconfirmed'])
        clock.now += 31.0
        timed_out = controller.status()
        self.assertFalse(timed_out['move_pending'])
        self.assertTrue(timed_out['move_unconfirmed'])
        self.assertEqual(timed_out['last_requested_position'], 1500)
        focuser.IsMoving = False
        self.assertFalse(controller.status()['move_unconfirmed'])

    def test_stop_selection_change_cannot_confirm_old_focuser_stopped(self):
        focuser = FakeFocuser()
        focuser.IsMoving = True
        app = FakeApplication(focuser)
        replacement = FakeFocuser()
        replacement.Name = 'ZWO EAF'  # same display name, different instance
        replacement.Position = 1000
        replacement.IsMoving = False

        def switch_selection(_obj):
            app.Focusers.SelectedFocuser = replacement

        focuser.on_halt = switch_selection
        controller = make_controller(app=app)
        result = controller.stop()
        self.assertFalse(result['confirmed'])
        self.assertTrue(result['device_changed'])
        self.assertTrue(focuser.IsMoving)
        self.assertEqual(focuser.halt_calls, 1)
        self.assertEqual(replacement.halt_calls, 0)

    def test_stop_with_unreadable_motion_or_disconnect_is_unconfirmed(self):
        focuser = FakeFocuser()
        focuser.IsMoving = True
        focuser.on_halt = lambda obj: setattr(obj, 'IsMoving', None)
        controller = make_controller(focuser)
        result = controller.stop()
        self.assertFalse(result['confirmed'])
        self.assertIsNone(result['moving'])

        focuser2 = FakeFocuser()
        focuser2.IsMoving = True
        focuser2.on_halt = lambda obj: setattr(obj, 'Connected', False)
        controller2 = make_controller(focuser2)
        self.assertFalse(controller2.stop()['confirmed'])


class FocuserStopTests(unittest.TestCase):
    def assert_error(self, code, call):
        with self.assertRaises(BridgeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_stop_confirms_from_readback_and_clears_pending(self):
        focuser = FakeFocuser()
        controller = make_controller(focuser)
        controller.move(1500)
        self.assertTrue(controller.status()['move_pending'])
        focuser.IsMoving = True
        result = controller.stop()
        self.assertTrue(result['confirmed'])
        self.assertFalse(result['moving'])
        self.assertEqual(result['stop_method'], 'Halt')
        self.assertEqual(focuser.halt_calls, 1)
        status = controller.status()
        self.assertFalse(status['move_pending'])
        self.assertFalse(status['move_unconfirmed'])
        self.assertFalse(status['is_moving'])

    def test_stop_not_confirmed_when_readback_still_moving(self):
        focuser = FakeFocuser()
        focuser.IsMoving = True
        focuser.on_halt = lambda obj: None
        controller = make_controller(focuser)
        result = controller.stop()
        self.assertFalse(result['confirmed'])
        self.assertTrue(result['moving'])
        self.assertEqual(focuser.halt_calls, 1)

    def test_stop_unavailable_or_failed_is_structured(self):
        focuser = FakeFocuser()
        focuser.Halt = None
        controller = make_controller(focuser)
        status = controller.status()
        self.assertFalse(status['can_stop'])
        self.assertIsNone(status['stop_method'])
        self.assert_error('unsupported', controller.stop)
        faulty = FakeFocuser()
        faulty.halt_error = 'halt failed'
        self.assert_error('focuser_stop_failed', make_controller(faulty).stop)

    def test_stop_while_disconnected_is_refused(self):
        focuser = FakeFocuser()
        focuser.Connected = False
        self.assert_error('focuser_disconnected', make_controller(focuser).stop)
        self.assertEqual(focuser.halt_calls, 0)


if __name__ == '__main__':
    unittest.main()
