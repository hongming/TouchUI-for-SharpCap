"""Phase 07R angular reticle host scale math, cache, wire response and adapter.

Pure standard-library tests; no SharpCap, camera, mount or hardware needed.
"""
import copy
import json
import math
import os
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
from pathlib import Path

from bridge import eyepiece_fov
from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.core import BridgeError
from bridge.eyepiece_fov import (
    ANGULAR_RETICLE_DIAMETERS_DEG, ANGULAR_SCALE_STATES, AngularScaleCache,
    SCALE_CACHED, SCALE_ESTIMATED, SCALE_SOLVED, SCALE_UNKNOWN,
    angular_scale_cache_key, build_angular_scale_response,
    scale_profile_fingerprint, wcs_pixel_scale_arcsec)
from bridge.optics_profiles import (SCHEMA_VERSION, OpticsProfileStore,
                                    make_geometry as store_make_geometry)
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


def make_wcs(scale_arcsec=6.0, angle_deg=17.0, anisotropy=1.0):
    s = float(scale_arcsec) / 3600.0
    th = math.radians(angle_deg)
    c, sn = math.cos(th), math.sin(th)
    bx, by = -s * anisotropy, s
    return {
        'CD1_1': c * bx, 'CD1_2': -sn * by,
        'CD2_1': sn * bx, 'CD2_2': c * by,
        'CRPIX1': 640.0, 'CRPIX2': 480.0,
        'CRVAL1': 120.0, 'CRVAL2': 30.0,
        'NAXIS1': 1280, 'NAXIS2': 960,
    }


def make_geometry_full(width=1280, height=960,
                       camera='Test Cameras::Test Camera 1',
                       binning=1, roi=None):
    roi = roi or {'x': 0, 'y': 0, 'width': width, 'height': height}
    return store_make_geometry(
        camera, width, height,
        dict(roi, full_width=roi['width'], full_height=roi['height'],
             capture_area='%dx%d' % (roi['width'], roi['height'])),
        binning)


def make_geometry(width=1280, height=960,
                  camera='Test Cameras::Test Camera 1',
                  binning=1, roi=None):
    return make_geometry_full(width, height, camera=camera, binning=binning,
                              roi=roi)


def make_entry(optics=None, state='calibrated', profile_id='dob16'):
    optics = optics if optics is not None else make_optics()
    return {
        'id': profile_id, 'name': 'Dob 16', 'state': state, 'reason': '',
        'message': '', 'optics': copy.deepcopy(optics),
        'active_point': {'x': 720.0, 'y': 500.0} if state == 'calibrated' else None,
    }


class AngularReticleHostTests(unittest.TestCase):
    def test_named_diameters_are_authoritative_true_sky_degrees(self):
        self.assertEqual(ANGULAR_RETICLE_DIAMETERS_DEG,
                         (0.25, 0.5, 1.0, 2.0, 4.0))
        self.assertEqual(ANGULAR_SCALE_STATES,
                         (SCALE_SOLVED, SCALE_CACHED, SCALE_ESTIMATED,
                          SCALE_UNKNOWN))
        # Spec formula check: r_px = d * 3600 / (2 * s).
        for diameter, expected in ((0.25, 45), (0.5, 90), (1.0, 180),
                                   (2.0, 360), (4.0, 720)):
            self.assertAlmostEqual(diameter * 3600.0 / (2.0 * 10.0), expected)

    def test_fresh_wcs_is_solved_scale_for_nonuniform_cd(self):
        wcs = make_wcs(scale_arcsec=6.0, angle_deg=23.0, anisotropy=1.04)
        scale = wcs_pixel_scale_arcsec(wcs)
        # Geometric mean sqrt(|det CD|) is the scalar ring scale.
        det = abs(wcs['CD1_1'] * wcs['CD2_2'] - wcs['CD1_2'] * wcs['CD2_1'])
        self.assertAlmostEqual(scale, math.sqrt(det) * 3600.0, places=6)
        response = build_angular_scale_response(
            make_entry(), make_geometry(), {'width': 1280, 'height': 960},
            wcs=wcs, validity={'state': 'FRESH'}, wcs_reason=None)
        self.assertEqual(response['state'], SCALE_SOLVED)
        self.assertTrue(response['available'])
        self.assertEqual(response['source'], 'wcs')
        self.assertFalse(response['estimated'])
        self.assertFalse(response['cached'])
        self.assertTrue(response['position_valid'])
        self.assertAlmostEqual(response['pixel_scale_arcsec_per_px'], scale,
                               places=5)
        self.assertEqual(response['reason'], '')

    def test_profile_fingerprint_ignores_eyepieces_and_tracks_optics(self):
        a = make_optics()
        b = make_optics()
        b['eyepieces'] = []
        b['active_eyepiece_id'] = None
        b['quick_eyepiece_ids'] = []
        self.assertEqual(scale_profile_fingerprint(a),
                         scale_profile_fingerprint(b))
        for field, value in (('effective_focal_length_mm', 1200.0),
                             ('focal_length_multiplier', 0.63),
                             ('telescope_aperture_mm', 80.0),
                             ('pixel_scale_arcsec_per_px', 3.76)):
            changed = make_optics(**{field: value})
            self.assertNotEqual(scale_profile_fingerprint(a),
                                scale_profile_fingerprint(changed), field)

    def test_cache_key_changes_only_for_scale_geometry_profile_binding(self):
        entry = make_entry()
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        key = angular_scale_cache_key(entry, geom, frame)
        self.assertTrue(key)
        # Camera switch, binning, ROI, resolution and profile change.
        for changed_geom in (
                make_geometry(camera='Other Cam'),
                make_geometry(binning=2),
                make_geometry(roi={'x': 10, 'y': 0, 'width': 1280, 'height': 960}),
                make_geometry(width=640, height=480)):
            self.assertNotEqual(
                key, angular_scale_cache_key(entry, changed_geom, frame))
        other_entry = make_entry(profile_id='other')
        self.assertNotEqual(key, angular_scale_cache_key(other_entry, geom, frame))
        edited = make_entry(optics=make_optics(effective_focal_length_mm=1000.0))
        self.assertNotEqual(key, angular_scale_cache_key(edited, geom, frame))
        # Frame/geometry mismatch or missing geometry cannot bind a cache.
        self.assertEqual('', angular_scale_cache_key(
            entry, geom, {'width': 640, 'height': 480}))
        self.assertEqual(angular_scale_cache_key(entry, None, frame), '')

    def test_cache_observe_invalidates_on_binding_change_and_overwrites(self):
        cache = AngularScaleCache()
        self.assertIsNone(cache.get('k1'))
        self.assertFalse(cache.remember('', 6.0))
        self.assertFalse(cache.remember('k1', 0.0))
        self.assertFalse(cache.remember('k1', float('nan')))
        self.assertTrue(cache.remember('k1', 6.0))
        self.assertEqual(cache.get('k1')['pixel_scale_arcsec_per_px'], 6.0)
        self.assertIsNone(cache.get('k2'))
        # Transient unavailable input (empty key) keeps the cache for an
        # identical reconnect, but never exposes it for another binding.
        cache.observe('')
        self.assertIsNotNone(cache.get('k1'))
        # New binding clears the old entry.
        cache.observe('k2')
        self.assertIsNone(cache.get('k1'))
        self.assertIsNone(cache.get('k2'))
        cache.remember('k2', 2.6)
        # A fresh solve overwrites the remembered scale.
        cache.remember('k2', 2.5)
        self.assertEqual(cache.get('k2')['pixel_scale_arcsec_per_px'], 2.5)
        cache.clear()
        self.assertIsNone(cache.get('k2'))

    def test_cache_is_thread_safe_under_concurrent_reads_and_writes(self):
        cache = AngularScaleCache()
        cache.remember('k', 3.0)
        errors = []

        def worker(idx):
            try:
                for i in range(200):
                    if (i + idx) % 7 == 0:
                        cache.observe('k' if idx % 2 == 0 else 'k')
                        cache.remember('k' if idx % 2 == 0 else 'k', 3.0)
                    cache.get('k')
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_unknown_scale_reasons_never_fabricate_rings(self):
        entry = make_entry()
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        # No WCS, no configured scale, no cached scale, no solution.
        r = build_angular_scale_response(
            entry, geom, frame, wcs=None, validity=None, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertFalse(r['available'])
        self.assertIsNone(r['pixel_scale_arcsec_per_px'])
        self.assertEqual(r['source'], 'none')
        self.assertEqual(r['reason'], 'no_solution')
        # Invalid camera/frame geometry.
        r = build_angular_scale_response(
            entry, None, None, wcs=make_wcs(), validity={'state': 'FRESH'})
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertEqual(r['reason'], 'camera_unavailable')
        # Geometry mismatch between frame and current camera.
        r = build_angular_scale_response(
            entry, geom, {'width': 640, 'height': 480}, wcs=make_wcs(),
            validity={'state': 'FRESH'}, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        # Fresh WCS rejected by reason or invalid CD matrix.
        r = build_angular_scale_response(
            entry, geom, frame, wcs=make_wcs(),
            validity={'state': 'FRESH'}, wcs_reason='provider_cannot_map')
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertEqual(r['reason'], 'provider_cannot_map')
        bad_wcs = dict(make_wcs(), CD1_1=0.0, CD1_2=0.0,
                       CD2_1=0.0, CD2_2=0.0)
        r = build_angular_scale_response(
            entry, geom, frame, wcs=bad_wcs,
            validity={'state': 'FRESH'}, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertEqual(r['reason'], 'wcs_unavailable')

    def test_estimated_scale_is_explicit_and_not_used_when_recalibration_due(self):
        entry = make_entry(optics=make_optics(pixel_scale_arcsec_per_px=3.76))
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        r = build_angular_scale_response(
            entry, geom, frame, wcs=None,
            validity={'state': 'STALE', 'reason': 'age'},
            wcs_reason='solution_stale')
        self.assertEqual(r['state'], SCALE_ESTIMATED)
        self.assertTrue(r['available'])
        self.assertTrue(r['estimated'])
        self.assertEqual(r['source'], 'pixel_scale_estimate')
        self.assertAlmostEqual(r['pixel_scale_arcsec_per_px'], 3.76)
        self.assertFalse(r['position_valid'])
        # Recalibration-required/unavailable geometry may not borrow the
        # estimate; recalibration reports the explicit reason.
        bad = make_entry(optics=make_optics(pixel_scale_arcsec_per_px=3.76),
                         state='recalibration_required')
        r = build_angular_scale_response(
            bad, geom, frame, wcs=None, validity=None, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertFalse(r['available'])
        self.assertEqual(r['reason'], 'recalibration_required')
        bad = make_entry(optics=make_optics(pixel_scale_arcsec_per_px=3.76),
                         state='unavailable')
        r = build_angular_scale_response(
            bad, geom, frame, wcs=None, validity=None, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_UNKNOWN)
        self.assertFalse(r['available'])
        self.assertNotEqual(r['source'], 'pixel_scale_estimate')
        # Invalid configured scale is ignored (SCALE_UNKNOWN).
        bad = make_entry(optics=make_optics(pixel_scale_arcsec_per_px=-1.0))
        r = build_angular_scale_response(bad, geom, frame)
        self.assertEqual(r['state'], SCALE_UNKNOWN)

    def test_no_eyepiece_configuration_required_for_scale(self):
        optics = make_optics(eyepieces=[], active_eyepiece_id=None,
                             quick_eyepiece_ids=[])
        entry = make_entry(optics=optics)
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        r = build_angular_scale_response(
            entry, geom, frame, wcs=make_wcs(scale_arcsec=5.0),
            validity={'state': 'FRESH'}, wcs_reason=None)
        self.assertEqual(r['state'], SCALE_SOLVED)
        self.assertAlmostEqual(r['pixel_scale_arcsec_per_px'], 5.0, places=4)

    def test_stale_position_keeps_cached_scale_but_never_sky_positions(self):
        entry = make_entry()
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        key = angular_scale_cache_key(entry, geom, frame)
        cache = AngularScaleCache()
        fresh = build_angular_scale_response(
            entry, geom, frame, wcs=make_wcs(scale_arcsec=6.0),
            validity={'state': 'FRESH'}, wcs_reason=None, cached=cache.get(key))
        cache.remember(key, fresh['pixel_scale_arcsec_per_px'])
        stale = build_angular_scale_response(
            entry, geom, frame, wcs=None,
            validity={'state': 'STALE', 'reason': 'age'},
            wcs_reason='solution_stale', cached=cache.get(key))
        self.assertEqual(stale['state'], SCALE_CACHED)
        self.assertTrue(stale['available'])
        self.assertTrue(stale['cached'])
        self.assertEqual(stale['source'], 'cached_wcs')
        self.assertFalse(stale['position_valid'])
        self.assertAlmostEqual(stale['pixel_scale_arcsec_per_px'], 6.0,
                               places=5)
        # Never returns coordinates, overlay targets, N/E vectors or WCS.
        for forbidden in ('wcs', 'targets', 'north', 'east', 'center',
                          'ra', 'dec', 'alt', 'az'):
            self.assertNotIn(forbidden, stale)
        # A later fresh solve overrides the cached scale.
        newer = build_angular_scale_response(
            entry, geom, frame, wcs=make_wcs(scale_arcsec=6.4),
            validity={'state': 'FRESH'}, wcs_reason=None, cached=cache.get(key))
        self.assertEqual(newer['state'], SCALE_SOLVED)
        self.assertAlmostEqual(newer['pixel_scale_arcsec_per_px'], 6.4,
                               places=5)
        cache.remember(key, newer['pixel_scale_arcsec_per_px'])
        self.assertAlmostEqual(cache.get(key)['pixel_scale_arcsec_per_px'],
                               6.4, places=5)

    def test_camera_binning_roi_profile_changes_invalidate_cached_scale(self):
        entry = make_entry()
        geom = make_geometry()
        frame = {'width': 1280, 'height': 960}
        variants = [
            ('camera', make_geometry(camera='Other Cam'), entry, frame),
            ('binning', make_geometry(binning=2), entry, frame),
            ('roi', make_geometry(roi={'x': 8, 'y': 0, 'width': 1280,
                                      'height': 960}), entry, frame),
            ('resolution', make_geometry(width=640, height=480),
             entry, {'width': 640, 'height': 480}),
            ('profile', geom, make_entry(profile_id='other'), frame),
            ('optics', geom,
             make_entry(optics=make_optics(effective_focal_length_mm=1000.0)),
             frame),
        ]
        for label, g, e, f in variants:
            cache = AngularScaleCache()
            k1 = angular_scale_cache_key(entry, geom, frame)
            cache.remember(k1, 6.0)
            k2 = angular_scale_cache_key(e, g, f)
            self.assertNotEqual(k1, k2, label)
            cache.observe(k2)
            self.assertIsNone(cache.get(k2), label)
            r = build_angular_scale_response(
                e, g, f, wcs=None, validity={'state': 'STALE'},
                wcs_reason='solution_stale', cached=cache.get(k2))
            self.assertEqual(r['state'], SCALE_UNKNOWN, label)


class AngularReticleAdapterTests(unittest.TestCase):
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

    def make_stub(self, inputs_holder):
        adapter = object.__new__(self.module.SharpCapControlAdapter)
        adapter.optics_store = self.store
        adapter.angular_scale_cache = self.module.AngularScaleCache()
        adapter.invoke = lambda fn: fn()
        adapter._current_optics_geometry = lambda: self.geom
        adapter._sync_solution_from_identify = lambda: None
        adapter._refresh_solution_geometry = lambda: None
        adapter._optics_fov_inputs_native = lambda: inputs_holder[0]
        return adapter

    def _inputs(self, wcs=None, validity='FRESH', wcs_reason=None,
               geometry='default', frame='default'):
        return {
            'geometry': self.geom if geometry == 'default' else geometry,
            'frame': ({'width': 1280, 'height': 960}
                      if frame == 'default' else frame),
            'wcs': wcs,
            'validity': ({'state': validity} if isinstance(validity, str)
                         else validity),
            'wcs_reason': wcs_reason,
        }

    def test_adapter_solves_caches_overrides_and_clears_on_binding_change(self):
        holder = [self._inputs(wcs=make_wcs(scale_arcsec=6.0))]
        adapter = self.make_stub(holder)
        solved = adapter.optics_angular_scale({})
        self.assertEqual(solved['state'], SCALE_SOLVED)
        self.assertEqual(solved['profile_id'], 'dob16')
        self.assertEqual(solved['source'], 'wcs')
        self.assertAlmostEqual(solved['pixel_scale_arcsec_per_px'], 6.0,
                               places=4)
        # Solve expires/mount moves: cached verified scale still drives rings.
        holder[0] = self._inputs(wcs=None, validity='STALE',
                                 wcs_reason='solution_stale')
        cached = adapter.optics_angular_scale({})
        self.assertEqual(cached['state'], SCALE_CACHED)
        self.assertTrue(cached['cached'])
        self.assertFalse(cached['position_valid'])
        self.assertAlmostEqual(cached['pixel_scale_arcsec_per_px'], 6.0,
                               places=4)
        # USB/camera transient unavailability keeps no fake state; same
        # geometry reconnect recovers the cached scale.
        holder[0] = self._inputs(wcs=None, validity={'state': 'NO_SOLUTION'},
                                 geometry=None, frame=None)
        gone = adapter.optics_angular_scale({})
        self.assertEqual(gone['state'], SCALE_UNKNOWN)
        self.assertEqual(gone['reason'], 'camera_unavailable')
        holder[0] = self._inputs(wcs=None, validity='STALE',
                                 wcs_reason='solution_stale')
        recovered = adapter.optics_angular_scale({})
        self.assertEqual(recovered['state'], SCALE_CACHED)
        # A fresh solve with new scale overrides the cached value.
        holder[0] = self._inputs(wcs=make_wcs(scale_arcsec=6.5))
        refreshed = adapter.optics_angular_scale({})
        self.assertEqual(refreshed['state'], SCALE_SOLVED)
        self.assertAlmostEqual(refreshed['pixel_scale_arcsec_per_px'], 6.5,
                               places=4)
        holder[0] = self._inputs(wcs=None, validity='STALE',
                                 wcs_reason='solution_stale')
        holder[0]['geometry'] = make_geometry(camera='Switched Cam')
        adapter._current_optics_geometry = lambda: holder[0]['geometry']
        switched = adapter.optics_angular_scale({})
        self.assertEqual(switched['state'], SCALE_UNKNOWN)
        # Camera returns to original geometry: the old cache was invalidated.
        holder[0]['geometry'] = self.geom
        adapter._current_optics_geometry = lambda: self.geom
        back = adapter.optics_angular_scale({})
        self.assertEqual(back['state'], SCALE_UNKNOWN)

    def test_adapter_binning_roi_resolution_and_profile_change_invalidate(self):
        holder = [self._inputs(wcs=make_wcs(scale_arcsec=6.0))]
        adapter = self.make_stub(holder)
        self.assertEqual(adapter.optics_angular_scale({})['state'], SCALE_SOLVED)
        for changed_geom, frame in (
                (make_geometry(binning=2), {'width': 1280, 'height': 960}),
                (make_geometry(roi={'x': 4, 'y': 0, 'width': 1280,
                                    'height': 960}),
                 {'width': 1280, 'height': 960}),
                (make_geometry(width=640, height=480),
                 {'width': 640, 'height': 480})):
            holder[0] = self._inputs(wcs=None, validity='STALE',
                                     wcs_reason='solution_stale',
                                     geometry=changed_geom, frame=frame)
            adapter._current_optics_geometry = lambda g=changed_geom: g
            stale = adapter.optics_angular_scale({})
            self.assertEqual(stale['state'], SCALE_UNKNOWN)
        # Re-solve under new geometry caches for that geometry only.
        holder[0] = self._inputs(wcs=make_wcs(scale_arcsec=12.0),
                                 geometry=changed_geom, frame=frame)
        self.assertEqual(adapter.optics_angular_scale({})['state'],
                         SCALE_SOLVED)
        holder[0] = self._inputs(wcs=None, validity='STALE',
                                 wcs_reason='solution_stale',
                                 geometry=changed_geom, frame=frame)
        self.assertEqual(adapter.optics_angular_scale({})['state'],
                         SCALE_CACHED)
        # Profile switch invalidates the cached scale. Add a second profile
        # and make it active.
        doc_path = self.path
        with open(doc_path, encoding='utf-8') as stream:
            doc = json.load(stream)
        doc['profiles'].append({
            'id': 'second', 'name': 'Second', 'calibration': None,
            'optics': make_optics(effective_focal_length_mm=700.0),
        })
        with open(doc_path, 'w', encoding='utf-8') as stream:
            json.dump(doc, stream)
        self.store.select('second')
        holder[0] = self._inputs(wcs=None, validity='STALE',
                                 wcs_reason='solution_stale',
                                 geometry=changed_geom, frame=frame)
        self.assertEqual(adapter.optics_angular_scale({})['state'],
                         SCALE_UNKNOWN)

    def test_adapter_estimated_and_unknown_paths(self):
        holder = [self._inputs(wcs=None, validity={'state': 'NO_SOLUTION'})]
        adapter = self.make_stub(holder)
        unknown = adapter.optics_angular_scale({})
        self.assertEqual(unknown['state'], SCALE_UNKNOWN)
        self.assertFalse(unknown['available'])
        # Configure an explicit pixel-scale estimate; it is marked estimated.
        with open(self.path, encoding='utf-8') as stream:
            doc = json.load(stream)
        doc['profiles'][0]['optics']['pixel_scale_arcsec_per_px'] = 3.76
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(doc, stream)
        estimate = adapter.optics_angular_scale({})
        self.assertEqual(estimate['state'], SCALE_ESTIMATED)
        self.assertTrue(estimate['estimated'])
        self.assertEqual(estimate['source'], 'pixel_scale_estimate')
        self.assertAlmostEqual(estimate['pixel_scale_arcsec_per_px'], 3.76)
        # Fresh WCS always wins over the estimate.
        holder[0] = self._inputs(wcs=make_wcs(scale_arcsec=6.0))
        self.assertEqual(adapter.optics_angular_scale({})['state'],
                         SCALE_SOLVED)

    def test_adapter_rejects_parameters_and_has_no_eyepiece_calls(self):
        holder = [self._inputs(wcs=make_wcs())]
        adapter = self.make_stub(holder)
        for bad in ({'x': 1}, {'command': 'mount.goto'}, [], 'x'):
            with self.assertRaises(BridgeError) as caught:
                adapter.optics_angular_scale(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        self.assertEqual(adapter.optics_angular_scale(None)['state'],
                         SCALE_SOLVED)
        source = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(
            encoding='utf-8')
        method = source[source.index('def optics_angular_scale'):
                       source.index('def sharpcap_annotation_start')]
        self.assertNotIn('optics_eyepiece_select', method)
        self.assertNotIn('optics.fov', method)
        self.assertNotIn('eyepiece_id', method)
        for forbidden in ('camera.set', 'mount.goto', 'mount.jog',
                          'mount.tracking', 'mount.sync', 'mount.unpark',
                          'camera.capture', 'focuser.move'):
            self.assertNotIn(forbidden, method)

    def test_allowlists_and_adapter_registration(self):
        for command in ('optics.angular_scale', 'optics.profiles', 'optics.fov'):
            self.assertIn(command, CONTROL_ALLOWED_COMMANDS)
            self.assertIn(command, CONTROL_ADAPTER_COMMANDS)
            self.assertIn(command, DEVICE_ALLOWED_COMMANDS)
        self.assertEqual(self.module.ADAPTER_BUILD, 'touchui-adapter-20261225d')
        source = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(
            encoding='utf-8')
        self.assertIn("'optics.angular_scale': self.optics_angular_scale",
                      source)
        self.assertIn('self.angular_scale_cache = AngularScaleCache()', source)


if __name__ == '__main__':
    unittest.main()
