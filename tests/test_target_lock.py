"""Phase 08 target lock host tests: catalog identity, great-circle offset,
WCS validity, ring/status inputs and read-only adapter integration.

Pure standard-library tests; no SharpCap, camera, mount, real sky or
hardware is required.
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

from bridge import catalog
from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.core import BridgeError
from bridge.eyepiece_fov import world_to_pixel
from bridge.optics_profiles import (SCHEMA_VERSION, OpticsProfileStore,
                                    make_geometry)
from bridge.target_lock import (
    NEAR_CENTER_ARCMIN, TARGET_SCHEMA_VERSION, TARGET_STATUSES,
    TARGET_STATUS_NEAR_CENTER, TARGET_STATUS_OFFSET,
    TARGET_STATUS_POSITION_UNCERTAIN, TARGET_STATUS_SOLVE_REQUIRED,
    TARGET_STATUS_UNCALIBRATED, build_target_resolve_response,
    parse_resolve_params)
from bridge.usb_link import DEVICE_ALLOWED_COMMANDS

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'firmware' / 'main'


def make_optics():
    return {
        'telescope_aperture_mm': 200.0,
        'effective_focal_length_mm': 1800.0,
        'focal_length_multiplier': 1.0,
        'pixel_scale_arcsec_per_px': None,
        'eyepieces': [],
        'quick_eyepiece_ids': [],
        'active_eyepiece_id': None,
    }


def simple_wcs(ra0=0.0, dec0=0.0, scale_arcsec=1.0, crpix=(640.0, 480.0),
               flip_x=True):
    s = float(scale_arcsec) / 3600.0
    return {
        'CD1_1': -s if flip_x else s, 'CD1_2': 0.0,
        'CD2_1': 0.0, 'CD2_2': s,
        'CRPIX1': float(crpix[0]), 'CRPIX2': float(crpix[1]),
        'CRVAL1': float(ra0), 'CRVAL2': float(dec0),
        'NAXIS1': 1280, 'NAXIS2': 960,
    }


def geometry(key='geom-1', width=1280, height=960):
    return {'geometry_key': key, 'image_width': width,
            'image_height': height}


def frame(width=1280, height=960):
    return {'width': width, 'height': height}


def profile_entry(state='calibrated', point=(640.0, 480.0),
                  profile_id='scope-1'):
    entry = {'id': profile_id, 'name': 'Scope', 'state': state,
             'reason': '', 'active_point': None}
    if state == 'calibrated' and point is not None:
        entry['active_point'] = {'x': point[0], 'y': point[1]}
    return entry


def target(ra_deg, dec_deg, target_id='T1', **kw):
    data = {
        'id': target_id,
        'name': 'T1 / Test Target',
        'designation': target_id,
        'type': 'Galaxy',
        'kind': 'deep-sky',
        'mag': 8.4,
        'ra_deg': ra_deg,
        'dec_deg': dec_deg,
        'epoch': 'J2000',
    }
    data.update(kw)
    return data


def fresh(solution_id='sol-1'):
    return {'state': 'FRESH', 'solution_id': solution_id}


def haversine_arcmin(ra1, dec1, ra2, dec2):
    """Independent great-circle (haversine) expected value in arcminutes."""
    p1, p2 = math.radians(dec1), math.radians(dec2)
    dp = p2 - p1
    dl = math.radians(ra2 - ra1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    a = max(0.0, min(1.0, a))
    return math.degrees(2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))) * 60.0


def tan_world_to_pixel(wcs, ra_deg, dec_deg):
    """Independent forward TAN projection for simple axis-aligned CD."""
    ra0, dec0 = math.radians(wcs['CRVAL1']), math.radians(wcs['CRVAL2'])
    ra, dec = math.radians(ra_deg), math.radians(dec_deg)
    dra = ra - ra0
    cosc = math.sin(dec0) * math.sin(dec) + math.cos(dec0) * math.cos(dec) * math.cos(dra)
    xi = math.cos(dec) * math.sin(dra) / cosc
    eta = (math.cos(dec0) * math.sin(dec) -
           math.sin(dec0) * math.cos(dec) * math.cos(dra)) / cosc
    cd = [[math.radians(wcs['CD1_1']), math.radians(wcs['CD1_2'])],
          [math.radians(wcs['CD2_1']), math.radians(wcs['CD2_2'])]]
    det = cd[0][0] * cd[1][1] - cd[0][1] * cd[1][0]
    dx = (cd[1][1] * xi - cd[0][1] * eta) / det
    dy = (-cd[1][0] * xi + cd[0][0] * eta) / det
    return wcs['CRPIX1'] + dx, wcs['CRPIX2'] + dy


class CatalogResolveTests(unittest.TestCase):
    def test_aliases_dedupe_to_one_canonical_target(self):
        seen = {}
        for text in ('M82', 'm82', ' M82 ', 'NGC3034', 'NGC 3034',
                     'Cigar Galaxy', 'cigar  galaxy'):
            item = catalog.resolve_target(text)
            seen[text] = item['id']
            self.assertEqual(item['id'], 'M82')
            self.assertEqual(item['epoch'], 'J2000')
            self.assertIn('NGC3034', [a.replace(' ', '') for a in item['aliases']])
        self.assertEqual(set(seen.values()), {'M82'})
        self.assertEqual(catalog.resolve_target('HR 2491')['id'],
                         catalog.resolve_target('Sirius')['id'])
        self.assertEqual(catalog.resolve_target('Sirius')['kind'], 'star')
        # Catalog angle/hour fields are internally consistent.
        m = catalog.resolve_target('M82')
        self.assertAlmostEqual(m['ra_hours'] * 15.0, m['ra_deg'], places=6)
        self.assertLessEqual(abs(m['dec_deg']), 90.0)

    def test_invalid_unknown_and_ambiguous_identifiers(self):
        for bad in ('', '   ', 'x' * 65, 'M\n82', 'M\x0082'):
            with self.assertRaises(BridgeError) as caught:
                catalog.resolve_target(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        for bad in (None, 82, ['M82']):
            with self.assertRaises(BridgeError) as caught:
                catalog.resolve_target(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        with self.assertRaises(BridgeError) as caught:
            catalog.resolve_target('Definitely Not A Catalog Object 12345')
        self.assertEqual(caught.exception.code, 'target_not_found')

        entries = []
        counts = {'messier': 0, 'deep-sky': 0, 'star': 0}
        catalog._add(entries, counts, 'A1', 'First', 'Galaxy', 'deep-sky',
                     10.0, 20.0, 9.0, ('Shared Alias',))
        catalog._add(entries, counts, 'A2', 'Second', 'Galaxy', 'deep-sky',
                     11.0, 21.0, 9.0, ('Shared Alias',))
        with unittest.mock.patch.object(catalog, '_ENTRIES', entries), \
                unittest.mock.patch.object(catalog, '_COUNTS', counts):
            with self.assertRaises(BridgeError) as caught:
                catalog.resolve_target('Shared Alias')
            self.assertEqual(caught.exception.code, 'ambiguous_target')
            self.assertEqual(catalog.resolve_target('A2')['id'], 'A2')


class TargetResolveHostTests(unittest.TestCase):
    def test_machine_and_parameter_validation(self):
        self.assertEqual(TARGET_SCHEMA_VERSION, 1)
        self.assertEqual(NEAR_CENTER_ARCMIN, 1.0)
        self.assertEqual(set(TARGET_STATUSES), {
            TARGET_STATUS_OFFSET, TARGET_STATUS_NEAR_CENTER,
            TARGET_STATUS_UNCALIBRATED, TARGET_STATUS_SOLVE_REQUIRED,
            TARGET_STATUS_POSITION_UNCERTAIN})
        self.assertEqual(parse_resolve_params({'target_id': ' M82 '}), 'M82')
        self.assertEqual(parse_resolve_params(None), '') if False else None
        for bad in (None, [], 'M82', {}, {'target_id': ''},
                    {'target_id': '   '}, {'target_id': 'M82', 'extra': 1},
                    {'target_id': 'x' * 65}, {'target_id': 'M\n82'},
                    {'target_id': 82}):
            with self.assertRaises(BridgeError) as caught:
                parse_resolve_params(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')

    def test_great_circle_offsets_against_independent_expected_values(self):
        cases = [
            # label, ra0, dec0, target_ra, target_dec, scale_arcsec,
            # axis pixel
            ('same_position', 120.0, 30.0, 120.0, 30.0, 1.0, (640, 480)),
            ('ra_0h_24h_wrap', 0.0, 0.0, 360.0, 0.0, 1.0, (640, 480)),
            ('ra_wrap_small', 359.99, 0.0, 0.01, 0.0, 3.0, (640, 480)),
            ('high_dec_small_circle', 10.0, 89.5, 11.0, 89.5, 5.0, (640, 480)),
            ('different_dec', 10.0, 20.0, 10.0, 20.0025, 1.0, (640, 480)),
            ('tiny_separation', 30.0, 30.0, 30.0003, 30.0, 0.5, (640, 480)),
            ('offscreen_large', 40.0, 10.0, 40.1, 10.0, 1.0, (640, 480)),
        ]
        for label, ra0, dec0, tra, tdec, scale, axis in cases:
            with self.subTest(label=label):
                wcs = simple_wcs(ra0=ra0, dec0=dec0, scale_arcsec=scale)
                entry = profile_entry(point=axis)
                t = target(tra, tdec, epoch='J2000')
                r = build_target_resolve_response(
                    t, entry, geometry(), frame(), wcs=wcs,
                    validity=fresh(), wcs_reason=None)
                self.assertEqual(r['schema_version'], 1)
                self.assertEqual(r['target_id'], 'T1')
                self.assertEqual(r['target_name'], 'T1 / Test Target')
                self.assertEqual(r['object_type'], 'Galaxy')
                self.assertAlmostEqual(r['magnitude'], 8.4, places=6)
                self.assertEqual(r['epoch'], 'J2000')
                self.assertEqual(r['solution_id'], 'sol-1')
                self.assertEqual(r['profile_id'], 'scope-1')
                self.assertEqual(r['calibration_status'], 'calibrated')
                self.assertEqual(r['geometry_key'], 'geom-1')
                self.assertEqual(r['frame'], {'width': 1280, 'height': 960})
                self.assertTrue(r['position_valid'])
                self.assertIn(r['status'], (TARGET_STATUS_OFFSET,
                                            TARGET_STATUS_NEAR_CENTER))
                # Axis pixel at CRPIX maps exactly to CRVAL for this simple WCS.
                # For all cases the axis is the calibrated point (also CRPIX).
                expected = haversine_arcmin(ra0, dec0, tra, tdec)
                self.assertAlmostEqual(r['offset_arcmin'], expected, places=3,
                                       msg='offset arcmin')
                self.assertAlmostEqual(r['offset_deg'] * 60.0, expected,
                                       places=4)
                tx, ty = tan_world_to_pixel(wcs, tra, tdec)
                self.assertAlmostEqual(r['target_pixel']['x'], tx, places=2)
                self.assertAlmostEqual(r['target_pixel']['y'], ty, places=2)
                self.assertEqual(r['in_frame'],
                                 0.0 <= tx < 1280.0 and 0.0 <= ty < 960.0)
                self.assertEqual(r['uncertainty_reason'], '')
                # No cached sky coordinates / device commands leak.
                for forbidden in ('wcs', 'ra_deg', 'dec_deg', 'mount',
                                  'goto', 'tracking', 'target_name_write'):
                    self.assertNotIn(forbidden, r)
        # Tiny/zero cases specifically:
        r0 = build_target_resolve_response(
            target(120.0, 30.0), profile_entry(), geometry(), frame(),
            wcs=simple_wcs(120.0, 30.0), validity=fresh())
        self.assertEqual(r0['status'], TARGET_STATUS_NEAR_CENTER)
        self.assertLess(r0['offset_arcmin'], NEAR_CENTER_ARCMIN)
        # RA 0h / 24h wrap is identical and never ~360 degrees.
        rw = build_target_resolve_response(
            target(0.0, 0.0), profile_entry(), geometry(), frame(),
            wcs=simple_wcs(360.0, 0.0), validity=fresh())
        self.assertEqual(rw['status'], TARGET_STATUS_NEAR_CENTER)
        self.assertLess(rw['offset_arcmin'], 1e-6)
        # Hours/degrees: host uses RA degrees from catalog (ra_hours ignored).
        rh = build_target_resolve_response(
            target(0.02, 0.0, ra_hours=999.0), profile_entry(), geometry(),
            frame(), wcs=simple_wcs(0.0, 0.0, 3.0), validity=fresh())
        self.assertAlmostEqual(rh['offset_arcmin'],
                               haversine_arcmin(0.0, 0.0, 0.02, 0.0),
                               places=3)
        self.assertAlmostEqual(rh['offset_arcmin'], 1.2, places=3)

    def test_near_center_threshold_and_offscreen_target(self):
        wcs = simple_wcs(0.0, 0.0, 1.0)
        # 60 arcsec exactly = 1.0 arcmin -> OFFSET; 59.4 arcsec -> NEAR_CENTER.
        for ra, expected_status in ((60.0 / 3600.0, TARGET_STATUS_OFFSET),
                                    (59.4 / 3600.0, TARGET_STATUS_NEAR_CENTER)):
            r = build_target_resolve_response(
                target(ra, 0.0), profile_entry(), geometry(), frame(),
                wcs=wcs, validity=fresh())
            self.assertEqual(r['status'], expected_status)
        # Outside frame still returns a trusted offset and pixel, in_frame false.
        out = build_target_resolve_response(
            target(0.5, 0.0), profile_entry(), geometry(), frame(),
            wcs=wcs, validity=fresh())
        self.assertEqual(out['status'], TARGET_STATUS_OFFSET)
        self.assertTrue(out['position_valid'])
        self.assertFalse(out['in_frame'])
        self.assertIsNotNone(out['target_pixel'])
        self.assertAlmostEqual(out['offset_arcmin'], 30.0, places=3)
        # Target exactly on the upper x frame edge is outside (half-open).
        edge = build_target_resolve_response(
            target(-640.0 / 3600.0, 0.0), profile_entry(), geometry(), frame(),
            wcs=wcs, validity=fresh())
        self.assertAlmostEqual(edge['target_pixel']['x'], 1280.0, places=2)
        self.assertFalse(edge['in_frame'])

    def test_calibrated_optical_axis_not_camera_center(self):
        wcs = simple_wcs(100.0, 20.0, 2.0)
        t = target(100.0 + 12.0 / 3600.0, 20.0)  # 12 arcsec east of CRVAL
        center = build_target_resolve_response(
            t, profile_entry(point=(640.0, 480.0)), geometry(), frame(),
            wcs=wcs, validity=fresh())
        shifted = build_target_resolve_response(
            t, profile_entry(point=(700.0, 420.0)), geometry(), frame(),
            wcs=wcs, validity=fresh())
        expected_center = haversine_arcmin(
            100.0, 20.0, 100.0 + 12.0 / 3600.0, 20.0)
        self.assertAlmostEqual(center['offset_arcmin'], expected_center, places=3)
        self.assertNotAlmostEqual(shifted['offset_arcmin'],
                                  center['offset_arcmin'], places=3)
        # Independent expected value from calibrated axis pixel -> sky.
        # Axis x=700 -> 60 px west (CD1_1=-s): xi=-60*2/3600 deg -> ~-120 arcsec.
        # Use local inverse via target separation around CRVAL/axis geometry.
        a_dx, a_dy = 700.0 - 640.0, 420.0 - 480.0
        s_deg = 2.0 / 3600.0
        xi = -a_dx * s_deg
        eta = a_dy * s_deg
        rho = math.hypot(xi, eta)
        c = math.atan(math.radians(rho))
        dec0 = math.radians(20.0)
        axis_dec = math.degrees(math.asin(math.cos(c) * math.sin(dec0) +
                                          math.radians(eta) * math.sin(c) *
                                          math.cos(dec0) / math.radians(rho)))
        axis_ra = (100.0 + math.degrees(math.atan2(
            math.radians(xi) * math.sin(c),
            math.radians(rho) * math.cos(dec0) * math.cos(c) -
            math.radians(eta) * math.sin(dec0) * math.sin(c)))) % 360.0
        expected = haversine_arcmin(axis_ra, axis_dec, 100.0 + 12.0 / 3600.0, 20.0)
        self.assertAlmostEqual(shifted['offset_arcmin'], expected, places=3)
        self.assertEqual(shifted['axis_pixel'], {'x': 700.0, 'y': 420.0})

    def test_stale_failed_wcs_and_geometry_failures_never_fabricate_offsets(self):
        wcs = simple_wcs(50.0, 10.0)
        t = target(50.01, 10.0)
        for state in ('STALE', 'FAILED', 'SOLVING', 'NO_SOLUTION'):
            r = build_target_resolve_response(
                t, profile_entry(), geometry(), frame(), wcs=wcs,
                validity={'state': state, 'reason': 'age'})
            self.assertEqual(r['status'], TARGET_STATUS_SOLVE_REQUIRED, state)
            self.assertFalse(r['position_valid'])
            self.assertIsNone(r['offset_arcmin'])
            self.assertIsNone(r['offset_deg'])
            self.assertIsNone(r['target_pixel'])
            self.assertFalse(r['in_frame'])
            self.assertNotEqual(r['uncertainty_reason'], '')
        for validity in ({'state': 'UNKNOWN'}, None, {}):
            r = build_target_resolve_response(
                t, profile_entry(), geometry(), frame(), wcs=wcs,
                validity=validity)
            self.assertEqual(r['status'], TARGET_STATUS_POSITION_UNCERTAIN)
            self.assertFalse(r['position_valid'])
            self.assertIsNone(r['offset_arcmin'])
            self.assertIsNone(r['target_pixel'])
        # FRESH but missing/degenerate WCS or provider reason.
        for wcs_value, reason in ((None, None), (None, 'provider_cannot_map'),
                                  ({'CD1_1': 0.0, 'CD1_2': 0.0,
                                    'CD2_1': 0.0, 'CD2_2': 0.0,
                                    'CRPIX1': 1, 'CRPIX2': 1,
                                    'CRVAL1': 0, 'CRVAL2': 0}, None)):
            r = build_target_resolve_response(
                t, profile_entry(), geometry(), frame(), wcs=wcs_value,
                validity=fresh(), wcs_reason=reason)
            self.assertEqual(r['status'], TARGET_STATUS_POSITION_UNCERTAIN)
            self.assertFalse(r['position_valid'])
            self.assertIsNone(r['offset_arcmin'])
            if reason:
                self.assertEqual(r['uncertainty_reason'], reason)
        # Missing geometry / camera frame mismatch / frame not geometry dims.
        r = build_target_resolve_response(
            t, profile_entry(), None, None, wcs=wcs, validity=fresh())
        self.assertEqual(r['status'], TARGET_STATUS_POSITION_UNCERTAIN)
        self.assertEqual(r['uncertainty_reason'], 'camera_unavailable')
        r = build_target_resolve_response(
            t, profile_entry(), geometry(), frame(640, 480), wcs=wcs,
            validity=fresh())
        self.assertEqual(r['status'], TARGET_STATUS_POSITION_UNCERTAIN)
        self.assertIsNone(r['offset_arcmin'])
        # Target projection singularity -> uncertain, no fabricated pixel.
        r = build_target_resolve_response(
            target(0.0, 90.0), profile_entry(), geometry(), frame(),
            wcs=simple_wcs(0.0, 0.0), validity=fresh())
        self.assertEqual(r['status'], TARGET_STATUS_POSITION_UNCERTAIN)
        self.assertEqual(r['uncertainty_reason'], 'target_projection_failed')
        self.assertIsNone(r['target_pixel'])
        self.assertIsNone(r['offset_arcmin'])

    def test_uncalibrated_profiles_have_pixel_but_no_offset_or_ring_basis(self):
        wcs = simple_wcs(30.0, 5.0)
        t = target(30.02, 5.0)
        for state, expected_reason in (
                ('uncalibrated', 'not_calibrated'),
                ('recalibration_required', 'recalibration_required'),
                ('unavailable', 'unavailable')):
            r = build_target_resolve_response(
                t, profile_entry(state=state), geometry(), frame(), wcs=wcs,
                validity=fresh(), wcs_reason=None)
            self.assertEqual(r['status'], TARGET_STATUS_UNCALIBRATED)
            self.assertTrue(r['position_valid'])
            self.assertIsNone(r['offset_arcmin'])
            self.assertIsNone(r['offset_deg'])
            self.assertIsNone(r['axis_pixel'])
            self.assertIsNotNone(r['target_pixel'])
            self.assertEqual(r['uncertainty_reason'], expected_reason)
            tx, ty = tan_world_to_pixel(wcs, 30.02, 5.0)
            self.assertAlmostEqual(r['target_pixel']['x'], tx, places=2)
            self.assertAlmostEqual(r['target_pixel']['y'], ty, places=2)
        # Calibrated state without a usable point is never given a fake axis.
        bad = profile_entry(state='calibrated', point=None)
        r = build_target_resolve_response(
            t, bad, geometry(), frame(), wcs=wcs, validity=fresh())
        self.assertNotEqual(r['status'], TARGET_STATUS_OFFSET)
        self.assertIsNone(r['offset_arcmin'])
        self.assertIsNone(r['axis_pixel'])

    def test_target_metadata_and_epoch_validation(self):
        wcs = simple_wcs()
        # Missing coords, out-of-range dec, wrong epoch -> not resolvable.
        for bad_target in ({'id': 'X'}, target(1.0, 91.0),
                           target(1.0, 0.0, epoch='B1950'),
                           {'id': '', 'ra_deg': 1.0, 'dec_deg': 0.0}):
            with self.assertRaises(BridgeError) as caught:
                build_target_resolve_response(
                    bad_target, profile_entry(), geometry(), frame(),
                    wcs=wcs, validity=fresh())
            self.assertEqual(caught.exception.code, 'target_not_found')
        # Missing magnitude stays None (JSON null), never a fake value.
        r = build_target_resolve_response(
            {'id': 'X', 'ra_deg': 0.0, 'dec_deg': 0.0, 'epoch': 'J2000'},
            profile_entry(), geometry(), frame(), wcs=wcs, validity=fresh())
        self.assertIsNone(r['magnitude'])
        self.assertEqual(r['target_name'], 'X')
        self.assertEqual(r['object_type'], '')
        # Non-finite input values are rejected, not serialized as NaN.
        with self.assertRaises(BridgeError):
            build_target_resolve_response(
                target(float('nan'), 0.0), profile_entry(), geometry(),
                frame(), wcs=wcs, validity=fresh())


class TargetResolveAdapterTests(unittest.TestCase):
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
        self.geom = make_geometry(
            'Test Cameras::Test Camera 1', 1280, 960,
            {'x': 0, 'y': 0, 'width': 1280, 'height': 960,
             'full_width': 1280, 'full_height': 960,
             'capture_area': '1280x960'}, 1)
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
        store.save_calibration('dob16', {'x': 700.0, 'y': 420.0}, self.geom)
        self.store = store

    def tearDown(self):
        self.directory.cleanup()

    def make_stub(self, holder):
        adapter = object.__new__(self.module.SharpCapControlAdapter)
        adapter.optics_store = self.store
        adapter.invoke = lambda fn: fn()
        adapter._sync_solution_from_identify = lambda: None
        adapter._refresh_solution_geometry = lambda: None
        adapter._optics_fov_inputs_native = lambda: holder[0]
        return adapter

    def inputs(self, wcs=None, validity='FRESH', geometry=None, frame=None,
               wcs_reason=None):
        return {
            'geometry': self.geom if geometry is None else geometry,
            'frame': {'width': 1280, 'height': 960} if frame is None else frame,
            'wcs': wcs,
            'validity': ({'state': validity, 'solution_id': 'sol-1'}
                         if isinstance(validity, str) else validity),
            'wcs_reason': wcs_reason,
        }

    def test_adapter_resolves_alias_with_read_only_offset(self):
        wcs = simple_wcs(0.0, 0.0, 2.0)
        holder = [self.inputs(wcs=wcs)]
        adapter = self.make_stub(holder)
        m82 = catalog.resolve_target('M82')
        r = adapter.sky_target_resolve({'target_id': 'Cigar Galaxy'})
        self.assertEqual(r['target_id'], 'M82')
        self.assertEqual(r['target_name'], m82['name'])
        self.assertEqual(r['solution_id'], 'sol-1')
        self.assertEqual(r['profile_id'], 'dob16')
        self.assertEqual(r['calibration_status'], 'calibrated')
        self.assertEqual(r['geometry_key'], self.geom['geometry_key'])
        self.assertEqual(r['axis_pixel'], {'x': 700.0, 'y': 420.0})
        self.assertTrue(r['position_valid'])
        self.assertIn(r['status'], (TARGET_STATUS_OFFSET,
                                    TARGET_STATUS_NEAR_CENTER))
        self.assertIsNotNone(r['offset_arcmin'])
        self.assertIsNotNone(r['target_pixel'])
        # Same as direct pure build for the same inputs.
        expected = build_target_resolve_response(
            m82, self.store.describe(self.geom)['profiles'][0],
            self.geom, {'width': 1280, 'height': 960}, wcs=wcs,
            validity={'state': 'FRESH', 'solution_id': 'sol-1'})
        self.assertEqual(r, expected)

    def test_adapter_stale_uncalibrated_missing_provider_and_bad_params(self):
        holder = [self.inputs(wcs=None, validity='STALE',
                              wcs_reason='solution_stale')]
        adapter = self.make_stub(holder)
        stale = adapter.sky_target_resolve({'target_id': 'M82'})
        self.assertEqual(stale['status'], TARGET_STATUS_SOLVE_REQUIRED)
        self.assertFalse(stale['position_valid'])
        self.assertIsNone(stale['offset_arcmin'])
        self.assertIsNone(stale['target_pixel'])
        self.assertEqual(stale['target_id'], 'M82')  # identity preserved

        holder[0] = self.inputs(wcs=simple_wcs(0.0, 0.0, 2.0),
                                validity={'state': 'FRESH',
                                          'solution_id': 'sol-1'})
        self.store.reset_calibration('dob16')
        uncal = adapter.sky_target_resolve({'target_id': 'M82'})
        self.assertEqual(uncal['status'], TARGET_STATUS_UNCALIBRATED)
        self.assertTrue(uncal['position_valid'])
        self.assertIsNone(uncal['offset_arcmin'])
        self.assertIsNone(uncal['axis_pixel'])
        self.assertIsNotNone(uncal['target_pixel'])

        self.store.save_calibration('dob16', {'x': 700.0, 'y': 420.0}, self.geom)
        holder[0] = self.inputs(wcs=None, validity='FRESH',
                                wcs_reason='provider_cannot_map')
        missing = adapter.sky_target_resolve({'target_id': 'M82'})
        self.assertEqual(missing['status'], TARGET_STATUS_POSITION_UNCERTAIN)
        self.assertEqual(missing['uncertainty_reason'], 'provider_cannot_map')
        self.assertIsNone(missing['offset_arcmin'])

        for bad in ({}, {'target_id': ''}, {'target_id': 'M82', 'x': 1},
                    {'target_id': 82}, [], 'M82'):
            with self.assertRaises(BridgeError) as caught:
                adapter.sky_target_resolve(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        with self.assertRaises(BridgeError) as caught:
            adapter.sky_target_resolve({'target_id': 'No Such Target 999'})
        self.assertEqual(caught.exception.code, 'target_not_found')

    def test_adapter_is_allowlisted_registered_and_never_commands_devices(self):
        self.assertIn('sky.target.resolve', CONTROL_ADAPTER_COMMANDS)
        self.assertIn('sky.target.resolve', CONTROL_ALLOWED_COMMANDS)
        self.assertIn('sky.target.resolve', DEVICE_ALLOWED_COMMANDS)
        self.assertEqual(self.module.ADAPTER_BUILD, 'touchui-adapter-20261225d')
        source = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(
            encoding='utf-8')
        self.assertIn("'sky.target.resolve': self.sky_target_resolve", source)
        method = source[source.index('def sky_target_resolve'):
                        source.index('def _sky_frame_native')]
        code = method.split('"""', 2)[2] if method.count('"""') >= 2 else method
        for forbidden in ('mount.goto', 'mount.jog', 'mount.tracking',
                          'mount.sync', 'mount.unpark', 'camera.set',
                          'camera.capture', 'focuser.move', 'TargetName',
                          'annotation.identify.start',
                          'jsonschema', 'socket', 'urllib'):
            self.assertNotIn(forbidden, code)
        self.assertIn('resolve_target(target_id)', method)
        self.assertIn('_optics_fov_inputs_native', method)
        self.assertIn('build_target_resolve_response', method)
        # Pure module remains standard-library and contains no device calls.
        lock_source = (ROOT / 'bridge' / 'target_lock.py').read_text(encoding='utf-8')
        for forbidden in ('mount.', 'camera.set', 'camera.capture', 'goto',
                          'tracking.set', 'sync', 'focuser', 'unpark',
                          'requests', 'urllib', 'socket', 'TargetName'):
            self.assertNotIn(forbidden, lock_source)


if __name__ == '__main__':
    unittest.main()
