"""Solve result validity state-machine tests (pure CPython)."""
import unittest


from bridge.solve_validity import (STATE_FAILED, STATE_FRESH, STATE_NO_SOLUTION,
                                   STATE_SOLVING, STATE_STALE, STATE_UNKNOWN,
                                   SolveValidityTracker, binding_from_frame, solution_geometry_key)

BASE_FRAME = {
    'camera': 'Test Camera 1 (Deep Sky)', 'frame_index': 10,
    'frame_end_utc': '2026-12-24T12:00:00Z', 'width': 1280, 'height': 960,
    'bit_depth': 8, 'colour_space': 'RGB24', 'binning': None,
    'crop': [0, 0, 1280, 960],
}


class Clock(object):
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


class SolveValidityTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.wall = Clock(1766577600.0)
        self.tracker = SolveValidityTracker(ttl_seconds=90.0, clock=self.clock,
                                            wall_clock=self.wall)
        self.binding = binding_from_frame(BASE_FRAME)

    def _fresh(self, solution_id='sol-1', source='provider_wcs'):
        self.tracker.solve_started(self.binding, solution_id)
        self.clock.value += 2.0
        self.assertTrue(self.tracker.solve_succeeded(
            solution_id, mapping_source=source,
            solved_at_utc='2026-12-24T12:00:02Z',
            solved_monotonic=self.clock.value))
        return self.tracker.snapshot()

    def test_initial_state_is_no_solution(self):
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_NO_SOLUTION)
        self.assertEqual(snap['reason'], 'no_solution')
        self.assertIsNone(snap['age_seconds'])
        self.assertFalse(snap['usable_for_overlay'])
        self.assertFalse(snap['field_motion_verified'])
        self.assertIn('known_motion_events_only', snap['trust_basis'])

    def test_solving_transition_then_fresh_with_explicit_age(self):
        self.tracker.solve_started(self.binding, 'sol-1')
        self.assertEqual(self.tracker.snapshot()['state'], STATE_SOLVING)
        self.assertFalse(self.tracker.snapshot()['usable_for_overlay'])
        self.assertTrue(self.tracker.solve_succeeded(
            'sol-1', 'SolveResults.MappingData', '2026-12-24T12:00:02Z',
            self.clock.value))
        self.clock.value += 2.0
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_FRESH)
        self.assertEqual(snap['solution_id'], 'sol-1')
        self.assertEqual(snap['solved_at_utc'], '2026-12-24T12:00:02Z')
        self.assertEqual(snap['mapping_source'], 'SolveResults.MappingData')
        self.assertAlmostEqual(snap['age_seconds'], 2.0, places=3)
        self.assertAlmostEqual(snap['expires_in_seconds'], 88.0, places=3)
        self.assertEqual(snap['ttl_seconds'], 90.0)
        self.assertEqual(snap['image_identity']['width'], 1280)
        self.assertEqual(snap['image_identity']['height'], 960)
        self.assertTrue(snap['usable_for_overlay'])
        self.assertFalse(snap['historical'])
        # Time not expired must never be reported as verified motion.
        self.assertFalse(snap['field_motion_verified'])

    def test_ttl_timeout_marks_stale_and_hides_overlay(self):
        self._fresh()
        self.clock.value += 89.0
        live = self.tracker.check(geometry_key=self.binding['geometry_key'])
        self.assertEqual(live['state'], STATE_FRESH)
        self.clock.value += 1.0
        stale = self.tracker.check(geometry_key=self.binding['geometry_key'])
        self.assertEqual(stale['state'], STATE_STALE)
        self.assertEqual(stale['reason'], 'validity_timeout')
        self.assertEqual(stale['invalidated_reason'], 'validity_timeout')
        self.assertFalse(stale['usable_for_overlay'])
        self.assertTrue(stale['historical'])
        self.assertIsNotNone(stale['solution_id'])
        self.assertIsNotNone(stale['solved_at_utc'])
        self.assertGreaterEqual(stale['age_seconds'], 90.0)
        # The solution never becomes fresh again without a new solve.
        self.clock.value += 10.0
        self.assertEqual(self.tracker.snapshot()['state'], STATE_STALE)

    def test_same_camera_geometry_does_not_keep_old_solution_forever(self):
        self._fresh()
        # Identical frame geometry and camera: only the time bound catches
        # a manually moved (unobservable) field.
        self.assertEqual(self.tracker.snapshot()['geometry_key'],
                         self.binding['geometry_key'])
        self.clock.value += 91.0
        snap = self.tracker.check(geometry_key=self.binding['geometry_key'])
        self.assertEqual(snap['state'], STATE_STALE)
        self.assertEqual(snap['reason'], 'validity_timeout')

    def test_geometry_change_invalidates_and_stays_stale(self):
        self._fresh()
        changed = dict(BASE_FRAME, width=640, height=480, binning='2',
                       crop=[0, 0, 640, 480])
        new_key = solution_geometry_key(changed)
        self.assertNotEqual(new_key, self.binding['geometry_key'])
        snap = self.tracker.check(geometry_key=new_key)
        self.assertEqual(snap['state'], STATE_STALE)
        self.assertEqual(snap['reason'], 'geometry_changed')
        self.assertFalse(snap['usable_for_overlay'])
        # Returning to the old geometry must not resurrect the old solution.
        again = self.tracker.check(geometry_key=self.binding['geometry_key'])
        self.assertEqual(again['state'], STATE_STALE)
        self.assertEqual(again['reason'], 'geometry_changed')

    def test_camera_disconnect_and_known_motion_events_invalidate(self):
        for reason in ('camera_disconnected', 'camera_changed', 'mount_motion',
                       'mount_goto', 'mount_jog', 'geometry_changed'):
            tracker = SolveValidityTracker(ttl_seconds=90.0, clock=self.clock,
                                           wall_clock=self.wall)
            tracker.solve_started(self.binding, 'sol')
            tracker.solve_succeeded('sol', 'provider_wcs', None, self.clock.value)
            self.assertEqual(tracker.snapshot()['state'], STATE_FRESH)
            tracker.invalidate(reason)
            snap = tracker.snapshot()
            self.assertEqual(snap['state'], STATE_STALE, reason)
            self.assertEqual(snap['reason'], reason)
            self.assertEqual(snap['invalidated_reason'], reason)
            self.assertFalse(snap['usable_for_overlay'])

    def test_motion_during_solving_makes_completed_result_stale(self):
        self.tracker.solve_started(self.binding, 'sol')
        self.tracker.invalidate('mount_motion')
        self.assertEqual(self.tracker.snapshot()['state'], STATE_SOLVING)
        self.assertTrue(self.tracker.solve_succeeded('sol', 'provider_wcs',
                                                     None, self.clock.value))
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_STALE)
        self.assertEqual(snap['reason'], 'mount_motion')
        self.assertFalse(snap['usable_for_overlay'])

    def test_failed_solve_does_not_revive_old_solution(self):
        self._fresh('old-sol')
        self.tracker.solve_started(self.binding, 'new-sol')
        self.assertEqual(self.tracker.snapshot()['state'], STATE_SOLVING)
        self.assertTrue(self.tracker.solve_failed('solve_failed'))
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_FAILED)
        self.assertEqual(snap['reason'], 'solve_failed')
        self.assertIsNone(snap['solution_id'])
        self.assertFalse(snap['usable_for_overlay'])
        # A late success from an older/other attempt is ignored.
        self.assertFalse(self.tracker.solve_succeeded('old-sol', 'provider_wcs'))
        self.assertEqual(self.tracker.snapshot()['state'], STATE_FAILED)

    def test_new_solve_start_invalidates_previous_fresh_solution(self):
        self._fresh('sol-1')
        self.tracker.solve_started(self.binding, 'sol-2')
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_SOLVING)
        self.assertIsNone(snap['solution_id'])
        self.assertFalse(snap['usable_for_overlay'])
        # Late completion of sol-1 must not overwrite the new attempt.
        self.assertFalse(self.tracker.solve_succeeded('sol-1', 'provider_wcs'))
        self.assertEqual(self.tracker.snapshot()['state'], STATE_SOLVING)

    def test_missing_image_binding_is_unknown_not_fresh(self):
        self.tracker.solve_started(None, 'sol-x')
        self.assertTrue(self.tracker.solve_succeeded('sol-x', 'provider_wcs'))
        snap = self.tracker.snapshot()
        self.assertEqual(snap['state'], STATE_UNKNOWN)
        self.assertEqual(snap['reason'], 'image_identity_unavailable')
        self.assertIsNone(snap['image_identity'])
        self.assertFalse(snap['usable_for_overlay'])
        self.assertTrue(snap['historical'])

    def test_cancel_is_failed_and_mapping_source_can_be_recorded(self):
        self.tracker.solve_started(self.binding, 'sol-a')
        self.tracker.solve_succeeded('sol-a', None, None, self.clock.value)
        self.assertIsNone(self.tracker.snapshot()['mapping_source'])
        self.tracker.note_mapping_source('PixelPositionProvider.GetCDHeaderInfo(J2000)')
        self.assertEqual(self.tracker.snapshot()['mapping_source'],
                         'PixelPositionProvider.GetCDHeaderInfo(J2000)')
        tracker2 = SolveValidityTracker(ttl_seconds=90.0, clock=self.clock,
                                        wall_clock=self.wall)
        tracker2.solve_started(self.binding, 'sol-b')
        self.assertTrue(tracker2.solve_failed('solve_cancelled'))
        self.assertEqual(tracker2.snapshot()['state'], STATE_FAILED)
        self.assertEqual(tracker2.snapshot()['reason'], 'solve_cancelled')



class AdapterWiringTests(unittest.TestCase):
    """Static checks that the SharpCap adapter wires the validity model."""

    def test_adapter_hooks_invalidate_on_known_events(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / 'bridge' /
                  'sharpcap_control.py').read_text(encoding='utf-8')
        for text in ("self.solution_validity = SolveValidityTracker()",
                     "self.solution_validity.solve_started(binding)",
                     "self.solution_validity.invalidate('camera_changed')",
                     "self.solution_validity.invalidate('geometry_changed')",
                     "self.solution_validity.invalidate('mount_goto')",
                     "self.solution_validity.invalidate('mount_jog')",
                     "self.solution_validity.invalidate('mount_stop')",
                     "self.solution_validity.invalidate('mount_sync')",
                     "self.solution_validity.invalidate('mount_tracking_changed')",
                     "result['validity'] = self.solution_validity.snapshot()",
                     "validity=self.solution_validity"):
            self.assertIn(text, source)
        # Exposure/Gain writes do not invalidate geometry.
        start = source.index('def set_control(')
        block = source[start:source.index('def _set_control(', start)]
        self.assertIn("name in ('Binning', 'ColourSpace', 'OutputFormat')", block)

    def test_solve_controller_records_finish_timestamp(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / 'bridge' /
                  'solve.py').read_text(encoding='utf-8')
        self.assertIn("job['finished_at_utc']", source)
        self.assertIn("'finished_at_utc': job.get('finished_at_utc')", source)

if __name__ == '__main__':
    unittest.main()
