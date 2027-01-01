"""Phase 15D read-only main-axis computation and trusted-input tests.

Pure offline tests; no SharpCap, camera, mount, real sky or hardware is used.
Expected sky coordinates are computed independently with a 3D TAN vector
formula, never by the resolver under test.
"""
import copy
import json
import math
import os
import tempfile
import unittest
from pathlib import Path

from bridge import main_axis
from bridge.main_axis import (
    ALLOWED_MAPPING_SOURCE, ALLOWED_WCS_SOURCE, MAIN_AXIS_EPOCH,
    SYNC_UNAVAILABLE_MESSAGE, adapt_sharpcap_provider_header,
    main_axis_calibration_digest, normalize_wcs_header,
    resolve_main_axis_j2000,
)
from bridge.optics_profiles import (
    OpticsProfileStore, geometry_from_frame, installation_configuration_fingerprint,
)
from bridge.solve_validity import (
    SolveValidityTracker, binding_from_frame, solution_geometry_key,
)

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = os.environ.get('PHASE15D_EVIDENCE_DIR')
EXPECTED_MESSAGE = 'Sync unavailable \u2014 no trusted WCS'
EXPECTED_SYNC_MESSAGE = SYNC_UNAVAILABLE_MESSAGE
_CASES = {'g_cases': [], 'rejections': [], 'scenarios': {}, 'faults': {}}

CAMERA = 'Test Cameras::Test Camera 1 (Deep Sky)'
DEVICE_ID = 'test-cam-device-001'
WIDTH, HEIGHT = 1000, 800
BASE_CD = (-0.010, 0.003, 0.001, 0.010)
BASE_CRPIX = (499.5, 399.5)


def write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


def tearDownModule():
    write_evidence('summary.json', _CASES)
    write_evidence('g_reference_values.json', {'cases': _CASES['g_cases']})
    write_evidence('rejection_cases.json', {'rejections': _CASES['rejections']})
    write_evidence('scenarios.json', _CASES['scenarios'])
    write_evidence('key_trace.json', {
        'g1_counterexample': _CASES['scenarios'].get('g1_counterexample'),
        'provider_cannot_map_overlay': _CASES['scenarios'].get('provider_cannot_map_overlay'),
        'pixel_origin_conventions': _CASES['scenarios'].get('pixel_origin_conventions'),
        'profile_switch_away_back': _CASES['scenarios'].get('profile_switch_away_back'),
        'mapping_evidence': _CASES['scenarios'].get('mapping_evidence'),
        'display_invariance': _CASES['scenarios'].get('display_invariance'),
    })


class FakeMount(object):
    """Recording fake mount; main_axis must never call it during 15D."""

    def __init__(self):
        self.sync_to_calls = 0
        self.calls = []

    def SyncTo(self, position):
        self.sync_to_calls += 1
        self.calls.append(position)
        raise AssertionError('Phase 15D must not call SyncTo')


def make_header(crval=(120.0, 30.0), crpix=BASE_CRPIX, width=WIDTH,
                height=HEIGHT, cd=None, **overrides):
    cd = BASE_CD if cd is None else cd
    header = {
        'NAXIS1': width, 'NAXIS2': height,
        'CTYPE1': 'RA---TAN', 'CTYPE2': 'DEC--TAN',
        'CUNIT1': 'deg', 'CUNIT2': 'deg',
        'RADESYS': 'ICRS', 'EQUINOX': 2000.0,
        'PIXEL_ORIGIN': '0-based', 'PIXEL_CENTER': 'center',
        'PIXEL_Y_AXIS': 'down',
        'CRPIX1': float(crpix[0]), 'CRPIX2': float(crpix[1]),
        'CRVAL1': float(crval[0]), 'CRVAL2': float(crval[1]),
        'CD1_1': cd[0], 'CD1_2': cd[1], 'CD2_1': cd[2], 'CD2_2': cd[3],
    }
    header.update(overrides)
    return header


def independent_tan_pixel_to_world(wcs, x, y):
    """Independent 3D TAN vector calculation for zero-based camera pixels."""
    ra0 = math.radians(float(wcs['CRVAL1']))
    dec0 = math.radians(float(wcs['CRVAL2']))
    u = [math.cos(dec0) * math.cos(ra0),
         math.cos(dec0) * math.sin(ra0),
         math.sin(dec0)]
    east = [-math.sin(ra0), math.cos(ra0), 0.0]
    north = [-math.sin(dec0) * math.cos(ra0),
             -math.sin(dec0) * math.sin(ra0),
             math.cos(dec0)]
    dx = float(x) - float(wcs['CRPIX1'])
    dy = float(y) - float(wcs['CRPIX2'])
    xi = math.radians(float(wcs['CD1_1']) * dx + float(wcs['CD1_2']) * dy)
    eta = math.radians(float(wcs['CD2_1']) * dx + float(wcs['CD2_2']) * dy)
    vector = [u[i] + xi * east[i] + eta * north[i] for i in range(3)]
    ra = math.degrees(math.atan2(vector[1], vector[0])) % 360.0
    dec = math.degrees(math.atan2(vector[2], math.hypot(vector[0], vector[1])))
    return ra, dec


def independent_angle_arcsec(ra1, dec1, ra2, dec2):
    p1, p2 = math.radians(dec1), math.radians(dec2)
    dp = p2 - p1
    dl = math.radians(ra2 - ra1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    a = max(0.0, min(1.0, a))
    return math.degrees(2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))) * 3600.0


class Fixture(object):
    def __init__(self, testcase, active=(549.5, 379.5), crval=(120.0, 30.0),
                 crpix=BASE_CRPIX, width=WIDTH, height=HEIGHT, binning=1,
                 crop=None, cd=None, header_extra=None, frame_extra=None,
                 snapshot_extra=None, save_point=True, wall_time=1790000000.0):
        self.td = tempfile.TemporaryDirectory()
        testcase.addCleanup(self.td.cleanup)
        self.path = os.path.join(self.td.name, 'optics_profiles.json')
        self.width = width
        self.height = height
        self.binning = binning
        self.camera = CAMERA
        self.device_id = DEVICE_ID
        self.frame = {
            'camera': CAMERA, 'frame_index': 10,
            'frame_end_utc': '2026-12-28T12:00:00Z',
            'width': width, 'height': height, 'bit_depth': 8,
            'colour_space': 'RGB24', 'binning': binning,
            'crop': list(crop or [0, 0, width, height]),
        }
        if frame_extra:
            self.frame.update(frame_extra)
        self.snapshot = {
            'connected': True, 'camera': CAMERA,
            'device_id': DEVICE_ID, 'device_generation': 7,
            'controls': {'Binning': {'value': binning}},
            'capture_area': {'value': '%dx%d' % (width, height),
                             'full_width': width, 'full_height': height},
        }
        if snapshot_extra:
            self.snapshot.update(snapshot_extra)
        self.geometry = geometry_from_frame(self.snapshot, self.frame)
        if self.geometry is None:
            raise AssertionError('test geometry could not be built')
        self.store = OpticsProfileStore(self.path, wall_clock=lambda: wall_time)
        if save_point:
            self.store.save_calibration('default', {'x': active[0], 'y': active[1]},
                                        self.geometry)
        self.described = self.store.describe(self.geometry)
        self.entry = self._find_entry(self.described)
        self.header = make_header(crval, crpix, width, height, cd=cd,
                                  **(header_extra or {}))
        self.sky_header = self.header
        self.clock = [100.0]
        self.tracker = SolveValidityTracker(
            ttl_seconds=90.0, clock=lambda: self.clock[0],
            wall_clock=lambda: wall_time)
        self.binding = binding_from_frame(
            self.frame, orientation_deg=self.frame.get('orientation_deg'),
            mirror=self.frame.get('mirror'))
        self.tracker.solve_started(self.binding, 'sol-1')
        self.clock[0] += 1.0
        self.tracker.solve_succeeded(
            'sol-1', ALLOWED_WCS_SOURCE, '2026-12-28T12:00:01Z', self.clock[0])

    @staticmethod
    def _find_entry(described):
        active = described.get('active_profile_id')
        matches = [item for item in described.get('profiles', [])
                   if item.get('id') == active]
        if len(matches) != 1:
            raise AssertionError('active profile entry is not unique')
        return matches[0]

    def refresh(self):
        self.described = self.store.describe(self.geometry)
        self.entry = self._find_entry(self.described)

    def validity(self, frame=None, geometry_key=None):
        target = self.frame if frame is None else frame
        key = geometry_key or solution_geometry_key(target)
        return self.tracker.check(geometry_key=key)

    def solution(self, **overrides):
        solution = {
            'job_id': 'identify-job-1', 'purpose': 'Annotation',
            'state': 'succeeded', 'success': True,
            'solution_id': 'sol-1',
            'camera_id': self.camera,
            'camera_device_id': self.device_id,
            'connection_generation': self.geometry.get('connection_generation'),
            'geometry_key': self.geometry['geometry_key'],
            'profile_id': self.described.get('active_profile_id'),
            'optics_generation': 5,
            'calibration_digest': main_axis_calibration_digest(
                self.described, self.geometry),
            'installation_configuration': self.entry['installation_configuration'],
            'orientation_deg': self.frame.get('orientation_deg'),
            'mirror': self.frame.get('mirror'),
            'wcs_source': ALLOWED_WCS_SOURCE,
        }
        solution.update(overrides)
        return solution

    def evidence(self, solution, sky_wcs=None, points=None, map_fn=None, **overrides):
        sky_wcs = self.sky_header if sky_wcs is None else sky_wcs
        if points is None:
            points = [(self.width * 0.10, self.height * 0.12),
                      (self.width * 0.90, self.height * 0.14),
                      (self.width * 0.48, self.height * 0.86),
                      (self.width * 0.52, self.height * 0.50)]
        samples = []
        for x, y in points:
            ra, dec = independent_tan_pixel_to_world(sky_wcs, x, y)
            mapped_x, mapped_y = (x, y) if map_fn is None else map_fn(x, y)
            samples.append({
                'x': float(x), 'y': float(y),
                'ra_deg': float(ra), 'dec_deg': float(dec),
                'mapped_x': float(mapped_x), 'mapped_y': float(mapped_y),
            })
        evidence = {
            'source': ALLOWED_MAPPING_SOURCE,
            'solution_id': solution['solution_id'],
            'job_id': solution['job_id'],
            'geometry_key': solution['geometry_key'],
            'camera_id': solution['camera_id'],
            'camera_device_id': solution['camera_device_id'],
            'connection_generation': solution['connection_generation'],
            'profile_id': solution['profile_id'],
            'optics_generation': solution['optics_generation'],
            'calibration_digest': solution['calibration_digest'],
            'installation_configuration': solution['installation_configuration'],
            'points': samples,
        }
        evidence.update(overrides)
        return evidence

    def inputs(self):
        solution = self.solution()
        return {
            'described': copy.deepcopy(self.described),
            'geometry': copy.deepcopy(self.geometry),
            'frame': copy.deepcopy(self.frame),
            'validity': self.validity(),
            'solution': solution,
            'header': copy.deepcopy(self.header),
            'mapping_evidence': self.evidence(solution),
            'wcs_source': ALLOWED_WCS_SOURCE,
            'optics_generation': 5,
        }


class MainAxisReferenceTests(unittest.TestCase):
    def test_unavailable_message_exact_and_no_syncto_in_module(self):
        self.assertEqual(SYNC_UNAVAILABLE_MESSAGE, EXPECTED_MESSAGE)
        self.assertEqual(EXPECTED_SYNC_MESSAGE, EXPECTED_MESSAGE)
        source = (ROOT / 'bridge' / 'main_axis.py').read_text(encoding='utf-8')
        self.assertNotIn('SyncTo', source)
        self.assertNotIn('mount.sync', source)

    def _run_case(self, name, active, crval, expected_ra_deg, expected_ra_hours,
                  expected_dec_deg):
        fixture = Fixture(self, active=active, crval=crval)
        inputs = fixture.inputs()
        record = {
            'case': name, 'crval_deg': list(crval),
            'active_point_px': list(active),
            'expected': {'ra_deg': expected_ra_deg, 'ra_hours': expected_ra_hours,
                         'dec_deg': expected_dec_deg, 'epoch': MAIN_AXIS_EPOCH},
        }
        # Fixed table constants must also agree with the independent vector math.
        expected_vector = independent_tan_pixel_to_world(
            make_header(crval), active[0], active[1])
        table_vs_vector_arcsec = independent_angle_arcsec(
            expected_vector[0], expected_vector[1], expected_ra_deg, expected_dec_deg)
        record['independent_vector'] = {
            'ra_deg': expected_vector[0], 'ra_hours': expected_vector[0] / 15.0,
            'dec_deg': expected_vector[1],
            'table_vs_vector_arcsec': table_vs_vector_arcsec,
        }
        self.assertLessEqual(table_vs_vector_arcsec, 0.001)
        result = resolve_main_axis_j2000(inputs)
        record['result'] = {
            'ok': result.get('ok'), 'reason': result.get('reason'),
            'detail': result.get('detail'), 'ra_hours': result.get('ra_hours'),
            'dec_deg': result.get('dec_deg'), 'ra_deg': result.get('ra_deg'),
            'epoch': result.get('epoch'),
        }
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['epoch'], MAIN_AXIS_EPOCH)
        self.assertEqual(result['coordinate'][2], MAIN_AXIS_EPOCH)
        self.assertEqual(result['coordinate'][0], result['ra_hours'])
        self.assertEqual(result['coordinate'][1], result['dec_deg'])
        self.assertLessEqual(
            abs(result['ra_hours'] - expected_ra_hours) * 15.0 * 3600.0, 0.1)
        self.assertLessEqual(abs(result['dec_deg'] - expected_dec_deg) * 3600.0, 0.1)
        angular_error = independent_angle_arcsec(
            result['ra_deg'], result['dec_deg'], expected_ra_deg, expected_dec_deg)
        self.assertLessEqual(angular_error, 0.1)
        # Unit, range, sign and wrap checks are asserted separately.
        self.assertGreaterEqual(result['ra_hours'], 0.0)
        self.assertLess(result['ra_hours'], 24.0)
        self.assertGreaterEqual(result['ra_deg'], 0.0)
        self.assertLess(result['ra_deg'], 360.0)
        self.assertGreaterEqual(result['dec_deg'], -90.0)
        self.assertLessEqual(result['dec_deg'], 90.0)
        self.assertAlmostEqual(result['ra_hours'], (result['ra_deg'] % 360.0) / 15.0,
                               places=14)
        if name == 'G0':
            self.assertAlmostEqual(result['ra_hours'], 8.0, places=9)
            self.assertGreater(result['dec_deg'], 0.0)
        elif name == 'G1':
            self.assertLess(result['ra_hours'], 8.0)
            self.assertGreater(result['ra_hours'], 7.0)
            self.assertGreater(result['dec_deg'], 0.0)
            self.assertLess(result['dec_deg'], 30.0)
        elif name == 'G2':
            self.assertLess(result['ra_deg'], 5.0)
            self.assertGreater(result['ra_deg'], 0.0)
            self.assertGreater(result['dec_deg'], 75.0)
        elif name == 'G3':
            self.assertGreater(result['ra_deg'], 350.0)
            self.assertLess(result['ra_deg'], 360.0)
            self.assertLess(result['dec_deg'], 0.0)
        self.assertTrue(result['unrounded'])
        self.assertEqual(result['read_only'], True)
        record['angular_error_arcsec'] = angular_error
        _CASES['g_cases'].append(record)
        return fixture, inputs, result

    def test_reference_values_g0_to_g3_independent_vector_math(self):
        # Independent 3D TAN vector expectations (also matching the fixed table).
        self._run_case('G0', (499.5, 399.5), (120.0, 30.0),
                       120.000000000, 8.000000000, 30.000000000)
        self._run_case('G1', (549.5, 379.5), (120.0, 30.0),
                       119.354370936, 7.956958062, 29.848429996)
        self._run_case('G2', (459.5, 429.5), (359.9, 75.0),
                       1.825104766, 0.121673651, 75.252036890)
        self._run_case('G3', (549.5, 379.5), (0.2, -68.0),
                       358.695694355, 23.913046290, -68.143176306)

    def test_g1_off_axis_is_not_camera_center_mount_or_locked_target(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        inputs = fixture.inputs()
        camera_center = independent_tan_pixel_to_world(
            make_header((120.0, 30.0)), 499.5, 399.5)
        mount_reported = {'ra_hours': 5.123456, 'dec_deg': -12.345678, 'epoch': 'J2000'}
        locked_target = {'ra_hours': 9.876543, 'dec_deg': 41.234567, 'epoch': 'J2000'}
        # Extra untrusted candidate coordinates must not influence the result.
        inputs['mount_reported_position'] = mount_reported
        inputs['locked_target'] = locked_target
        inputs['display'] = {'zoom': 3.5, 'pan_x': 420, 'pan_y': -80,
                             'jpeg_quality': 720, 'rotation_deg': 90, 'mirror': True,
                             'angular_ring_deg': 2.0}
        mount = FakeMount()
        inputs['mount'] = mount
        result = resolve_main_axis_j2000(inputs)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['epoch'], MAIN_AXIS_EPOCH)
        # Main axis differs from the camera solve centre by about 0.57972 deg.
        separation_from_center = independent_angle_arcsec(
            result['ra_deg'], result['dec_deg'], camera_center[0], camera_center[1])
        self.assertGreater(separation_from_center, 0.579 * 3600.0)
        self.assertLess(separation_from_center, 0.581 * 3600.0)
        self.assertNotAlmostEqual(result['ra_hours'], 8.000000, places=4)
        self.assertNotAlmostEqual(result['dec_deg'], 30.0, places=4)
        self.assertNotEqual((result['ra_hours'], result['dec_deg']),
                            (mount_reported['ra_hours'], mount_reported['dec_deg']))
        self.assertNotEqual((result['ra_hours'], result['dec_deg']),
                            (locked_target['ra_hours'], locked_target['dec_deg']))
        self.assertEqual(mount.sync_to_calls, 0)
        # The result reports the unrounded coordinate, not the center.
        self.assertAlmostEqual(result['ra_hours'], 7.956958062374, places=9)
        self.assertAlmostEqual(result['dec_deg'], 29.848429995920, places=9)
        self.assertEqual(result['active_point'], {'x': 549.5, 'y': 379.5})
        self.assertIn('mapping_evidence_limitation', result)
        self.assertFalse(result['field_motion_verified'])
        _CASES['scenarios']['g1_counterexample'] = {
            'main_axis': {'ra_hours': result['ra_hours'], 'dec_deg': result['dec_deg']},
            'camera_center': {'ra_hours': camera_center[0] / 15.0,
                              'dec_deg': camera_center[1]},
            'mount_reported_position': mount_reported,
            'locked_target': locked_target,
            'separation_from_camera_center_deg': separation_from_center / 3600.0,
            'sync_to_calls': mount.sync_to_calls,
        }

    def test_g0_requires_valid_center_calibration_and_rejects_without_it(self):
        fixture = Fixture(self, active=(499.5, 399.5), crval=(120.0, 30.0))
        good = resolve_main_axis_j2000(fixture.inputs())
        self.assertTrue(good['ok'], good)
        # Deleting the calibration must reject the same geometry/WCS.
        fixture.store.reset_calibration('default')
        fixture.refresh()
        inputs = fixture.inputs()
        inputs['solution'] = fixture.solution()
        inputs['mapping_evidence'] = fixture.evidence(inputs['solution'])
        bad = resolve_main_axis_j2000(inputs)
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['reason'], 'profile_uncalibrated')
        self.assertEqual(bad['message'], EXPECTED_MESSAGE)
        self.assertIsNone(bad['ra_hours'])
        self.assertIsNone(bad['dec_deg'])
        _CASES['rejections'].append({
            'case': 'G0_calibration_deleted', 'reason': bad['reason'],
            'message': bad['message'],
        })

    def test_stored_point_and_normalized_point_are_never_fallbacks(self):
        fixture = Fixture(self, active=(499.5, 399.5), crval=(120.0, 30.0))
        inputs = fixture.inputs()
        described = copy.deepcopy(inputs['described'])
        entry = Fixture._find_entry(described)
        entry['state'] = 'uncalibrated'
        entry['reason'] = 'no_calibration'
        entry['active_point'] = None
        entry['stored_point'] = {'x': 499.5, 'y': 399.5}
        entry['normalized'] = {'x': 0.4995, 'y': 0.499375}
        inputs['described'] = described
        result = resolve_main_axis_j2000(inputs)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'profile_uncalibrated')
        self.assertEqual(result['message'], EXPECTED_MESSAGE)
        # A calibrated=true flag alone is also not enough.
        entry['state'] = 'confirmation_required'
        entry['calibrated'] = True
        entry['active_point'] = {'x': 499.5, 'y': 399.5}
        result2 = resolve_main_axis_j2000(inputs)
        self.assertFalse(result2['ok'])
        self.assertEqual(result2['reason'], 'confirmation_required')
        _CASES['rejections'].append({
            'case': 'stored_point_not_fallback', 'reason': result['reason'],
            'message': result['message'],
        })
        _CASES['rejections'].append({
            'case': 'calibrated_flag_only_confirmation_required',
            'reason': result2['reason'], 'message': result2['message'],
        })


class MainAxisWcsGeometryTests(unittest.TestCase):
    def test_reference_pixel_off_center_and_cd_rotation_reflection(self):
        cases = [
            ('off_center_crpix', (200.25, 650.75), (600.5, 300.5), (-0.010, 0.003, 0.001, 0.010)),
            ('rotated_cd', (300.0, 500.0), (480.25, 410.75),
             (-0.008 * math.cos(0.4), -0.008 * math.sin(0.4),
              0.009 * math.sin(0.4), 0.009 * math.cos(0.4))),
            ('mirrored_cd', (499.5, 399.5), (610.25, 355.75),
             (0.010, -0.003, 0.001, 0.010)),
            ('anisotropic_rotated', (350.5, 420.5), (455.0, 512.5),
             (-0.012 * math.cos(0.7) - 0.004 * math.sin(0.7),
              0.012 * math.sin(0.7) - 0.004 * math.cos(0.7),
              0.006 * math.cos(0.7) - 0.002 * math.sin(0.7),
              -0.006 * math.sin(0.7) - 0.002 * math.cos(0.7))),
        ]
        for name, crpix, active, cd in cases:
            fixture = Fixture(self, active=active, crval=(37.5, -22.25),
                              crpix=crpix, cd=cd)
            result = resolve_main_axis_j2000(fixture.inputs())
            self.assertTrue(result['ok'], (name, result))
            expected = independent_tan_pixel_to_world(
                make_header((37.5, -22.25), crpix, cd=cd),
                active[0], active[1])
            error = independent_angle_arcsec(
                result['ra_deg'], result['dec_deg'], expected[0], expected[1])
            self.assertLessEqual(error, 0.1, name)
            self.assertAlmostEqual(result['normalized_wcs']['CRPIX1'], crpix[0], places=9)
            self.assertAlmostEqual(result['normalized_wcs']['CRPIX2'], crpix[1], places=9)
            _CASES['scenarios']['wcs_' + name] = {
                'ok': result['ok'], 'angular_error_arcsec': error,
                'ra_hours': result['ra_hours'], 'dec_deg': result['dec_deg'],
            }

    def test_roi_and_binning_valid_calibration_does_not_double_scale(self):
        frame_crop = [10, 20, 500, 400]
        fixture = Fixture(
            self, active=(321.25, 187.5), crval=(210.0, 15.0),
            crpix=(250.0, 200.0), width=500, height=400, binning=2,
            crop=frame_crop,
            cd=(-0.020, 0.004, 0.002, 0.020))
        self.assertEqual(fixture.geometry['image_width'], 500)
        self.assertEqual(fixture.geometry['image_height'], 400)
        self.assertEqual(fixture.geometry['binning'], 2)
        self.assertEqual(fixture.geometry['roi']['x'], 10)
        self.assertEqual(fixture.geometry['roi']['y'], 20)
        result = resolve_main_axis_j2000(fixture.inputs())
        self.assertTrue(result['ok'], result)
        expected = independent_tan_pixel_to_world(
            make_header((210.0, 15.0), (250.0, 200.0), width=500, height=400,
                        cd=(-0.020, 0.004, 0.002, 0.020)),
            321.25, 187.5)
        error = independent_angle_arcsec(
            result['ra_deg'], result['dec_deg'], expected[0], expected[1])
        self.assertLessEqual(error, 0.1)
        # Using a double-cropped / double-binned point would differ substantially.
        wrong = independent_tan_pixel_to_world(
            make_header((210.0, 15.0), (250.0, 200.0), width=500, height=400,
                        cd=(-0.020, 0.004, 0.002, 0.020)),
            321.25 / 2.0, 187.5 / 2.0)
        self.assertGreater(independent_angle_arcsec(
            result['ra_deg'], result['dec_deg'], wrong[0], wrong[1]), 100.0)
        self.assertEqual(result['normalized_wcs']['NAXIS1'], 500)
        self.assertEqual(result['normalized_wcs']['NAXIS2'], 400)
        self.assertEqual(result['active_point'], {'x': 321.25, 'y': 187.5})
        _CASES['scenarios']['roi_binning'] = {
            'ok': result['ok'], 'angular_error_arcsec': error,
            'geometry': {'width': 500, 'height': 400, 'binning': 2,
                         'roi': fixture.geometry['roi']},
            'active_point': result['active_point'],
            'normalized_crpix': [result['normalized_wcs']['CRPIX1'],
                                 result['normalized_wcs']['CRPIX2']],
        }

    def test_fixed_binning_1_without_binning_control_accepts_null_frame_binning(self):
        # SharpCap Test Camera 1 has no Binning control; frame metadata carries
        # binning=None while geometry_from_frame records the fixed value 1.
        fixture = Fixture(self, frame_extra={'binning': None},
                          snapshot_extra={'controls': {}})
        self.assertEqual(fixture.geometry['binning'], 1)
        result = resolve_main_axis_j2000(fixture.inputs())
        self.assertTrue(result['ok'], result)
        # A missing frame binning must not be treated as fixed 1 when the
        # calibrated geometry says a different binning is active.
        other = Fixture(self, binning=2, frame_extra={'binning': None})
        self.assertEqual(other.geometry['binning'], 2)
        rejected = resolve_main_axis_j2000(other.inputs())
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['reason'], 'geometry_changed')

    def test_pixel_origin_one_based_and_y_axis_conventions_are_separate(self):
        # Same G1 sky as a zero-based header, expressed as raw FITS 1-based y-down.
        raw_down = make_header(
            (120.0, 30.0), crpix=(500.5, 400.5),
            PIXEL_ORIGIN='1-based-fits', PIXEL_Y_AXIS='down')
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        fixture.header = raw_down
        fixture.sky_header = make_header((120.0, 30.0))  # independent normalized equivalent
        result = resolve_main_axis_j2000(fixture.inputs())
        self.assertTrue(result['ok'], result)
        expected = independent_tan_pixel_to_world(
            make_header((120.0, 30.0)), 549.5, 379.5)
        self.assertLessEqual(independent_angle_arcsec(
            result['ra_deg'], result['dec_deg'], expected[0], expected[1]), 0.1)
        self.assertAlmostEqual(result['normalized_wcs']['CRPIX1'], 499.5, places=12)
        self.assertAlmostEqual(result['normalized_wcs']['CRPIX2'], 399.5, places=12)
        # Wrong declared origin (0-based with 1-based CRPIX) must give a different result.
        wrong_header = dict(raw_down)
        wrong_header['PIXEL_ORIGIN'] = '0-based'
        fixture.header = wrong_header
        wrong_fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        wrong_fixture.header = wrong_header
        wrong_fixture.sky_header = make_header((120.0, 30.0))  # normalized expected sky
        wrong = resolve_main_axis_j2000(wrong_fixture.inputs())
        self.assertFalse(wrong['ok'])
        self.assertEqual(wrong['reason'], 'mapping_evidence_mismatch')
        # Raw FITS 1-based y-up: convert CRPIX2 and CD column 2 exactly once.
        raw_up = make_header(
            (120.0, 30.0), crpix=(500.5, 400.5),
            PIXEL_ORIGIN='1-based-fits', PIXEL_Y_AXIS='up',
            CD1_2=-0.003, CD2_2=-0.010)
        up_fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        up_fixture.header = raw_up
        up_fixture.sky_header = make_header((120.0, 30.0))
        up_result = resolve_main_axis_j2000(up_fixture.inputs())
        self.assertTrue(up_result['ok'], up_result)
        self.assertLessEqual(independent_angle_arcsec(
            up_result['ra_deg'], up_result['dec_deg'], expected[0], expected[1]), 0.1)
        self.assertAlmostEqual(up_result['normalized_wcs']['CRPIX2'], 399.5, places=12)
        self.assertAlmostEqual(up_result['normalized_wcs']['CD1_2'], 0.003, places=12)
        self.assertAlmostEqual(up_result['normalized_wcs']['CD2_2'], 0.010, places=12)
        # Explicitly reject undeclared origin/centre/y-axis and unsupported values.
        for field, value, reason in (
                ('PIXEL_ORIGIN', None, 'wcs_pixel_origin_undeclared'),
                ('PIXEL_ORIGIN', 'corner-ish', 'wcs_pixel_origin_unsupported'),
                ('PIXEL_CENTER', 'corner', 'wcs_pixel_center_unsupported'),
                ('PIXEL_Y_AXIS', None, 'wcs_y_axis_undeclared'),
                ('PIXEL_Y_AXIS', 'sideways', 'wcs_y_axis_unsupported')):
            h = make_header((120.0, 30.0))
            if value is None:
                h.pop(field)
            else:
                h[field] = value
            with self.assertRaises(Exception) as caught:
                normalize_wcs_header(h, WIDTH, HEIGHT)
            self.assertEqual(caught.exception.code, reason)
        _CASES['scenarios']['pixel_origin_conventions'] = {
            'y_down_ok': True, 'y_up_ok': True,
            'wrong_origin_reason': wrong['reason'],
            'normalized_y_up_crpix2': up_result['normalized_wcs']['CRPIX2'],
            'normalized_y_up_cd_row2': [up_result['normalized_wcs']['CD2_1'],
                                        up_result['normalized_wcs']['CD2_2']],
        }


    def test_sharpcap_provider_auxiliary_cdelt_crota_header_is_adapted(self):
        raw = make_header((120.0, 30.0))
        for key in ('NAXIS1', 'NAXIS2', 'PIXEL_ORIGIN', 'PIXEL_CENTER',
                    'PIXEL_Y_AXIS'):
            raw.pop(key)
        raw.update({
            'CDELT1': math.hypot(BASE_CD[0], BASE_CD[2]),
            'CDELT2': math.hypot(BASE_CD[1], BASE_CD[3]),
            'CROTA1': 73.3, 'CROTA2': 73.3,
            'Solver': None, 'Warning': None,
        })
        before = copy.deepcopy(raw)
        adapted = adapt_sharpcap_provider_header(raw, WIDTH, HEIGHT)
        self.assertEqual(raw, before)
        for key in ('CDELT1', 'CDELT2', 'CROTA1', 'CROTA2'):
            self.assertNotIn(key, adapted)
        self.assertEqual(adapted['NAXIS1'], WIDTH)
        self.assertEqual(adapted['NAXIS2'], HEIGHT)
        self.assertEqual(adapted['PIXEL_ORIGIN'], '0-based')
        self.assertEqual(adapted['PIXEL_CENTER'], 'center')
        self.assertEqual(adapted['PIXEL_Y_AXIS'], 'down')
        normalized = normalize_wcs_header(adapted, WIDTH, HEIGHT)
        expected = normalize_wcs_header(make_header((120.0, 30.0)),
                                        WIDTH, HEIGHT)
        for key in ('CRPIX1', 'CRPIX2', 'CRVAL1', 'CRVAL2',
                    'CD1_1', 'CD1_2', 'CD2_1', 'CD2_2'):
            self.assertEqual(normalized[key], expected[key])
        # Explicit declarations are preserved, never silently overwritten.
        declared = dict(raw, PIXEL_ORIGIN='1-based-fits')
        adapted_declared = adapt_sharpcap_provider_header(declared, WIDTH, HEIGHT)
        self.assertEqual(adapted_declared['PIXEL_ORIGIN'], '1-based-fits')
        normalized_declared = normalize_wcs_header(adapted_declared,
                                                   WIDTH, HEIGHT)
        self.assertEqual(normalized_declared['CRPIX1'],
                         expected['CRPIX1'] - 1.0)
        # A PC matrix or CDELT-only header still cannot pass strict validation.
        with self.assertRaises(main_axis.MainAxisError) as caught:
            normalize_wcs_header(
                adapt_sharpcap_provider_header(dict(raw, PC1_1=1.0),
                                               WIDTH, HEIGHT),
                WIDTH, HEIGHT)
        self.assertEqual(caught.exception.code, 'wcs_representation_unsupported')
        cdelt_only = dict(raw)
        for key in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2'):
            cdelt_only.pop(key)
        with self.assertRaises(main_axis.MainAxisError) as caught:
            normalize_wcs_header(
                adapt_sharpcap_provider_header(cdelt_only, WIDTH, HEIGHT),
                WIDTH, HEIGHT)
        self.assertEqual(caught.exception.code, 'wcs_representation_unsupported')


class MainAxisTrustedInputTests(unittest.TestCase):
    def test_calibration_identity_installation_and_profile_checks(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        base = fixture.inputs()
        self.assertTrue(resolve_main_axis_j2000(base)['ok'])

        def mutate_entry(**fields):
            inputs = copy.deepcopy(base)
            entry = Fixture._find_entry(inputs['described'])
            entry.update(fields)
            return inputs

        rejections = [
            ('name_only_source', mutate_entry(identity_source='name_only'),
             'camera_identity_untrusted'),
            ('name_only_confirmation',
             mutate_entry(identity_confirmation='user_calibration_without_stable_id'),
             'camera_identity_untrusted'),
            ('legacy_identity_version', mutate_entry(identity_version=1),
             'camera_identity_untrusted'),
            ('device_id_mismatch', mutate_entry(camera_device_id='other-device'),
             'camera_identity_untrusted'),
            ('geometry_key_mismatch',
             mutate_entry(geometry_key='optgeom-v2-000000000000000000000000'),
             'geometry_changed'),
            ('installation_changed',
             mutate_entry(optics=dict(Fixture._find_entry(base['described'])['optics'],
                                      effective_focal_length_mm=1900.0)),
             'installation_changed'),
            ('confirmation_required',
             mutate_entry(state='confirmation_required',
                          reason='stable_camera_identity_missing'),
             'confirmation_required'),
            ('recalibration_required',
             mutate_entry(state='recalibration_required', reason='binning_changed'),
             'recalibration_required'),
        ]
        # profile state mutations also need active payload consistency; resolver
        # uses the profiles[] entry selected by active_profile_id.
        for name, inputs, expected_reason in rejections:
            # old solve digest would also change for some cases; the profile/
            # identity checks run before solution digest verification.
            result = resolve_main_axis_j2000(inputs)
            self.assertFalse(result['ok'], name)
            self.assertEqual(result['reason'], expected_reason, (name, result))
            self.assertEqual(result['message'], EXPECTED_MESSAGE)
            _CASES['rejections'].append({'case': name, 'reason': result['reason']})

        # active_point validity and bounds; stored_point is ignored.
        for name, point, expected_reason in (
                ('active_point_nan', {'x': float('nan'), 'y': 10.0}, 'active_point_invalid'),
                ('active_point_inf', {'x': 10.0, 'y': float('inf')}, 'active_point_invalid'),
                ('active_point_x_equals_width', {'x': 1000.0, 'y': 10.0},
                 'active_point_out_of_bounds'),
                ('active_point_negative', {'x': -0.01, 'y': 10.0},
                 'active_point_out_of_bounds'),
                ('active_point_y_edge', {'x': 10.0, 'y': 800.0},
                 'active_point_out_of_bounds')):
            inputs = mutate_entry(active_point=point)
            result = resolve_main_axis_j2000(inputs)
            self.assertFalse(result['ok'], name)
            self.assertEqual(result['reason'], expected_reason, (name, result))
            _CASES['rejections'].append({'case': name, 'reason': result['reason']})

        # A phase-06 store can persist x == width (legacy bound), but sync path rejects it.
        fixture_edge = Fixture(self, active=(1000.0, 10.0), crval=(120.0, 30.0))
        result_edge = resolve_main_axis_j2000(fixture_edge.inputs())
        self.assertFalse(result_edge['ok'])
        self.assertEqual(result_edge['reason'], 'active_point_out_of_bounds')
        _CASES['rejections'].append({'case': 'stored_x_equals_width_rejected',
                                     'reason': result_edge['reason']})

        # Missing active_point with stored_point present still rejects.
        inputs = mutate_entry(active_point=None)
        result = resolve_main_axis_j2000(inputs)
        self.assertEqual(result['reason'], 'active_point_unavailable')
        _CASES['rejections'].append({'case': 'active_point_missing_with_stored_point',
                                     'reason': result['reason']})

    def test_solution_validity_binding_and_profile_switch_away_and_back(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        base = fixture.inputs()
        self.assertTrue(resolve_main_axis_j2000(base)['ok'])

        # Ordinary video frame index / timestamp increments do not invalidate.
        inputs = copy.deepcopy(base)
        inputs['frame']['frame_index'] = 11
        inputs['frame']['frame_end_utc'] = '2026-12-28T12:00:01Z'
        ok_next = resolve_main_axis_j2000(inputs)
        self.assertTrue(ok_next['ok'], ok_next)
        self.assertEqual(ok_next['ra_hours'], base_result_ra(base)[0])

        # Switching camera, ROI, binning or capture orientation invalidates.
        for name, patch, expected_reason in (
                ('camera_switch', {'camera': 'Other Camera'}, 'camera_changed'),
                ('roi_switch', {'crop': [0, 0, 500, 400], 'width': 500, 'height': 400},
                 'geometry_changed'),
                ('binning_switch', {'binning': 2}, 'geometry_changed'),
                ('capture_flip',
                 {'orientation_deg': 180.0, 'mirror': True}, 'capture_changed')):
            changed = copy.deepcopy(base)
            changed['frame'].update(patch)
            result = resolve_main_axis_j2000(changed)
            self.assertFalse(result['ok'], name)
            self.assertEqual(result['reason'], expected_reason, (name, result))
            _CASES['rejections'].append({'case': name, 'reason': result['reason']})

        # Connection generation and solution binding mismatches.
        for name, mutate, expected_reason in (
                ('connection_reconnect',
                 lambda d: d['solution'].__setitem__('connection_generation', 8),
                 'camera_reconnected'),
                ('camera_device_changed',
                 lambda d: d['solution'].__setitem__('camera_device_id', 'other-device'),
                 'camera_identity_untrusted'),
                ('solution_geometry_key',
                 lambda d: d['solution'].__setitem__('geometry_key', 'other-geom'),
                 'geometry_changed'),
                ('solution_job_failed',
                 lambda d: d['solution'].__setitem__('state', 'failed'),
                 'solution_not_succeeded'),
                ('solution_success_false',
                 lambda d: d['solution'].__setitem__('success', False),
                 'solution_not_succeeded'),
                ('solution_wrong_purpose',
                 lambda d: d['solution'].__setitem__('purpose', 'LiveStack'),
                 'wrong_solve_purpose'),
                ('solution_not_succeeded_state',
                 lambda d: d['solution'].__setitem__('state', 'running'),
                 'solution_not_succeeded'),
                ('solution_id_mismatch',
                 lambda d: d.__setitem__('validity',
                                         dict(d['validity'], solution_id='other-sol')),
                 'solution_mismatch'),
                ('calibration_changed',
                 lambda d: d['solution'].__setitem__('calibration_digest', 'old-digest'),
                 'calibration_changed'),
                ('installation_binding_changed',
                 lambda d: d['solution'].__setitem__('installation_configuration',
                                                      'other-install'),
                 'installation_changed'),
                ('profile_binding_changed',
                 lambda d: d['solution'].__setitem__('profile_id', 'other-profile'),
                 'profile_changed'),
                ('optics_generation_changed',
                 lambda d: d.__setitem__('optics_generation', 6),
                 'optics_changed'),
                ('wcs_source_overlay',
                 lambda d: d.__setitem__('wcs_source', ALLOWED_MAPPING_SOURCE),
                 'mapping_not_invertible')):
            changed = copy.deepcopy(base)
            mutate(changed)
            result = resolve_main_axis_j2000(changed)
            self.assertFalse(result['ok'], name)
            self.assertEqual(result['reason'], expected_reason, (name, result))
            self.assertEqual(result['message'], EXPECTED_MESSAGE)
            _CASES['rejections'].append({'case': name, 'reason': result['reason']})

        # Frame-level reconnect generation mismatch is rejected before solve use.
        frame_reconnect = copy.deepcopy(base)
        frame_reconnect['frame']['connection_generation'] = 8
        result_fr = resolve_main_axis_j2000(frame_reconnect)
        self.assertEqual(result_fr['reason'], 'camera_reconnected')
        # Profile lookup is exact and must be unique.
        missing = copy.deepcopy(base)
        missing['described']['active_profile_id'] = 'no-such-profile'
        result_missing = resolve_main_axis_j2000(missing)
        self.assertEqual(result_missing['reason'], 'active_profile_missing')
        ambiguous = copy.deepcopy(base)
        ambiguous['described']['profiles'].append(
            copy.deepcopy(Fixture._find_entry(base['described'])))
        result_ambiguous = resolve_main_axis_j2000(ambiguous)
        self.assertEqual(result_ambiguous['reason'], 'active_profile_ambiguous')
        _CASES['rejections'].append({'case': 'frame_connection_reconnect',
                                     'reason': result_fr['reason']})
        _CASES['rejections'].append({'case': 'active_profile_missing',
                                     'reason': result_missing['reason']})

        # Real recalibration changes the calibration digest; an old solve rejects.
        old_solution = fixture.solution()
        fixture.store.save_calibration(
            'default', {'x': 480.0, 'y': 360.0}, fixture.geometry)
        fixture.refresh()
        recalculated = copy.deepcopy(base)
        recalculated['described'] = copy.deepcopy(fixture.described)
        recalculated['solution'] = old_solution
        result_recal = resolve_main_axis_j2000(recalculated)
        self.assertFalse(result_recal['ok'])
        self.assertEqual(result_recal['reason'], 'calibration_changed')
        _CASES['rejections'].append({'case': 'recalibration_changes_digest',
                                     'reason': result_recal['reason']})

        # Validity state machine invalidations: motion, timeout, reconnect, new solve.
        for reason in ('validity_timeout', 'mount_motion_observed', 'mount_motion',
                       'camera_disconnected', 'geometry_changed'):
            tracker = SolveValidityTracker(ttl_seconds=90.0, clock=lambda: 100.0)
            binding = binding_from_frame(fixture.frame)
            tracker.solve_started(binding, 'sol-1')
            tracker.solve_succeeded('sol-1', ALLOWED_WCS_SOURCE)
            if reason == 'validity_timeout':
                stale = dict(tracker.snapshot(), state='STALE', reason=reason,
                             invalidated_reason=reason)
            else:
                tracker.invalidate(reason)
                stale = tracker.snapshot()
            changed = copy.deepcopy(base)
            changed['validity'] = stale
            result = resolve_main_axis_j2000(changed)
            self.assertFalse(result['ok'], reason)
            self.assertEqual(result['reason'], reason, (reason, result))
            _CASES['rejections'].append({'case': 'validity_' + reason,
                                         'reason': result['reason']})

        # A fresh tracker after new solve_started is SOLVING, never old success.
        tracker2 = SolveValidityTracker(ttl_seconds=90.0, clock=lambda: 100.0)
        tracker2.solve_started(binding_from_frame(fixture.frame), 'sol-2')
        changed = copy.deepcopy(base)
        changed['validity'] = tracker2.snapshot()
        result = resolve_main_axis_j2000(changed)
        self.assertEqual(result['reason'], 'solution_in_progress')

        # Switching active profile away, then back to the same profile/point,
        # must still reject the old solve (profile/optics generation changed).
        described_a = copy.deepcopy(base['described'])
        entry_a = Fixture._find_entry(described_a)
        described_b = copy.deepcopy(described_a)
        described_b['active_profile_id'] = 'second-profile'
        entry_b = copy.deepcopy(entry_a)
        entry_b['id'] = 'second-profile'
        entry_b['name'] = 'Second Scope'
        entry_b['active_point'] = {'x': 700.0, 'y': 500.0}
        described_b['profiles'].append(entry_b)
        described_b['active'] = dict(described_b['active'], profile_id='second-profile')
        away = copy.deepcopy(base)
        away['described'] = described_b
        away['optics_generation'] = 6
        away_result = resolve_main_axis_j2000(away)
        self.assertFalse(away_result['ok'])
        self.assertIn(away_result['reason'],
                      ('profile_changed', 'calibration_changed', 'optics_changed'))
        back = copy.deepcopy(base)
        back['optics_generation'] = 6  # generation incremented on select; old solution has 5
        back_result = resolve_main_axis_j2000(back)
        self.assertFalse(back_result['ok'])
        self.assertEqual(back_result['reason'], 'optics_changed')
        _CASES['scenarios']['profile_switch_away_back'] = {
            'away_reason': away_result['reason'], 'back_reason': back_result['reason'],
            'old_optics_generation': 5, 'new_optics_generation': 6,
        }

    def test_fresh_provider_cannot_map_and_overlay_only_reject_safely(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        mount = FakeMount()
        # FRESH validity + provider cannot map, even with an old header attached.
        inputs = fixture.inputs()
        inputs['mount'] = mount
        inputs['wcs_reason'] = 'provider_cannot_map'
        result = resolve_main_axis_j2000(inputs)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'provider_cannot_map')
        self.assertEqual(result['message'], EXPECTED_MESSAGE)
        self.assertEqual(mount.sync_to_calls, 0)
        _CASES['rejections'].append({'case': 'fresh_provider_cannot_map',
                                     'reason': result['reason'],
                                     'message': result['message']})
        # Explicit provider flag false also rejects, with header absent.
        inputs2 = fixture.inputs()
        inputs2['mount'] = mount
        inputs2['provider_can_map'] = False
        inputs2['header'] = None
        result2 = resolve_main_axis_j2000(inputs2)
        self.assertFalse(result2['ok'])
        self.assertEqual(result2['reason'], 'provider_cannot_map')
        self.assertEqual(result2['message'], EXPECTED_MESSAGE)
        inputs2b = fixture.inputs()
        inputs2b['mount'] = mount
        inputs2b['provider_can_map'] = False
        # Old header present must not be trusted when provider cannot map.
        result2b = resolve_main_axis_j2000(inputs2b)
        self.assertFalse(result2b['ok'])
        self.assertEqual(result2b['reason'], 'provider_cannot_map')
        self.assertEqual(result2b['message'], EXPECTED_MESSAGE)
        # Overlay-only MappingData cannot be used as an inverse WCS.
        inputs3 = fixture.inputs()
        inputs3['mount'] = mount
        inputs3['wcs_source'] = ALLOWED_MAPPING_SOURCE
        inputs3['header'] = None
        result3 = resolve_main_axis_j2000(inputs3)
        self.assertFalse(result3['ok'])
        self.assertEqual(result3['reason'], 'mapping_not_invertible')
        self.assertEqual(result3['message'], EXPECTED_MESSAGE)
        inputs3b = fixture.inputs()
        inputs3b['mount'] = mount
        inputs3b['overlay_only'] = True
        inputs3b['header'] = None
        result3b = resolve_main_axis_j2000(inputs3b)
        self.assertFalse(result3b['ok'])
        self.assertEqual(result3b['reason'], 'overlay_only_mapping')
        self.assertEqual(result3b['message'], EXPECTED_MESSAGE)
        # Missing mapping evidence (even with provider WCS) rejects.
        inputs4 = fixture.inputs()
        inputs4['mount'] = mount
        inputs4['mapping_evidence'] = None
        result4 = resolve_main_axis_j2000(inputs4)
        self.assertFalse(result4['ok'])
        self.assertEqual(result4['reason'], 'mapping_evidence_missing')
        self.assertEqual(result4['message'], EXPECTED_MESSAGE)
        self.assertEqual(mount.sync_to_calls, 0)
        self.assertEqual(mount.calls, [])
        _CASES['scenarios']['provider_cannot_map_overlay'] = {
            'provider_cannot_map': {'ok': result2['ok'], 'reason': result2['reason'],
                                    'message': result2['message']},
            'overlay_only': {'ok': result3['ok'], 'reason': result3['reason'],
                             'message': result3['message']},
            'mapping_evidence_missing': {'reason': result4['reason']},
            'driver_calls': mount.sync_to_calls,
        }

    def test_mapping_evidence_stale_wcs_mismatch_collinear_and_metadata(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        base = fixture.inputs()
        self.assertTrue(resolve_main_axis_j2000(base)['ok'])
        # Stale/different WCS: header changed after evidence samples were made.
        stale = copy.deepcopy(base)
        stale['header']['CRVAL1'] = 120.05
        result = resolve_main_axis_j2000(stale)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'mapping_evidence_mismatch')
        _CASES['rejections'].append({'case': 'stale_wcs_vs_evidence',
                                     'reason': result['reason']})
        # Same-solve mapping disagreement at one sample.
        mismatch = copy.deepcopy(base)
        mismatch['mapping_evidence']['points'][1]['mapped_x'] += 5.0
        result2 = resolve_main_axis_j2000(mismatch)
        self.assertFalse(result2['ok'])
        self.assertEqual(result2['reason'], 'mapping_evidence_mismatch')
        _CASES['rejections'].append({'case': 'mapping_evidence_point_mismatch',
                                     'reason': result2['reason']})
        # Strict 0.25 px threshold is retained: even a 0.5 px disagreement
        # at a sample point is rejected.
        subpixel = copy.deepcopy(base)
        subpixel['mapping_evidence']['points'][0]['mapped_x'] += 0.5
        subpixel_result = resolve_main_axis_j2000(subpixel)
        self.assertFalse(subpixel_result['ok'])
        self.assertEqual(subpixel_result['reason'], 'mapping_evidence_mismatch')
        _CASES['rejections'].append({'case': 'mapping_evidence_subpixel_mismatch',
                                     'reason': subpixel_result['reason']})
        # Collinear samples are not evidence of a 2-D mapping.
        collinear_fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        solution = collinear_fixture.solution()
        collinear_points = [(100.0, 100.0), (300.0, 150.0), (500.0, 200.0)]
        inputs = {
            'described': copy.deepcopy(collinear_fixture.described),
            'geometry': copy.deepcopy(collinear_fixture.geometry),
            'frame': copy.deepcopy(collinear_fixture.frame),
            'validity': collinear_fixture.validity(),
            'solution': solution,
            'header': copy.deepcopy(collinear_fixture.header),
            'mapping_evidence': collinear_fixture.evidence(
                solution, points=collinear_points),
            'wcs_source': ALLOWED_WCS_SOURCE, 'optics_generation': 5,
        }
        result3 = resolve_main_axis_j2000(inputs)
        self.assertFalse(result3['ok'])
        self.assertEqual(result3['reason'], 'mapping_evidence_collinear')
        _CASES['rejections'].append({'case': 'mapping_evidence_collinear',
                                     'reason': result3['reason']})
        # Evidence metadata must belong to this job/geometry/camera.
        for field in ('job_id', 'solution_id', 'geometry_key', 'camera_device_id',
                      'connection_generation', 'profile_id', 'optics_generation',
                      'calibration_digest', 'installation_configuration', 'source'):
            bad = copy.deepcopy(base)
            bad['mapping_evidence'][field] = 'other-value'
            got = resolve_main_axis_j2000(bad)
            self.assertFalse(got['ok'], field)
            expected = ('mapping_evidence_untrusted' if field == 'source'
                        else 'mapping_evidence_mismatch')
            self.assertEqual(got['reason'], expected, (field, got))
        _CASES['scenarios']['mapping_evidence'] = {
            'points': 4, 'stale_wcs_reason': result['reason'],
            'mismatch_reason': result2['reason'],
            'collinear_reason': result3['reason'],
            'limitation_recorded': 'mapping_evidence_limitation' in base_result(base),
        }


class MainAxisNumericAndHeaderRejectionTests(unittest.TestCase):
    def test_singular_nonfinite_out_of_bounds_and_unsupported_headers(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        base = fixture.inputs()
        self.assertTrue(resolve_main_axis_j2000(base)['ok'])

        def header_case(name, mutate, expected_reason):
            inputs = copy.deepcopy(base)
            mutate(inputs['header'])
            result = resolve_main_axis_j2000(inputs)
            self.assertFalse(result['ok'], name)
            self.assertEqual(result['reason'], expected_reason, (name, result))
            self.assertEqual(result['message'], EXPECTED_MESSAGE)
            _CASES['rejections'].append({'case': name, 'reason': result['reason']})

        header_case('singular_cd_zero',
                    lambda h: h.update(CD1_1=0.0, CD1_2=0.0, CD2_1=0.0, CD2_2=0.0),
                    'wcs_cd_singular')
        header_case('singular_cd_duplicate_rows',
                    lambda h: h.update(CD2_1=-0.010, CD2_2=0.003),
                    'wcs_cd_singular')
        header_case('near_singular_cd',
                    lambda h: h.update(CD2_1=0.001, CD2_2=-0.0003 + 1e-15),
                    'wcs_cd_singular')
        header_case('nonfinite_cd_nan', lambda h: h.update(CD1_1=float('nan')),
                    'wcs_value_nonfinite')
        header_case('nonfinite_cd_inf', lambda h: h.update(CD2_2=float('inf')),
                    'wcs_value_nonfinite')
        header_case('nonfinite_crpix', lambda h: h.update(CRPIX1=float('nan')),
                    'wcs_value_nonfinite')
        header_case('nonfinite_crval', lambda h: h.update(CRVAL2=float('inf')),
                    'wcs_value_nonfinite')
        header_case('missing_cd_field', lambda h: h.pop('CD1_2'),
                    'wcs_field_missing')
        header_case('projection_sin', lambda h: h.update(CTYPE1='RA---SIN'),
                    'wcs_projection_unsupported')
        header_case('projection_tan_sip', lambda h: h.update(CTYPE2='DEC--TAN-SIP'),
                    'wcs_projection_unsupported')
        header_case('missing_ctype', lambda h: h.pop('CTYPE1'),
                    'wcs_projection_undeclared')
        header_case('units_arcsec', lambda h: h.update(CUNIT1='arcsec'),
                    'wcs_units_unsupported')
        header_case('missing_cunit', lambda h: h.pop('CUNIT2'),
                    'wcs_units_unsupported')
        header_case('epoch_fk4', lambda h: h.update(RADESYS='FK4'),
                    'wcs_epoch_unsupported')
        header_case('epoch_equinox_1950', lambda h: h.update(EQUINOX=1950.0),
                    'wcs_epoch_unsupported')
        header_case('epoch_missing',
                    lambda h: [h.pop('RADESYS', None), h.pop('EQUINOX', None),
                               h.pop('EPOCH', None)],
                    'wcs_epoch_unavailable')
        header_case('epoch_jnow', lambda h: h.update(EPOCH='JNOW'),
                    'wcs_epoch_unsupported')
        header_case('dimension_width', lambda h: h.update(NAXIS1=999),
                    'wcs_dimensions_mismatch')
        header_case('dimension_height', lambda h: h.update(NAXIS2=801),
                    'wcs_dimensions_mismatch')
        header_case('missing_naxis', lambda h: h.pop('NAXIS2'),
                    'wcs_dimensions_unavailable')
        header_case('cdelt_representation', lambda h: h.update(CDELT1=0.01),
                    'wcs_representation_unsupported')
        header_case('pc_representation', lambda h: h.update(PC1_1=1.0),
                    'wcs_representation_unsupported')
        header_case('crval1_range', lambda h: h.update(CRVAL1=360.0),
                    'wcs_crval_out_of_range')
        header_case('crval2_range', lambda h: h.update(CRVAL2=91.0),
                    'wcs_crval_out_of_range')
        header_case('header_solution_id_mismatch',
                    lambda h: h.update(SOLUTION_ID='other-solution'),
                    'wcs_solution_mismatch')
        header_case('header_job_id_mismatch',
                    lambda h: h.update(JOB_ID='other-job'),
                    'wcs_solution_mismatch')
        header_case('header_geometry_key_mismatch',
                    lambda h: h.update(GEOMETRY_KEY='other-geometry'),
                    'wcs_geometry_mismatch')
        # Missing header itself is a clean "no trusted WCS" failure.
        inputs = copy.deepcopy(base)
        inputs['header'] = None
        result = resolve_main_axis_j2000(inputs)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'wcs_unavailable')
        self.assertEqual(result['message'], EXPECTED_MESSAGE)
        # Evidence sample outside frame / non-finite also rejects.
        bad_point = copy.deepcopy(base)
        bad_point['mapping_evidence']['points'][0]['x'] = -1.0
        got = resolve_main_axis_j2000(bad_point)
        self.assertEqual(got['reason'], 'mapping_evidence_mismatch')
        bad_sky = copy.deepcopy(base)
        bad_sky['mapping_evidence']['points'][0]['ra_deg'] = float('nan')
        got2 = resolve_main_axis_j2000(bad_sky)
        self.assertEqual(got2['reason'], 'mapping_evidence_mismatch')

    def test_display_transforms_do_not_change_result_and_no_driver_calls(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        baseline_inputs = fixture.inputs()
        mount = FakeMount()
        baseline = resolve_main_axis_j2000(baseline_inputs)
        self.assertTrue(baseline['ok'], baseline)
        variants = [
            {'zoom': 2.0, 'pan_x': 140, 'pan_y': -60, 'jpeg_quality': 720},
            {'zoom': 4.0, 'pan_x': -300, 'pan_y': 200, 'jpeg_quality': 960},
            {'rotation_deg': 90, 'mirror': True, 'angular_ring_deg': 4.0,
             'screen_x': 123, 'screen_y': 456, 'ret_X': 1, 'ret_Y': 2},
        ]
        for index, display in enumerate(variants):
            inputs = copy.deepcopy(baseline_inputs)
            inputs['display'] = display
            inputs['mount'] = mount
            # Display/JPEG/rotation fields are not part of the trusted geometry
            # or calibration inputs and must be ignored by the pure resolver.
            result = resolve_main_axis_j2000(inputs)
            self.assertTrue(result['ok'], (index, result))
            self.assertEqual(result['ra_hours'], baseline['ra_hours'])
            self.assertEqual(result['dec_deg'], baseline['dec_deg'])
            self.assertEqual(result['epoch'], MAIN_AXIS_EPOCH)
            self.assertEqual(result['active_point'], baseline['active_point'])
        self.assertEqual(mount.sync_to_calls, 0)
        # Module source contains no mount write/sync call.
        source = (ROOT / 'bridge' / 'main_axis.py').read_text(encoding='utf-8')
        self.assertNotIn('SyncTo', source)
        self.assertNotIn('mount.sync', source)
        self.assertEqual(baseline['read_only'], True)
        _CASES['scenarios']['display_invariance'] = {
            'variants': variants,
            'ra_hours': baseline['ra_hours'], 'dec_deg': baseline['dec_deg'],
            'driver_calls': mount.sync_to_calls,
        }

    def test_unrounded_semantics_and_trust_metadata(self):
        fixture = Fixture(self, active=(549.5, 379.5), crval=(120.0, 30.0))
        result = resolve_main_axis_j2000(fixture.inputs())
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['epoch'], 'J2000')
        self.assertEqual(result['coordinate'][2], 'J2000')
        self.assertEqual(result['coordinate'][0], result['ra_hours'])
        self.assertEqual(result['coordinate'][1], result['dec_deg'])
        self.assertNotEqual(result['ra_hours'], round(result['ra_hours'], 9))
        self.assertNotEqual(result['dec_deg'], round(result['dec_deg'], 9))
        self.assertEqual(result['wcs_source'], ALLOWED_WCS_SOURCE)
        self.assertEqual(result['mapping_source'], ALLOWED_MAPPING_SOURCE)
        self.assertEqual(result['mapping_evidence']['source'], ALLOWED_MAPPING_SOURCE)
        self.assertIn('limitation', result['mapping_evidence'])
        self.assertIn('cannot prove', result['mapping_evidence_limitation'])
        self.assertFalse(result['field_motion_verified'])
        self.assertEqual(result['camera_id'], CAMERA)
        self.assertEqual(result['camera_device_id'], DEVICE_ID)
        self.assertEqual(result['connection_generation'], 7)
        self.assertEqual(result['profile_id'], 'default')
        self.assertEqual(result['solution_id'], 'sol-1')
        self.assertEqual(result['job_id'], 'identify-job-1')
        _CASES['scenarios']['trust_metadata'] = {
            'ra_hours': result['ra_hours'], 'dec_deg': result['dec_deg'],
            'epoch': result['epoch'], 'solution_id': result['solution_id'],
            'job_id': result['job_id'], 'profile_id': result['profile_id'],
            'limitation': result['mapping_evidence_limitation'],
        }


def base_result_ra(inputs):
    result = resolve_main_axis_j2000(inputs)
    return result['ra_hours'], result['dec_deg']


def base_result(inputs):
    return resolve_main_axis_j2000(inputs)


if __name__ == '__main__':
    unittest.main()
