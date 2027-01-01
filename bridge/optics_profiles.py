"""Optical equipment profiles and eyepiece/auxiliary-camera alignment config.

PC-side authoritative, lightweight local configuration for TouchUI Finder.
The JSON file is intentionally separate from the Gateway token and the USB
pairing store.  It contains no credentials, no camera control and no mount
commands: only named optics profiles (telescope/eyepiece parameters), their
calibrated optical-axis point in the auxiliary camera frame pixels, and an
optional validated pixel scale used only for clearly marked estimated FOV.

Pure Python standard library only, compatible with CPython tests and
SharpCap's IronPython runtime.
"""
import copy
import hashlib
import json
import math
import os
import re
import threading
import time

from bridge.eyepiece_fov import (MAX_AFOV_DEG, MAX_APERTURE_MM,
                                 MAX_EFFECTIVE_FOCAL_MM, MAX_EYEPIECE_FL_MM,
                                 MAX_FIELD_STOP_MM, MAX_MULTIPLIER,
                                 MAX_PIXEL_SCALE_ARCSEC, MIN_AFOV_DEG,
                                 MIN_APERTURE_MM, MIN_EFFECTIVE_FOCAL_MM,
                                 MIN_EYEPIECE_FL_MM, MIN_FIELD_STOP_MM,
                                 MIN_MULTIPLIER, MIN_PIXEL_SCALE_ARCSEC,
                                 compute_eyepiece_metrics)

SCHEMA_VERSION = 2
COORDINATE_SYSTEM = 'camera_frame_px_v1'
COORDINATE_VERSION = 1
GEOMETRY_VERSION = 2
CALIBRATION_IDENTITY_VERSION = 2
GEOMETRY_KEY_PREFIX = 'optgeom-v2-'
LEGACY_GEOMETRY_KEY_PREFIX = 'optgeom-v1-'
INSTALLATION_KEY_PREFIX = 'optinst-v1-'
IDENTITY_SOURCE_STABLE = 'stable_device_id'
IDENTITY_SOURCE_NAME_ONLY = 'name_only'
IDENTITY_CONFIRMATION_STABLE = 'stable_device_id'
IDENTITY_CONFIRMATION_NAME_ONLY = 'user_calibration_without_stable_id'
IDENTITY_CONFIRMATIONS = (IDENTITY_CONFIRMATION_STABLE,
                          IDENTITY_CONFIRMATION_NAME_ONLY)
MAX_PROFILES = 32
MAX_ID_LEN = 48
MAX_NAME_LEN = 64
MAX_EYEPIECES = 16
MAX_QUICK_EYEPIECES = 3
MAX_EYEPIECE_ID_LEN = 48
MAX_EYEPIECE_NAME_LEN = 48
MAX_GEOMETRY_DIM = 1000000
MAX_JSON_BYTES = 262144
DEFAULT_PROFILE_ID = 'default'
DEFAULT_PROFILE_NAME = 'Default'
CONFIG_FILENAME = 'optics_profiles.json'

_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$')
_DEVICE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$')
_INSTALLATION_KEY_RE = re.compile(r'^optinst-v1-[0-9a-f]{24}$')

try:
    _INTEGER_TYPES = (int, long)  # noqa: F821 (IronPython/Python 2)
except NameError:
    _INTEGER_TYPES = (int,)
_NUMBER_TYPES = _INTEGER_TYPES + (float,)


class OpticsProfileError(Exception):
    """Validation or storage error with a stable machine-readable code."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message

    def __str__(self):
        return self.message


def default_config_path():
    """Return the per-user config path, separate from token/USB secrets."""
    local = os.environ.get('LOCALAPPDATA')
    if local:
        return os.path.join(local, 'PocketHC', CONFIG_FILENAME)
    return None


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, _NUMBER_TYPES):
        return False
    value = float(value)
    return not (value != value or value == float('inf') or value == float('-inf'))


def _as_int(value, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, _NUMBER_TYPES):
        return None
    f = float(value)
    if f != f or f == float('inf') or f == float('-inf') or f != int(f):
        return None
    i = int(f)
    if minimum is not None and i < minimum:
        return None
    if maximum is not None and i > maximum:
        return None
    return i


def _finite_in_range(value, name, minimum, maximum, allow_none=False):
    if value is None:
        if allow_none:
            return None
        raise OpticsProfileError('invalid_optics', '%s is required' % name)
    if not _is_finite_number(value):
        raise OpticsProfileError('invalid_optics', '%s must be a finite number' % name)
    number = float(value)
    if number < minimum or number > maximum:
        raise OpticsProfileError('invalid_optics', '%s is out of range' % name)
    return number


def _clean_text(value, max_len, ascii_only=False):
    if not isinstance(value, str):
        try:
            value = str(value)
        except Exception:
            return None
    value = value.strip()
    if not value or len(value) > max_len:
        return None
    for ch in value:
        if ord(ch) < 0x20 or ord(ch) == 0x7f:
            return None
        if ascii_only and ord(ch) > 0x7e:
            return None
    return value


def _clean_id(value, max_len=MAX_ID_LEN):
    text = _clean_text(value, max_len, ascii_only=True)
    if text is None or not _ID_RE.match(text):
        return None
    return text


def _clean_binning(value):
    """Normalise a camera binning value to int (or short stable string)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, _NUMBER_TYPES):
        i = _as_int(value, 1, 64)
        return i if i is not None else None
    text = _clean_text(value, 24, ascii_only=True)
    if text is None:
        return None
    if text.isdigit():
        i = int(text)
        return i if 1 <= i <= 64 else None
    return text.lower()


def _roi_from_frame(frame, width, height):
    crop = frame.get('crop') if isinstance(frame, dict) else None
    if (isinstance(crop, (list, tuple)) and len(crop) == 4 and
            all(_as_int(v) is not None for v in crop)):
        x, y, w, h = [_as_int(v) for v in crop]
        if x >= 0 and y >= 0 and w > 0 and h > 0 and w <= MAX_GEOMETRY_DIM and h <= MAX_GEOMETRY_DIM:
            return {'x': x, 'y': y, 'width': w, 'height': h}
    return {'x': 0, 'y': 0, 'width': width, 'height': height}


def _geometry_key(fields):
    version = fields.get('geometry_version', GEOMETRY_VERSION)
    payload = dict(fields)
    # A reconnect is a new connection generation for the same physical device;
    # it must not by itself invalidate a calibrated optical-axis offset.
    payload.pop('connection_generation', None)
    payload.pop('geometry_key', None)
    data = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True)
    digest = hashlib.sha256(data.encode('utf-8')).hexdigest()[:24]
    if version == 1:
        return LEGACY_GEOMETRY_KEY_PREFIX + digest
    return GEOMETRY_KEY_PREFIX + digest


def _clean_device_id(value):
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if not _DEVICE_ID_RE.match(value):
        return None
    return value


def _normalise_geometry(fields):
    camera_identity = _clean_text(fields.get('camera_identity'), 160)
    if camera_identity is None:
        raise OpticsProfileError('invalid_geometry', 'camera_identity is required')
    width = _as_int(fields.get('image_width'), 1, MAX_GEOMETRY_DIM)
    height = _as_int(fields.get('image_height'), 1, MAX_GEOMETRY_DIM)
    if width is None or height is None:
        raise OpticsProfileError('invalid_geometry', 'image size must be positive integers')
    roi_in = fields.get('roi')
    if not isinstance(roi_in, dict):
        raise OpticsProfileError('invalid_geometry', 'roi information is required')
    roi = {
        'x': _as_int(roi_in.get('x'), 0, MAX_GEOMETRY_DIM),
        'y': _as_int(roi_in.get('y'), 0, MAX_GEOMETRY_DIM),
        'width': _as_int(roi_in.get('width'), 1, MAX_GEOMETRY_DIM),
        'height': _as_int(roi_in.get('height'), 1, MAX_GEOMETRY_DIM),
    }
    if any(v is None for v in roi.values()):
        raise OpticsProfileError('invalid_geometry', 'roi bounds are invalid')
    for key in ('full_width', 'full_height'):
        if key in roi_in and roi_in.get(key) is not None:
            value = _as_int(roi_in.get(key), 1, MAX_GEOMETRY_DIM)
            if value is None:
                raise OpticsProfileError('invalid_geometry', 'roi %s is invalid' % key)
            roi[key] = value
    if 'capture_area' in roi_in and roi_in.get('capture_area') is not None:
        cap = _clean_text(roi_in.get('capture_area'), 64, ascii_only=True)
        if cap is None:
            raise OpticsProfileError('invalid_geometry', 'capture_area is invalid')
        roi['capture_area'] = cap
    binning = _clean_binning(fields.get('binning'))
    if binning is None:
        raise OpticsProfileError('invalid_geometry', 'binning is required')
    if fields.get('coordinate_system') not in (None, COORDINATE_SYSTEM):
        raise OpticsProfileError('invalid_geometry', 'unsupported coordinate system')
    version = fields.get('coordinate_version', COORDINATE_VERSION)
    if version != COORDINATE_VERSION:
        raise OpticsProfileError('invalid_geometry', 'unsupported coordinate version')
    geometry_version = fields.get('geometry_version', GEOMETRY_VERSION)
    if (isinstance(geometry_version, bool) or
            not isinstance(geometry_version, _INTEGER_TYPES) or
            geometry_version not in (1, GEOMETRY_VERSION)):
        raise OpticsProfileError('invalid_geometry', 'unsupported geometry version')

    if geometry_version == 1:
        # Preserve stored legacy geometry/key byte-for-byte so old configs load
        # without quarantine and are explicitly confirmed instead.
        base = {
            'coordinate_system': COORDINATE_SYSTEM,
            'coordinate_version': COORDINATE_VERSION,
            'geometry_version': 1,
            'camera_identity': camera_identity,
            'image_width': width,
            'image_height': height,
            'roi': roi,
            'binning': binning,
        }
        key = _geometry_key(base)
        expected = fields.get('geometry_key')
        if expected is not None and expected != key:
            raise OpticsProfileError('invalid_geometry', 'geometry key does not match geometry')
        result = dict(base)
        result['geometry_key'] = key
        return result

    raw_device_id = fields.get('camera_device_id')
    if raw_device_id is None or raw_device_id == '':
        camera_device_id = None
    else:
        camera_device_id = _clean_device_id(raw_device_id)
        if camera_device_id is None:
            raise OpticsProfileError('invalid_geometry', 'camera_device_id is invalid')
    identity_source = (IDENTITY_SOURCE_STABLE if camera_device_id
                       else IDENTITY_SOURCE_NAME_ONLY)
    supplied_source = fields.get('identity_source')
    if supplied_source is not None and supplied_source != identity_source:
        raise OpticsProfileError('invalid_geometry', 'identity_source does not match device id')
    connection_generation = fields.get('connection_generation')
    if connection_generation is not None:
        connection_generation = _as_int(connection_generation, 0, 2147483647)
        if connection_generation is None:
            raise OpticsProfileError('invalid_geometry',
                                     'connection_generation is invalid')
    base = {
        'coordinate_system': COORDINATE_SYSTEM,
        'coordinate_version': COORDINATE_VERSION,
        'geometry_version': GEOMETRY_VERSION,
        'camera_identity': camera_identity,
        'camera_device_id': camera_device_id,
        'identity_source': identity_source,
        'image_width': width,
        'image_height': height,
        'roi': roi,
        'binning': binning,
    }
    key = _geometry_key(base)
    expected = fields.get('geometry_key')
    if expected is not None and expected != key:
        raise OpticsProfileError('invalid_geometry', 'geometry key does not match geometry')
    result = dict(base)
    if connection_generation is not None:
        result['connection_generation'] = connection_generation
    result['geometry_key'] = key
    return result


def make_geometry(camera_identity, image_width, image_height, roi, binning,
                  camera_device_id=None, connection_generation=None):
    """Build (validate) a camera geometry record with its stable key."""
    return _normalise_geometry({
        'camera_identity': camera_identity,
        'camera_device_id': camera_device_id,
        'connection_generation': connection_generation,
        'image_width': image_width,
        'image_height': image_height,
        'roi': roi,
        'binning': binning,
    })


def validate_geometry(geometry):
    if not isinstance(geometry, dict):
        raise OpticsProfileError('invalid_geometry', 'geometry must be an object')
    return _normalise_geometry(geometry)


def geometry_from_frame(snapshot, frame):
    """Derive current camera geometry from a SharpCap snapshot + frame meta.

    ``frame`` is the read-only metadata returned by the adapter's displayed
    frame path (camera identity, width/height, binning, crop).  ROI/capture
    area from the snapshot are included in the geometry identity.  Returns
    None when a required field (camera, displayed frame size, binning) is not
    safely available; callers must not calibrate against unknown geometry.
    """
    if not isinstance(snapshot, dict) or not isinstance(frame, dict):
        return None
    camera_identity = frame.get('camera') or snapshot.get('camera')
    width = _as_int(frame.get('width'), 1, MAX_GEOMETRY_DIM)
    height = _as_int(frame.get('height'), 1, MAX_GEOMETRY_DIM)
    if width is None or height is None:
        return None
    binning = frame.get('binning')
    if binning is None:
        controls = snapshot.get('controls') if isinstance(snapshot.get('controls'), dict) else None
        if isinstance(controls, dict) and 'Binning' in controls:
            bin_ctl = controls.get('Binning') if isinstance(controls.get('Binning'), dict) else {}
            binning = bin_ctl.get('value')
        elif isinstance(controls, dict):
            # Cameras such as SharpCap's Test Camera expose no Binning control
            # at all; their binning is fixed and cannot change through SharpCap,
            # so record the stable fixed value 1. Camera/ROI/image-size changes
            # still alter the geometry key. A present but unreadable Binning
            # control (value missing) stays unknown and refuses calibration.
            binning = 1
        else:
            binning = None
    binning = _clean_binning(binning)
    if binning is None:
        return None
    roi = _roi_from_frame(frame, width, height)
    capture_area = snapshot.get('capture_area')
    if isinstance(capture_area, dict):
        value = capture_area.get('value')
        if value is not None:
            text = _clean_text(value, 64, ascii_only=True)
            if text:
                roi['capture_area'] = text
        for key in ('full_width', 'full_height'):
            iv = _as_int(capture_area.get(key), 1, MAX_GEOMETRY_DIM)
            if iv is not None:
                roi[key] = iv
    frame_device_id = frame.get('camera_device_id')
    snapshot_device_id = snapshot.get('device_id')
    if (frame_device_id not in (None, '') and snapshot_device_id not in (None, '') and
            frame_device_id != snapshot_device_id):
        # Displayed frame and mounted-camera snapshot disagree: never guess.
        return None
    camera_device_id = (frame_device_id if frame_device_id not in (None, '')
                        else snapshot_device_id)
    if 'connection_generation' in frame:
        connection_generation = frame.get('connection_generation')
    else:
        connection_generation = snapshot.get('device_generation')
    try:
        return _normalise_geometry({
            'camera_identity': camera_identity,
            'camera_device_id': camera_device_id,
            'connection_generation': connection_generation,
            'image_width': width,
            'image_height': height,
            'roi': roi,
            'binning': binning,
        })
    except OpticsProfileError:
        return None


def _default_optics():
    return {
        'telescope_aperture_mm': None,
        'effective_focal_length_mm': None,
        'focal_length_multiplier': 1.0,
        'pixel_scale_arcsec_per_px': None,
        'eyepieces': [],
        'quick_eyepiece_ids': [],
        'active_eyepiece_id': '',
    }


def _validate_optics(raw, profile_id):
    """Validate optics/eyepiece parameters for a profile.

    ``effective_focal_length_mm`` is the final optical-train effective focal
    length (Barlow/reducer already included).  ``focal_length_multiplier`` is
    optional descriptive metadata only and is never multiplied into the
    effective focal length again.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise OpticsProfileError('invalid_optics', 'optics must be an object')
    aperture = _finite_in_range(raw.get('telescope_aperture_mm'),
                                'telescope_aperture_mm',
                                MIN_APERTURE_MM, MAX_APERTURE_MM, allow_none=True)
    effective = _finite_in_range(raw.get('effective_focal_length_mm'),
                                 'effective_focal_length_mm',
                                 MIN_EFFECTIVE_FOCAL_MM, MAX_EFFECTIVE_FOCAL_MM,
                                 allow_none=True)
    if raw.get('focal_length_multiplier') is None:
        multiplier = 1.0
    else:
        multiplier = _finite_in_range(raw.get('focal_length_multiplier'),
                                      'focal_length_multiplier',
                                      MIN_MULTIPLIER, MAX_MULTIPLIER)
    pixel_scale = _finite_in_range(raw.get('pixel_scale_arcsec_per_px'),
                                   'pixel_scale_arcsec_per_px',
                                   MIN_PIXEL_SCALE_ARCSEC, MAX_PIXEL_SCALE_ARCSEC,
                                   allow_none=True)
    eps_raw = raw.get('eyepieces')
    if eps_raw is None:
        eps_raw = []
    if not isinstance(eps_raw, list) or len(eps_raw) > MAX_EYEPIECES:
        raise OpticsProfileError('invalid_optics',
                                 'eyepieces must contain 0..%d entries' % MAX_EYEPIECES)
    eyepieces = []
    seen = set()
    for item in eps_raw:
        if not isinstance(item, dict):
            raise OpticsProfileError('invalid_optics', 'eyepiece must be an object')
        eid = _clean_id(item.get('id'), MAX_EYEPIECE_ID_LEN)
        if eid is None or eid in seen:
            raise OpticsProfileError('invalid_optics', 'eyepiece id invalid or duplicated')
        seen.add(eid)
        name = _clean_text(item.get('name'), MAX_EYEPIECE_NAME_LEN, ascii_only=True)
        if name is None:
            raise OpticsProfileError('invalid_optics', 'eyepiece name invalid')
        focal = _finite_in_range(item.get('focal_length_mm'),
                                 'eyepiece focal_length_mm',
                                 MIN_EYEPIECE_FL_MM, MAX_EYEPIECE_FL_MM)
        afov = _finite_in_range(item.get('afov_deg'), 'eyepiece afov_deg',
                                MIN_AFOV_DEG, MAX_AFOV_DEG)
        field_stop = _finite_in_range(item.get('field_stop_mm'),
                                      'eyepiece field_stop_mm',
                                      MIN_FIELD_STOP_MM, MAX_FIELD_STOP_MM,
                                      allow_none=True)
        eyepieces.append({
            'id': eid,
            'name': name,
            'focal_length_mm': focal,
            'afov_deg': afov,
            'field_stop_mm': field_stop,
        })
    quick_raw = raw.get('quick_eyepiece_ids')
    if quick_raw is None:
        quick = [item['id'] for item in eyepieces[:MAX_QUICK_EYEPIECES]]
    else:
        if not isinstance(quick_raw, list) or len(quick_raw) > MAX_QUICK_EYEPIECES:
            raise OpticsProfileError('invalid_optics',
                                     'quick_eyepiece_ids may contain at most %d ids' %
                                     MAX_QUICK_EYEPIECES)
        quick = []
        for value in quick_raw:
            qid = _clean_id(value, MAX_EYEPIECE_ID_LEN)
            if qid is None or qid not in seen or qid in quick:
                raise OpticsProfileError('invalid_optics', 'quick eyepiece id invalid')
            quick.append(qid)
    active_raw = raw.get('active_eyepiece_id')
    if active_raw in (None, ''):
        active_id = eyepieces[0]['id'] if eyepieces else ''
    else:
        active_id = _clean_id(active_raw, MAX_EYEPIECE_ID_LEN)
        if active_id is None or active_id not in seen:
            raise OpticsProfileError('invalid_optics', 'active_eyepiece_id invalid')
    if not eyepieces:
        active_id = ''
        quick = []
    return {
        'telescope_aperture_mm': aperture,
        'effective_focal_length_mm': effective,
        'focal_length_multiplier': multiplier,
        'pixel_scale_arcsec_per_px': pixel_scale,
        'eyepieces': eyepieces,
        'quick_eyepiece_ids': quick,
        'active_eyepiece_id': active_id,
    }


def _describe_optics(optics):
    """Return a detailed read-only view with computed eyepiece metrics."""
    normalized = _validate_optics(optics, 'describe')
    quick_order = {eid: index for index, eid
                   in enumerate(normalized['quick_eyepiece_ids'])}
    active_id = normalized['active_eyepiece_id']
    enriched = []
    active_metrics = None
    for ep in normalized['eyepieces']:
        metrics = compute_eyepiece_metrics(normalized, ep)
        entry = copy.deepcopy(ep)
        entry['quick'] = ep['id'] in quick_order
        if entry['quick']:
            entry['quick_order'] = quick_order[ep['id']]
        entry['active'] = ep['id'] == active_id
        if metrics is not None:
            for key in ('magnification', 'tfov_deg', 'true_fov_deg', 'estimated',
                        'method', 'exit_pupil_mm', 'effective_focal_length_mm',
                        'focal_length_multiplier', 'focal_length_multiplier_applied'):
                entry[key] = metrics[key]
        else:
            entry.update({'magnification': None, 'tfov_deg': None, 'true_fov_deg': None,
                          'estimated': None, 'method': None, 'exit_pupil_mm': None,
                          'effective_focal_length_mm': normalized['effective_focal_length_mm'],
                          'focal_length_multiplier': normalized['focal_length_multiplier'],
                          'focal_length_multiplier_applied': False})
        enriched.append(entry)
        if ep['id'] == active_id:
            active_metrics = metrics
    result = copy.deepcopy(normalized)
    result['eyepieces'] = enriched
    result['active_eyepiece'] = active_metrics
    result['configured'] = bool(normalized['effective_focal_length_mm'] is not None and
                                active_metrics is not None)
    return result


def _installation_fields(optics):
    normalized = _validate_optics(optics, 'installation')
    return {
        'telescope_aperture_mm': normalized['telescope_aperture_mm'],
        'effective_focal_length_mm': normalized['effective_focal_length_mm'],
        'focal_length_multiplier': normalized['focal_length_multiplier'],
    }


def installation_configuration_fingerprint(optics):
    """Stable fingerprint of the optical installation (eyepieces excluded).

    Changing telescope, effective focal length (Barlow/reducer/spacing), or
    calibrated pixel scale means the optical axis installation may have moved;
    changing only eyepieces or quick selections does not invalidate it.
    """
    fields = _installation_fields(optics)
    payload = {'version': 1, 'installation': fields}
    data = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True)
    digest = hashlib.sha256(data.encode('utf-8')).hexdigest()[:24]
    return INSTALLATION_KEY_PREFIX + digest


def _default_document():
    return {
        'schema_version': SCHEMA_VERSION,
        'active_profile_id': DEFAULT_PROFILE_ID,
        'profiles': [{
            'id': DEFAULT_PROFILE_ID,
            'name': DEFAULT_PROFILE_NAME,
            'calibration': None,
            'optics': _default_optics(),
        }],
    }


def _validate_point(point, geometry):
    if not isinstance(point, dict) or set(point.keys()) != set(('x', 'y')):
        raise OpticsProfileError('invalid_point', 'point must contain x and y')
    x = float(point['x']) if _is_finite_number(point.get('x')) else None
    y = float(point['y']) if _is_finite_number(point.get('y')) else None
    if x is None or y is None:
        raise OpticsProfileError('invalid_point', 'point coordinates must be finite numbers')
    if x < 0.0 or y < 0.0 or x > float(geometry['image_width']) or y > float(geometry['image_height']):
        raise OpticsProfileError('invalid_point', 'point is outside the camera image')
    return {'x': x, 'y': y}


def _validate_calibration(profile_id, calibration):
    if calibration is None:
        return None
    if not isinstance(calibration, dict):
        raise OpticsProfileError('corrupt_config', 'calibration must be an object or null')
    if calibration.get('profile_id') != profile_id:
        raise OpticsProfileError('corrupt_config', 'calibration profile_id mismatch')
    if calibration.get('coordinate_system') != COORDINATE_SYSTEM:
        raise OpticsProfileError('corrupt_config', 'unsupported calibration coordinate system')
    if calibration.get('coordinate_version') != COORDINATE_VERSION:
        raise OpticsProfileError('corrupt_config', 'unsupported calibration coordinate version')
    geometry = validate_geometry(calibration.get('geometry'))
    stored_key = calibration.get('geometry_key')
    if stored_key is not None and stored_key != geometry['geometry_key']:
        raise OpticsProfileError('corrupt_config', 'calibration geometry_key mismatch')
    point = _validate_point(calibration.get('point'), geometry)
    normalized = {
        'x': round(point['x'] / float(geometry['image_width']), 6),
        'y': round(point['y'] / float(geometry['image_height']), 6),
    }
    if 'normalized' in calibration and calibration.get('normalized') is not None:
        norm = calibration.get('normalized')
        if not isinstance(norm, dict):
            raise OpticsProfileError('corrupt_config', 'calibration normalized invalid')
        if (not _is_finite_number(norm.get('x')) or not _is_finite_number(norm.get('y')) or
                abs(float(norm['x']) - normalized['x']) > 1e-4 or
                abs(float(norm['y']) - normalized['y']) > 1e-4):
            raise OpticsProfileError('corrupt_config', 'calibration normalized mismatch')
    at = _clean_text(calibration.get('calibrated_at_utc'), 32, ascii_only=True)
    if at is None:
        raise OpticsProfileError('corrupt_config', 'calibration time is invalid')
    identity_version = calibration.get('identity_version')
    if identity_version is not None:
        if (isinstance(identity_version, bool) or
                not isinstance(identity_version, _INTEGER_TYPES) or
                identity_version not in (1, CALIBRATION_IDENTITY_VERSION)):
            raise OpticsProfileError('corrupt_config',
                                     'calibration identity_version is invalid')
    identity_confirmation = calibration.get('identity_confirmation')
    if identity_confirmation in (None, ''):
        identity_confirmation = None
    elif identity_confirmation not in IDENTITY_CONFIRMATIONS:
        raise OpticsProfileError('corrupt_config',
                                 'calibration identity_confirmation is invalid')
    installation = calibration.get('installation_configuration')
    if installation in (None, ''):
        installation = None
    elif (not isinstance(installation, str) or
          not _INSTALLATION_KEY_RE.match(installation)):
        raise OpticsProfileError('corrupt_config',
                                 'calibration installation_configuration is invalid')
    result = {
        'profile_id': profile_id,
        'coordinate_system': COORDINATE_SYSTEM,
        'coordinate_version': COORDINATE_VERSION,
        'geometry': geometry,
        'geometry_key': geometry['geometry_key'],
        'point': point,
        'normalized': normalized,
        'calibrated_at_utc': at,
    }
    if identity_version is not None:
        result['identity_version'] = identity_version
    if identity_confirmation is not None:
        result['identity_confirmation'] = identity_confirmation
    if installation is not None:
        result['installation_configuration'] = installation
    return result


def _validate_document(document):
    if not isinstance(document, dict):
        raise OpticsProfileError('corrupt_config', 'configuration root must be an object')
    schema = document.get('schema_version')
    if (isinstance(schema, bool) or not isinstance(schema, _INTEGER_TYPES) or
            schema not in (1, SCHEMA_VERSION)):
        raise OpticsProfileError('corrupt_config', 'unsupported or missing schema_version')
    profiles_in = document.get('profiles')
    if not isinstance(profiles_in, list) or not 1 <= len(profiles_in) <= MAX_PROFILES:
        raise OpticsProfileError('corrupt_config', 'profiles must contain 1..%d entries' % MAX_PROFILES)
    profiles = []
    seen = set()
    for item in profiles_in:
        if not isinstance(item, dict):
            raise OpticsProfileError('corrupt_config', 'profile must be an object')
        profile_id = _clean_id(item.get('id'))
        if profile_id is None or profile_id in seen:
            raise OpticsProfileError('corrupt_config', 'profile id invalid or duplicated')
        seen.add(profile_id)
        name = _clean_text(item.get('name'), MAX_NAME_LEN, ascii_only=True)
        if name is None:
            raise OpticsProfileError('corrupt_config', 'profile name invalid')
        calibration = _validate_calibration(profile_id, item.get('calibration'))
        try:
            optics = _validate_optics(item.get('optics') if schema >= 2 else None,
                                      profile_id)
        except OpticsProfileError as error:
            raise OpticsProfileError('corrupt_config', error.message)
        profiles.append({'id': profile_id, 'name': name,
                         'calibration': calibration, 'optics': optics})
    active = document.get('active_profile_id')
    if not isinstance(active, str) or active not in seen:
        raise OpticsProfileError('corrupt_config', 'active_profile_id is not a configured profile')
    return {'schema_version': SCHEMA_VERSION, 'active_profile_id': active, 'profiles': profiles}


def _missing_fields(stored, current):
    fields = []
    if stored.get('camera_identity') != current.get('camera_identity'):
        fields.append(('camera_identity_mismatch', 'Camera identity changed; recalibrate'))
    stored_version = stored.get('geometry_version', 1)
    current_version = current.get('geometry_version', 1)
    if stored_version >= GEOMETRY_VERSION and current_version >= GEOMETRY_VERSION:
        stored_device = stored.get('camera_device_id')
        current_device = current.get('camera_device_id')
        if stored_device != current_device:
            if stored_device and current_device:
                fields.append(('camera_device_id_mismatch',
                               'Different camera device detected; recalibrate'))
            else:
                fields.append(('stable_camera_identity_missing',
                               'Stable camera identity unavailable; confirm camera and recalibrate'))
    roi_a = stored.get('roi') if isinstance(stored.get('roi'), dict) else {}
    roi_b = current.get('roi') if isinstance(current.get('roi'), dict) else {}
    if roi_a != roi_b:
        fields.append(('roi_changed', 'Camera ROI info changed; recalibrate'))
    if stored.get('binning') != current.get('binning'):
        fields.append(('binning_changed', 'Camera binning changed; recalibrate'))
    if (stored.get('image_width') != current.get('image_width') or
            stored.get('image_height') != current.get('image_height')):
        fields.append(('image_size_changed', 'Camera image size changed; recalibrate'))
    return fields


def _confirmation_required(reason, message):
    return {'state': 'confirmation_required', 'reason': reason,
            'message': message, 'point': None, 'point_valid': False}


def resolve_calibration(calibration, current_geometry, optics=None):
    """Resolve stored calibration against the current camera geometry.

    Exact geometry/identity match yields ``calibrated``.  Legacy calibration
    records and missing stable camera identity yield ``confirmation_required``
    (never returning the stored point for use).  A different camera device id,
    camera/ROI/binning/image-size/geometry change, or a changed optical
    installation configuration yields ``recalibration_required``.
    """
    if calibration is None:
        return {'state': 'uncalibrated', 'reason': 'no_calibration',
                'message': 'Not calibrated; using image center',
                'point': None, 'point_valid': False}
    if current_geometry is None:
        return {'state': 'unavailable', 'reason': 'camera_unavailable',
                'message': 'Camera geometry unavailable',
                'point': None, 'point_valid': False}
    stored = calibration.get('geometry') or {}
    key_a = calibration.get('geometry_key') or stored.get('geometry_key')
    key_b = current_geometry.get('geometry_key')
    identity_version = calibration.get('identity_version')
    confirmation = calibration.get('identity_confirmation')
    stored_installation = calibration.get('installation_configuration')
    current_installation = None
    if optics is not None:
        try:
            current_installation = installation_configuration_fingerprint(optics)
        except OpticsProfileError:
            current_installation = None
    legacy = (stored.get('geometry_version', 1) < GEOMETRY_VERSION or
              identity_version != CALIBRATION_IDENTITY_VERSION or
              not stored_installation or
              confirmation not in IDENTITY_CONFIRMATIONS)
    if not key_a or key_a != key_b:
        changes = _missing_fields(stored, current_geometry)
        visual_changes = [item for item in changes
                          if item[0] != 'stable_camera_identity_missing']
        if visual_changes:
            reasons = ','.join(item[0] for item in visual_changes)
            return {'state': 'recalibration_required', 'reason': reasons,
                    'message': visual_changes[0][1],
                    'point': None, 'point_valid': False}
        stored_version = stored.get('geometry_version', 1)
        stored_device = stored.get('camera_device_id')
        current_device = current_geometry.get('camera_device_id')
        if legacy:
            return _confirmation_required(
                'legacy_calibration_identity',
                'Saved calibration predates stable camera identity; confirm by recalibrating')
        if stored_device and current_device and stored_device != current_device:
            return {'state': 'recalibration_required',
                    'reason': 'camera_device_id_mismatch',
                    'message': 'Different camera device detected; recalibrate',
                    'point': None, 'point_valid': False}
        if stored_device and not current_device:
            return _confirmation_required(
                'stable_camera_identity_missing',
                'Stable camera identity is unavailable; confirm camera and recalibrate')
        if current_device and not stored_device:
            return _confirmation_required(
                'stored_camera_identity_unverified',
                'Saved calibration has no stable camera identity; confirm by recalibrating')
        if stored_version < GEOMETRY_VERSION:
            return _confirmation_required(
                'legacy_calibration_identity',
                'Saved calibration predates stable camera identity; confirm by recalibrating')
        return {'state': 'recalibration_required',
                'reason': 'geometry_changed',
                'message': 'Camera geometry changed; recalibrate',
                'point': None, 'point_valid': False}
    if (stored_installation and current_installation and
            stored_installation != current_installation):
        return {'state': 'recalibration_required',
                'reason': 'installation_configuration_changed',
                'message': 'Optical installation configuration changed; recalibrate',
                'point': None, 'point_valid': False}
    if legacy:
        return _confirmation_required(
            'legacy_calibration_identity',
            'Saved calibration predates stable camera identity; confirm by recalibrating')
    stored_device = stored.get('camera_device_id')
    current_device = current_geometry.get('camera_device_id')
    if stored_device and current_device and stored_device != current_device:
        return {'state': 'recalibration_required',
                'reason': 'camera_device_id_mismatch',
                'message': 'Different camera device detected; recalibrate',
                'point': None, 'point_valid': False}
    if stored_device and not current_device:
        return _confirmation_required(
            'stable_camera_identity_missing',
            'Stable camera identity is unavailable; confirm camera and recalibrate')
    if current_device and not stored_device:
        return _confirmation_required(
            'stored_camera_identity_unverified',
            'Saved calibration has no stable camera identity; confirm by recalibrating')
    if not stored_device and not current_device:
        if confirmation != IDENTITY_CONFIRMATION_NAME_ONLY:
            return _confirmation_required(
                'stable_camera_identity_missing',
                'Camera has no stable device ID; confirm calibration explicitly')
    point = calibration.get('point')
    return {'state': 'calibrated', 'reason': '',
            'message': 'Calibrated',
            'point': {'x': float(point['x']), 'y': float(point['y'])},
            'point_valid': True}


class OpticsProfileStore(object):
    """Thread-safe JSON store with atomic writes and corruption recovery."""

    def __init__(self, path=None, wall_clock=None):
        self.path = path
        self._wall_clock = wall_clock or time.time
        self._lock = threading.Lock()
        self.recovered = False
        self.recovery_reason = ''
        self.future_schema = False
        self.load_error = ''

    def default_document(self):
        return copy.deepcopy(_default_document())

    def _now_utc(self):
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self._wall_clock()))

    def _write_locked(self, document):
        if not self.path:
            raise OpticsProfileError('config_unavailable',
                                     'LOCALAPPDATA is unavailable for optics profiles')
        document = _validate_document(document)
        directory = os.path.dirname(self.path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        temporary = self.path + '.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(document, stream, indent=2, sort_keys=True, ensure_ascii=True)
                stream.write('\n')
                stream.flush()
                try:
                    os.fsync(stream.fileno())
                except Exception:
                    pass
        except Exception as error:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise OpticsProfileError('config_error', 'cannot write optics config: %s' % error)
        try:
            os.replace(temporary, self.path)
        except Exception as error:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise OpticsProfileError('config_error', 'cannot replace optics config: %s' % error)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _recover_locked(self, reason):
        backup = None
        if self.path and os.path.isfile(self.path):
            backup = self.path + '.corrupt'
            try:
                os.replace(self.path, backup)
            except Exception as error:
                self.recovered = True
                self.recovery_reason = reason
                self.load_error = 'cannot quarantine corrupt config: %s' % error
                return self.default_document()
        document = self.default_document()
        try:
            self._write_locked(document)
        except OpticsProfileError as error:
            self.load_error = error.message
        self.recovered = True
        self.recovery_reason = reason
        return document

    def _load_locked(self):
        self.recovered = False
        self.recovery_reason = ''
        self.future_schema = False
        self.load_error = ''
        if not self.path or not os.path.isfile(self.path):
            return self.default_document()
        try:
            size = os.path.getsize(self.path)
            if size > MAX_JSON_BYTES:
                raise OpticsProfileError('corrupt_config', 'configuration file too large')
            stream = open(self.path, 'rb')
            try:
                raw = stream.read()
            finally:
                stream.close()
            document = json.loads(raw.decode('utf-8'))
            if isinstance(document, dict):
                schema = document.get('schema_version')
                if (isinstance(schema, _INTEGER_TYPES) and not isinstance(schema, bool) and
                        schema > SCHEMA_VERSION):
                    # Never overwrite a newer configuration written by a later version.
                    self.future_schema = True
                    self.load_error = 'unsupported_schema_version'
                    return self.default_document()
            try:
                return _validate_document(document)
            except OpticsProfileError as error:
                return self._recover_locked(error.message)
        except OpticsProfileError as error:
            if error.code == 'corrupt_config':
                return self._recover_locked(error.message)
            self.load_error = error.message
            return self.default_document()
        except Exception as error:
            return self._recover_locked(str(error))

    def _ensure_writable_locked(self):
        if self.future_schema:
            raise OpticsProfileError('unsupported_schema',
                                     'configuration uses a newer schema_version; refusing to modify')

    def _find_profile(self, document, profile_id):
        pid = _clean_id(profile_id)
        if pid is None:
            raise OpticsProfileError('invalid_params', 'profile_id is invalid')
        for profile in document['profiles']:
            if profile['id'] == pid:
                return profile
        raise OpticsProfileError('profile_not_found', 'Unknown optics profile')

    def _resolve_entry(self, profile, current_geometry):
        calibration = profile.get('calibration')
        resolved = resolve_calibration(calibration, current_geometry,
                                       profile.get('optics'))
        geometry = calibration.get('geometry') if isinstance(calibration, dict) else None
        optics_view = _describe_optics(profile.get('optics'))
        stored_identity_source = None
        if isinstance(geometry, dict):
            stored_identity_source = geometry.get('identity_source')
            if stored_identity_source is None:
                stored_identity_source = (IDENTITY_SOURCE_STABLE
                                          if geometry.get('camera_device_id')
                                          else IDENTITY_SOURCE_NAME_ONLY)
        entry = {
            'id': profile['id'],
            'name': profile['name'],
            'calibrated': calibration is not None,
            'state': resolved['state'],
            'reason': resolved['reason'],
            'message': resolved['message'],
            'active_point': resolved['point'],
            'stored_point': calibration.get('point') if isinstance(calibration, dict) else None,
            'normalized': calibration.get('normalized') if isinstance(calibration, dict) else None,
            'calibrated_at_utc': (calibration.get('calibrated_at_utc') or '') if isinstance(calibration, dict) else '',
            'camera_identity': (geometry or {}).get('camera_identity', ''),
            'camera_device_id': (geometry or {}).get('camera_device_id'),
            'identity_source': stored_identity_source or '',
            'connection_generation': ((geometry or {}).get('connection_generation')
                                      if isinstance(geometry, dict) else None),
            'installation_configuration': ((calibration or {}).get('installation_configuration')
                                           if isinstance(calibration, dict) else None),
            'identity_confirmation': ((calibration or {}).get('identity_confirmation')
                                      if isinstance(calibration, dict) else None),
            'identity_version': ((calibration or {}).get('identity_version')
                                 if isinstance(calibration, dict) else None),
            'image_width': (geometry or {}).get('image_width', 0),
            'image_height': (geometry or {}).get('image_height', 0),
            'roi': (geometry or {}).get('roi'),
            'binning': (geometry or {}).get('binning'),
            'coordinate_system': COORDINATE_SYSTEM,
            'coordinate_version': COORDINATE_VERSION,
            'geometry_key': (geometry or {}).get('geometry_key', ''),
            'optics': optics_view,
        }
        return entry

    def describe(self, current_geometry=None):
        if current_geometry is not None:
            try:
                current_geometry = validate_geometry(current_geometry)
            except OpticsProfileError:
                current_geometry = None
        with self._lock:
            document = self._load_locked()
            profiles = [self._resolve_entry(p, current_geometry) for p in document['profiles']]
            active = document['active_profile_id']
            active_entry = None
            for entry in profiles:
                if entry['id'] == active:
                    active_entry = entry
                    break
            active_payload = None
            if active_entry is not None:
                active_payload = {
                    'profile_id': active_entry['id'],
                    'profile_name': active_entry['name'],
                    'state': active_entry['state'],
                    'reason': active_entry['reason'],
                    'message': active_entry['message'],
                    'active_point': copy.deepcopy(active_entry['active_point']),
                    'optics': copy.deepcopy(active_entry['optics']),
                }
            return {
                'schema_version': SCHEMA_VERSION,
                'active_profile_id': active,
                'profiles': profiles,
                'active': active_payload,
                'current_geometry': current_geometry,
                'recovered': bool(self.recovered),
                'recovery_reason': self.recovery_reason,
                'future_schema': bool(self.future_schema),
                'load_error': self.load_error,
            }

    def select(self, profile_id):
        with self._lock:
            document = self._load_locked()
            self._ensure_writable_locked()
            profile = self._find_profile(document, profile_id)
            document['active_profile_id'] = profile['id']
            self._write_locked(document)
            self.recovered = False
            return copy.deepcopy(document)

    def select_eyepiece(self, profile_id, eyepiece_id):
        with self._lock:
            document = self._load_locked()
            self._ensure_writable_locked()
            profile = self._find_profile(document, profile_id)
            eid = _clean_id(eyepiece_id, MAX_EYEPIECE_ID_LEN)
            if eid is None:
                raise OpticsProfileError('invalid_params', 'eyepiece_id is invalid')
            known = [item['id'] for item in profile['optics']['eyepieces']]
            if eid not in known:
                raise OpticsProfileError('eyepiece_not_found', 'Unknown eyepiece')
            profile['optics']['active_eyepiece_id'] = eid
            self._write_locked(document)
            self.recovered = False
            return copy.deepcopy(document)

    def save_calibration(self, profile_id, point, geometry, expected_geometry_key=None):
        current = validate_geometry(geometry)
        if expected_geometry_key is not None and expected_geometry_key != current['geometry_key']:
            raise OpticsProfileError('geometry_changed',
                                     'Camera geometry changed; reopen alignment and recalibrate')
        point = _validate_point(point, current)
        with self._lock:
            document = self._load_locked()
            self._ensure_writable_locked()
            profile = self._find_profile(document, profile_id)
            confirmation = (IDENTITY_CONFIRMATION_STABLE
                            if current.get('identity_source') == IDENTITY_SOURCE_STABLE
                            else IDENTITY_CONFIRMATION_NAME_ONLY)
            calibration = {
                'profile_id': profile['id'],
                'coordinate_system': COORDINATE_SYSTEM,
                'coordinate_version': COORDINATE_VERSION,
                'identity_version': CALIBRATION_IDENTITY_VERSION,
                'identity_confirmation': confirmation,
                'installation_configuration':
                    installation_configuration_fingerprint(profile.get('optics')),
                'geometry': current,
                'geometry_key': current['geometry_key'],
                'point': point,
                'normalized': {
                    'x': round(point['x'] / float(current['image_width']), 6),
                    'y': round(point['y'] / float(current['image_height']), 6),
                },
                'calibrated_at_utc': self._now_utc(),
            }
            profile['calibration'] = calibration
            self._write_locked(document)
            self.recovered = False
            return copy.deepcopy(document)

    def reset_calibration(self, profile_id):
        with self._lock:
            document = self._load_locked()
            self._ensure_writable_locked()
            profile = self._find_profile(document, profile_id)
            profile['calibration'] = None
            self._write_locked(document)
            self.recovered = False
            return copy.deepcopy(document)


_ACTIVE_PROFILE_FIELDS = (
    'id', 'name', 'calibrated', 'state', 'reason', 'message', 'active_point',
    'stored_point', 'calibrated_at_utc', 'camera_identity', 'camera_device_id',
    'identity_source', 'connection_generation', 'image_width',
    'image_height', 'roi', 'binning', 'coordinate_system',
    'coordinate_version', 'geometry_key',
)
# Short wire keys keep worst-case 16 eyepieces inside the firmware's 8 KiB
# JSON response buffer.  The firmware parser accepts both these short keys and
# the original long names.
_COMPACT_EYEPIECE_KEYS = (
    ('i', 'id'), ('n', 'name'), ('f', 'focal_length_mm'), ('a', 'afov_deg'),
    ('s', 'field_stop_mm'), ('q', 'quick'), ('k', 'quick_order'),
    ('u', 'active'), ('m', 'magnification'), ('t', 'tfov_deg'),
    ('e', 'estimated'), ('p', 'exit_pupil_mm'),
)


def wire_describe(described):
    """Compact wire-safe form of ``describe`` for the ESP32 8 KiB link body.

    The ESP32 only needs full calibration/geometry fields for the active
    profile, full eyepiece metrics for its active eyepieces, and id/name state
    for profile switching.  Worst-case configured limits (16 profiles x 16
    eyepieces with maximum-length names/ids) stay below the firmware's 8 KiB
    JSON response buffer.  Non-wire callers keep using ``describe``.
    """
    if not isinstance(described, dict):
        return {'schema_version': SCHEMA_VERSION, 'active_profile_id': '',
                'profiles': [], 'current_geometry': None, 'recovered': False,
                'recovery_reason': '', 'future_schema': False, 'load_error': '',
                'active': None}
    active_id = described.get('active_profile_id')
    profiles = []
    active_out = None
    for profile in described.get('profiles', []):
        if not isinstance(profile, dict):
            continue
        is_active = profile.get('id') == active_id
        if is_active:
            item = {}
            for key in _ACTIVE_PROFILE_FIELDS:
                if key in profile:
                    item[key] = copy.deepcopy(profile.get(key))
        else:
            item = {
                'id': profile.get('id'),
                'name': profile.get('name'),
                'calibrated': bool(profile.get('calibrated')),
                'state': profile.get('state') or '',
            }
        profiles.append(item)
        if is_active:
            optics = profile.get('optics') or {}
            eyepieces = []
            for ep in optics.get('eyepieces') or []:
                if not isinstance(ep, dict):
                    continue
                eyepieces.append({short: copy.deepcopy(ep.get(long))
                                  for short, long in _COMPACT_EYEPIECE_KEYS
                                  if long in ep})
            active_out = {
                'profile_id': profile.get('id'),
                'profile_name': profile.get('name'),
                'state': profile.get('state'),
                'reason': profile.get('reason'),
                'message': profile.get('message'),
                'active_point': copy.deepcopy(profile.get('active_point')),
                'telescope_aperture_mm': optics.get('telescope_aperture_mm'),
                'effective_focal_length_mm': optics.get('effective_focal_length_mm'),
                'focal_length_multiplier': optics.get('focal_length_multiplier'),
                'pixel_scale_arcsec_per_px': optics.get('pixel_scale_arcsec_per_px'),
                'active_eyepiece_id': optics.get('active_eyepiece_id') or '',
                'eyepieces': eyepieces,
            }
    return {
        'schema_version': SCHEMA_VERSION,
        'active_profile_id': active_id,
        'profiles': profiles,
        'active': active_out,
        'current_geometry': copy.deepcopy(described.get('current_geometry')),
        'recovered': bool(described.get('recovered')),
        'recovery_reason': described.get('recovery_reason') or '',
        'future_schema': bool(described.get('future_schema')),
        'load_error': described.get('load_error') or '',
    }
