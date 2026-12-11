import unittest

from bridge.frame_identity import (cache_identity, canonical, classify_source,
                                   presentation_identity, source_identity, source_timing)


BASE = {
    'camera': 'ZWO ASI585MC',
    'frame_end_utc': '2026-12-09T12:00:00.1000000Z',
    'width': 1920, 'height': 1080, 'bit_depth': 8,
    'effective_bit_depth': 8, 'colour_space': 'RAW8', 'binning': '2',
    'crop': [0, 0, 1920, 1080], 'frame_flags': 'FromCamera',
    'display_levels': {'DisplayBlackLevel': 0.0, 'DisplayMidLevel': 0.5,
                       'DisplayWhiteLevel': 1.0, 'DisplayStretchEnable': True},
}


class FrameIdentityTests(unittest.TestCase):
    def test_source_identity_ignores_frame_index_and_call_count(self):
        first, quality = source_identity(dict(BASE, frame_index=10))
        second, quality2 = source_identity(dict(BASE, frame_index=999))
        self.assertEqual(quality, 'timestamp')
        self.assertEqual(quality2, 'timestamp')
        self.assertEqual(canonical(first), canonical(second))
        self.assertNotIn('frame_index', first)

    def test_source_identity_changes_with_timestamp_and_geometry(self):
        first, _ = source_identity(BASE)
        later, _ = source_identity(dict(BASE, frame_end_utc='2026-12-09T12:00:01.1000000Z'))
        binned, _ = source_identity(dict(BASE, binning='1', width=3840, height=2160))
        self.assertNotEqual(canonical(first), canonical(later))
        self.assertNotEqual(canonical(first), canonical(binned))

    def test_missing_timestamp_never_invents_a_source(self):
        source, quality = source_identity(dict(BASE, frame_end_utc=''))
        self.assertIsNone(source)
        self.assertEqual(quality, 'missing')

    def test_presentation_identity_changes_for_display_or_render_only(self):
        first = presentation_identity(BASE, (1280, 75, 'bilinear', False))
        second = presentation_identity(dict(BASE, frame_end_utc='2026-12-09T12:00:09Z',
                                            frame_index=77),
                                       (1280, 75, 'bilinear', False))
        self.assertEqual(canonical(first), canonical(second))
        levels = dict(BASE['display_levels'], DisplayMidLevel=0.6)
        changed = presentation_identity(dict(BASE, display_levels=levels),
                                        (1280, 75, 'bilinear', False))
        self.assertNotEqual(canonical(first), canonical(changed))
        rendered = presentation_identity(BASE, (960, 75, 'bilinear', False))
        self.assertNotEqual(canonical(first), canonical(rendered))

    def test_cache_identity_changes_for_either_side(self):
        source, _ = source_identity(BASE)
        presentation = presentation_identity(BASE, (1280, 75, 'bilinear', False))
        key = cache_identity(source, presentation)
        self.assertNotEqual(canonical(key), canonical(cache_identity(
            source_identity(dict(BASE, frame_end_utc='2026-12-09T12:00:01Z'))[0], presentation)))
        self.assertNotEqual(canonical(key), canonical(cache_identity(
            source, presentation_identity(dict(BASE, display_levels={}), (1280, 75, 'bilinear', False)))))


class SourceStateExpectedValueTests(unittest.TestCase):
    """Expected thresholds are written down here, not inferred from the helper."""

    def test_timing_thresholds_for_short_and_long_exposures(self):
        short = source_timing(50, 1 / 12)
        self.assertEqual(short['expected_interval_ms'], 83.3)
        self.assertEqual(short['stale_after_ms'], 2500.0)
        one_second = source_timing(1000, 1 / 12)
        self.assertEqual(one_second['expected_interval_ms'], 1000.0)
        self.assertEqual(one_second['stale_after_ms'], 3000.0)
        two_seconds = source_timing(2000, 1 / 12)
        self.assertEqual(two_seconds['expected_interval_ms'], 2000.0)
        self.assertEqual(two_seconds['stale_after_ms'], 6000.0)
        for exposure_ms, stale_ms in ((10000, 30000.0), (15000, 45000.0),
                                      (30000, 90000.0)):
            timing = source_timing(exposure_ms, 1 / 12)
            self.assertTrue(timing['known'])
            self.assertEqual(timing['stale_after_ms'], stale_ms)
        unknown = source_timing(None, 1 / 12)
        self.assertFalse(unknown['known'])
        self.assertIsNone(unknown['expected_interval_ms'])
        self.assertEqual(unknown['stale_after_ms'], 30000.0)

    def test_known_exposure_stall_cap_is_bounded_above_the_exposure(self):
        # A pathological configured exposure must not create an unbounded
        # wait, but the cap is still longer than the exposure itself.
        timing = source_timing(60000, 1 / 12)
        self.assertTrue(timing['known'])
        self.assertEqual(timing['stale_after_ms'], 120000.0)
        self.assertEqual(classify_source('duplicate', 121.0, 60000, 1 / 12)['state'],
                         'stalled')

    def test_long_exposure_wait_is_not_a_stall(self):
        waiting = classify_source('duplicate', 0.6, 1000, 1 / 12)
        self.assertEqual(waiting['state'], 'waiting')
        still_live = classify_source('duplicate', 0.4, 1000, 1 / 12)
        self.assertEqual(still_live['state'], 'live')

    def test_measured_slow_cadence_widens_the_stall_window(self):
        timing = source_timing(125, 1 / 12, observed_interval=4.5)
        self.assertTrue(timing['known'])
        self.assertEqual(timing['expected_interval_ms'], 4500.0)
        self.assertEqual(timing['stale_after_ms'], 13500.0)
        self.assertEqual(timing['observed_interval_ms'], 4500.0)
        waiting = classify_source('duplicate', 3.0, 125, 1 / 12,
                                  observed_interval=4.5)
        self.assertEqual(waiting['state'], 'waiting')
        self.assertEqual(classify_source('duplicate', 13.6, 125, 1 / 12,
                                         observed_interval=4.5)['state'], 'stalled')

    def test_startup_grace_until_cadence_is_measured(self):
        timing = source_timing(50, 1 / 12, startup_grace=True)
        self.assertEqual(timing['stale_after_ms'], 15000.0)
        self.assertNotEqual(classify_source('duplicate', 3.0, 50, 1 / 12,
                                            startup_grace=True)['state'], 'stalled')
        measured = source_timing(50, 1 / 12, observed_interval=0.1)
        self.assertEqual(measured['stale_after_ms'], 2500.0)

    def test_observed_interval_sample_is_capped(self):
        timing = source_timing(125, 1 / 12, observed_interval=60)
        self.assertEqual(timing['observed_interval_ms'], 10000.0)
        self.assertEqual(timing['stale_after_ms'], 30000.0)

    def test_a_missing_or_old_identity_never_becomes_a_new_frame(self):
        self.assertEqual(classify_source('missing', None, 1000, 1 / 12)['state'],
                         'identity_unavailable')
        self.assertEqual(classify_source('duplicate', 3.1, 1000, 1 / 12)['state'],
                         'stalled')
        self.assertEqual(classify_source('timestamp', 6.1, 2000, 1 / 12)['state'],
                         'stalled')
        self.assertEqual(classify_source('timestamp', 0.0, 1000, 1 / 12)['state'],
                         'live')
        self.assertEqual(classify_source('duplicate', 29.0, None, 1 / 12)['state'],
                         'exposure_unknown')
        self.assertEqual(classify_source('duplicate', 31.0, None, 1 / 12)['state'],
                         'stalled')
        self.assertEqual(classify_source('duplicate', 89.0, 30000, 1 / 12)['state'],
                         'waiting')
        self.assertEqual(classify_source('duplicate', 91.0, 30000, 1 / 12)['state'],
                         'stalled')

    def test_short_exposure_does_not_enter_waiting_state(self):
        self.assertEqual(classify_source('duplicate', 0.2, 50, 1 / 12)['state'], 'live')
        self.assertEqual(classify_source('duplicate', 2.6, 50, 1 / 12)['state'], 'stalled')


if __name__ == '__main__':
    unittest.main()
