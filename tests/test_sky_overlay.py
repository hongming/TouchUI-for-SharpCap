"""Read-only sky overlay target selection and mapping tests (CPython)."""
import json
import unittest

from bridge import annotation, sky_overlay
from bridge.core import BridgeError

WCS = {
    'CD1_1': -5.9823665651492774e-05, 'CD1_2': 0.0011843660613521934,
    'CD2_1': -0.0012083053588867188, 'CD2_2': -5.9747697378043085e-05,
    'CRPIX1': 640.0, 'CRPIX2': 480.0,
    'CRVAL1': 83.83635443316305, 'CRVAL2': -5.3098125477893285,
    'NAXIS1': 1280, 'NAXIS2': 960,
}


def make_frame(index=12, end='2026-12-07T00:00:00Z'):
    return {'camera': 'Test Cameras::Test Camera 1 (Deep Sky)', 'frame_index': index,
            'frame_end_utc': end, 'width': 1280, 'height': 960,
            'bit_depth': 8, 'colour_space': 'RGB24', 'binning': None}


def payload(frame):
    identity = [frame['camera'], frame['frame_index'], frame['frame_end_utc'],
                frame['width'], frame['height'], frame['bit_depth'],
                frame['colour_space'], frame['binning']]
    return {'frame': frame,
            'frame_id': json.dumps(identity, separators=(',', ':'), sort_keys=True)}


class FakeProvider(object):
    def __init__(self, can_map=True, header=None, failure=''):
        self.can_map = can_map
        self.header = WCS if header is None else header
        self.FailureMessage = failure
        self.Orientation_UpDegreesEastOfNorth = 0.0

    def CanMapPixel(self):
        return self.can_map


def sky_overlay_binding(frame):
    from bridge.solve_validity import binding_from_frame
    return binding_from_frame(frame)


class FakeApplication(object):
    def __init__(self, provider=None):
        self.PixelPositionProvider = provider if provider is not None else FakeProvider()


READ_HEADER = lambda provider: dict(provider.header)


def tan_map(provider, ra_deg, dec_deg):
    return annotation.tan_world_to_pixel(WCS, ra_deg, dec_deg)


class SkyOverlayTests(unittest.TestCase):
    def test_parameter_validation(self):
        self.assertEqual(sky_overlay.parse_params({}), (9.0, 40))
        self.assertEqual(sky_overlay.parse_params({'mag_limit': 5, 'limit': 80}), (5.0, 80))
        for bad, code in (
                ({'mag_limit': 4.9}, 'out_of_range'),
                ({'mag_limit': 14.1}, 'out_of_range'),
                ({'mag_limit': True}, 'invalid_params'),
                ({'limit': 0}, 'invalid_params'),
                ({'limit': 81}, 'invalid_params'),
                ({'limit': 1.5}, 'invalid_params'),
                ({'other': 1}, 'invalid_params'),
                ([], 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                sky_overlay.parse_params(bad)
            self.assertEqual(raised.exception.code, code)

    def test_field_radius_covers_corners(self):
        radius = sky_overlay.field_radius_deg(WCS)
        half_diag = (WCS['NAXIS1'] / 2.0) * (WCS['CD1_1'] ** 2 + WCS['CD2_1'] ** 2) ** 0.5
        self.assertGreater(radius, half_diag)
        self.assertLessEqual(radius, 10.0)

    def test_targets_include_orion_nebula_inside_frame(self):
        calls = []
        frame = make_frame()
        app = FakeApplication()

        def read_frame():
            calls.append(1)
            return payload(frame)

        result = sky_overlay.annotation_targets(app, read_frame, {'limit': 30},
                                                read_header=READ_HEADER, map_point=tan_map)
        self.assertFalse(result['stale'])
        self.assertIsNone(result['reason'])
        self.assertEqual(result['frame_id'], payload(frame)['frame_id'])
        self.assertIsNotNone(result['calibration']['calibration_id'])
        self.assertGreater(result['target_count'], 0)
        self.assertEqual(len(calls), 2)
        names = [target['id'] for target in result['targets']]
        self.assertIn('M42', names)
        m42 = result['targets'][names.index('M42')]
        self.assertTrue(m42['inside'])
        self.assertLess(abs(m42["pixel"]["x"] - 640.0), 100.0)
        self.assertLess(abs(m42["pixel"]["y"] - 480.0), 100.0)
        for target in result['targets']:
            self.assertLessEqual(target['mag'], 9.0)
            self.assertIn('name', target)
            self.assertIn('kind', target)

    def test_magnitude_limit_and_count_cap(self):
        app = FakeApplication()
        bright = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                {'mag_limit': 6, 'limit': 80},
                                                read_header=READ_HEADER, map_point=tan_map)
        faint = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                               {'mag_limit': 12, 'limit': 80},
                                               read_header=READ_HEADER, map_point=tan_map)
        self.assertTrue(all(target['mag'] <= 6.0 for target in bright['targets']))
        self.assertGreaterEqual(faint['target_count'], bright['target_count'])
        capped = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                {'limit': 2}, read_header=READ_HEADER, map_point=tan_map)
        self.assertEqual(capped['target_count'], 2)
        self.assertEqual(capped['limit'], 2)

    def test_provider_unavailable_is_stale_without_targets(self):
        app = FakeApplication(FakeProvider(can_map=False, failure='not solved'))
        result = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                read_header=READ_HEADER, map_point=tan_map)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'provider_unavailable')
        self.assertEqual(result['targets'], [])
        self.assertEqual(result['target_count'], 0)
        self.assertEqual(result['calibration']['failure_message'], 'not solved')

    def test_missing_header_is_stale(self):
        app = FakeApplication(FakeProvider(header={}))
        result = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                read_header=READ_HEADER, map_point=tan_map)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'provider_unavailable')
        self.assertEqual(result['targets'], [])

    def test_no_frame_and_disconnected_are_stale(self):
        app = FakeApplication()

        def raise_error(code):
            def reader():
                raise BridgeError(code, 'x')
            return reader

        for code in ('no_frame', 'camera_disconnected'):
            result = sky_overlay.annotation_targets(app, raise_error(code), read_header=READ_HEADER, map_point=tan_map)
            self.assertTrue(result['stale'])
            self.assertEqual(result['reason'], code)
            self.assertEqual(result['targets'], [])

        def other_error():
            raise BridgeError('invalid_params', 'x')

        with self.assertRaises(BridgeError):
            sky_overlay.annotation_targets(app, other_error, read_header=READ_HEADER, map_point=tan_map)

    def test_live_frame_advance_keeps_targets_valid(self):
        # A live camera advances the frame index during mapping; the camera
        # geometry and provider mapping are unchanged, so targets stay valid.
        app = FakeApplication()
        frames = [payload(make_frame(1)), payload(make_frame(2))]
        result = sky_overlay.annotation_targets(app, lambda: frames.pop(0) if len(frames) > 1
                                                else frames[0], read_header=READ_HEADER, map_point=tan_map)
        self.assertFalse(result['stale'])
        self.assertGreater(result['target_count'], 0)

    def test_geometry_change_during_mapping_is_stale(self):
        app = FakeApplication()
        first = payload(make_frame(1))
        other = make_frame(2)
        other['width'] = 640
        other['height'] = 480
        frames = [first, payload(other)]
        result = sky_overlay.annotation_targets(app, lambda: frames.pop(0) if len(frames) > 1
                                                else frames[0], read_header=READ_HEADER, map_point=tan_map)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'frame_changed')
        self.assertEqual(result['targets'], [])
        self.assertEqual(result['target_count'], 0)

    def test_mapping_failures_are_reported_per_target(self):
        app = FakeApplication()
        calls = []

        def flaky_map(provider, ra_deg, dec_deg):
            calls.append(1)
            if len(calls) == 1:
                return None
            if len(calls) == 2:
                raise RuntimeError('outside chart')
            return 10.0, 10.0

        result = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                {'limit': 3}, read_header=READ_HEADER, map_point=flaky_map)
        self.assertFalse(result['stale'])
        self.assertEqual(result['target_count'], 3)
        self.assertIsNone(result['targets'][0]['pixel'])
        self.assertIn('error', result['targets'][1])
        self.assertFalse(result['targets'][0]['inside'])
        self.assertTrue(result['targets'][2]['inside'])
        # A target outside the frame is reported, not hidden.
        off = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                             {'limit': 1},
                                             read_header=READ_HEADER, map_point=lambda p, r, d: (-5.0, 10.0))
        self.assertFalse(off['targets'][0]['inside'])
        self.assertEqual(off['targets'][0]['pixel'], {'x': -5.0, 'y': 10.0})

    def _solve_job(self, state='succeeded', has_mapping=True, success=True):
        class FakeMapping(object):
            HasMapping = has_mapping

        return {'state': state, 'mapping': FakeMapping(), 'result': {
            'success': success,
            'position': {'right_ascension_raw': WCS['CRVAL1'] / 15.0,
                         'declination_raw': WCS['CRVAL2']},
            'field_size_degrees': [1.546, 1.137],
            'orientation_raw': 272.9}}

    def test_solve_mapping_fallback_when_provider_gated(self):
        app = FakeApplication(FakeProvider(
            can_map=False, failure='Plate solve results too far from mount position, please resync'))
        fallback = sky_overlay.solve_job_fallback(self._solve_job())
        self.assertIsNotNone(fallback)
        self.assertEqual(fallback['source'], 'SolveResults.MappingData')
        result = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                solve_fallback=fallback,
                                                read_header=READ_HEADER, map_point=tan_map)
        self.assertFalse(result['stale'])
        self.assertEqual(result['mapping_mode'], 'solve_mapping')
        self.assertGreater(result['target_count'], 0)
        self.assertTrue(result['calibration']['can_map_pixel'])
        self.assertEqual(result['calibration']['source'], 'SolveResults.MappingData')
        self.assertIsNone(result['calibration']['failure_message'])
        self.assertIn('too far', result['calibration']['provider_failure_message'])
        self.assertTrue(any(t.get('inside') for t in result['targets']))

    def test_solve_mapping_fallback_without_provider_object(self):
        class NoProvider(object):
            PixelPositionProvider = None

        result = sky_overlay.annotation_targets(
            NoProvider(), lambda: payload(make_frame()),
            solve_fallback=sky_overlay.solve_job_fallback(self._solve_job()),
            map_point=tan_map)
        self.assertFalse(result['stale'])
        self.assertGreater(result['target_count'], 0)

    def test_provider_mapping_preferred_over_solve_fallback(self):
        app = FakeApplication()
        result = sky_overlay.annotation_targets(
            app, lambda: payload(make_frame()),
            solve_fallback=sky_overlay.solve_job_fallback(self._solve_job()),
            read_header=READ_HEADER, map_point=tan_map)
        self.assertFalse(result['stale'])
        self.assertEqual(result['mapping_mode'], 'provider_wcs')
        self.assertEqual(result['calibration']['source'],
                         'PixelPositionProvider.GetCDHeaderInfo(J2000)')

    def test_solve_job_fallback_validation(self):
        self.assertIsNone(sky_overlay.solve_job_fallback(None))
        self.assertIsNone(sky_overlay.solve_job_fallback(
            self._solve_job(state='failed')))
        self.assertIsNone(sky_overlay.solve_job_fallback(
            self._solve_job(has_mapping=False)))
        self.assertIsNone(sky_overlay.solve_job_fallback(
            self._solve_job(success=False)))
        job = self._solve_job()
        job['mapping'] = None
        self.assertIsNone(sky_overlay.solve_job_fallback(job))
        job = self._solve_job()
        job['result']['field_size_degrees'] = [None, None]
        self.assertIsNone(sky_overlay.solve_job_fallback(job))


    def _tracker_for(self, frame=None, clock=None, ttl=90.0):
        from bridge import solve_validity
        class Clock(object):
            value = 100.0
            def __call__(self):
                return self.value
        clk = clock or Clock()
        tracker = solve_validity.SolveValidityTracker(ttl_seconds=ttl, clock=clk)
        binding = solve_validity.binding_from_frame(frame or make_frame())
        tracker.solve_started(binding, 'sol-1')
        tracker.solve_succeeded('sol-1', 'provider_wcs',
                                '2026-12-24T12:00:00Z', clk())
        return tracker, clk

    def test_smart_priority_categories_and_axis_distance(self):
        app = FakeApplication()
        result = sky_overlay.annotation_targets(
            app, lambda: payload(make_frame()), {'mag_limit': 9, 'limit': 32},
            read_header=READ_HEADER, map_point=tan_map)
        self.assertFalse(result['stale'])
        ranks = [t['priority_rank'] for t in result['targets']]
        self.assertEqual(ranks, sorted(ranks))
        cat = [t['category'] for t in result['targets']]
        rank_by_cat = {'messier': 0, 'deep-sky': 1, 'star': 2, 'other': 3}
        self.assertEqual(ranks, [rank_by_cat[c] for c in cat])
        # Messier entries come first; M43 is nearer the field centre than M42,
        # so within the category it ranks first.
        self.assertEqual(result['targets'][0]['id'], 'M43')
        self.assertEqual(result['targets'][0]['category'], 'messier')
        names = [t['id'] for t in result['targets']]
        self.assertIn('M42', names)
        self.assertLess(names.index('M42'), ranks.index(1) if 1 in ranks else len(ranks))
        for target in result['targets']:
            if target.get('pixel') is not None:
                self.assertIsNotNone(target['axis_distance_px'])
            else:
                self.assertIsNone(target['axis_distance_px'])
        # Category mapping for catalog rows.
        self.assertEqual(sky_overlay.target_category({'kind': 'messier'}), 'messier')
        self.assertEqual(sky_overlay.target_category({'kind': 'deep-sky'}), 'deep-sky')
        self.assertEqual(sky_overlay.target_category({'kind': 'star'}), 'star')
        self.assertEqual(sky_overlay.target_category({'kind': 'planet'}), 'other')

    def test_validity_fresh_attaches_snapshot_and_source(self):
        tracker, clk = self._tracker_for()
        result = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame()),
            {'mag_limit': 9, 'limit': 8}, read_header=READ_HEADER,
            map_point=tan_map, validity=tracker)
        self.assertFalse(result['stale'])
        validity = result['validity']
        self.assertEqual(validity['state'], 'FRESH')
        self.assertEqual(validity['solution_id'], 'sol-1')
        self.assertIsNotNone(validity['solved_at_utc'])
        self.assertIsNotNone(validity['age_seconds'])
        self.assertEqual(validity['image_identity']['width'], 1280)
        self.assertEqual(validity['mapping_source'],
                         'PixelPositionProvider.GetCDHeaderInfo(J2000)')
        self.assertFalse(validity['field_motion_verified'])
        self.assertTrue(validity['usable_for_overlay'])
        self.assertGreater(result['target_count'], 0)

    def test_validity_blocks_targets_when_not_fresh(self):
        tracker, clk = self._tracker_for()
        tracker.invalidate('mount_motion')
        result = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame()),
            read_header=READ_HEADER, map_point=tan_map, validity=tracker)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'mount_motion')
        self.assertEqual(result['targets'], [])
        self.assertEqual(result['validity']['state'], 'STALE')
        self.assertTrue(result['validity']['historical'])

    def test_m42_then_unobserved_manual_move_goes_stale_at_ttl(self):
        tracker, clk = self._tracker_for()
        fresh = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame()),
            {'limit': 8}, read_header=READ_HEADER, map_point=tan_map,
            validity=tracker)
        self.assertFalse(fresh['stale'])
        self.assertIn('M42', [t['id'] for t in fresh['targets']])
        # A manual Dob move is not observable through camera metadata; the
        # same camera/frame geometry stays identical.  Only the conservative
        # TTL catches it and hides the old field labels.
        clk.value += 91.0
        stale = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame(13)),
            {'limit': 8}, read_header=READ_HEADER, map_point=tan_map,
            validity=tracker)
        self.assertTrue(stale['stale'])
        self.assertEqual(stale['reason'], 'validity_timeout')
        self.assertEqual(stale['targets'], [])
        self.assertEqual(stale['validity']['state'], 'STALE')
        self.assertIsNotNone(stale['validity']['solved_at_utc'])
        self.assertGreaterEqual(stale['validity']['age_seconds'], 90.0)

    def test_same_geometry_stale_solution_never_returns_targets(self):
        old = make_frame()
        tracker, clk = self._tracker_for(frame=old)
        # Binning/ROI geometry changes after solve.
        new_frame = dict(make_frame(20), width=640, height=480,
                         binning='2', crop=[0, 0, 640, 480])
        result = sky_overlay.annotation_targets(
            FakeApplication(),
            lambda: {'frame': new_frame, 'frame_id': 'geom-new'},
            read_header=lambda provider: dict(WCS, NAXIS1=640, NAXIS2=480),
            map_point=tan_map, validity=tracker)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'geometry_changed')
        self.assertEqual(result['targets'], [])
        # Returning to the original frame geometry does not revive it.
        again = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame(21)),
            read_header=READ_HEADER, map_point=tan_map, validity=tracker)
        self.assertTrue(again['stale'])
        self.assertEqual(again['reason'], 'geometry_changed')
        self.assertEqual(again['targets'], [])

    def test_new_solve_and_failed_solve_block_old_overlay(self):
        tracker, clk = self._tracker_for()
        tracker.solve_started(sky_overlay_binding(make_frame()), 'sol-2')
        solving = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame()),
            read_header=READ_HEADER, map_point=tan_map, validity=tracker)
        self.assertTrue(solving['stale'])
        self.assertEqual(solving['reason'], 'solve_in_progress')
        self.assertEqual(solving['targets'], [])
        self.assertEqual(solving['validity']['state'], 'SOLVING')
        # Late completion of the old solution must be ignored.
        self.assertFalse(tracker.solve_succeeded('sol-1', 'provider_wcs'))
        tracker.solve_failed('solve_failed')
        failed = sky_overlay.annotation_targets(
            FakeApplication(), lambda: payload(make_frame()),
            read_header=READ_HEADER, map_point=tan_map, validity=tracker)
        self.assertTrue(failed['stale'])
        self.assertEqual(failed['reason'], 'solve_failed')
        self.assertEqual(failed['targets'], [])

    def test_provider_unavailable_with_fresh_solution_is_unknown(self):
        tracker, clk = self._tracker_for()
        tracker.solve_started(sky_overlay_binding(make_frame()), 'sol-3')
        tracker.solve_succeeded('sol-3', 'provider_wcs', None, clk())
        app = FakeApplication(FakeProvider(can_map=False, failure='not solved'))
        result = sky_overlay.annotation_targets(
            app, lambda: payload(make_frame()),
            read_header=READ_HEADER, map_point=tan_map, validity=tracker)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'provider_unavailable')
        self.assertEqual(result['targets'], [])
        self.assertEqual(result['validity']['state'], 'UNKNOWN')
        self.assertEqual(result['validity']['reason'], 'mapping_unavailable')
        self.assertFalse(result['validity']['usable_for_overlay'])

    def test_camera_disconnect_invalidates_tracker(self):
        tracker, clk = self._tracker_for()

        def disconnected():
            raise BridgeError('camera_disconnected', 'x')

        result = sky_overlay.annotation_targets(
            FakeApplication(), disconnected, read_header=READ_HEADER,
            map_point=tan_map, validity=tracker)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'camera_disconnected')
        self.assertEqual(result['validity']['state'], 'STALE')
        self.assertEqual(result['validity']['reason'], 'camera_disconnected')
        self.assertEqual(tracker.snapshot()['state'], 'STALE')

    def test_provider_unavailable_without_solve_fallback(self):
        app = FakeApplication(FakeProvider(
            can_map=False, failure='Plate solve results too far from mount position, please resync'))
        result = sky_overlay.annotation_targets(app, lambda: payload(make_frame()),
                                                read_header=READ_HEADER, map_point=tan_map)
        self.assertTrue(result['stale'])
        self.assertEqual(result['reason'], 'provider_unavailable')
        self.assertEqual(result['calibration']['failure_message'],
                         'Plate solve results too far from mount position, please resync')

    def test_header_dict_is_copied_with_frame_size(self):
        values = sky_overlay.wcs_from_header(dict(WCS), 640, 480)
        self.assertEqual(values['NAXIS1'], 640)
        self.assertEqual(values['NAXIS2'], 480)
        self.assertIsNone(sky_overlay.wcs_from_header({'CRVAL1': 1}, 640, 480))
        self.assertIsNone(sky_overlay.wcs_from_header(None, 640, 480))


if __name__ == '__main__':
    unittest.main()
