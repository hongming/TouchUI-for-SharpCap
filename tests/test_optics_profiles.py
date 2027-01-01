"""Phase 06 optical equipment profiles and calibration storage tests."""
import copy
import hashlib
import json
import math
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.optics_profiles import (CALIBRATION_IDENTITY_VERSION,
                                    COORDINATE_SYSTEM, COORDINATE_VERSION,
                                    GEOMETRY_VERSION,
                                    IDENTITY_CONFIRMATION_NAME_ONLY,
                                    IDENTITY_CONFIRMATION_STABLE,
                                    IDENTITY_SOURCE_NAME_ONLY,
                                    IDENTITY_SOURCE_STABLE, OpticsProfileError,
                                    OpticsProfileStore,
                                    geometry_from_frame,
                                    installation_configuration_fingerprint,
                                    resolve_calibration)


def make_snapshot(**kw):
    snapshot = {
        'connected': True,
        'camera': 'Test Cameras::Test Camera 1 (Deep Sky)',
        'capture_area': {'ok': True, 'available': True, 'value': '1280x960',
                         'full_width': 1280, 'full_height': 960},
        'controls': {'Binning': {'value': 1, 'min': 1, 'max': 2, 'available': True}},
    }
    snapshot.update(kw)
    return snapshot


def make_frame(**kw):
    frame = {
        'camera': 'Test Cameras::Test Camera 1 (Deep Sky)',
        'width': 1280, 'height': 960, 'binning': 1,
        'crop': [0, 0, 1280, 960],
    }
    frame.update(kw)
    return frame


class GeometryTests(unittest.TestCase):
    def test_geometry_identity_and_sensitivity(self):
        base = geometry_from_frame(make_snapshot(), make_frame())
        self.assertIsNotNone(base)
        self.assertEqual(base['coordinate_system'], COORDINATE_SYSTEM)
        self.assertEqual(base['coordinate_version'], COORDINATE_VERSION)
        self.assertEqual(base['camera_identity'], 'Test Cameras::Test Camera 1 (Deep Sky)')
        self.assertEqual((base['image_width'], base['image_height']), (1280, 960))
        self.assertEqual(base['binning'], 1)
        self.assertEqual(base['roi']['x'], 0)
        self.assertEqual(base['roi']['capture_area'], '1280x960')
        self.assertTrue(base['geometry_key'].startswith('optgeom-v2-'))

        changes = [
            geometry_from_frame(make_snapshot(), make_frame(camera='Other Cam')),
            geometry_from_frame(make_snapshot(), make_frame(crop=[10, 20, 640, 480])),
            geometry_from_frame(make_snapshot(), make_frame(binning=2)),
            geometry_from_frame(make_snapshot(), make_frame(width=640, height=480)),
            geometry_from_frame(make_snapshot(capture_area={'value': '640x480',
                                                           'full_width': 640,
                                                           'full_height': 480}),
                                make_frame()),
        ]
        keys = set([base['geometry_key']])
        for changed in changes:
            self.assertIsNotNone(changed)
            self.assertNotIn(changed['geometry_key'], keys)
            keys.add(changed['geometry_key'])

    def test_missing_camera_or_binning_geometry_is_unavailable(self):
        # A present Binning control without a readable value is unknown and
        # must not be guessed.
        self.assertIsNone(geometry_from_frame(make_snapshot(controls={'Binning': {}}),
                                              make_frame(binning=None)))
        snapshot = make_snapshot()
        snapshot['camera'] = ''
        frame = make_frame(camera='')
        self.assertIsNone(geometry_from_frame(snapshot, frame))
        self.assertIsNone(geometry_from_frame(make_snapshot(), None))

    def test_binning_falls_back_to_snapshot_control(self):
        geom = geometry_from_frame(make_snapshot(controls={'Binning': {'value': 2}}),
                                   make_frame(binning=None))
        self.assertIsNotNone(geom)
        self.assertEqual(geom['binning'], 2)

    def test_camera_without_binning_control_uses_fixed_binning_one(self):
        snapshot = make_snapshot(controls={})
        geom = geometry_from_frame(snapshot, make_frame(binning=None))
        self.assertIsNotNone(geom)
        self.assertEqual(geom['binning'], 1)
        changed = geometry_from_frame(snapshot, make_frame(binning=None, width=640, height=480))
        self.assertNotEqual(geom['geometry_key'], changed['geometry_key'])

    def test_bad_crop_falls_back_to_full_frame_roi(self):
        geom = geometry_from_frame(make_snapshot(), make_frame(crop=[0, 0, 0, 0]))
        self.assertEqual(geom['roi']['width'], 1280)
        self.assertEqual(geom['roi']['height'], 960)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, 'optics_profiles.json')
        self.geom = geometry_from_frame(make_snapshot(), make_frame())
        self.store = OpticsProfileStore(self.path, wall_clock=lambda: 1790000000.0)

    def tearDown(self):
        self.directory.cleanup()

    def three_profiles(self):
        document = {
            'schema_version': 1,
            'active_profile_id': 'dob16',
            'profiles': [
                {'id': 'dob16', 'name': 'Dob 16', 'calibration': None},
                {'id': 'c11', 'name': 'C11', 'calibration': None},
                {'id': '150apo', 'name': '150 APO', 'calibration': None},
            ],
        }
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        return document

    def test_missing_config_uses_default_without_creating_file(self):
        payload = self.store.describe(self.geom)
        self.assertTrue(payload['profiles'])
        self.assertEqual(payload['active_profile_id'], 'default')
        self.assertEqual(payload['profiles'][0]['state'], 'uncalibrated')
        self.assertIsNone(payload['profiles'][0]['active_point'])
        self.assertFalse(os.path.exists(self.path))

    def test_save_persists_all_required_calibration_fields(self):
        self.three_profiles()
        self.store.select('c11')
        self.store.save_calibration('c11', {'x': 720.0, 'y': 512.5}, self.geom)
        self.assertTrue(os.path.isfile(self.path))
        self.assertFalse(os.path.exists(self.path + '.tmp'))
        if os.name != 'nt':
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        with open(self.path, encoding='utf-8') as stream:
            raw = json.load(stream)
        self.assertEqual(raw['schema_version'], 2)
        self.assertEqual(raw['active_profile_id'], 'c11')
        cal = [p for p in raw['profiles'] if p['id'] == 'c11'][0]['calibration']
        self.assertEqual(cal['profile_id'], 'c11')
        self.assertEqual(cal['coordinate_system'], COORDINATE_SYSTEM)
        self.assertEqual(cal['coordinate_version'], COORDINATE_VERSION)
        self.assertEqual(cal['geometry']['camera_identity'],
                         'Test Cameras::Test Camera 1 (Deep Sky)')
        self.assertEqual(cal['geometry']['image_width'], 1280)
        self.assertEqual(cal['geometry']['image_height'], 960)
        self.assertEqual(cal['geometry']['roi']['width'], 1280)
        self.assertEqual(cal['geometry']['binning'], 1)
        self.assertEqual(cal['geometry_key'], self.geom['geometry_key'])
        self.assertEqual(cal['point'], {'x': 720.0, 'y': 512.5})
        self.assertAlmostEqual(cal['normalized']['x'], 720.0 / 1280.0, places=5)
        self.assertAlmostEqual(cal['normalized']['y'], 512.5 / 960.0, places=5)
        self.assertEqual(cal['calibrated_at_utc'], '2026-09-21T14:13:20Z')

        reloaded = OpticsProfileStore(self.path, wall_clock=lambda: 1790000100.0)
        payload = reloaded.describe(self.geom)
        self.assertEqual(payload['active_profile_id'], 'c11')
        entry = [p for p in payload['profiles'] if p['id'] == 'c11'][0]
        self.assertEqual(entry['state'], 'calibrated')
        self.assertEqual(entry['active_point'], {'x': 720.0, 'y': 512.5})
        self.assertTrue(entry['calibrated'])
        self.assertEqual(entry['coordinate_system'], COORDINATE_SYSTEM)
        self.assertEqual(entry['coordinate_version'], COORDINATE_VERSION)

    def test_invalid_points_and_unknown_profile_are_rejected(self):
        self.three_profiles()
        with open(self.path, encoding='utf-8') as stream:
            before = stream.read()
        for bad in ({'x': -1.0, 'y': 10.0}, {'x': 1280.5, 'y': 10.0},
                    {'x': float('nan'), 'y': 10.0}, {'x': float('inf'), 'y': 10.0},
                    {'x': True, 'y': 10.0}, {'x': 10.0}):
            with self.assertRaises(OpticsProfileError):
                self.store.save_calibration('dob16', bad, self.geom)
        with self.assertRaises(OpticsProfileError) as caught:
            self.store.save_calibration('missing', {'x': 10.0, 'y': 10.0}, self.geom)
        self.assertEqual(caught.exception.code, 'profile_not_found')
        with open(self.path, encoding='utf-8') as stream:
            self.assertEqual(stream.read(), before)

    def test_expected_geometry_key_mismatch_is_rejected(self):
        self.three_profiles()
        changed = geometry_from_frame(make_snapshot(), make_frame(binning=2))
        with self.assertRaises(OpticsProfileError) as caught:
            self.store.save_calibration('dob16', {'x': 100.0, 'y': 100.0}, self.geom,
                                        expected_geometry_key=changed['geometry_key'])
        self.assertEqual(caught.exception.code, 'geometry_changed')
        with open(self.path) as stream:
            self.assertIsNone(json.load(stream)['profiles'][0]['calibration'])

    def test_profile_switching_and_reset(self):
        self.three_profiles()
        payload = self.store.select('150apo')
        self.assertEqual(payload['active_profile_id'], '150apo')
        self.assertEqual(self.store.describe(self.geom)['active_profile_id'], '150apo')
        self.store.save_calibration('150apo', {'x': 640.0, 'y': 480.0}, self.geom)
        self.assertEqual(self.store.describe(self.geom)['profiles'][2]['state'], 'calibrated')
        self.store.select('dob16')
        payload = self.store.describe(self.geom)
        self.assertEqual(payload['active_profile_id'], 'dob16')
        self.assertEqual(payload['profiles'][2]['state'], 'calibrated')  # other profile kept
        self.assertEqual(payload['profiles'][0]['state'], 'uncalibrated')
        self.store.reset_calibration('150apo')
        payload = self.store.describe(self.geom)
        self.assertEqual(payload['profiles'][2]['state'], 'uncalibrated')
        self.assertIsNone(payload['profiles'][2]['stored_point'])
        with self.assertRaises(OpticsProfileError) as caught:
            self.store.select('nope')
        self.assertEqual(caught.exception.code, 'profile_not_found')

    def test_camera_roi_binning_and_size_changes_require_recalibration(self):
        self.three_profiles()
        self.store.save_calibration('dob16', {'x': 700.0, 'y': 500.0}, self.geom)
        cases = [
            (geometry_from_frame(make_snapshot(), make_frame(camera='Other Cam')),
             'camera_identity_mismatch'),
            (geometry_from_frame(make_snapshot(), make_frame(crop=[10, 20, 640, 480])),
             'roi_changed'),
            (geometry_from_frame(make_snapshot(), make_frame(binning=2)), 'binning_changed'),
            (geometry_from_frame(make_snapshot(), make_frame(width=640, height=480)),
             'image_size_changed'),
        ]
        for geom, reason in cases:
            entry = self.store.describe(geom)['profiles'][0]
            self.assertEqual(entry['state'], 'recalibration_required')
            self.assertIn(reason, entry['reason'])
            self.assertIsNone(entry['active_point'])
            self.assertFalse(entry['calibrated'] is False)  # stored calibration still visible
            self.assertEqual(entry['stored_point'], {'x': 700.0, 'y': 500.0})
        entry = self.store.describe(None)['profiles'][0]
        self.assertEqual(entry['state'], 'unavailable')
        self.assertIsNone(entry['active_point'])
        # Original geometry remains calibrated and stored point unchanged.
        restored = self.store.describe(self.geom)['profiles'][0]
        self.assertEqual(restored['state'], 'calibrated')
        self.assertEqual(restored['active_point'], {'x': 700.0, 'y': 500.0})

    def test_normalised_coordinates_alone_cannot_restore_unknown_roi(self):
        cal = {
            'profile_id': 'dob16',
            'coordinate_system': COORDINATE_SYSTEM,
            'coordinate_version': COORDINATE_VERSION,
            'geometry': self.geom,
            'geometry_key': self.geom['geometry_key'],
            'point': {'x': 640.0, 'y': 480.0},
            'normalized': {'x': 0.5, 'y': 0.5},
            'calibrated_at_utc': '2026-12-24T00:00:00Z',
        }
        changed = geometry_from_frame(make_snapshot(), make_frame(crop=[40, 40, 600, 600]))
        resolved = resolve_calibration(cal, changed)
        self.assertEqual(resolved['state'], 'recalibration_required')
        self.assertIsNone(resolved['point'])
        self.assertFalse(resolved['point_valid'])

    def test_corrupt_file_is_quarantined_and_recovered(self):
        with open(self.path, 'w', encoding='utf-8') as stream:
            stream.write('{not json')
        payload = self.store.describe(self.geom)
        self.assertTrue(payload['recovered'])
        self.assertEqual(payload['active_profile_id'], 'default')
        self.assertTrue(os.path.isfile(self.path + '.corrupt'))
        self.assertTrue(os.path.isfile(self.path))
        reloaded = OpticsProfileStore(self.path)
        self.assertEqual(reloaded.describe(self.geom)['active_profile_id'], 'default')
        # Semantic corruption (invalid geometry key/bounds) also recovers.
        document = self.three_profiles()
        document['profiles'][0]['calibration'] = {
            'profile_id': 'dob16', 'coordinate_system': COORDINATE_SYSTEM,
            'coordinate_version': COORDINATE_VERSION, 'geometry': self.geom,
            'geometry_key': 'wrong', 'point': {'x': 10, 'y': 10},
            'normalized': {'x': 0.0, 'y': 0.0},
            'calibrated_at_utc': '2026-12-24T00:00:00Z'}
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        payload = OpticsProfileStore(self.path).describe(self.geom)
        self.assertTrue(payload['recovered'])
        self.assertEqual(payload['active_profile_id'], 'default')

    def test_future_schema_is_not_overwritten(self):
        future = {'schema_version': 99, 'active_profile_id': 'x', 'profiles': []}
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(future, stream)
        payload = self.store.describe(None)
        self.assertTrue(payload['future_schema'])
        self.assertEqual(payload['load_error'], 'unsupported_schema_version')
        self.assertFalse(os.path.exists(self.path + '.corrupt'))
        with self.assertRaises(OpticsProfileError) as caught:
            self.store.select('default')
        self.assertEqual(caught.exception.code, 'unsupported_schema')
        with open(self.path) as stream:
            self.assertEqual(json.load(stream)['schema_version'], 99)

    def test_failed_atomic_replace_keeps_old_file_and_cleans_temp(self):
        self.three_profiles()
        with open(self.path, encoding='utf-8') as stream:
            before = stream.read()
        with mock.patch('bridge.optics_profiles.os.replace', side_effect=OSError('disk full')):
            with self.assertRaises(OpticsProfileError) as caught:
                self.store.select('c11')
        self.assertEqual(caught.exception.code, 'config_error')
        with open(self.path, encoding='utf-8') as stream:
            self.assertEqual(stream.read(), before)
        self.assertFalse(os.path.exists(self.path + '.tmp'))

    def test_profiles_store_cannot_contain_secrets_or_motion_via_commands(self):
        # The config schema only accepts id/name/calibration; unknown fields are
        # ignored on load and never written by the store.
        document = self.three_profiles()
        document['token'] = 'must-not-be-used'
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        self.store.select('c11')
        with open(self.path, encoding='utf-8') as stream:
            raw = json.load(stream)
        self.assertNotIn('token', raw)
        # Adapter/config command surface does not add mount/camera motion.
        self.assertIn('optics.calibration.save', CONTROL_ADAPTER_COMMANDS)
        self.assertIn('optics.profiles', CONTROL_ALLOWED_COMMANDS)
        self.assertIn('optics.profile.select', CONTROL_ALLOWED_COMMANDS)
        self.assertIn('optics.calibration.reset', CONTROL_ALLOWED_COMMANDS)
        with open('bridge/sharpcap_control.py', encoding='utf-8') as stream:
            source = stream.read()
        section = source[source.index('# ---- Phase 06: optical'):
                         source.index('def sharpcap_annotation_start')]
        for forbidden in ('camera.set', 'mount.goto', 'mount.jog', 'mount.tracking',
                          'mount.sync', 'camera.select', 'focuser.move'):
            self.assertNotIn(forbidden, section)
        with open('bridge/optics_profiles.py', encoding='utf-8') as stream:
            config_source = stream.read()
        self.assertNotIn('pockethc_token', config_source.lower())
        self.assertNotIn('usb_devices.json', config_source)



class Phase14R2IdentityTests(unittest.TestCase):
    """R11: persistent device id vs connection generation vs optics install."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, 'optics_profiles.json')
        self.store = OpticsProfileStore(self.path, wall_clock=lambda: 1790000000.0)

    def tearDown(self):
        self.directory.cleanup()

    def stable_geometry(self, device_id='device-a-0123456789abcdef',
                        generation=1, **frame_kw):
        snapshot = make_snapshot(device_id=device_id,
                                 device_generation=generation)
        return geometry_from_frame(snapshot, make_frame(**frame_kw))

    def test_device_id_and_generation_are_separate_from_geometry_key(self):
        geom = self.stable_geometry(generation=1)
        self.assertEqual(geom['geometry_version'], GEOMETRY_VERSION)
        self.assertEqual(geom['camera_device_id'], 'device-a-0123456789abcdef')
        self.assertEqual(geom['identity_source'], IDENTITY_SOURCE_STABLE)
        self.assertEqual(geom['connection_generation'], 1)
        self.assertTrue(geom['geometry_key'].startswith('optgeom-v2-'))

        # Reconnect of the same physical camera is a new connection generation
        # but keeps the geometry key and calibration usable.
        reconnected = self.stable_geometry(generation=7)
        self.assertEqual(reconnected['connection_generation'], 7)
        self.assertEqual(reconnected['geometry_key'], geom['geometry_key'])
        self.assertNotEqual(reconnected['connection_generation'],
                            geom['connection_generation'])

        # Same name and same size, different physical device: never reuse.
        other_device = self.stable_geometry(device_id='device-b-fedcba9876543210')
        self.assertEqual(other_device['camera_identity'], geom['camera_identity'])
        self.assertNotEqual(other_device['geometry_key'], geom['geometry_key'])

        # Missing stable id is explicitly marked name-only.
        name_only = self.stable_geometry(device_id=None)
        self.assertIsNone(name_only['camera_device_id'])
        self.assertEqual(name_only['identity_source'], IDENTITY_SOURCE_NAME_ONLY)
        self.assertNotEqual(name_only['geometry_key'], geom['geometry_key'])

    def test_conflicting_frame_and_snapshot_device_id_is_unavailable(self):
        snapshot = make_snapshot(device_id='device-a')
        frame = make_frame(camera_device_id='device-b')
        self.assertIsNone(geometry_from_frame(snapshot, frame))

    def test_same_name_same_size_different_device_requires_recalibration(self):
        self.store.select('default')
        geom_a = self.stable_geometry(device_id='device-a')
        self.store.save_calibration('default', {'x': 640.0, 'y': 480.0}, geom_a)
        with open(self.path, encoding='utf-8') as stream:
            raw = json.load(stream)
        cal = raw['profiles'][0]['calibration']
        self.assertEqual(cal['identity_version'], CALIBRATION_IDENTITY_VERSION)
        self.assertEqual(cal['identity_confirmation'],
                         IDENTITY_CONFIRMATION_STABLE)
        self.assertEqual(cal['geometry']['camera_device_id'], 'device-a')
        self.assertEqual(cal['installation_configuration'],
                         installation_configuration_fingerprint({}))

        same = self.store.describe(self.stable_geometry(device_id='device-a',
                                                         generation=5))['profiles'][0]
        self.assertEqual(same['state'], 'calibrated')
        self.assertEqual(same['active_point'], {'x': 640.0, 'y': 480.0})
        self.assertEqual(same['camera_device_id'], 'device-a')
        self.assertEqual(same['identity_source'], IDENTITY_SOURCE_STABLE)

        other = self.store.describe(self.stable_geometry(
            device_id='device-b'))['profiles'][0]
        self.assertEqual(other['state'], 'recalibration_required')
        self.assertEqual(other['reason'], 'camera_device_id_mismatch')
        self.assertIsNone(other['active_point'])
        self.assertEqual(other['stored_point'], {'x': 640.0, 'y': 480.0})

    def test_missing_stable_identity_requires_confirmation(self):
        self.store.select('default')
        geom_stable = self.stable_geometry(device_id='device-a')
        self.store.save_calibration('default', {'x': 640.0, 'y': 480.0}, geom_stable)
        missing = self.store.describe(self.stable_geometry(
            device_id=None))['profiles'][0]
        self.assertEqual(missing['state'], 'confirmation_required')
        self.assertEqual(missing['reason'], 'stable_camera_identity_missing')
        self.assertIsNone(missing['active_point'])

        # A name-only calibration without explicit confirmation is not active.
        self.store.reset_calibration('default')
        geom_name_only = self.stable_geometry(device_id=None)
        self.store.save_calibration('default', {'x': 500.0, 'y': 400.0},
                                    geom_name_only)
        with open(self.path, encoding='utf-8') as stream:
            raw = json.load(stream)
        cal = raw['profiles'][0]['calibration']
        self.assertIsNone(cal['geometry']['camera_device_id'])
        self.assertEqual(cal['identity_confirmation'],
                         IDENTITY_CONFIRMATION_NAME_ONLY)
        saved = self.store.describe(geom_name_only)['profiles'][0]
        self.assertEqual(saved['state'], 'calibrated')
        self.assertEqual(saved['identity_source'], IDENTITY_SOURCE_NAME_ONLY)
        # Later the camera exposes a stable id; the old name-only record needs
        # explicit re-confirmation rather than auto-reuse.
        later = self.store.describe(self.stable_geometry(
            device_id='device-a'))['profiles'][0]
        self.assertEqual(later['state'], 'confirmation_required')
        self.assertEqual(later['reason'], 'stored_camera_identity_unverified')
        self.assertIsNone(later['active_point'])

    def test_legacy_v1_calibration_loads_and_requires_confirmation(self):
        legacy_base = {
            'coordinate_system': COORDINATE_SYSTEM,
            'coordinate_version': COORDINATE_VERSION,
            'geometry_version': 1,
            'camera_identity': 'Test Cameras::Test Camera 1 (Deep Sky)',
            'image_width': 1280, 'image_height': 960,
            'roi': {'x': 0, 'y': 0, 'width': 1280, 'height': 960,
                    'full_width': 1280, 'full_height': 960,
                    'capture_area': '1280x960'},
            'binning': 1,
        }
        digest = hashlib.sha256(json.dumps(
            legacy_base, sort_keys=True, separators=(',', ':')
        ).encode('utf-8')).hexdigest()[:24]
        legacy_key = 'optgeom-v1-' + digest
        legacy_geom = dict(legacy_base, geometry_key=legacy_key)
        document = {
            'schema_version': 2,
            'active_profile_id': 'default',
            'profiles': [{
                'id': 'default', 'name': 'Default',
                'calibration': {
                    'profile_id': 'default',
                    'coordinate_system': COORDINATE_SYSTEM,
                    'coordinate_version': COORDINATE_VERSION,
                    'geometry': legacy_geom,
                    'geometry_key': legacy_key,
                    'point': {'x': 700.0, 'y': 500.0},
                    'normalized': {'x': round(700.0 / 1280.0, 6),
                                   'y': round(500.0 / 960.0, 6)},
                    'calibrated_at_utc': '2026-12-24T00:00:00Z',
                },
                'optics': {},
            }],
        }
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        current = self.stable_geometry(device_id='device-a')
        payload = self.store.describe(current)
        self.assertFalse(payload['recovered'])
        entry = payload['profiles'][0]
        self.assertEqual(entry['state'], 'confirmation_required')
        self.assertEqual(entry['reason'], 'legacy_calibration_identity')
        self.assertIsNone(entry['active_point'])
        self.assertEqual(entry['stored_point'], {'x': 700.0, 'y': 500.0})

    def test_optics_installation_change_requires_recalibration(self):
        document = {
            'schema_version': 2,
            'active_profile_id': 'default',
            'profiles': [{
                'id': 'default', 'name': 'Default', 'calibration': None,
                'optics': {
                    'telescope_aperture_mm': 200.0,
                    'effective_focal_length_mm': 1800.0,
                    'focal_length_multiplier': 1.0,
                    'pixel_scale_arcsec_per_px': 1.2,
                    'eyepieces': [{
                        'id': 'ep25', 'name': '25mm', 'focal_length_mm': 25.0,
                        'afov_deg': 68.0, 'field_stop_mm': None,
                    }],
                    'quick_eyepiece_ids': ['ep25'],
                    'active_eyepiece_id': 'ep25',
                },
            }],
        }
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(document, stream)
        geom = self.stable_geometry(device_id='device-a')
        self.store.save_calibration('default', {'x': 640.0, 'y': 480.0}, geom)
        self.assertEqual(self.store.describe(geom)['profiles'][0]['state'],
                         'calibrated')

        # Changing only eyepiece metadata/selection does not invalidate.
        self.store.select_eyepiece('default', 'ep25')
        self.assertEqual(self.store.describe(geom)['profiles'][0]['state'],
                         'calibrated')

        # Changing effective focal length / Barlow installation does.
        with open(self.path, encoding='utf-8') as stream:
            doc = json.load(stream)
        doc['profiles'][0]['optics']['effective_focal_length_mm'] = 1260.0
        with open(self.path, 'w', encoding='utf-8') as stream:
            json.dump(doc, stream)
        changed = self.store.describe(geom)['profiles'][0]
        self.assertEqual(changed['state'], 'recalibration_required')
        self.assertEqual(changed['reason'], 'installation_configuration_changed')
        self.assertIsNone(changed['active_point'])
        self.assertEqual(changed['stored_point'], {'x': 640.0, 'y': 480.0})

        # Explicit recalibration records the new installation configuration.
        self.store.save_calibration('default', {'x': 620.0, 'y': 460.0}, geom)
        restored = self.store.describe(geom)['profiles'][0]
        self.assertEqual(restored['state'], 'calibrated')
        self.assertEqual(restored['active_point'], {'x': 620.0, 'y': 460.0})


class Phase14R2AdapterIdentityTests(unittest.TestCase):
    """Adapter must pass snapshot device id/generation into calibration."""

    def _import_adapter(self):
        fake = types.ModuleType('System')
        fake.Action = object
        with mock.patch.dict(sys.modules, {'System': fake}):
            sys.modules.pop('bridge.sharpcap_control', None)
            from bridge import sharpcap_control
        return sharpcap_control

    def test_adapter_optics_profiles_uses_device_id_and_generation(self):
        module = self._import_adapter()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'optics_profiles.json')
        store = OpticsProfileStore(path, wall_clock=lambda: 1790000000.0)
        snapshot_holder = [{'connected': True,
                            'camera': 'Same Cam',
                            'device_id': 'device-a',
                            'device_generation': 3,
                            'controls': {'Binning': {'value': 1}},
                            'capture_area': {'value': '640x480'}}]
        adapter = object.__new__(module.SharpCapControlAdapter)
        adapter.optics_store = store
        adapter.invoke = lambda fn: fn()
        adapter.read_snapshot = lambda: dict(snapshot_holder[0])
        adapter._sky_frame_native = lambda: {
            'frame': {'camera': 'Same Cam', 'width': 640, 'height': 480,
                      'binning': 1, 'crop': [0, 0, 640, 480]}}
        result = adapter.optics_profiles({})
        current = result['current_geometry']
        self.assertEqual(current['camera_device_id'], 'device-a')
        self.assertEqual(current['identity_source'], IDENTITY_SOURCE_STABLE)
        self.assertEqual(current['connection_generation'], 3)
        saved = adapter.optics_calibration_save({
            'profile_id': 'default', 'point': {'x': 320.0, 'y': 240.0},
            'geometry_key': current['geometry_key']})
        self.assertEqual(saved['active']['state'], 'calibrated')
        # Reconnect (new generation) still calibrated; same-name other device
        # requires recalibration.
        snapshot_holder[0] = dict(snapshot_holder[0], device_generation=5)
        self.assertEqual(adapter.optics_profiles({})['active']['state'],
                         'calibrated')
        snapshot_holder[0] = dict(snapshot_holder[0], device_id='device-b')
        changed = adapter.optics_profiles({})
        self.assertEqual(changed['active']['state'], 'recalibration_required')
        self.assertEqual(changed['active']['reason'], 'camera_device_id_mismatch')

if __name__ == '__main__':
    unittest.main()
