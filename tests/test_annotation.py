"""Live annotation binding and TAN projection tests (CPython, no .NET)."""
import json
import math
import unittest

import bridge.annotation as annotation
from bridge.core import BridgeError


class AnnotationTests(unittest.TestCase):
    def setUp(self):
        self.wcs = {
            'CD1_1': -5.9823665651492774e-05, 'CD1_2': 0.0011843660613521934,
            'CD2_1': -0.0012083053588867188, 'CD2_2': -5.9747697378043085e-05,
            'CRPIX1': 640.0, 'CRPIX2': 480.0,
            'CRVAL1': 83.83635443316305, 'CRVAL2': -5.3098125477893285,
            'NAXIS1': 1280, 'NAXIS2': 960,
        }

    def test_target_validation_and_units(self):
        targets = annotation.normalise_targets([
            {'id': 'a', 'name': 'A', 'ra_deg': 10.0, 'dec_deg': 20.0},
            {'id': 'b', 'ra_hours': 1.0, 'dec_deg': -30.0, 'epoch': 'J2000'},
        ])
        self.assertEqual(targets[0]['epoch'], 'J2000')
        self.assertAlmostEqual(targets[1]['ra_deg'], 15.0)
        for bad, code in [
            ({'targets': 'x'}, 'invalid_params'),
            ({'targets': [{'ra_deg': 10, 'dec_deg': 91}]}, 'out_of_range'),
            ({'targets': [{'ra_deg': 10, 'dec_deg': 0, 'epoch': 'B1950'}]}, 'invalid_params'),
            ({'targets': [{'ra_deg': float('nan'), 'dec_deg': 0}]}, 'invalid_params'),
        ]:
            with self.assertRaises(BridgeError) as raised:
                annotation.normalise_targets(bad['targets'])
            self.assertEqual(raised.exception.code, code)

    def test_tan_center_and_offsets(self):
        x, y = annotation.tan_world_to_pixel(self.wcs, self.wcs['CRVAL1'], self.wcs['CRVAL2'])
        self.assertAlmostEqual(x, 640.0, places=10)
        self.assertAlmostEqual(y, 480.0, places=10)
        # Move 10 pixels along the CD x axis; the result should be that pixel.
        ra = self.wcs['CRVAL1'] + 10.0 * self.wcs['CD1_1'] / math.cos(math.radians(self.wcs['CRVAL2']))
        dec = self.wcs['CRVAL2'] + 10.0 * self.wcs['CD2_1']
        x, y = annotation.tan_world_to_pixel(self.wcs, ra, dec)
        self.assertAlmostEqual(x, 650.0, delta=0.05)
        self.assertAlmostEqual(y, 480.0, delta=0.05)

    def test_frame_binding_identity_and_stale_reasons(self):
        frame = {'camera': 'Test Cameras::Test Camera 1 (Deep Sky)', 'frame_index': 12,
                 'frame_end_utc': '2026-12-07T00:00:00Z', 'width': 1280, 'height': 960,
                 'bit_depth': 8, 'colour_space': 'RGB24', 'binning': None}
        frame_id, binding = annotation.frame_binding(frame, 272.8, False)
        self.assertEqual(binding['frame_id'], frame_id)
        self.assertIn('Test Cameras', frame_id)
        self.assertEqual(binding['crop'], [0, 0, 1280, 960])
        calibration_id = annotation.calibration_digest(frame_id, self.wcs)
        self.assertEqual(annotation.stale_reason(frame_id, calibration_id, frame_id,
                                                 calibration_id, True), None)
        self.assertEqual(annotation.stale_reason(frame_id, calibration_id, frame_id + 'x',
                                                 calibration_id, True), 'frame_changed')
        self.assertEqual(annotation.stale_reason(frame_id, calibration_id, frame_id,
                                                 calibration_id + 'x', True), 'calibration_changed')
        self.assertEqual(annotation.stale_reason(None, None, frame_id, calibration_id, False),
                         'provider_unavailable')

    def test_stable_geometry_excludes_frame_index_and_binds_every_authority(self):
        base = {'camera': 'Test Camera 1', 'frame_index': 1,
                'frame_end_utc': '2026-12-07T00:00:00Z', 'width': 1280, 'height': 960,
                'bit_depth': 12, 'colour_space': 'RGB24', 'binning': '1'}
        geometry_id, geometry = annotation.geometry_binding(base, 272.8, False)
        next_frame = dict(base, frame_index=2,
                          frame_end_utc='2026-12-07T00:00:01Z')
        next_id, next_geometry = annotation.geometry_binding(next_frame, 272.8, False)
        self.assertEqual(geometry_id, next_id)
        self.assertEqual(geometry, next_geometry)
        first_cal = annotation.geometry_calibration_digest(geometry, self.wcs)
        self.assertEqual(first_cal,
                         annotation.geometry_calibration_digest(next_geometry, self.wcs))

        changed = dict(base, binning='2')
        binning_id, _ = annotation.geometry_binding(changed, 272.8, False)
        self.assertNotEqual(geometry_id, binning_id)
        resized = dict(base, width=640, crop=[0, 0, 640, 960])
        resized_id, _ = annotation.geometry_binding(resized, 272.8, False)
        self.assertNotEqual(geometry_id, resized_id)
        rotated_id, _ = annotation.geometry_binding(base, 271.0, False)
        self.assertNotEqual(geometry_id, rotated_id)
        # Tracking moves the provider WCS centre (CRVAL) continuously; the
        # calibration must survive that because pointing is guarded
        # separately.  A changed plate scale/orientation must still stale it.
        tracked_wcs = dict(self.wcs, CRVAL1=self.wcs['CRVAL1'] + 0.01,
                           CRVAL2=self.wcs['CRVAL2'] + 0.01)
        self.assertEqual(first_cal,
                         annotation.geometry_calibration_digest(geometry, tracked_wcs))
        other_wcs = dict(self.wcs, CD1_1=self.wcs['CD1_1'] * 1.001)
        self.assertNotEqual(first_cal, annotation.geometry_calibration_digest(geometry, other_wcs))

    def test_angular_separation_is_small_for_close_targets(self):
        self.assertEqual(annotation.angular_separation_deg(10.0, 20.0, 10.0, 20.0), 0.0)
        self.assertAlmostEqual(annotation.angular_separation_deg(10.0, 0.0, 10.001, 0.0),
                               0.001, places=7)

    def test_target_pixels_marks_off_image(self):
        targets = annotation.normalise_targets([
            {'id': 'center', 'ra_deg': self.wcs['CRVAL1'], 'dec_deg': self.wcs['CRVAL2']},
            {'id': 'off', 'ra_deg': self.wcs['CRVAL1'] + 10.0, 'dec_deg': self.wcs['CRVAL2']},
        ])
        result = annotation.target_pixels(self.wcs, targets)
        self.assertTrue(result[0]['inside'])
        self.assertFalse(result[1]['inside'])
        self.assertIsNotNone(result[0]['pixel'])
        json.dumps(result)


if __name__ == '__main__':
    unittest.main()
