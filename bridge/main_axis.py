"""Phase 15D read-only main-optical-axis J2000 resolver.

Pure standard-library Python (compatible with CPython and SharpCap's
IronPython).  This module performs no device, camera, mount or write calls.
It only validates already-collected trusted inputs and computes
the main-scope optical-axis sky coordinate from a fresh solve's invertible
J2000 TAN WCS.

Coordinate model
----------------
Phase 06 calibration stores the main-axis position as a ``camera_frame_px_v1``
pixel: zero-based pixel-centre coordinates in the current camera frame, after
ROI and binning have already been applied.  The calibration point must never
be cropped or binned again.

Strict WCS headers must explicitly declare:
- ``PIXEL_ORIGIN``: ``0-based`` (SharpCap camera frame) or ``1-based-fits``;
- ``PIXEL_CENTER``: ``center`` (reject corner-referenced headers);
- ``PIXEL_Y_AXIS``: ``down`` (SharpCap camera frame) or ``up`` (FITS sky);
- ``CTYPE1`` / ``CTYPE2``: exactly ``RA---TAN`` / ``DEC--TAN``;
- ``CUNIT1`` / ``CUNIT2``: degrees;
- ``RADESYS`` / ``EQUINOX`` / ``EPOCH``: an explicit J2000 declaration;
- ``NAXIS1`` / ``NAXIS2`` matching the current frame width/height;
- finite ``CD1_1``..``CD2_2``, ``CRPIX1/2`` and ``CRVAL1/2`` with an
  invertible CD matrix.

The explicit pixel-origin/centre/y-axis declarations are deliberate: absence
is rejected rather than guessed, and no arbitrary +/-1, repeated crop, repeated
binning or y-flip is ever applied.  Conversion to the repository's zero-based,
y-down camera frame happens only here, once, from the declared conventions.
SharpCap's raw ``GetCDHeaderInfo(J2000)`` output omits these declarations and
also includes auxiliary ``CDELT1/2`` and ``CROTA1/2`` values; the adapter uses
:func:`adapt_sharpcap_provider_header` to build a strict-contract copy (adding
only SharpCap's verified 0-based, pixel-center, y-down camera-frame convention
and removing only the auxiliary legacy keys when a complete CD matrix exists)
before this resolver validates it.  Raw headers passed to this module are
still rejected.

Trusted binding
---------------
The caller supplies ``described`` (``optics_store.describe(geometry)``),
current ``geometry`` and ``frame`` metadata, a ``solution_validity`` snapshot,
an ``annotation.identify`` solution binding, the provider WCS header, and
mapping evidence from the same solve job's ``SolveResults.MappingData``.
SharpCap's ``GetCDHeaderInfo(J2000)`` provider exposes no solve identifier, so
the evidence must agree with the provider WCS at least at three non-collinear
pixel samples inside the current frame.  ``MappingData.MapCoordinate`` is used
only as a forward sky-to-pixel cross-check; it is never used as an inverse.
An overlay-only mapping, a missing provider WCS or unprovable agreement is
rejected with the display message ``Sync unavailable - no trusted WCS``.

The solver returns unrounded ``(ra_hours, dec_deg, "J2000")``.  Phase 15E
remains responsible for the single driver-epoch conversion and for any write.

Pure input contract
-------------------
``resolve_main_axis_j2000(inputs)`` accepts one dict with:
- ``described``: current ``OpticsProfileStore.describe(geometry)`` result;
- ``geometry``: current validated geometry (with stable camera device id and
  connection generation);
- ``frame``: current frame metadata (camera, frame_index, frame_end_utc,
  width, height, bit_depth, colour_space, binning, crop, and optional
  orientation_deg/mirror);
- ``validity``: current ``SolveValidityTracker`` snapshot (must be FRESH);
- ``solution``: identify-job binding (job_id, purpose='Annotation',
  solution_id, state='succeeded', success=True, camera_id, camera_device_id,
  connection_generation, geometry_key, profile_id, optics_generation,
  calibration_digest, installation_configuration, orientation_deg, mirror,
  wcs_source='PixelPositionProvider.GetCDHeaderInfo(J2000)');
- ``header``: strict WCS header (see coordinate model above);
- ``mapping_evidence``: same-job SolveResults.MappingData samples with
  metadata matching ``solution`` and at least three non-collinear points
  (x, y, ra_deg, dec_deg, mapped_x, mapped_y);
- ``optics_generation``: caller-maintained integer incremented on any profile
  selection, calibration save/reset or optical installation change;
- ``wcs_source`` and optional ``provider_can_map``/``wcs_reason``.

The caller must capture the calibration digest with
:func:`main_axis_calibration_digest` when the solve starts.  This module never
opens devices or mutates profiles, and every rejection carries the same
short display message ``Sync unavailable -- no trusted WCS`` (with an em dash).
"""
import copy
import hashlib
import json
import math

from bridge.eyepiece_fov import angular_separation_deg, pixel_to_world, wcs_values, world_to_pixel
from bridge.optics_profiles import (
    CALIBRATION_IDENTITY_VERSION, COORDINATE_SYSTEM, COORDINATE_VERSION,
    IDENTITY_CONFIRMATION_STABLE, IDENTITY_SOURCE_STABLE,
    OpticsProfileError, installation_configuration_fingerprint,
    validate_geometry,
)
from bridge.solve_validity import (
    SOLUTION_GEOMETRY_FIELDS, frame_binding, solution_geometry_key,
)

MAIN_AXIS_SCHEMA_VERSION = 1
MAIN_AXIS_EPOCH = 'J2000'
SYNC_UNAVAILABLE_MESSAGE = 'Sync unavailable \u2014 no trusted WCS'
ALLOWED_WCS_SOURCE = 'PixelPositionProvider.GetCDHeaderInfo(J2000)'
ALLOWED_MAPPING_SOURCE = 'SolveResults.MappingData'

WCS_ORIGIN_ZERO = '0-based'
WCS_ORIGIN_FITS = '1-based-fits'
WCS_PIXEL_CENTER = 'center'
WCS_Y_AXIS_CAMERA = 'down'
WCS_Y_AXIS_UP = 'up'

MIN_EVIDENCE_POINTS = 3
MAX_EVIDENCE_POINTS = 64
EVIDENCE_MAX_PIXEL_ERROR = 0.25
EVIDENCE_MAX_SKY_ARCSEC = 0.5
EVIDENCE_MIN_AREA_RATIO = 1e-6
CD_MIN_RELATIVE_DET = 1e-12
ROUNDTRIP_MAX_ERROR_PX = 1e-4

MAPPING_EVIDENCE_LIMITATION = (
    'SharpCap PixelPositionProvider.GetCDHeaderInfo(J2000) exposes no solve '
    'identifier and its TAN WCS can differ from SharpCap\'s distortion-aware '
    'solve MappingData away from the frame center.  Same-solve binding relies '
    'on agreement between the provider WCS and the identify job '
    'SolveResults.MappingData at sampled non-collinear points clustered near '
    'the frame center, plus FRESH validity and camera/geometry/config bindings. '
    'Sampling cannot prove agreement between or outside sample points and '
    'cannot prove the star field was absolutely stationary; a different '
    'solution outside the samples or an unobserved manual move within the '
    'short TTL would not be detected.')

TRUST_BASIS = ('read_only_pure_math_ttl_geometry_known_invalidations_'
               'and_sampled_mapping_consistency')


class MainAxisError(Exception):
    """Typed rejection raised inside the pure resolver (never shown as stack)."""

    def __init__(self, code, detail=''):
        Exception.__init__(self, str(detail or code))
        self.code = str(code)
        self.detail = str(detail or code)


def _is_bool(value):
    return isinstance(value, bool)


def _finite(value, allow_string=False):
    if _is_bool(value):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif allow_string and isinstance(value, str):
        try:
            number = float(value.strip())
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def _positive_int(value):
    if _is_bool(value) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _header_int(value):
    if _is_bool(value):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _token(value):
    if value is None:
        return ''
    return str(value).strip().upper()


def _normalised_token(value):
    return _token(value).replace('_', '-').replace(' ', '-')


def _normalise_binning(value):
    if value is None or _is_bool(value):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return int(value) if float(value).is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
        return text.lower() or None
    return None


def _validate_j2000_declaration(header):
    radesys = _token(header.get('RADESYS'))
    if radesys and radesys not in ('ICRS', 'FK5'):
        raise MainAxisError('wcs_epoch_unsupported',
                            'RADESYS must be ICRS or FK5 for J2000')
    equinox_present = 'EQUINOX' in header and header.get('EQUINOX') not in (None, '')
    equinox = None
    if equinox_present:
        equinox = _finite(header.get('EQUINOX'), allow_string=True)
        if equinox is None:
            raise MainAxisError('wcs_epoch_invalid', 'EQUINOX is not finite')
        if abs(equinox - 2000.0) > 1e-9:
            raise MainAxisError('wcs_epoch_unsupported',
                                'EQUINOX must be J2000 (2000.0)')
    epoch_present = 'EPOCH' in header and header.get('EPOCH') not in (None, '')
    epoch_j2000 = False
    if epoch_present:
        raw = header.get('EPOCH')
        if isinstance(raw, str):
            text = raw.strip().upper().replace(' ', '')
            if text in ('J2000', 'J2000.0'):
                epoch_j2000 = True
            else:
                try:
                    epoch_j2000 = abs(float(text) - 2000.0) <= 1e-9
                except ValueError:
                    epoch_j2000 = False
        else:
            value = _finite(raw, allow_string=False)
            epoch_j2000 = value is not None and abs(value - 2000.0) <= 1e-9
        if not epoch_j2000:
            raise MainAxisError('wcs_epoch_unsupported',
                                'EPOCH must be J2000')
    if not radesys and not equinox_present and not epoch_j2000:
        raise MainAxisError('wcs_epoch_unavailable',
                            'WCS must explicitly declare J2000 epoch/frame')
    if radesys == 'FK5' and not equinox_present and not epoch_j2000:
        raise MainAxisError('wcs_epoch_unavailable',
                            'FK5 WCS lacks a J2000 EQUINOX/EPOCH')
    return {'RADESYS': radesys or 'FK5', 'EQUINOX': 2000.0, 'EPOCH': 'J2000'}


SHARPCAP_PROVIDER_AUXILIARY_KEYS = ('CDELT1', 'CDELT2', 'CROTA1', 'CROTA2')


def adapt_sharpcap_provider_header(header, width, height):
    """Return a strict-contract copy of SharpCap's raw provider WCS header.

    SharpCap 4.1 ``PixelPositionProvider.GetCDHeaderInfo(J2000)`` emits an
    explicit CD/TAN matrix, CRPIX/CRVAL, CTYPE/CUNIT/RADESYS and auxiliary
    ``CDELT1``/``CDELT2``/``CROTA1``/``CROTA2`` members, but no ``NAXIS1``/
    ``NAXIS2`` or pixel convention declarations.  SharpCap camera-frame pixel
    coordinates are verified 0-based, pixel-center and y-down.  This adapter
    copies the header, drops only those auxiliary legacy keys when a complete
    explicit CD matrix is present (no PC matrix), and fills only missing frame
    size/convention fields.  Any supplied declaration is preserved and left
    for ``normalize_wcs_header`` to validate; it is never overwritten here.
    """
    if not isinstance(header, dict):
        return header
    adapted = dict(header)
    if (all(key in adapted for key in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2'))
            and not any(key in adapted
                        for key in ('PC1_1', 'PC1_2', 'PC2_1', 'PC2_2'))):
        for key in SHARPCAP_PROVIDER_AUXILIARY_KEYS:
            adapted.pop(key, None)
    if 'NAXIS1' not in adapted:
        adapted['NAXIS1'] = width
    if 'NAXIS2' not in adapted:
        adapted['NAXIS2'] = height
    if 'PIXEL_ORIGIN' not in adapted:
        adapted['PIXEL_ORIGIN'] = WCS_ORIGIN_ZERO
    if 'PIXEL_CENTER' not in adapted:
        adapted['PIXEL_CENTER'] = WCS_PIXEL_CENTER
    if 'PIXEL_Y_AXIS' not in adapted:
        adapted['PIXEL_Y_AXIS'] = WCS_Y_AXIS_CAMERA
    return adapted


def normalize_wcs_header(header, width, height):
    """Validate and normalise a strict J2000 TAN header into zero-based camera pixels.

    Returns a scalar header dict compatible with ``eyepiece_fov.wcs_values``
    (0-based, y-down camera-frame pixels, CD in degrees/pixel).  Raises
    :class:`MainAxisError` for any missing, ambiguous or unsupported field.
    """
    if not isinstance(header, dict):
        raise MainAxisError('wcs_header_missing', 'WCS header is not an object')
    width_int = _positive_int(width)
    height_int = _positive_int(height)
    if width_int is None or height_int is None:
        raise MainAxisError('frame_size_invalid', 'frame dimensions are invalid')
    if any(key in header for key in ('CDELT1', 'CDELT2', 'PC1_1', 'PC1_2',
                                     'PC2_1', 'PC2_2')):
        raise MainAxisError('wcs_representation_unsupported',
                            'only an explicit CD matrix is supported')
    origin_raw = header.get('PIXEL_ORIGIN')
    if origin_raw is None:
        raise MainAxisError('wcs_pixel_origin_undeclared',
                            'PIXEL_ORIGIN must be declared')
    origin = _normalised_token(origin_raw).lower()
    if origin in ('0-based', 'zero-based', '0based'):
        one_based = False
    elif origin in ('1-based-fits', '1-based', 'fits-1based', '1based'):
        one_based = True
    else:
        raise MainAxisError('wcs_pixel_origin_unsupported',
                            'PIXEL_ORIGIN must be 0-based or 1-based-fits')
    center_raw = header.get('PIXEL_CENTER')
    if center_raw is None:
        raise MainAxisError('wcs_pixel_center_undeclared',
                            'PIXEL_CENTER must be declared')
    center = _normalised_token(center_raw).lower()
    if center not in ('center', 'pixel-center'):
        raise MainAxisError('wcs_pixel_center_unsupported',
                            'CRPIX must reference pixel centers')
    yaxis_raw = header.get('PIXEL_Y_AXIS')
    if yaxis_raw is None:
        raise MainAxisError('wcs_y_axis_undeclared',
                            'PIXEL_Y_AXIS must be declared')
    yaxis = _token(yaxis_raw).lower()
    if yaxis not in (WCS_Y_AXIS_CAMERA, WCS_Y_AXIS_UP):
        raise MainAxisError('wcs_y_axis_unsupported',
                            'PIXEL_Y_AXIS must be down or up')
    y_up = yaxis == WCS_Y_AXIS_UP

    ctype1 = _normalised_token(header.get('CTYPE1'))
    ctype2 = _normalised_token(header.get('CTYPE2'))
    if not ctype1 or not ctype2:
        raise MainAxisError('wcs_projection_undeclared',
                            'CTYPE1/CTYPE2 must be declared')
    if ctype1 != 'RA---TAN' or ctype2 != 'DEC--TAN':
        raise MainAxisError('wcs_projection_unsupported',
                            'only RA---TAN / DEC--TAN is supported')
    cunit1 = _token(header.get('CUNIT1'))
    cunit2 = _token(header.get('CUNIT2'))
    if cunit1 not in ('DEG', 'DEGREE', 'DEGREES') or cunit2 not in ('DEG', 'DEGREE', 'DEGREES'):
        raise MainAxisError('wcs_units_unsupported',
                            'CUNIT1/CUNIT2 must be degrees')
    epoch_meta = _validate_j2000_declaration(header)

    naxis1 = _header_int(header.get('NAXIS1'))
    naxis2 = _header_int(header.get('NAXIS2'))
    if naxis1 is None or naxis2 is None:
        raise MainAxisError('wcs_dimensions_unavailable',
                            'NAXIS1/NAXIS2 must be declared')
    if naxis1 != width_int or naxis2 != height_int:
        raise MainAxisError('wcs_dimensions_mismatch',
                            'WCS dimensions do not match the current frame')

    names = ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2',
             'CRPIX1', 'CRPIX2', 'CRVAL1', 'CRVAL2')
    values = {}
    for name in names:
        if name not in header:
            raise MainAxisError('wcs_field_missing', '%s is required' % name)
        number = _finite(header.get(name), allow_string=True)
        if number is None:
            raise MainAxisError('wcs_value_nonfinite', '%s is not finite' % name)
        values[name] = number
    if not 0.0 <= values['CRVAL1'] < 360.0:
        raise MainAxisError('wcs_crval_out_of_range',
                            'CRVAL1 must be in [0, 360) degrees')
    if not -90.0 <= values['CRVAL2'] <= 90.0:
        raise MainAxisError('wcs_crval_out_of_range',
                            'CRVAL2 must be in [-90, 90] degrees')
    det = values['CD1_1'] * values['CD2_2'] - values['CD1_2'] * values['CD2_1']
    norm = max(abs(values['CD1_1']), abs(values['CD1_2']),
               abs(values['CD2_1']), abs(values['CD2_2']))
    if not math.isfinite(det) or norm == 0.0:
        raise MainAxisError('wcs_cd_singular', 'CD matrix is singular')
    if abs(det) <= CD_MIN_RELATIVE_DET * norm * norm:
        raise MainAxisError('wcs_cd_singular',
                            'CD matrix is singular or non-invertible')

    crpix1 = values['CRPIX1'] - (1.0 if one_based else 0.0)
    crpix2_zero_based = values['CRPIX2'] - (1.0 if one_based else 0.0)
    cd12 = values['CD1_2']
    cd22 = values['CD2_2']
    if y_up:
        crpix2 = float(height_int - 1) - crpix2_zero_based
        cd12 = -cd12
        cd22 = -cd22
    else:
        crpix2 = crpix2_zero_based
    if not (math.isfinite(crpix1) and math.isfinite(crpix2)):
        raise MainAxisError('wcs_value_nonfinite', 'normalised CRPIX is not finite')

    normalised = dict(header)
    normalised.update({
        'NAXIS1': width_int, 'NAXIS2': height_int,
        'CD1_1': values['CD1_1'], 'CD1_2': cd12,
        'CD2_1': values['CD2_1'], 'CD2_2': cd22,
        'CRPIX1': crpix1, 'CRPIX2': crpix2,
        'CRVAL1': values['CRVAL1'], 'CRVAL2': values['CRVAL2'],
        'PIXEL_ORIGIN': WCS_ORIGIN_ZERO,
        'PIXEL_CENTER': WCS_PIXEL_CENTER,
        'PIXEL_Y_AXIS': WCS_Y_AXIS_CAMERA,
        'CTYPE1': 'RA---TAN', 'CTYPE2': 'DEC--TAN',
        'CUNIT1': 'deg', 'CUNIT2': 'deg',
        'RADESYS': epoch_meta['RADESYS'],
        'EQUINOX': epoch_meta['EQUINOX'],
    })
    if wcs_values(normalised, width_int, height_int) is None:
        raise MainAxisError('wcs_invalid', 'normalised WCS is not usable')
    return normalised


def _select_active_entry(described, geometry):
    if not isinstance(described, dict):
        raise MainAxisError('optics_description_unavailable',
                            'optics description is not an object')
    if described.get('recovered') or described.get('future_schema') or described.get('load_error'):
        raise MainAxisError('optics_store_untrusted',
                            'optics store recovered/load error or future schema')
    active_id = described.get('active_profile_id')
    if not isinstance(active_id, str) or not active_id:
        raise MainAxisError('no_active_profile', 'active_profile_id is missing')
    profiles = described.get('profiles')
    if not isinstance(profiles, list):
        raise MainAxisError('profiles_unavailable', 'profiles list is missing')
    matches = [item for item in profiles
               if isinstance(item, dict) and item.get('id') == active_id]
    if not matches:
        raise MainAxisError('active_profile_missing', 'active profile not found')
    if len(matches) != 1:
        raise MainAxisError('active_profile_ambiguous', 'active profile duplicated')
    entry = matches[0]
    current = described.get('current_geometry')
    if not isinstance(current, dict):
        raise MainAxisError('current_geometry_unavailable',
                            'described current_geometry is missing')
    for key in ('geometry_key', 'camera_identity', 'camera_device_id',
                'image_width', 'image_height', 'roi', 'binning',
                'coordinate_system', 'coordinate_version'):
        if current.get(key) != geometry.get(key):
            raise MainAxisError('current_geometry_mismatch',
                                'described geometry does not match current geometry')
    return active_id, entry


def _calibration_digest_payload(entry):
    point = entry.get('active_point')
    point_tuple = None
    if isinstance(point, dict):
        x = _finite(point.get('x'))
        y = _finite(point.get('y'))
        if x is not None and y is not None:
            point_tuple = (x, y)
    return {
        'profile_id': entry.get('id'),
        'state': entry.get('state'),
        'active_point': point_tuple,
        'calibrated_at_utc': entry.get('calibrated_at_utc'),
        'geometry_key': entry.get('geometry_key'),
        'camera_identity': entry.get('camera_identity'),
        'camera_device_id': entry.get('camera_device_id'),
        'identity_source': entry.get('identity_source'),
        'identity_confirmation': entry.get('identity_confirmation'),
        'identity_version': entry.get('identity_version'),
        'installation_configuration': entry.get('installation_configuration'),
        'coordinate_system': entry.get('coordinate_system'),
        'coordinate_version': entry.get('coordinate_version'),
    }


def main_axis_calibration_digest(described, geometry):
    """Stable digest of the active profile's main-axis calibration binding.

    Bind this digest at identify start; a profile change, recalibration,
    identity change or geometry change changes the current digest and makes an
    old solve unsuitable for sync.
    """
    try:
        geom = validate_geometry(geometry)
    except OpticsProfileError as error:
        raise MainAxisError('geometry_unavailable', error.code)
    if not isinstance(geometry, dict) or geometry.get('geometry_key') != geom['geometry_key']:
        raise MainAxisError('geometry_unavailable', 'geometry key is missing or stale')
    _active_id, entry = _select_active_entry(described, geom)
    payload = _calibration_digest_payload(entry)
    text = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True)
    return 'mainaxis-cal-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:24]


def _frame_capture(frame):
    if not isinstance(frame, dict):
        raise MainAxisError('frame_unavailable', 'frame metadata is not an object')
    orientation_raw = frame.get('orientation_deg')
    orientation = None
    if orientation_raw is not None:
        orientation = _finite(orientation_raw)
        if orientation is None:
            raise MainAxisError('capture_binding_invalid',
                                'frame orientation_deg is not finite')
    mirror_raw = frame.get('mirror')
    mirror = None
    if mirror_raw is not None:
        if not isinstance(mirror_raw, bool):
            raise MainAxisError('capture_binding_invalid',
                                'frame mirror must be boolean')
        mirror = mirror_raw
    try:
        _frame_id, binding = frame_binding(frame, orientation_deg=orientation,
                                           mirror=mirror)
        geometry_key = solution_geometry_key(frame)
    except Exception as error:
        code = getattr(error, 'code', 'frame_unavailable')
        raise MainAxisError('frame_unavailable', code)
    return orientation, mirror, binding, geometry_key


def _check_frame_matches_geometry(frame, geometry):
    width = geometry['image_width']
    height = geometry['image_height']
    if frame.get('camera') != geometry['camera_identity']:
        raise MainAxisError('camera_changed', 'frame camera differs from calibration camera')
    if frame.get('width') != width or frame.get('height') != height:
        raise MainAxisError('geometry_changed', 'frame dimensions differ from calibration')
    frame_binning = _normalise_binning(frame.get('binning'))
    if frame_binning is None and geometry.get('binning') == 1:
        # Cameras such as SharpCap's Test Camera expose no Binning control:
        # frame metadata reports None while optics_profiles.geometry_from_frame
        # records the stable fixed binning 1 for that camera.
        frame_binning = 1
    if frame_binning != geometry.get('binning'):
        raise MainAxisError('geometry_changed', 'frame binning differs from calibration')
    crop = frame.get('crop')
    if (not isinstance(crop, (list, tuple)) or len(crop) != 4 or
            any(_is_bool(item) or not isinstance(item, int) for item in crop)):
        raise MainAxisError('geometry_changed', 'frame crop metadata is invalid')
    roi = geometry.get('roi') or {}
    if crop[0] != roi.get('x') or crop[1] != roi.get('y') or crop[2] != width or crop[3] != height:
        raise MainAxisError('geometry_changed', 'frame ROI differs from calibration')
    if 'camera_device_id' in frame and frame.get('camera_device_id') not in (None, ''):
        if frame.get('camera_device_id') != geometry.get('camera_device_id'):
            raise MainAxisError('camera_changed', 'frame device id differs from geometry')
    if 'connection_generation' in frame and frame.get('connection_generation') is not None:
        if frame.get('connection_generation') != geometry.get('connection_generation'):
            raise MainAxisError('camera_reconnected',
                                'frame connection generation differs from geometry')


def _check_geometry_object(geometry):
    try:
        geom = validate_geometry(geometry)
    except OpticsProfileError as error:
        raise MainAxisError('geometry_unavailable', error.code)
    if not isinstance(geometry, dict) or geometry.get('geometry_key') != geom['geometry_key']:
        raise MainAxisError('geometry_unavailable', 'geometry_key is missing or stale')
    if geom.get('identity_source') != IDENTITY_SOURCE_STABLE or not geom.get('camera_device_id'):
        raise MainAxisError('camera_identity_untrusted',
                            'stable camera device id is required')
    if geom.get('connection_generation') is None:
        raise MainAxisError('connection_generation_unavailable',
                            'current connection generation is unavailable')
    return geom


def _check_profile_and_point(described, geometry):
    active_id, entry = _select_active_entry(described, geometry)
    state = entry.get('state')
    if state != 'calibrated':
        reason = entry.get('reason') or 'profile_not_calibrated'
        if state == 'confirmation_required':
            code = 'confirmation_required'
        elif state == 'recalibration_required':
            code = 'recalibration_required'
        elif state == 'uncalibrated':
            code = 'profile_uncalibrated'
        else:
            code = 'profile_not_calibrated'
        raise MainAxisError(code, str(reason))
    if entry.get('calibrated') is not True or entry.get('reason') not in (None, ''):
        raise MainAxisError('profile_not_calibrated',
                            'calibrated state is inconsistent')
    point = entry.get('active_point')
    if not isinstance(point, dict):
        raise MainAxisError('active_point_unavailable',
                            'active_point is missing; no fallback point is allowed')
    x = _finite(point.get('x'))
    y = _finite(point.get('y'))
    if x is None or y is None:
        raise MainAxisError('active_point_invalid',
                            'active_point x/y must be finite numbers')
    if not (0.0 <= x < float(geometry['image_width']) and
            0.0 <= y < float(geometry['image_height'])):
        raise MainAxisError('active_point_out_of_bounds',
                            'active_point is outside the current camera frame')
    if entry.get('identity_version') != CALIBRATION_IDENTITY_VERSION:
        raise MainAxisError('camera_identity_untrusted',
                            'legacy calibration identity version')
    if entry.get('identity_source') != IDENTITY_SOURCE_STABLE:
        raise MainAxisError('camera_identity_untrusted',
                            'stable camera device identity is required')
    if entry.get('identity_confirmation') != IDENTITY_CONFIRMATION_STABLE:
        raise MainAxisError('camera_identity_untrusted',
                            'calibration identity was not confirmed with a stable device id')
    device_id = entry.get('camera_device_id')
    if (not isinstance(device_id, str) or not device_id.strip() or
            device_id != geometry.get('camera_device_id')):
        raise MainAxisError('camera_identity_untrusted',
                            'calibration camera device id does not match current camera')
    if entry.get('camera_identity') != geometry.get('camera_identity'):
        raise MainAxisError('camera_changed', 'calibration camera name does not match current camera')
    if (entry.get('coordinate_system') != COORDINATE_SYSTEM or
            entry.get('coordinate_version') != COORDINATE_VERSION):
        raise MainAxisError('calibration_schema_untrusted',
                            'calibration coordinate schema is unsupported')
    if entry.get('geometry_key') != geometry.get('geometry_key'):
        raise MainAxisError('geometry_changed', 'calibration geometry key differs from current geometry')
    for key in ('image_width', 'image_height', 'roi', 'binning'):
        if entry.get(key) != geometry.get(key):
            raise MainAxisError('geometry_changed',
                                'calibration %s differs from current geometry' % key)
    stored_install = entry.get('installation_configuration')
    if not isinstance(stored_install, str) or not stored_install:
        raise MainAxisError('installation_changed',
                            'calibration installation configuration is unavailable')
    try:
        current_install = installation_configuration_fingerprint(entry.get('optics'))
    except Exception:
        raise MainAxisError('installation_changed',
                            'current optics installation configuration is invalid')
    if stored_install != current_install:
        raise MainAxisError('installation_changed',
                            'optical installation configuration changed')
    return active_id, entry, {'x': x, 'y': y}, stored_install


def _check_solution(solution, geometry, active_id, optics_generation,
                    current_install, described, orientation, mirror):
    if not isinstance(solution, dict):
        raise MainAxisError('solution_unavailable', 'solve binding is missing')
    job_id = solution.get('job_id')
    solution_id = solution.get('solution_id')
    if not isinstance(job_id, str) or not job_id.strip():
        raise MainAxisError('solution_unavailable', 'identify job_id is missing')
    if not isinstance(solution_id, str) or not solution_id.strip():
        raise MainAxisError('solution_unavailable', 'solution_id is missing')
    if solution.get('state') != 'succeeded' or solution.get('success') is not True:
        raise MainAxisError('solution_not_succeeded',
                            'solve job is not a successful annotation identify job')
    if solution.get('purpose') != 'Annotation':
        raise MainAxisError('wrong_solve_purpose',
                            'solve job is not bound to Annotation identify')
    if solution.get('camera_id') != geometry.get('camera_identity'):
        raise MainAxisError('camera_changed', 'solve camera differs from current camera')
    if solution.get('camera_device_id') != geometry.get('camera_device_id'):
        raise MainAxisError('camera_identity_untrusted',
                            'solve camera device id differs from current camera')
    if solution.get('connection_generation') != geometry.get('connection_generation'):
        raise MainAxisError('camera_reconnected',
                            'camera connection generation changed since solve start')
    if solution.get('geometry_key') != geometry.get('geometry_key'):
        raise MainAxisError('geometry_changed', 'solve geometry differs from current geometry')
    if solution.get('profile_id') != active_id:
        raise MainAxisError('profile_changed', 'solve profile differs from active profile')
    if solution.get('optics_generation') != optics_generation:
        raise MainAxisError('optics_changed',
                            'optics profile/calibration generation changed since solve start')
    if solution.get('installation_configuration') != current_install:
        raise MainAxisError('installation_changed',
                            'optical installation changed since solve start')
    try:
        current_digest = main_axis_calibration_digest(described, geometry)
    except MainAxisError:
        raise
    if solution.get('calibration_digest') != current_digest:
        raise MainAxisError('calibration_changed',
                            'main-axis calibration changed since solve start')
    sol_orientation = solution.get('orientation_deg')
    if sol_orientation is not None:
        sol_orientation = _finite(sol_orientation)
        if sol_orientation is None:
            raise MainAxisError('capture_binding_invalid',
                                'solve orientation_deg is not finite')
    sol_mirror = solution.get('mirror')
    if sol_mirror is not None and not isinstance(sol_mirror, bool):
        raise MainAxisError('capture_binding_invalid', 'solve mirror must be boolean')
    if sol_orientation != orientation or sol_mirror != mirror:
        raise MainAxisError('capture_changed',
                            'capture orientation/mirror changed since solve start')
    if solution.get('wcs_source') != ALLOWED_WCS_SOURCE:
        raise MainAxisError('wcs_source_untrusted',
                            'solve WCS source is not the trusted J2000 provider WCS')
    return job_id, solution_id


def _check_validity(validity, geometry, solution, orientation, mirror, binding,
                    frame_geometry_key):
    if not isinstance(validity, dict):
        raise MainAxisError('validity_unavailable', 'solution validity snapshot is missing')
    state = validity.get('state')
    if state != 'FRESH':
        reason = validity.get('invalidated_reason') or validity.get('reason')
        if state == 'SOLVING':
            raise MainAxisError('solution_in_progress', str(reason or 'solve in progress'))
        if state == 'STALE':
            raise MainAxisError(str(reason or 'solution_stale'),
                                'solve validity is STALE: %s' % (reason or 'stale'))
        if state == 'FAILED':
            raise MainAxisError('solution_failed', str(reason or 'solve failed'))
        if state == 'NO_SOLUTION':
            raise MainAxisError('no_solution', 'no solve solution is available')
        raise MainAxisError('solution_not_fresh', str(state or 'unknown state'))
    if validity.get('reason') not in (None, '') or validity.get('invalidated_reason') not in (None, ''):
        raise MainAxisError(str(validity.get('invalidated_reason') or validity.get('reason')),
                            'fresh validity snapshot carries an invalidation reason')
    if validity.get('historical') is True:
        raise MainAxisError('solution_stale', 'historical solution cannot be used')
    if validity.get('usable_for_overlay') is False:
        raise MainAxisError('solution_not_fresh', 'solution is not marked usable')
    if str(validity.get('solution_id')) != str(solution.get('solution_id')):
        raise MainAxisError('solution_mismatch',
                            'validity solution_id does not match solve job binding')
    if validity.get('geometry_key') != frame_geometry_key:
        raise MainAxisError('geometry_changed',
                            'validity geometry key differs from current frame geometry')
    try:
        expires = validity.get('expires_in_seconds')
        if expires is not None and _finite(expires) is not None and float(expires) <= 0.0:
            raise MainAxisError('validity_timeout', 'solve validity has expired')
        age = validity.get('age_seconds')
        ttl = validity.get('ttl_seconds')
        if age is not None and ttl is not None:
            if float(age) >= float(ttl):
                raise MainAxisError('validity_timeout', 'solve age exceeds TTL')
    except (TypeError, ValueError):
        raise MainAxisError('validity_unavailable', 'validity timing fields are invalid')
    image = validity.get('image_identity')
    if not isinstance(image, dict):
        raise MainAxisError('image_identity_unavailable',
                            'validity image identity is missing')
    for field in SOLUTION_GEOMETRY_FIELDS:
        if image.get(field) != binding.get(field):
            if field == 'camera_id':
                raise MainAxisError('camera_changed', 'solve image camera differs from current frame')
            raise MainAxisError('geometry_changed',
                                'solve image %s differs from current frame' % field)
    if image.get('orientation_deg') != orientation or image.get('mirror') != mirror:
        raise MainAxisError('capture_changed',
                            'solve image orientation/mirror differs from current frame')
    if (image.get('orientation_deg') != solution.get('orientation_deg') or
            image.get('mirror') != solution.get('mirror')):
        raise MainAxisError('capture_changed',
                            'solve image orientation/mirror differs from solve binding')
    return True


def _angular_sep_deg(ra1, dec1, ra2, dec2):
    return angular_separation_deg(ra1, dec1, ra2, dec2)


def _check_mapping_evidence(evidence, normalized_wcs, geometry, frame,
                            solution, job_id, solution_id, active_id,
                            optics_generation, calibration_digest, current_install):
    if evidence is None:
        raise MainAxisError('mapping_evidence_missing',
                            'same-solve mapping evidence is required')
    if not isinstance(evidence, dict):
        raise MainAxisError('mapping_evidence_missing',
                            'same-solve mapping evidence is not an object')
    if evidence.get('source') != ALLOWED_MAPPING_SOURCE:
        raise MainAxisError('mapping_evidence_untrusted',
                            'mapping evidence source must be SolveResults.MappingData')
    expected = {
        'solution_id': solution_id,
        'job_id': job_id,
        'geometry_key': geometry.get('geometry_key'),
        'camera_id': geometry.get('camera_identity'),
        'camera_device_id': geometry.get('camera_device_id'),
        'connection_generation': geometry.get('connection_generation'),
        'profile_id': active_id,
        'optics_generation': optics_generation,
        'calibration_digest': calibration_digest,
        'installation_configuration': current_install,
    }
    for key, value in expected.items():
        if evidence.get(key) != value:
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence %s does not match solve binding' % key)
    points = evidence.get('points')
    if not isinstance(points, list) or not (MIN_EVIDENCE_POINTS <= len(points) <= MAX_EVIDENCE_POINTS):
        raise MainAxisError('mapping_evidence_missing',
                            'mapping evidence needs 3..%d sample points' % MAX_EVIDENCE_POINTS)
    width = float(frame['width'])
    height = float(frame['height'])
    samples = []
    max_pixel_error = 0.0
    max_sky_error = 0.0
    for item in points:
        if not isinstance(item, dict):
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence sample is not an object')
        values = {}
        for name in ('x', 'y', 'ra_deg', 'dec_deg', 'mapped_x', 'mapped_y'):
            number = _finite(item.get(name))
            if number is None:
                raise MainAxisError('mapping_evidence_mismatch',
                                    'mapping evidence %s is not finite' % name)
            values[name] = number
        x = values['x']
        y = values['y']
        if not (0.0 <= x < width and 0.0 <= y < height):
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence sample is outside the current frame')
        if not 0.0 <= values['ra_deg'] < 360.0:
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence RA is out of range')
        if not -90.0 <= values['dec_deg'] <= 90.0:
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence declination is out of range')
        try:
            ra_calc, dec_calc = pixel_to_world(normalized_wcs, x, y)
        except Exception:
            raise MainAxisError('wcs_projection_unsupported',
                                'WCS inverse cannot evaluate a mapping sample')
        if not (math.isfinite(ra_calc) and math.isfinite(dec_calc)):
            raise MainAxisError('wcs_value_nonfinite',
                                'WCS inverse returned a non-finite mapping sample')
        sky_error_deg = _angular_sep_deg(ra_calc, dec_calc,
                                         values['ra_deg'], values['dec_deg'])
        sky_error_arcsec = sky_error_deg * 3600.0
        pixel_error = math.hypot(values['mapped_x'] - x, values['mapped_y'] - y)
        if not math.isfinite(sky_error_arcsec) or not math.isfinite(pixel_error):
            raise MainAxisError('mapping_evidence_mismatch',
                                'mapping evidence error is non-finite')
        if sky_error_arcsec > EVIDENCE_MAX_SKY_ARCSEC:
            raise MainAxisError('mapping_evidence_mismatch',
                                'stale/different WCS: sample sky disagrees with evidence')
        if pixel_error > EVIDENCE_MAX_PIXEL_ERROR:
            raise MainAxisError('mapping_evidence_mismatch',
                                'same-solve MappingData does not invert the provider WCS sample')
        max_sky_error = max(max_sky_error, sky_error_arcsec)
        max_pixel_error = max(max_pixel_error, pixel_error)
        samples.append((x, y))
    max_area = 0.0
    count = len(samples)
    for i in range(count - 2):
        xi, yi = samples[i]
        for j in range(i + 1, count - 1):
            xj, yj = samples[j]
            for k in range(j + 1, count):
                xk, yk = samples[k]
                area = 0.5 * abs((xj - xi) * (yk - yi) - (yj - yi) * (xk - xi))
                if area > max_area:
                    max_area = area
    threshold = max(1e-9, EVIDENCE_MIN_AREA_RATIO * width * height)
    if max_area < threshold:
        raise MainAxisError('mapping_evidence_collinear',
                            'mapping evidence points must be non-collinear')
    return {
        'source': ALLOWED_MAPPING_SOURCE,
        'sample_count': count,
        'max_pixel_error_px': max_pixel_error,
        'max_sky_error_arcsec': max_sky_error,
        'max_triangle_area_px2': max_area,
        'limitation': MAPPING_EVIDENCE_LIMITATION,
    }


def _failure(code, detail=''):
    return {
        'schema_version': MAIN_AXIS_SCHEMA_VERSION,
        'ok': False,
        'reason': str(code or 'untrusted_input'),
        'detail': str(detail or ''),
        'message': SYNC_UNAVAILABLE_MESSAGE,
        'ra_hours': None,
        'dec_deg': None,
        'epoch': None,
        'ra_deg': None,
        'read_only': True,
    }


def _resolve(inputs):
    if not isinstance(inputs, dict):
        raise MainAxisError('invalid_input', 'inputs must be an object')
    geometry = _check_geometry_object(inputs.get('geometry'))
    described = inputs.get('described')
    active_id, entry, point, current_install = _check_profile_and_point(described, geometry)
    frame = inputs.get('frame')
    orientation, mirror, binding, frame_geometry_key = _frame_capture(frame)
    _check_frame_matches_geometry(frame, geometry)
    optics_generation = inputs.get('optics_generation')
    if (_is_bool(optics_generation) or not isinstance(optics_generation, int) or
            optics_generation < 0):
        raise MainAxisError('optics_generation_unavailable',
                            'current optics_generation must be a non-negative integer')
    solution = inputs.get('solution')
    job_id, solution_id = _check_solution(
        solution, geometry, active_id, optics_generation, current_install,
        described, orientation, mirror)
    validity = inputs.get('validity')
    _check_validity(validity, geometry, solution, orientation, mirror, binding,
                    frame_geometry_key)

    wcs_source = inputs.get('wcs_source')
    if wcs_source != ALLOWED_WCS_SOURCE:
        source_text = '' if wcs_source is None else str(wcs_source)
        if 'MappingData' in source_text or 'overlay' in source_text.lower():
            raise MainAxisError('mapping_not_invertible',
                                'MappingData.MapCoordinate is forward-only and cannot be an inverse WCS')
        raise MainAxisError('wcs_source_untrusted',
                            'WCS source is not PixelPositionProvider.GetCDHeaderInfo(J2000)')
    if inputs.get('overlay_only') is True:
        raise MainAxisError('overlay_only_mapping',
                            'overlay-only mapping is not an invertible WCS')
    provider_can_map = inputs.get('provider_can_map')
    if provider_can_map is False:
        raise MainAxisError('provider_cannot_map',
                            'PixelPositionProvider cannot map pixels for this solve')
    wcs_reason = inputs.get('wcs_reason')
    if wcs_reason not in (None, ''):
        raise MainAxisError(str(wcs_reason),
                            'WCS is unavailable for the requested reason')
    header = inputs.get('header')
    if header is None:
        raise MainAxisError('wcs_unavailable', 'WCS header is unavailable')
    normalized_header = normalize_wcs_header(header, frame['width'], frame['height'])
    normalized_values = wcs_values(normalized_header, frame['width'], frame['height'])
    if normalized_values is None:
        raise MainAxisError('wcs_invalid', 'normalised WCS is not usable')
    if normalized_header.get('SOLUTION_ID') not in (None, ''):
        if str(normalized_header.get('SOLUTION_ID')) != solution_id:
            raise MainAxisError('wcs_solution_mismatch',
                                'header SOLUTION_ID differs from solve solution_id')
    if normalized_header.get('JOB_ID') not in (None, ''):
        if str(normalized_header.get('JOB_ID')) != job_id:
            raise MainAxisError('wcs_solution_mismatch',
                                'header JOB_ID differs from identify job')
    if normalized_header.get('GEOMETRY_KEY') not in (None, ''):
        if normalized_header.get('GEOMETRY_KEY') != geometry.get('geometry_key'):
            raise MainAxisError('wcs_geometry_mismatch',
                                'header GEOMETRY_KEY differs from current geometry')
    calibration_digest = main_axis_calibration_digest(described, geometry)
    evidence_summary = _check_mapping_evidence(
        inputs.get('mapping_evidence'), normalized_values, geometry, frame,
        solution, job_id, solution_id, active_id, optics_generation,
        calibration_digest, current_install)

    x = point['x']
    y = point['y']
    try:
        ra_deg_raw, dec_deg = pixel_to_world(normalized_values, x, y)
    except Exception as error:
        raise MainAxisError('projection_out_of_domain',
                            'inverse TAN evaluation failed: %s' % type(error).__name__)
    ra_deg = float(ra_deg_raw) % 360.0
    dec_deg = float(dec_deg)
    if not (math.isfinite(ra_deg) and math.isfinite(dec_deg)):
        raise MainAxisError('output_nonfinite', 'inverse TAN returned non-finite values')
    if not -90.0 <= dec_deg <= 90.0:
        raise MainAxisError('dec_out_of_range', 'Dec is outside [-90, 90]')
    ra_hours = ra_deg / 15.0
    if not (0.0 <= ra_hours < 24.0):
        raise MainAxisError('ra_out_of_range', 'RA hours is outside [0, 24)')
    try:
        rx, ry = world_to_pixel(normalized_values, ra_deg, dec_deg)
    except Exception as error:
        raise MainAxisError('projection_out_of_domain',
                            'forward TAN verification failed: %s' % type(error).__name__)
    if not (math.isfinite(rx) and math.isfinite(ry)):
        raise MainAxisError('output_nonfinite', 'forward TAN verification is non-finite')
    if math.hypot(rx - x, ry - y) > ROUNDTRIP_MAX_ERROR_PX:
        raise MainAxisError('projection_out_of_domain',
                            'inverse TAN mapping is not invertible at the active point')
    result = {
        'schema_version': MAIN_AXIS_SCHEMA_VERSION,
        'ok': True,
        'reason': None,
        'detail': '',
        'message': None,
        'ra_hours': ra_hours,
        'dec_deg': dec_deg,
        'ra_deg': ra_deg,
        'epoch': MAIN_AXIS_EPOCH,
        'unrounded': True,
        'coordinate': (ra_hours, dec_deg, MAIN_AXIS_EPOCH),
        'profile_id': active_id,
        'profile_name': entry.get('name'),
        'active_point': copy.deepcopy(point),
        'solution_id': solution_id,
        'job_id': job_id,
        'purpose': 'Annotation',
        'geometry_key': geometry.get('geometry_key'),
        'camera_id': geometry.get('camera_identity'),
        'camera_device_id': geometry.get('camera_device_id'),
        'connection_generation': geometry.get('connection_generation'),
        'optics_generation': optics_generation,
        'calibration_digest': calibration_digest,
        'installation_configuration': current_install,
        'wcs_source': wcs_source,
        'mapping_source': evidence_summary['source'],
        'mapping_evidence': evidence_summary,
        'mapping_evidence_limitation': MAPPING_EVIDENCE_LIMITATION,
        'field_motion_verified': False,
        'trust_basis': TRUST_BASIS,
        'normalized_wcs': {
            'CRPIX1': normalized_values['CRPIX1'],
            'CRPIX2': normalized_values['CRPIX2'],
            'CRVAL1': normalized_values['CRVAL1'],
            'CRVAL2': normalized_values['CRVAL2'],
            'CD1_1': normalized_values['CD1_1'],
            'CD1_2': normalized_values['CD1_2'],
            'CD2_1': normalized_values['CD2_1'],
            'CD2_2': normalized_values['CD2_2'],
            'NAXIS1': normalized_values['NAXIS1'],
            'NAXIS2': normalized_values['NAXIS2'],
            'PIXEL_ORIGIN': WCS_ORIGIN_ZERO,
            'PIXEL_CENTER': WCS_PIXEL_CENTER,
            'PIXEL_Y_AXIS': WCS_Y_AXIS_CAMERA,
        },
        'read_only': True,
    }
    return result


def resolve_main_axis_j2000(inputs):
    """Resolve the current main-optical-axis RA/Dec at J2000, purely offline.

    Returns a dict with ``ok``, unrounded ``ra_hours``/``dec_deg``/``epoch``
    on success, or ``ok=False`` and the fixed safe display message
    ``Sync unavailable - no trusted WCS`` plus a machine ``reason``.  This
    function never imports or calls mount/camera code and never performs a
    mount write.
    """
    try:
        return _resolve(inputs)
    except MainAxisError as error:
        return _failure(error.code, error.detail)
    except Exception as error:
        return _failure('resolution_failed', type(error).__name__)
