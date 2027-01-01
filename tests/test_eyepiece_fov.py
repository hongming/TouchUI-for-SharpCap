"""Phase 07 eyepiece FOV math, WCS sampling, wire response and store tests.

Pure standard-library tests; no SharpCap, camera, mount or hardware needed.
"""
import copy
import json
import math
import os
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

from bridge import eyepiece_fov
from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.core import BridgeError
from bridge.eyepiece_fov import (angular_separation_deg, boundary_exceeds_frame,
                                 build_fov_response, compute_eyepiece_metrics,
                                 estimated_circle_boundary, offset_world,
                                 pixel_to_world, sample_fov_boundary,
                                 wcs_direction_vectors, wcs_pixel_scale_arcsec,
                                 wcs_values, world_to_pixel)
from bridge.optics_profiles import (CALIBRATION_IDENTITY_VERSION,
                                    IDENTITY_CONFIRMATION_NAME_ONLY,
                                    MAX_EYEPIECES, MAX_QUICK_EYEPIECES,
                                    SCHEMA_VERSION, OpticsProfileError,
                                    OpticsProfileStore,
                                    installation_configuration_fingerprint,
                                    make_geometry as store_make_geometry,
                                    wire_describe)
from bridge.usb_link import DEVICE_ALLOWED_COMMANDS

ROOT = Path(__file__).resolve().parents[1]


def make_optics(**kw):
    optics = {
        'telescope_aperture_mm': 200.0,
        'effective_focal_length_mm': 1800.0,
        'focal_length_multiplier': 1.0,
        'pixel_scale_arcsec_per_px': None,
        'eyepieces': [{
            'id': 'ep31', 'name': '31mm 82deg', 'focal_length_mm': 31.0,
            'afov_deg': 82.0, 'field_stop_mm': None,
        }],
        'quick_eyepiece_ids': ['ep31'],
        'active_eyepiece_id': 'ep31',
    }
    optics.update(kw)
    return optics


def make_wcs(scale_arcsec=6.0, angle_deg=17.0, anisotropy=1.0,
             crpix=(640.0, 480.0), crval=(120.0, 30.0)):
    """CD/TAN header (degrees per pixel) with optional rotation/anisotropy."""
    s = float(scale_arcsec) / 3600.0
    th = math.radians(angle_deg)
    c, sn = math.cos(th), math.sin(th)
    # base: RA left (-x), Dec up (+y in world CD) then rotate/mirror
    bx, by = -s * anisotropy, s
    cd1_1 = c * bx
    cd1_2 = -sn * by
    cd2_1 = sn * bx
    cd2_2 = c * by
    return {
        'CD1_1': cd1_1, 'CD1_2': cd1_2, 'CD2_1': cd2_1, 'CD2_2': cd2_2,
        'CRPIX1': float(crpix[0]), 'CRPIX2': float(crpix[1]),
        'CRVAL1': float(crval[0]), 'CRVAL2': float(crval[1]),
        'NAXIS1': 1280, 'NAXIS2': 960,
    }


def make_geometry(width=1280, height=960):
    return make_geometry_full(width, height)


def make_geometry_full(width=1280, height=960, camera='Test Cameras::Test Camera 1'):
    return store_make_geometry(camera, width, height,
                               {'x': 0, 'y': 0, 'width': width, 'height': height,
                                'full_width': width, 'full_height': height,
                                'capture_area': '%dx%d' % (width, height)}, 1)


def make_profile_entry(optics=None, point=(720.0, 500.0), state='calibrated',
                       reason='', frame=(1280, 960)):
    optics = optics if optics is not None else make_optics()
    entry = {
        'id': 'dob16', 'name': 'Dob 16', 'state': state, 'reason': reason,
        'message': '',
        'optics': copy.deepcopy(optics),
    }
    entry['optics']['active_eyepiece'] = None
    entry['active_point'] = ({'x': float(point[0]), 'y': float(point[1])}
                             if state == 'calibrated' and point is not None else None)
    return entry


class EyepieceMetricsTests(unittest.TestCase):
    def test_1800mm_31mm_82deg_magnification_and_estimated_tfov(self):
        metrics = compute_eyepiece_metrics(make_optics(), make_optics()['eyepieces'][0])
        self.assertAlmostEqual(metrics['magnification'], 1800.0 / 31.0, places=4)
        self.assertAlmostEqual(metrics['magnification'], 58.064516, places=4)
        self.assertAlmostEqual(metrics['tfov_deg'], 82.0 / (1800.0 / 31.0), places=6)
        self.assertAlmostEqual(metrics['tfov_deg'], 1.41222222, places=6)
        self.assertTrue(metrics['estimated'])
        self.assertEqual(metrics['method'], 'afov_estimate')
        self.assertAlmostEqual(metrics['exit_pupil_mm'], 200.0 / (1800.0 / 31.0), places=4)
        self.assertAlmostEqual(metrics['exit_pupil_mm'], 3.444444, places=4)
        self.assertFalse(metrics['focal_length_multiplier_applied'])

    def test_multiplier_is_descriptive_only_no_double_counting(self):
        optics = make_optics(focal_length_multiplier=2.0)
        metrics = compute_eyepiece_metrics(optics, optics['eyepieces'][0])
        self.assertAlmostEqual(metrics['magnification'], 58.064516, places=4)
        self.assertAlmostEqual(metrics['tfov_deg'], 1.41222222, places=6)
        self.assertAlmostEqual(metrics['effective_focal_length_mm'], 1800.0)
        self.assertAlmostEqual(metrics['focal_length_multiplier'], 2.0)
        self.assertIs(metrics['focal_length_multiplier_applied'], False)

    def test_field_stop_takes_priority_over_afov(self):
        optics = make_optics()
        eyepiece = dict(optics['eyepieces'][0], field_stop_mm=27.0)
        metrics = compute_eyepiece_metrics(optics, eyepiece)
        self.assertFalse(metrics['estimated'])
        self.assertEqual(metrics['method'], 'field_stop')
        self.assertAlmostEqual(metrics['tfov_deg'],
                               math.degrees(27.0 / 1800.0), places=7)
        self.assertAlmostEqual(metrics['tfov_deg'], 0.85943669, places=7)
        # Changing AFOV must not affect a field-stop-derived TFOV.
        eyepiece['afov_deg'] = 100.0
        changed = compute_eyepiece_metrics(optics, eyepiece)
        self.assertEqual(changed['tfov_deg'], metrics['tfov_deg'])
        self.assertEqual(changed['true_fov_deg'], metrics['tfov_deg'])

    def test_optional_exit_pupil_and_incomplete_inputs(self):
        optics = make_optics(telescope_aperture_mm=None)
        metrics = compute_eyepiece_metrics(optics, optics['eyepieces'][0])
        self.assertIsNone(metrics['exit_pupil_mm'])
        self.assertIsNone(compute_eyepiece_metrics(
            make_optics(effective_focal_length_mm=None),
            make_optics()['eyepieces'][0]))
        self.assertIsNone(compute_eyepiece_metrics(
            make_optics(), dict(make_optics()['eyepieces'][0], focal_length_mm=0.0)))
        self.assertIsNone(compute_eyepiece_metrics(None, make_optics()['eyepieces'][0]))

    def test_extremely_small_and_large_fov_metrics_and_boundary(self):
        small_optics = make_optics(effective_focal_length_mm=100000.0)
        small_ep = dict(make_optics()['eyepieces'][0], focal_length_mm=0.1,
                        afov_deg=0.1)
        small = compute_eyepiece_metrics(small_optics, small_ep)
        self.assertGreater(small['tfov_deg'], 0.0)
        self.assertLess(small['tfov_deg'], 0.001)
        large_optics = make_optics(effective_focal_length_mm=100.0)
        large_ep = dict(make_optics()['eyepieces'][0], focal_length_mm=100.0,
                        afov_deg=180.0, field_stop_mm=200.0)
        large = compute_eyepiece_metrics(large_optics, large_ep)
        self.assertGreater(large['tfov_deg'], 90.0)
        # A tiny field still yields a valid sampled polygon.
        wcs = make_wcs(scale_arcsec=6.0)
        tiny_entry = make_profile_entry(optics=small_optics)
        tiny_entry['optics']['eyepieces'] = [small_ep]
        tiny = build_fov_response(tiny_entry, make_geometry(), {'width': 1280, 'height': 960},
                                  wcs=wcs, validity={'state': 'FRESH'})
        self.assertTrue(tiny['fov']['available'])
        self.assertEqual(len(tiny['fov']['samples']), 96)
        # A very wide field still returns samples but is flagged as exceeding
        # the camera frame (the firmware clips visible arcs; it never rescales
        # true angular size to force a fit).
        huge_entry = make_profile_entry(optics=large_optics)
        huge_entry['optics']['eyepieces'] = [large_ep]
        huge_entry['optics']['active_eyepiece_id'] = large_ep['id']
        huge = build_fov_response(huge_entry, make_geometry(), {'width': 1280, 'height': 960},
                                  wcs=wcs, validity={'state': 'FRESH'})
        if huge['fov']['available']:
            self.assertTrue(huge['fov']['exceeds_frame'])
            self.assertEqual(len(huge['fov']['samples']), 96)
        else:
            self.assertEqual(huge['fov']['reason'], 'projection_failed')
        # A 180 degree TFOV (90 deg radius) cannot be TAN-projected and fails safely.
        sky_ep = dict(make_optics()['eyepieces'][0], focal_length_mm=100.0,
                      afov_deg=180.0, field_stop_mm=314.159265)
        sky_entry = make_profile_entry(optics=large_optics)
        sky_entry['optics']['eyepieces'] = [sky_ep]
        sky_entry['optics']['active_eyepiece_id'] = sky_ep['id']
        sky = build_fov_response(sky_entry, make_geometry(), {'width': 1280, 'height': 960},
                                 wcs=wcs, validity={'state': 'FRESH'})
        self.assertFalse(sky['fov']['available'])
        self.assertEqual(sky['fov']['reason'], 'projection_failed')
        self.assertEqual(sky['fov']['samples'], [])

    def test_different_frame_aspect_ratios_flag_exceeds(self):
        wcs = make_wcs(scale_arcsec=8.0)
        points = sample_fov_boundary(wcs, 640.0, 480.0, 0.70611111, 96)
        self.assertIsNotNone(points)
        self.assertFalse(boundary_exceeds_frame(points, 1280, 960))
        self.assertTrue(boundary_exceeds_frame(points, 800, 600))
        self.assertTrue(boundary_exceeds_frame(points, 1920, 600))  # narrow height
        portrait = sample_fov_boundary(make_wcs(scale_arcsec=8.0), 300.0, 500.0, 0.2, 96)
        self.assertFalse(boundary_exceeds_frame(portrait, 600, 1200))
        entry = make_profile_entry()
        geom = make_geometry(800, 600)
        resp = build_fov_response(entry, geom, {'width': 800, 'height': 600},
                                  wcs=wcs, validity={'state': 'FRESH'})
        self.assertTrue(resp['fov']['exceeds_frame'])
        self.assertTrue(resp['fov']['available'])
        self.assertEqual(len(resp['fov']['samples']), 96)


class ProjectionTests(unittest.TestCase):
    def test_pixel_world_roundtrip_and_angular_offsets(self):
        wcs = make_wcs(scale_arcsec=5.0, angle_deg=-31.0, anisotropy=1.3)
        for x, y in ((0.0, 0.0), (321.5, 222.25), (1279.5, 959.5), (640.0, 480.0)):
            ra, dec = pixel_to_world(wcs, x, y)
            bx, by = world_to_pixel(wcs, ra, dec)
            self.assertAlmostEqual(bx, x, places=4)
            self.assertAlmostEqual(by, y, places=4)
        ra0, dec0 = pixel_to_world(wcs, 640.0, 480.0)
        for bearing, expected_ra_sign in ((0.0, 0), (math.pi * 0.5, 1)):
            ra1, dec1 = offset_world(ra0, dec0, bearing, 0.5)
            self.assertAlmostEqual(angular_separation_deg(ra0, dec0, ra1, dec1),
                                   0.5, places=5)
        ra_e, dec_e = offset_world(ra0, dec0, math.pi * 0.5, 0.5)
        self.assertGreater(((ra_e - ra0 + 180.0) % 360.0) - 180.0, 0.0)
        ra_wrap, dec_wrap = offset_world(359.9, 0.0, math.pi * 0.5, 0.5)
        self.assertGreaterEqual(ra_wrap, 0.0)
        self.assertLess(ra_wrap, 1.0)

    def test_wcs_helpers_validate_and_direction_vectors(self):
        wcs = make_wcs(scale_arcsec=6.0, angle_deg=23.0)
        normalized = wcs_values(wcs, 1280, 960)
        self.assertIsNotNone(normalized)
        self.assertAlmostEqual(wcs_pixel_scale_arcsec(wcs),
                               math.sqrt(abs(wcs['CD1_1'] * wcs['CD2_2'] -
                                             wcs['CD1_2'] * wcs['CD2_1'])) * 3600.0,
                               places=5)
        self.assertIsNone(wcs_pixel_scale_arcsec({'CD1_1': 0, 'CD1_2': 0,
                                                  'CD2_1': 0, 'CD2_2': 0}))
        self.assertIsNone(wcs_values(None, 1280, 960))
        bad = dict(wcs)
        bad['CD1_1'] = 0
        bad['CD1_2'] = 0
        bad['CD2_1'] = 0
        bad['CD2_2'] = 0
        self.assertIsNone(wcs_values(bad, 1280, 960))
        vecs = wcs_direction_vectors(wcs, 640.0, 480.0, 0.7)
        self.assertIsNotNone(vecs)
        (ndx, ndy), (edx, edy) = vecs
        for dx, dy in ((ndx, ndy), (edx, edy)):
            self.assertAlmostEqual(math.hypot(dx, dy), 1.0, places=6)
        self.assertLess(abs(ndx * edx + ndy * edy), 0.02)
        ra0, dec0 = pixel_to_world(wcs, 640.0, 480.0)
        ra_n, dec_n = pixel_to_world(wcs, 640.0 + ndx, 480.0 + ndy)
        ra_e, dec_e = pixel_to_world(wcs, 640.0 + edx, 480.0 + edy)
        self.assertLess(angular_separation_deg(ra0, dec0, ra_n, dec_n), 0.01)
        self.assertLess(angular_separation_deg(ra0, dec0, ra_e, dec_e), 0.01)
        self.assertGreater(dec_n, dec0)
        self.assertLess(abs(((ra_n - ra0 + 180.0) % 360.0) - 180.0),
                        0.0001)
        self.assertLess(dec_e, dec0 + 0.0001)
        self.assertLess(dec_e, dec0)
        ra_delta = ((ra_e - ra0 + 180.0) % 360.0) - 180.0
        if abs(ra_delta) > 0.0002:
            self.assertGreater(ra_delta, 0.0)

    def test_boundary_sampling_true_angle_and_non_uniform_pixels(self):
        wcs = make_wcs(scale_arcsec=4.0, angle_deg=17.0, anisotropy=1.8)
        center = (650.25, 470.5)
        radius = 0.25
        points = sample_fov_boundary(wcs, center[0], center[1], radius, 96)
        self.assertIsNotNone(points)
        self.assertEqual(len(points), 96)
        ra0, dec0 = pixel_to_world(wcs, center[0], center[1])
        seps = [angular_separation_deg(ra0, dec0, *pixel_to_world(wcs, x, y))
                for x, y in points]
        for sep in seps:
            self.assertAlmostEqual(sep, radius, places=6)
        radii = [math.hypot(x - center[0], y - center[1]) for x, y in points]
        # Non-square pixels / CD rotation must not be flattened to a pixel circle.
        self.assertGreater(max(radii) / min(radii), 1.4)
        # A same-pixel-radius circle would deviate substantially from truth.
        mean_r = sum(radii) / len(radii)
        naive = [(center[0] + mean_r * math.cos(2 * math.pi * i / 96),
                  center[1] + mean_r * math.sin(2 * math.pi * i / 96))
                 for i in range(96)]
        deviation = max(math.hypot(a[0] - b[0], a[1] - b[1])
                        for a, b in zip(points, naive))
        self.assertGreater(deviation, 10.0)
        # Mirrored CD still samples correctly and produces unit N/E vectors.
        mirrored = make_wcs(scale_arcsec=6.0)
        mirrored['CD1_1'] = -mirrored['CD1_1']
        mirrored['CD1_2'] = -mirrored['CD1_2']
        pts2 = sample_fov_boundary(mirrored, 640.0, 480.0, 0.3, 48)
        self.assertEqual(len(pts2), 48)
        vecs = wcs_direction_vectors(mirrored, 640.0, 480.0, 0.3)
        self.assertIsNotNone(vecs)
        for dx, dy in vecs:
            self.assertAlmostEqual(math.hypot(dx, dy), 1.0, places=6)

    def test_invalid_boundary_parameters_return_none(self):
        wcs = make_wcs()
        self.assertIsNone(sample_fov_boundary(None, 1, 1, 0.5))
        self.assertIsNone(sample_fov_boundary(wcs, 1, 1, 0.0))
        self.assertIsNone(sample_fov_boundary(wcs, 1, 1, 89.0))
        self.assertIsNone(sample_fov_boundary(wcs, 1, 1, 0.5, samples=4))
        self.assertIsNone(estimated_circle_boundary(1, 1, 0.0))
        self.assertIsNone(estimated_circle_boundary(float('nan'), 1, 1.0))
        self.assertEqual(len(estimated_circle_boundary(10, 20, 5, 8)), 8)


class FovResponseTests(unittest.TestCase):
    def test_trusted_wcs_centered_on_calibrated_axis_off_center(self):
        wcs = make_wcs(scale_arcsec=6.0)
        entry = make_profile_entry(point=(720.0, 500.0))
        resp = build_fov_response(entry, make_geometry_full(), {'width': 1280, 'height': 960},
                                  wcs=wcs, validity={'state': 'FRESH'})
        fov = resp['fov']
        self.assertTrue(fov['available'])
        self.assertEqual(fov['source'], 'wcs')
        self.assertTrue(fov['trusted_wcs'])
        self.assertFalse(fov['estimated'])
        self.assertEqual(fov['reason'], '')
        self.assertEqual(fov['center'], {'x': 720.0, 'y': 500.0})
        self.assertEqual(len(fov['samples']), 96)
        self.assertFalse(fov['exceeds_frame'])
        self.assertIsNotNone(fov['north'])
        self.assertIsNotNone(fov['east'])
        for vec in (fov['north'], fov['east']):
            self.assertAlmostEqual(math.hypot(vec['dx'], vec['dy']), 1.0, places=5)
        # Samples are centered on the calibrated axis point, not image center.
        mean_x = sum(p[0] for p in fov['samples']) / len(fov['samples'])
        mean_y = sum(p[1] for p in fov['samples']) / len(fov['samples'])
        self.assertAlmostEqual(mean_x, 720.0, delta=1.0)
        self.assertAlmostEqual(mean_y, 500.0, delta=1.0)
        self.assertGreater(abs(mean_x - 640.0), 50.0)
        self.assertGreater(abs(mean_y - 480.0), 10.0)
        self.assertEqual(resp['eyepiece']['magnification'], 58.064516)
        self.assertEqual(resp['eyepiece']['estimated'], True)
        self.assertEqual(resp['calibration']['axis'], {'x': 720.0, 'y': 500.0})
        # Serialized response fits comfortably inside the 8 KiB link limit.
        self.assertLess(len(json.dumps(resp, separators=(',', ':'))), 8192)

    def test_wcs_stale_or_unavailable_hides_or_uses_marked_pixel_estimate(self):
        base = make_profile_entry()
        geom = make_geometry_full()
        stale = build_fov_response(base, geom, {'width': 1280, 'height': 960},
                                   wcs=None, validity={'state': 'STALE', 'reason': 'age'},
                                   wcs_reason='solution_stale')
        self.assertFalse(stale['fov']['available'])
        self.assertEqual(stale['fov']['reason'], 'wcs_stale')
        self.assertEqual(stale['fov']['source'], 'none')
        self.assertFalse(stale['fov']['trusted_wcs'])
        self.assertEqual(stale['fov']['samples'], [])
        self.assertIsNone(stale['fov']['north'])
        self.assertIsNone(stale['fov']['east'])
        no_solution = build_fov_response(base, geom, {'width': 1280, 'height': 960},
                                         wcs=None, validity={'state': 'NO_SOLUTION'},
                                         wcs_reason='no_solution')
        self.assertFalse(no_solution['fov']['available'])
        self.assertEqual(no_solution['fov']['reason'],
                         'wcs_unavailable_no_pixel_scale')
        # Configured/validated pixel scale without a trusted WCS: marked estimate.
        est_entry = make_profile_entry(optics=make_optics(pixel_scale_arcsec_per_px=8.0))
        est = build_fov_response(est_entry, geom, {'width': 1280, 'height': 960},
                                 wcs=None, validity={'state': 'STALE'},
                                 wcs_reason='solution_stale')
        fov = est['fov']
        self.assertTrue(fov['available'])
        self.assertEqual(fov['source'], 'pixel_scale_estimate')
        self.assertTrue(fov['estimated'])
        self.assertFalse(fov['trusted_wcs'])
        self.assertEqual(fov['reason'], '')
        self.assertEqual(len(fov['samples']), 96)
        self.assertIsNone(fov['north'])
        self.assertIsNone(fov['east'])
        expected_radius = (0.70611111 * 3600.0) / 8.0
        self.assertAlmostEqual(fov['radius_px'], expected_radius, delta=0.1)
        for x, y in fov['samples']:
            self.assertAlmostEqual(math.hypot(x - 720.0, y - 500.0),
                                   expected_radius, delta=0.05)

    def test_uncalibrated_or_incomplete_profile_has_no_marker(self):
        geom = make_geometry_full()
        wcs = make_wcs()
        uncal = build_fov_response(make_profile_entry(state='uncalibrated'),
                                   geom, {'width': 1280, 'height': 960}, wcs=wcs,
                                   validity={'state': 'FRESH'})
        self.assertFalse(uncal['fov']['available'])
        self.assertEqual(uncal['fov']['reason'], 'not_calibrated')
        recalc = build_fov_response(
            make_profile_entry(state='recalibration_required', reason='binning_changed'),
            geom, {'width': 1280, 'height': 960}, wcs=wcs, validity={'state': 'FRESH'})
        self.assertFalse(recalc['fov']['available'])
        self.assertEqual(recalc['fov']['reason'], 'recalibration_required')
        incomplete = make_profile_entry(optics=make_optics(effective_focal_length_mm=None))
        resp = build_fov_response(incomplete, geom, {'width': 1280, 'height': 960},
                                  wcs=wcs, validity={'state': 'FRESH'})
        self.assertFalse(resp['fov']['available'])
        self.assertEqual(resp['fov']['reason'], 'optics_incomplete')
        none = make_profile_entry(optics=make_optics(eyepieces=[],
                                                     quick_eyepiece_ids=[],
                                                     active_eyepiece_id=''))
        resp2 = build_fov_response(none, geom, {'width': 1280, 'height': 960},
                                   wcs=wcs, validity={'state': 'FRESH'})
        self.assertFalse(resp2['fov']['available'])
        self.assertEqual(resp2['fov']['reason'], 'no_eyepiece_configured')

    def test_display_mapping_error_from_sampled_wcs_and_json_rounding(self):
        """Measure synthetic frame->display error (firmware view replica).

        The host samples a true angular circle through TAN WCS and rounds
        frame pixel coordinates to 0.01 px for the USB JSON response.  Map the
        exact and serialized samples through all 16 local orientation states
        + zoom/pan and measure the resulting display-pixel difference.
        """
        wcs = make_wcs(scale_arcsec=5.0, angle_deg=17.0, anisotropy=1.4)
        center = (700.0, 500.0)
        entry = make_profile_entry(point=center)
        geom = make_geometry_full()
        response = build_fov_response(entry, geom, {'width': 1280, 'height': 960},
                                      wcs=wcs, validity={'state': 'FRESH'})
        parsed = json.loads(json.dumps(response, separators=(',', ':')))
        radius_deg = parsed['fov']['angular_radius_deg']
        samples_exact = sample_fov_boundary(wcs, center[0], center[1], radius_deg, 96)
        self.assertEqual(len(samples_exact), 96)
        samples_round = parsed['fov']['samples']

        def orient_point(rot, fh, fv, sw, sh, u, v):
            x1 = sw - u if fh else u
            y1 = sh - v if fv else v
            if rot == 1:
                return sh - y1, x1
            if rot == 2:
                return sw - x1, sh - y1
            if rot == 3:
                return y1, sw - x1
            return x1, y1

        def frame_to_display(rot, fh, fv, zoom, pan_x, pan_y, fx, fy):
            src_w, src_h = 720.0, 540.0
            u = fx * (src_w / 1280.0)
            v = fy * (src_h / 960.0)
            ox, oy = orient_point(rot, fh, fv, src_w, src_h, u, v)
            iw, ih = (src_h, src_w) if rot & 1 else (src_w, src_h)
            vw, vh = 720.0, 540.0
            fit = min(vw / iw, vh / ih)
            scale = fit * zoom
            left = vw * 0.5 + pan_x - iw * scale * 0.5
            top = vh * 0.5 + pan_y - ih * scale * 0.5
            return left + ox * scale, top + oy * scale

        max_err = 0.0
        for rot in range(4):
            for fh in (False, True):
                for fv in (False, True):
                    for zoom, pan in ((1.0, (0.0, 0.0)), (2.0, (25.0, -15.0)),
                                      (4.0, (-30.0, 20.0))):
                        for (ex, ey), (rx, ry) in zip(samples_exact,
                                                      samples_round):
                            dx1, dy1 = frame_to_display(rot, fh, fv, zoom,
                                                        pan[0], pan[1], ex, ey)
                            dx2, dy2 = frame_to_display(rot, fh, fv, zoom,
                                                        pan[0], pan[1], rx, ry)
                            err = math.hypot(dx1 - dx2, dy1 - dy2)
                            max_err = max(max_err, err)
        # Recorded result: rounding error stays far below 1 display pixel.
        self.assertLess(max_err, 1.0)
        self.assertLess(max_err, 0.1)

    def test_pixel_scale_response_size(self):
        entry = make_profile_entry(optics=make_optics(pixel_scale_arcsec_per_px=8.0))
        resp = build_fov_response(entry, make_geometry_full(),
                                  {'width': 1280, 'height': 960})
        self.assertTrue(resp['fov']['available'])
        self.assertLess(len(json.dumps(resp, separators=(',', ':'))), 8192)


class OpticsStorePhase07Tests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, 'optics_profiles.json')
        self.geom = make_geometry_full()

    def tearDown(self):
        self.directory.cleanup()

    def write_document(self, document):
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        return OpticsProfileStore(self.path, wall_clock=lambda: 1790000000.0)

    def schema2_document(self, optics=None, profiles=None, legacy=False):
        pid = 'dob16'
        optics = optics if optics is not None else make_optics()
        cal = {'profile_id': pid, 'coordinate_system': 'camera_frame_px_v1',
               'coordinate_version': 1, 'geometry': self.geom,
               'geometry_key': self.geom['geometry_key'],
               'point': {'x': 700.0, 'y': 520.0},
               'normalized': {'x': round(700.0 / 1280.0, 6),
                              'y': round(520.0 / 960.0, 6)},
               'calibrated_at_utc': '2026-12-24T00:00:00Z'}
        if not legacy:
            try:
                installation = installation_configuration_fingerprint(optics)
            except OpticsProfileError:
                installation = 'optinst-v1-' + '0' * 24
            cal.update({
                'identity_version': CALIBRATION_IDENTITY_VERSION,
                'identity_confirmation': IDENTITY_CONFIRMATION_NAME_ONLY,
                'installation_configuration': installation,
            })
        return {
            'schema_version': SCHEMA_VERSION,
            'active_profile_id': pid,
            'profiles': profiles if profiles is not None else [{
                'id': pid, 'name': 'Dob 16', 'calibration': cal,
                'optics': optics,
            }],
        }

    def test_schema1_config_migrates_to_v2_and_requires_confirmation(self):
        doc = self.schema2_document(legacy=True)
        doc['schema_version'] = 1
        doc['profiles'][0].pop('optics')
        store = self.write_document(doc)
        payload = store.describe(self.geom)
        self.assertEqual(payload['schema_version'], 2)
        self.assertFalse(payload['recovered'])
        entry = payload['profiles'][0]
        self.assertEqual(entry['state'], 'confirmation_required')
        self.assertEqual(entry['reason'], 'legacy_calibration_identity')
        self.assertIsNone(entry['active_point'])
        self.assertEqual(entry['stored_point'], {'x': 700.0, 'y': 520.0})
        self.assertEqual(entry['optics']['eyepieces'], [])
        self.assertIsNone(entry['optics']['effective_focal_length_mm'])
        # Next write upgrades the file to schema 2 without losing stored point,
        # and an explicit recalibration confirms the new identity record.
        store.select('dob16')
        with open(self.path, encoding='utf-8') as stream:
            raw = json.load(stream)
        self.assertEqual(raw['schema_version'], 2)
        self.assertEqual(raw['profiles'][0]['calibration']['point'],
                         {'x': 700.0, 'y': 520.0})
        self.assertIn('optics', raw['profiles'][0])
        store.save_calibration('dob16', {'x': 700.0, 'y': 520.0}, self.geom)
        entry = store.describe(self.geom)['profiles'][0]
        self.assertEqual(entry['state'], 'calibrated')
        self.assertEqual(entry['active_point'], {'x': 700.0, 'y': 520.0})

    def test_multiple_eyepieces_quick_limit_and_selection_persist(self):
        optics = make_optics()
        second = {'id': 'ep17', 'name': '17mm 68deg', 'focal_length_mm': 17.0,
                  'afov_deg': 68.0, 'field_stop_mm': 14.5}
        third = {'id': 'ep8', 'name': '8mm 82deg', 'focal_length_mm': 8.0,
                 'afov_deg': 82.0, 'field_stop_mm': None}
        fourth = {'id': 'ep4', 'name': '4mm 82deg', 'focal_length_mm': 4.0,
                  'afov_deg': 82.0, 'field_stop_mm': None}
        optics['eyepieces'] = [optics['eyepieces'][0], second, third, fourth]
        optics['quick_eyepiece_ids'] = ['ep31', 'ep17', 'ep8']
        optics['active_eyepiece_id'] = 'ep31'
        store = self.write_document(self.schema2_document(optics=optics))
        payload = store.describe(self.geom)
        entry = payload['profiles'][0]
        eps = entry['optics']['eyepieces']
        self.assertEqual(len(eps), 4)
        self.assertEqual([e['id'] for e in eps if e['quick']],
                         ['ep31', 'ep17', 'ep8'])
        self.assertTrue(eps[0]['active'])
        self.assertTrue(eps[0]['estimated'])
        self.assertFalse(eps[1]['estimated'])
        self.assertAlmostEqual(eps[1]['tfov_deg'], math.degrees(14.5 / 1800.0),
                               places=7)
        self.assertEqual(entry['optics']['active_eyepiece']['id'], 'ep31')
        store.select_eyepiece('dob16', 'ep17')
        payload = store.describe(self.geom)
        eps = payload['profiles'][0]['optics']['eyepieces']
        self.assertTrue(eps[1]['active'])
        self.assertFalse(eps[0]['active'])
        self.assertEqual(payload['profiles'][0]['optics']['active_eyepiece_id'], 'ep17')
        # Persisted to disk and reloadable.
        reloaded = OpticsProfileStore(self.path).describe(self.geom)
        self.assertTrue(reloaded['profiles'][0]['optics']['eyepieces'][1]['active'])
        with self.assertRaises(OpticsProfileError) as caught:
            store.select_eyepiece('dob16', 'missing')
        self.assertEqual(caught.exception.code, 'eyepiece_not_found')
        with self.assertRaises(OpticsProfileError) as caught:
            store.select_eyepiece('nope', 'ep17')
        self.assertEqual(caught.exception.code, 'profile_not_found')

    def test_quick_defaults_to_first_three_when_unspecified(self):
        optics = make_optics()
        eps = [{'id': 'e%d' % i, 'name': 'EP %d' % i,
                'focal_length_mm': 30.0 - i, 'afov_deg': 70.0,
                'field_stop_mm': None} for i in range(5)]
        optics['eyepieces'] = eps
        optics.pop('quick_eyepiece_ids')
        optics['active_eyepiece_id'] = 'e0'
        store = self.write_document(self.schema2_document(optics=optics))
        entry = store.describe(self.geom)['profiles'][0]
        quick = [e['id'] for e in entry['optics']['eyepieces'] if e['quick']]
        self.assertEqual(quick, ['e0', 'e1', 'e2'])
        self.assertEqual(entry['optics']['quick_eyepiece_ids'], quick)

    def test_invalid_optics_configs_are_rejected_and_quarantined(self):
        base = make_optics()
        bad_cases = []
        too_many_quick = copy.deepcopy(base)
        too_many_quick['quick_eyepiece_ids'] = ['a', 'b', 'c', 'd']
        for i, eid in enumerate(('a', 'b', 'c', 'd')):
            too_many_quick['eyepieces'].append({
                'id': eid, 'name': eid, 'focal_length_mm': 10.0 + i,
                'afov_deg': 60.0, 'field_stop_mm': None})
        bad_cases.append(too_many_quick)
        bad = copy.deepcopy(base)
        bad['eyepieces'] = [dict(base['eyepieces'][0])] * 2
        bad['quick_eyepiece_ids'] = ['ep31']
        bad_cases.append(bad)
        bad = copy.deepcopy(base)
        bad['eyepieces'][0]['id'] = 'ep31x'
        bad['active_eyepiece_id'] = 'ep31'
        bad_cases.append(bad)
        bad = copy.deepcopy(base)
        bad['quick_eyepiece_ids'] = ['unknown']
        bad_cases.append(bad)
        bad = copy.deepcopy(base)
        bad['eyepieces'] = [{
            'id': 'e%d' % i, 'name': 'EP %d' % i, 'focal_length_mm': 10.0,
            'afov_deg': 60.0, 'field_stop_mm': None}
            for i in range(MAX_EYEPIECES + 1)]
        bad['quick_eyepiece_ids'] = ['e0']
        bad['active_eyepiece_id'] = 'e0'
        bad_cases.append(bad)
        bad = copy.deepcopy(base)
        bad['eyepieces'][0]['field_stop_mm'] = -1.0
        bad_cases.append(bad)
        bad = copy.deepcopy(base)
        bad['effective_focal_length_mm'] = float('nan')
        bad_cases.append(bad)
        for optics in bad_cases:
            store = self.write_document(self.schema2_document(optics=optics))
            payload = store.describe(self.geom)
            self.assertTrue(payload['recovered'], optics)
            self.assertTrue(os.path.isfile(self.path + '.corrupt'))
            self.assertEqual(payload['active_profile_id'], 'default')
            os.remove(self.path + '.corrupt')

    def test_wire_describe_is_compact_and_bounded_for_max_config(self):
        self.geom = store_make_geometry(
            'C' * 160, 1280, 960,
            {'x': 0, 'y': 0, 'width': 1280, 'height': 960,
             'full_width': 1280, 'full_height': 960, 'capture_area': 'C' * 64}, 1)
        eps = [{'id': ('ep%02d' % i) + 'x' * 40, 'name': 'N' * 48,
                'focal_length_mm': 31.0 + i, 'afov_deg': 82.0,
                'field_stop_mm': 27.0} for i in range(MAX_EYEPIECES)]
        profiles = []
        active_id = 'p0' + 'y' * 44
        for j in range(16):
            pid = ('p%d' % j) + 'y' * 44
            optics = {
                'telescope_aperture_mm': 200.0,
                'effective_focal_length_mm': 1800.0,
                'focal_length_multiplier': 2.0,
                'pixel_scale_arcsec_per_px': 1.2,
                'eyepieces': eps,
                'quick_eyepiece_ids': [e['id'] for e in eps[:MAX_QUICK_EYEPIECES]],
                'active_eyepiece_id': eps[0]['id'],
            }
            cal = None
            if j == 0:
                cal = {'profile_id': pid,
                       'coordinate_system': 'camera_frame_px_v1',
                       'coordinate_version': 1, 'geometry': self.geom,
                       'geometry_key': self.geom['geometry_key'],
                       'identity_version': CALIBRATION_IDENTITY_VERSION,
                       'identity_confirmation': IDENTITY_CONFIRMATION_NAME_ONLY,
                       'installation_configuration':
                           installation_configuration_fingerprint(optics),
                       'point': {'x': 100.0, 'y': 100.0},
                       'normalized': {'x': round(100.0 / 1280.0, 6),
                                      'y': round(100.0 / 960.0, 6)},
                       'calibrated_at_utc': '2026-12-24T00:00:00Z'}
            profiles.append({
                'id': pid, 'name': 'P' * 64, 'calibration': cal,
                'optics': optics})
        doc = {'schema_version': SCHEMA_VERSION, 'active_profile_id': active_id,
               'profiles': profiles}
        store = self.write_document(doc)
        described = store.describe(self.geom)
        self.assertFalse(described['recovered'])
        self.assertEqual(described['profiles'][0]['state'], 'calibrated')
        # Full describe keeps long key names and all enriched fields.
        full_ep = described['profiles'][0]['optics']['eyepieces'][0]
        self.assertIn('focal_length_mm', full_ep)
        self.assertIn('true_fov_deg', full_ep)
        wire = wire_describe(described)
        encoded = json.dumps(wire, separators=(',', ':'))
        # Absolute worst-case allowed config + response envelope under 8 KiB.
        self.assertLess(len(encoded) + 64, 8192, len(encoded))
        self.assertEqual(len(wire['profiles']), 16)
        self.assertEqual(wire['profiles'][0]['state'], 'calibrated')
        self.assertIn('roi', wire['profiles'][0])
        self.assertNotIn('optics', wire['profiles'][1])
        eps_wire = wire['active']['eyepieces']
        self.assertEqual(len(eps_wire), MAX_EYEPIECES)
        self.assertEqual(set(eps_wire[0]),
                         {'i', 'n', 'f', 'a', 's', 'q', 'k', 'u', 'm', 't', 'e', 'p'})
        self.assertEqual(eps_wire[0]['i'], eps[0]['id'])
        self.assertEqual(eps_wire[0]['q'], True)
        self.assertEqual(eps_wire[0]['u'], True)
        self.assertEqual(eps_wire[0]['e'], False)
        self.assertEqual(eps_wire[0]['k'], 0)
        self.assertNotIn('k', eps_wire[3])

    def test_wire_describe_handles_empty_or_unavailable_input(self):
        empty = wire_describe(None)
        self.assertEqual(empty['profiles'], [])
        self.assertIsNone(empty['active'])


class AdapterPhase07Tests(unittest.TestCase):
    def _import_adapter(self):
        fake = types.ModuleType('System')
        fake.Action = object
        with unittest.mock.patch.dict(sys.modules, {'System': fake}):
            sys.modules.pop('bridge.sharpcap_control', None)
            from bridge import sharpcap_control
        return sharpcap_control

    def setUp(self):
        self.module = self._import_adapter()
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, 'optics_profiles.json')
        self.geom = make_geometry_full()
        store = OpticsProfileStore(self.path, wall_clock=lambda: 1790000000.0)
        doc = {
            'schema_version': SCHEMA_VERSION,
            'active_profile_id': 'dob16',
            'profiles': [{
                'id': 'dob16', 'name': 'Dob 16', 'calibration': None,
                'optics': make_optics(),
            }],
        }
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(doc, stream)
        store.save_calibration('dob16', {'x': 720.0, 'y': 500.0}, self.geom)
        self.store = store

    def tearDown(self):
        self.directory.cleanup()

    def make_stub(self, inputs):
        adapter = object.__new__(self.module.SharpCapControlAdapter)
        adapter.optics_store = self.store
        adapter.invoke = lambda fn: fn()
        adapter._current_optics_geometry = lambda: self.geom
        adapter._sync_solution_from_identify = lambda: None
        adapter._refresh_solution_geometry = lambda: None
        adapter._optics_fov_inputs_native = lambda: inputs
        return adapter

    def test_adapter_optics_fov_trusted_estimated_stale_and_validation(self):
        wcs = make_wcs(scale_arcsec=6.0)
        frame = {'width': 1280, 'height': 960}
        adapter = self.make_stub({
            'geometry': self.geom, 'frame': frame, 'wcs': wcs,
            'validity': {'state': 'FRESH'}, 'wcs_reason': None})
        result = adapter.optics_fov({})
        self.assertEqual(result['profile_id'], 'dob16')
        self.assertEqual(result['eyepiece']['id'], 'ep31')
        self.assertEqual(result['fov']['source'], 'wcs')
        self.assertTrue(result['fov']['trusted_wcs'])
        self.assertEqual(result['fov']['center'], {'x': 720.0, 'y': 500.0})
        # Stale solve without pixel scale: hidden marker, explicit reason.
        adapter = self.make_stub({
            'geometry': self.geom, 'frame': frame, 'wcs': None,
            'validity': {'state': 'STALE', 'reason': 'age'},
            'wcs_reason': 'solution_stale'})
        stale = adapter.optics_fov({})
        self.assertFalse(stale['fov']['available'])
        self.assertEqual(stale['fov']['reason'], 'wcs_stale')
        self.assertIsNone(stale['fov']['north'])
        # Bad parameters are rejected, never routed as commands.
        for bad in ({'x': 1}, {'command': 'mount.goto'}):
            with self.assertRaises(BridgeError) as caught:
                adapter.optics_fov(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        adapter = self.make_stub({
            'geometry': self.geom, 'frame': frame, 'wcs': wcs,
            'validity': {'state': 'FRESH'}, 'wcs_reason': None})
        with self.assertRaises(BridgeError):
            adapter.optics_fov(None if False else {'profile_id': 'x'})

    def test_adapter_eyepiece_select_and_profiles_wire(self):
        adapter = self.make_stub({})
        wire = adapter.optics_profiles({})
        self.assertEqual(wire['active']['profile_id'], 'dob16')
        self.assertEqual(wire['active']['eyepieces'][0]['i'], 'ep31')
        self.assertNotIn('optics', wire['profiles'][0])
        # Selecting an unknown eyepiece maps the store error to BridgeError.
        with self.assertRaises(BridgeError) as caught:
            adapter.optics_eyepiece_select({'profile_id': 'dob16',
                                            'eyepiece_id': 'missing'})
        self.assertEqual(caught.exception.code, 'eyepiece_not_found')
        for bad in ({'profile_id': 'dob16'}, {'eyepiece_id': 'ep31'},
                    {'profile_id': '', 'eyepiece_id': 'ep31'},
                    {'profile_id': 'dob16', 'eyepiece_id': 'ep31', 'extra': 1}):
            with self.assertRaises(BridgeError) as caught:
                adapter.optics_eyepiece_select(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        # Add a second eyepiece directly and select it via the adapter command.
        with open(self.path, encoding='utf-8') as stream:
            doc = json.load(stream)
        doc['profiles'][0]['optics']['eyepieces'].append({
            'id': 'ep17', 'name': '17mm', 'focal_length_mm': 17.0,
            'afov_deg': 68.0, 'field_stop_mm': 14.5})
        doc['profiles'][0]['optics']['quick_eyepiece_ids'] = ['ep31', 'ep17']
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(doc, stream)
        changed = adapter.optics_eyepiece_select({'profile_id': 'dob16',
                                                  'eyepiece_id': 'ep17'})
        self.assertEqual(changed['active']['active_eyepiece_id'], 'ep17')
        active_eps = {e['i']: e for e in changed['active']['eyepieces']}
        self.assertTrue(active_eps['ep17']['u'])
        self.assertFalse(active_eps['ep17']['e'])

    def test_command_allowlists_reload_and_no_motion_surface(self):
        for command in ('optics.eyepiece.select', 'optics.fov'):
            self.assertIn(command, CONTROL_ALLOWED_COMMANDS)
            self.assertIn(command, CONTROL_ADAPTER_COMMANDS)
            self.assertIn(command, DEVICE_ALLOWED_COMMANDS)
        self.assertEqual(self.module.ADAPTER_BUILD, 'touchui-adapter-20261225d')
        source = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8')
        section = source[source.index('# ---- Phase 06: optical'):
                         source.index('def sharpcap_annotation_start')]
        for forbidden in ('camera.set', 'mount.goto', 'mount.jog', 'mount.tracking',
                          'mount.sync', 'camera.select', 'focuser.move',
                          'camera.capture', 'scene.start', 'mount.unpark'):
            self.assertNotIn(forbidden, section)
        # Only fresh solve validity may supply a trusted WCS to the FOV builder.
        inputs = source[source.index('def _optics_fov_inputs_native'):
                        source.index('def optics_fov(')]
        self.assertIn("validity.get('state') != 'FRESH'", inputs)
        self.assertLess(inputs.index("validity.get('state') != 'FRESH'"),
                        inputs.index('CanMapPixel'))
        self.assertLess(inputs.index('CanMapPixel'),
                        inputs.index('wcs_from_header'))
        start_script = (ROOT / 'scripts' / 'sharpcap_start.py').read_text(encoding='utf-8')
        self.assertIn('bridge.eyepiece_fov', start_script)
        reload_section = source[source.index('def _reload_adapter'):
                                source.index('def _display_state_native')]
        self.assertLess(reload_section.index('import bridge.eyepiece_fov'),
                        reload_section.index('import bridge.optics_profiles'))
        self.assertLess(reload_section.index('importlib.reload(bridge.eyepiece_fov)'),
                        reload_section.index('importlib.reload(bridge.optics_profiles)'))


if __name__ == '__main__':
    unittest.main()
