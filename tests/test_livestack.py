"""Unit tests for capability-gated control of an active SharpCap Live Stack."""
import os
import tempfile
import unittest

from bridge.core import BridgeError
from bridge.livestack import LiveStackController


class FakePoint:
    def __init__(self, x, y):
        self.X = x
        self.Y = y


class FakeActions:
    def __init__(self, transform):
        self.transform = transform
        self.calls = []

    def Pause(self):
        self.calls.append('Pause')
        self.transform.IsPaused = True

    def Resume(self):
        self.calls.append('Resume')
        self.transform.IsPaused = False

    def DoAutoStretch(self):
        self.calls.append('DoAutoStretch')

    def DoAutoWhiteBalance(self):
        self.calls.append('DoAutoWhiteBalance')


class FakeTransform:
    def __init__(self, directory):
        self.directory = directory
        self.StackedFrames = 12
        self.TotalFrames = 15
        self.LastSavedAtFrames = 0
        self.IsPaused = False
        self.AlignActive = True
        self.DriftOffset = FakePoint(1.25, -0.5)
        self.Actions = FakeActions(self)
        self.saved_files = []
        self.save_calls = []
        self.save_arguments = []
        self.reset_calls = 0
        self.save_error = None
        self.save_creates = True
        self.save_empty = False
        self.save_returns = None
        self.save_seen_fallback = False
        self.get_saved_files_error = None

    def Reset(self):
        self.reset_calls += 1
        self.StackedFrames = 0
        self.TotalFrames = 0
        self.LastSavedAtFrames = 0

    def _record_save(self, name, bit_depth, filename):
        path = os.path.join(self.directory, name)
        self.save_calls.append((name, bit_depth, path))
        self.save_arguments.append((name, bit_depth, filename))
        if self.save_error is not None:
            raise RuntimeError(self.save_error)
        if self.save_creates:
            if self.save_empty:
                open(path, 'wb').close()
            else:
                with open(path, 'wb') as stream:
                    stream.write(b'stack-data')
            self.saved_files.append(path)
            return self.save_returns if self.save_returns is not None else None
        return self.save_returns

    def SaveFrame(self, bit_depth, filename):
        return self._record_save('stack_%s.fits' % bit_depth, bit_depth, filename)

    def SaveFrameAsSeen(self, filename):
        return self._record_save('viewed.png', None, filename)

    def SaveImageWithDisplayStretch(self, filename):
        self.save_seen_fallback = True
        return self._record_save('stretched.png', None, filename)

    def GetSavedFiles(self):
        if self.get_saved_files_error is not None:
            raise RuntimeError(self.get_saved_files_error)
        return list(self.saved_files)


class FakeApplication:
    def __init__(self, active=False, transform=None):
        self.IsLiveStacking = active
        self.LiveStacking = transform


class LiveStackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.transform = FakeTransform(self.temp.name)
        self.app = FakeApplication(active=True, transform=self.transform)
        self.controller = LiveStackController(self.app)

    def tearDown(self):
        self.temp.cleanup()

    def assert_error(self, code, call):
        with self.assertRaises(BridgeError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_unsupported_application_reports_unavailable(self):
        controller = LiveStackController(object())
        status = controller.status()
        self.assertFalse(status['supported'])
        self.assertEqual(status['reason'], 'unsupported')
        self.assertFalse(status['can_pause'])
        self.assertFalse(status['can_save_stack'])
        self.assert_error('unsupported', lambda: controller.action('pause'))
        self.assert_error('unsupported', lambda: controller.save({'mode': 'stack'}))

    def test_inactive_session_is_read_only_and_never_started(self):
        app = FakeApplication(active=False, transform=None)
        controller = LiveStackController(app)
        status = controller.status()
        self.assertTrue(status['supported'])
        self.assertIs(status['active'], False)
        self.assertFalse(status['transform_present'])
        self.assertEqual(status['reason'], 'not_active')
        self.assertFalse(status['can_pause'])
        self.assertFalse(status['can_reset'])
        self.assertFalse(status['can_save_stack'])
        self.assert_error('livestack_inactive', lambda: controller.action('reset'))
        self.assert_error('livestack_inactive', lambda: controller.action('auto_stretch'))
        self.assert_error('livestack_inactive',
                          lambda: controller.save({'mode': 'stack', 'bit_depth': 16}))
        self.assertEqual(self.transform.reset_calls, 0)
        self.assertEqual(self.transform.save_calls, [])

    def test_active_session_without_transform_is_refused(self):
        app = FakeApplication(active=True, transform=None)
        controller = LiveStackController(app)
        status = controller.status()
        self.assertIs(status['active'], True)
        self.assertEqual(status['reason'], 'transform_unavailable')
        self.assertFalse(status['can_pause'])
        self.assert_error('livestack_unavailable', lambda: controller.action('pause'))

    def test_status_reads_counters_pause_drift_and_capabilities(self):
        status = self.controller.status()
        self.assertTrue(status['supported'])
        self.assertIs(status['active'], True)
        self.assertTrue(status['transform_present'])
        self.assertIs(status['paused'], False)
        self.assertEqual(status['stacked_frames'], 12)
        self.assertEqual(status['total_frames'], 15)
        self.assertEqual(status['last_saved_at_frames'], 0)
        self.assertEqual(status['drift_offset'], {'x': 1.25, 'y': -0.5})
        self.assertIs(status['align_active'], True)
        self.assertTrue(status['can_pause'])
        self.assertFalse(status['can_resume'])
        self.assertTrue(status['can_reset'])
        self.assertTrue(status['can_auto_stretch'])
        self.assertTrue(status['can_auto_white_balance'])
        self.assertTrue(status['can_save_stack'])
        self.assertTrue(status['can_save_viewed'])
        self.assertEqual(status['save_stack_method'], 'SaveFrame')
        self.assertEqual(status['save_viewed_method'], 'SaveFrameAsSeen')
        self.assertIsNone(status['reason'])
        self.assertEqual(status['errors'], {})

    def test_pause_and_resume_confirm_from_readback(self):
        paused = self.controller.action('pause')
        self.assertEqual(paused['method'], 'Actions.Pause')
        self.assertTrue(paused['dispatched'])
        self.assertTrue(paused['confirmed'])
        self.assertIs(paused['readback_paused'], True)
        self.assertEqual(self.transform.Actions.calls, ['Pause'])
        self.assertFalse(paused['livestack']['can_pause'])
        self.assertTrue(paused['livestack']['can_resume'])
        self.assert_error('invalid_state', lambda: self.controller.action('pause'))
        resumed = self.controller.action('resume')
        self.assertEqual(resumed['method'], 'Actions.Resume')
        self.assertTrue(resumed['confirmed'])
        self.assertIs(resumed['readback_paused'], False)
        self.assertEqual(self.transform.Actions.calls, ['Pause', 'Resume'])
        self.assert_error('invalid_state', lambda: self.controller.action('resume'))

    def test_missing_pause_action_is_refused(self):
        self.transform.Actions = None
        status = self.controller.status()
        self.assertFalse(status['can_pause'])
        self.assertFalse(status['can_resume'])
        self.assert_error('unsupported', lambda: self.controller.action('pause'))
        self.assertEqual(self.transform.Actions, None)
        self.assertIs(self.transform.IsPaused, False)

    def test_auto_stretch_and_white_balance_dispatch_without_fake_readback(self):
        stretched = self.controller.action('auto_stretch')
        self.assertEqual(stretched['method'], 'Actions.DoAutoStretch')
        self.assertTrue(stretched['dispatched'])
        self.assertIsNone(stretched['confirmed'])
        balanced = self.controller.action('auto_white_balance')
        self.assertEqual(balanced['method'], 'Actions.DoAutoWhiteBalance')
        self.assertTrue(balanced['dispatched'])
        self.assertIsNone(balanced['confirmed'])
        self.assertEqual(self.transform.Actions.calls,
                         ['DoAutoStretch', 'DoAutoWhiteBalance'])
        self.assertEqual(self.transform.reset_calls, 0)

    def test_reset_is_confirmed_only_when_frames_clear(self):
        result = self.controller.action('reset')
        self.assertEqual(result['method'], 'Reset')
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['frames_before'], 12)
        self.assertEqual(result['readback_stacked_frames'], 0)

        # A reset that does not clear frames must not be reported as confirmed.
        transform = FakeTransform(self.temp.name)
        transform.Reset = lambda: None
        controller = LiveStackController(FakeApplication(active=True, transform=transform))
        unconfirmed = controller.action('reset')
        self.assertFalse(unconfirmed['confirmed'])
        self.assertEqual(unconfirmed['readback_stacked_frames'], 12)

    def test_auto_adjustment_failure_is_structured(self):
        def fail():
            raise RuntimeError('driver error')
        self.transform.Actions.DoAutoStretch = fail
        self.assert_error('livestack_action_failed',
                          lambda: self.controller.action('auto_stretch'))

    def test_invalid_action_and_parameter_validation(self):
        for bad in (None, '', 'start', 'stop', 'Pause', 1):
            self.assert_error('invalid_params', lambda bad=bad: self.controller.action(bad))
        for bad in (None, [], {}, {'mode': 'other'}, {'mode': 'stack', 'foo': 1},
                    {'mode': 'viewed', 'bit_depth': 8},
                    {'mode': 'stack', 'bit_depth': 32},
                    {'mode': 'stack', 'bit_depth': True},
                    {'mode': 'stack', 'bit_depth': '16'},
                    {'mode': 'stack', 'bit_depth': 16.0}):
            self.assert_error('invalid_params', lambda bad=bad: self.controller.save(bad))
        self.assertEqual(self.transform.save_calls, [])

    def test_save_stack_defaults_to_16_bit_null_filename_and_confirms_file(self):
        result = self.controller.save({'mode': 'stack'})
        self.assertEqual(result['method'], 'SaveFrame')
        self.assertEqual(result['bit_depth'], 16)
        self.assertTrue(result['dispatched'])
        self.assertTrue(result['confirmed'])
        self.assertIsNone(result['reason'])
        self.assertEqual(result['file'], self.transform.save_calls[0][2])
        self.assertTrue(result['file_exists'])
        self.assertEqual(result['file_size'], 10)
        # Caller never supplies a filename: SharpCap default naming is used.
        self.assertEqual(self.transform.save_arguments,
                         [('stack_16.fits', 16, None)])
        self.assertEqual(result['frames_before'], 12)
        self.assertEqual(result['last_saved_at_frames_after'], 0)

    def test_save_stack_supports_8_bit(self):
        result = self.controller.save({'mode': 'stack', 'bit_depth': 8})
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['bit_depth'], 8)
        self.assertEqual(len(self.transform.save_calls), 1)

    def test_save_viewed_uses_save_frame_as_seen_or_fallback(self):
        result = self.controller.save({'mode': 'viewed'})
        self.assertEqual(result['method'], 'SaveFrameAsSeen')
        self.assertIsNone(result['bit_depth'])
        self.assertTrue(result['confirmed'])
        self.assertEqual(self.transform.save_arguments,
                         [('viewed.png', None, None)])

        transform = FakeTransform(self.temp.name)
        transform.SaveFrameAsSeen = None
        controller = LiveStackController(FakeApplication(active=True, transform=transform))
        fallback = controller.save({'mode': 'viewed'})
        self.assertEqual(fallback['method'], 'SaveImageWithDisplayStretch')
        self.assertTrue(transform.save_seen_fallback)
        self.assertTrue(fallback['confirmed'])

    def test_save_requires_stacked_frames(self):
        self.transform.StackedFrames = 0
        status = self.controller.status()
        self.assertFalse(status['can_save_stack'])
        self.assertFalse(status['can_save_viewed'])
        self.assert_error('empty_stack',
                          lambda: self.controller.save({'mode': 'stack'}))
        self.assertEqual(self.transform.save_calls, [])

        self.transform.StackedFrames = None
        status = self.controller.status()
        self.assertFalse(status['can_save_stack'])
        self.assertIn('stacked_frames', status['errors'])
        self.assert_error('livestack_state_unavailable',
                          lambda: self.controller.save({'mode': 'stack'}))
        self.assertEqual(self.transform.save_calls, [])

    def test_save_reports_unconfirmed_when_no_new_file_is_evidence(self):
        self.transform.save_creates = False
        result = self.controller.save({'mode': 'stack'})
        self.assertTrue(result['dispatched'])
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'no_new_file')
        self.assertIsNone(result['file'])

    def test_save_reports_missing_or_empty_file(self):
        self.transform.save_creates = False
        self.transform.save_returns = os.path.join(self.temp.name, 'missing.fits')
        missing = self.controller.save({'mode': 'stack'})
        self.assertFalse(missing['confirmed'])
        self.assertEqual(missing['reason'], 'file_not_found')
        self.assertTrue(missing['file'].endswith('missing.fits'))

        transform = FakeTransform(self.temp.name)
        transform.save_empty = True
        controller = LiveStackController(FakeApplication(active=True, transform=transform))
        empty = controller.save({'mode': 'stack'})
        self.assertFalse(empty['confirmed'])
        self.assertEqual(empty['reason'], 'file_empty')
        self.assertEqual(empty['file_size'], 0)

    def test_save_reports_saved_files_list_unavailable(self):
        self.transform.get_saved_files_error = 'enumeration failed'
        result = self.controller.save({'mode': 'stack'})
        self.assertTrue(result['dispatched'])
        self.assertFalse(result['confirmed'])
        self.assertIn(result['reason'], ('saved_files_before_unavailable',
                                         'saved_files_unavailable'))
        self.assertEqual(len(self.transform.save_calls), 1)

    def test_save_method_failure_is_structured(self):
        self.transform.save_error = 'disk full'
        self.assert_error('livestack_save_failed',
                          lambda: self.controller.save({'mode': 'stack'}))

    def test_property_read_failure_is_recorded_and_fails_closed(self):
        class BrokenTransform(FakeTransform):
            @property
            def StackedFrames(self):
                raise RuntimeError('read failed')

            @StackedFrames.setter
            def StackedFrames(self, value):
                pass

        transform = BrokenTransform(self.temp.name)
        controller = LiveStackController(FakeApplication(active=True, transform=transform))
        status = controller.status()
        self.assertIsNone(status['stacked_frames'])
        self.assertEqual(status['errors'].get('stacked_frames'), 'read failed')
        self.assertFalse(status['can_save_stack'])
        self.assert_error('livestack_state_unavailable',
                          lambda: controller.save({'mode': 'stack'}))

    def test_actions_never_start_or_stop_live_stacking(self):
        for action in ('pause', 'resume', 'reset', 'auto_stretch',
                       'auto_white_balance'):
            method = getattr(self.transform, 'Start', None)
            self.assertIsNone(method)
            stop = getattr(self.transform, 'Stop', None)
            self.assertIsNone(stop)
        self.assertFalse(hasattr(self.transform, 'Start'))
        self.assertFalse(hasattr(self.transform, 'Stop'))
        self.controller.action('auto_stretch')
        self.controller.action('reset')
        self.assertFalse(hasattr(self.transform, 'Start'))
        self.assertFalse(hasattr(self.transform, 'Stop'))


if __name__ == '__main__':
    unittest.main()
