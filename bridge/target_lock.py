"""Phase 08 target lock resolution: stable target identity + angular offset.

Pure standard-library Python (CPython and IronPython compatible), no
SharpCap/.NET imports and no device/mount/camera commands.  The PC resolves a
catalog target identity and computes its great-circle angular distance from
the calibrated main optical axis using only a trusted, FRESH WCS.  Display
transforms (zoom/pan/rotation/mirror) never change this true-sky angle; the
ESP32 only maps the returned camera-frame pixel through its local display
pipeline and classifies the current fixed angular reticle rings.

Scale/position rules reuse Phase 04/07/07R:
- Validity must be FRESH and a valid CD/TAN WCS present; stale solves or
  missing calibration never produce an offset or cached sky position.
- Optical axis comes from the active Phase 06 optics profile calibration in
  camera-frame pixels, never the screen centre or camera frame centre when a
  calibrated axis exists.
- Target and optical-axis sky coordinates are both in J2000 degrees (the
  static catalog epoch and SharpCap's GetCDHeaderInfo(J2000) epoch).  The
  separation is the great-circle distance B-C, independent of RA wrap,
  declination sign or display orientation.
"""
import math

from bridge.core import BridgeError
from bridge.eyepiece_fov import (angular_separation_deg, pixel_to_world,
                                 wcs_values, world_to_pixel)

TARGET_SCHEMA_VERSION = 1
TARGET_STATUS_NEAR_CENTER = 'NEAR_CENTER'
TARGET_STATUS_OFFSET = 'OFFSET'
TARGET_STATUS_UNCALIBRATED = 'UNCALIBRATED'
TARGET_STATUS_SOLVE_REQUIRED = 'SOLVE_REQUIRED'
TARGET_STATUS_POSITION_UNCERTAIN = 'POSITION_UNCERTAIN'
TARGET_STATUSES = (
    TARGET_STATUS_OFFSET, TARGET_STATUS_NEAR_CENTER,
    TARGET_STATUS_UNCALIBRATED, TARGET_STATUS_SOLVE_REQUIRED,
    TARGET_STATUS_POSITION_UNCERTAIN,
)
# Display "Near center" (and never "Centered") below 1 arcmin.  This is a UI
# wording threshold, not a claim about the unverified calibration/solve error
# model.  Concentric angular rings are classified on the device with a
# separate, centralized tolerance (Phase 07R ring specs).
NEAR_CENTER_ARCMIN = 1.0
MAX_TARGET_ID_LEN = 64
SOLVE_REQUIRED_VALIDITY_STATES = ('STALE', 'NO_SOLUTION', 'FAILED', 'SOLVING')


def parse_resolve_params(params):
    """Validate ``sky.target.resolve`` parameters and return target_id."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise BridgeError('invalid_params', 'Expected a parameter object')
    unexpected = set(params) - {'target_id'}
    if unexpected:
        raise BridgeError('invalid_params', 'Unsupported parameters: %s' %
                          ', '.join(sorted(str(name) for name in unexpected)))
    target_id = params.get('target_id')
    if not isinstance(target_id, str):
        raise BridgeError('invalid_params', 'target_id must be a string')
    target_id = target_id.strip()
    if (not target_id or len(target_id) > MAX_TARGET_ID_LEN or
            any(ord(ch) < 32 for ch in target_id)):
        raise BridgeError('invalid_params',
                          'target_id must be 1..%d printable characters' %
                          MAX_TARGET_ID_LEN)
    return target_id


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _target_fields(target):
    if not isinstance(target, dict):
        raise BridgeError('target_not_found', 'Catalog target is missing')
    target_id = str(target.get('id') or '').strip()
    if not target_id:
        raise BridgeError('target_not_found', 'Catalog target has no stable id')
    ra_deg = _finite(target.get('ra_deg'))
    dec_deg = _finite(target.get('dec_deg'))
    if ra_deg is None or dec_deg is None or not -90.0 <= dec_deg <= 90.0:
        raise BridgeError('target_not_found', 'Catalog target has no reliable coordinates')
    mag = _finite(target.get('mag'))
    epoch = str(target.get('epoch') or 'J2000').strip().upper()
    if epoch != 'J2000':
        # SharpCap's provider WCS is requested in J2000 and the static
        # catalog is J2000; never mix frames silently.
        raise BridgeError('target_not_found', 'Target epoch is not J2000')
    return {
        'target_id': target_id,
        'target_name': str(target.get('name') or target_id),
        'designation': str(target.get('designation') or target_id),
        'object_type': str(target.get('type') or ''),
        'kind': str(target.get('kind') or ''),
        'magnitude': mag,
        'ra_deg': ra_deg % 360.0,
        'dec_deg': dec_deg,
        'epoch': epoch,
    }


def _profile_fields(profile_entry):
    entry = profile_entry if isinstance(profile_entry, dict) else {}
    profile_id = str(entry.get('id') or '')
    state = str(entry.get('state') or 'unavailable')
    point = entry.get('active_point') if isinstance(entry.get('active_point'), dict) else None
    axis = None
    if state == 'calibrated' and isinstance(point, dict):
        ax = _finite(point.get('x'))
        ay = _finite(point.get('y'))
        if ax is not None and ay is not None:
            axis = {'x': ax, 'y': ay}
    if axis is None and state not in ('uncalibrated', 'recalibration_required',
                                      'confirmation_required', 'unavailable'):
        state = 'unavailable'
    return profile_id, state, axis


def _geometry_fields(geometry, frame):
    geometry_key = ''
    geometry_w = geometry_h = 0
    if isinstance(geometry, dict):
        geometry_key = str(geometry.get('geometry_key') or '')
        try:
            geometry_w = int(geometry.get('image_width') or 0)
            geometry_h = int(geometry.get('image_height') or 0)
        except (TypeError, ValueError):
            geometry_w = geometry_h = 0
    frame_w = frame_h = 0
    if isinstance(frame, dict):
        try:
            frame_w = int(frame.get('width') or 0)
            frame_h = int(frame.get('height') or 0)
        except (TypeError, ValueError):
            frame_w = frame_h = 0
    if geometry_w > 0 and geometry_h > 0:
        if frame_w > 0 and frame_h > 0 and (frame_w, frame_h) != (geometry_w, geometry_h):
            return geometry_key, 0, 0
        if frame_w <= 0 or frame_h <= 0:
            frame_w, frame_h = geometry_w, geometry_h
    return geometry_key, frame_w, frame_h


def _response(fields, profile_id, calibration_status, geometry_key,
              frame_w, frame_h, solution_id, status, position_valid=False,
              offset_arcmin=None, offset_deg=None, target_pixel=None,
              in_frame=False, uncertainty_reason='', axis=None):
    return {
        'schema_version': TARGET_SCHEMA_VERSION,
        'target_id': fields['target_id'],
        'target_name': fields['target_name'],
        'designation': fields['designation'],
        'object_type': fields['object_type'],
        'kind': fields['kind'],
        'magnitude': fields['magnitude'],
        'epoch': fields['epoch'],
        'solution_id': solution_id,
        'profile_id': profile_id,
        'calibration_status': calibration_status,
        'geometry_key': geometry_key,
        'frame': {'width': frame_w, 'height': frame_h},
        'axis_pixel': (None if axis is None else
                       {'x': round(axis['x'], 4), 'y': round(axis['y'], 4)}),
        'position_valid': bool(position_valid),
        'status': status,
        'offset_deg': (None if offset_deg is None else round(offset_deg, 8)),
        'offset_arcmin': (None if offset_arcmin is None else round(offset_arcmin, 5)),
        'target_pixel': (None if target_pixel is None else
                         {'x': round(target_pixel[0], 3),
                          'y': round(target_pixel[1], 3)}),
        'in_frame': bool(in_frame),
        'uncertainty_reason': str(uncertainty_reason or ''),
    }


def build_target_resolve_response(target, profile_entry, geometry, frame,
                                  wcs=None, validity=None, wcs_reason=None):
    """Build the compact read-only ``sky.target.resolve`` response.

    ``wcs`` must only be supplied when the adapter verified a FRESH solve and
    read a trusted provider CD/TAN header.  Old/stale/unmapped solves return
    ``position_valid=False`` with no offset, no target pixel and no cached sky
    position; the firmware keeps the target identity but hides the marker and
    offset.  If the active profile has no usable calibration the target pixel
    may still be mapped via the trusted WCS, ``status`` is ``UNCALIBRATED``
    and no optical-axis offset/ring assignment is produced.
    """
    fields = _target_fields(target)
    profile_id, calibration_status, axis = _profile_fields(profile_entry)
    geometry_key, frame_w, frame_h = _geometry_fields(geometry, frame)
    validity_state = None
    validity_reason = None
    solution_id = None
    if isinstance(validity, dict):
        if validity.get('state') is not None:
            validity_state = str(validity.get('state'))
        if validity.get('reason') is not None:
            validity_reason = str(validity.get('reason'))
        if validity.get('solution_id') is not None:
            solution_id = str(validity.get('solution_id'))

    def invalid(status, reason):
        return _response(fields, profile_id, calibration_status, geometry_key,
                         frame_w, frame_h, solution_id, status,
                         position_valid=False, uncertainty_reason=reason,
                         axis=axis)

    if not geometry_key or frame_w <= 0 or frame_h <= 0:
        return invalid(TARGET_STATUS_POSITION_UNCERTAIN,
                       wcs_reason or validity_reason or 'camera_unavailable')
    if validity_state != 'FRESH':
        if validity_state in SOLVE_REQUIRED_VALIDITY_STATES:
            status = TARGET_STATUS_SOLVE_REQUIRED
        else:
            status = TARGET_STATUS_POSITION_UNCERTAIN
        reason = wcs_reason or validity_reason
        if not reason:
            reason = ('solve_in_progress' if validity_state == 'SOLVING'
                      else 'solution_not_fresh')
        return invalid(status, reason)
    normalized_wcs = wcs_values(wcs, frame_w, frame_h) if isinstance(wcs, dict) else None
    if wcs_reason is not None or normalized_wcs is None:
        return invalid(TARGET_STATUS_POSITION_UNCERTAIN,
                       wcs_reason or 'wcs_unavailable')

    try:
        tx, ty = world_to_pixel(normalized_wcs, fields['ra_deg'], fields['dec_deg'])
        if not (math.isfinite(tx) and math.isfinite(ty)):
            raise ValueError('non-finite target pixel')
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError):
        return invalid(TARGET_STATUS_POSITION_UNCERTAIN, 'target_projection_failed')
    in_frame = 0.0 <= tx < float(frame_w) and 0.0 <= ty < float(frame_h)

    if axis is None:
        reason = ('not_calibrated' if calibration_status == 'uncalibrated'
                  else calibration_status or 'not_calibrated')
        return _response(fields, profile_id, calibration_status, geometry_key,
                         frame_w, frame_h, solution_id,
                         TARGET_STATUS_UNCALIBRATED, position_valid=True,
                         target_pixel=(tx, ty), in_frame=in_frame,
                         uncertainty_reason=reason, axis=None)

    try:
        axis_ra, axis_dec = pixel_to_world(normalized_wcs, axis['x'], axis['y'])
        offset_deg = angular_separation_deg(axis_ra, axis_dec,
                                            fields['ra_deg'], fields['dec_deg'])
        if not math.isfinite(offset_deg) or offset_deg < 0.0:
            raise ValueError('invalid angular separation')
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError):
        return invalid(TARGET_STATUS_POSITION_UNCERTAIN,
                       'optical_axis_projection_failed')
    offset_arcmin = offset_deg * 60.0
    status = (TARGET_STATUS_NEAR_CENTER
              if offset_arcmin < NEAR_CENTER_ARCMIN else TARGET_STATUS_OFFSET)
    return _response(fields, profile_id, calibration_status, geometry_key,
                     frame_w, frame_h, solution_id, status,
                     position_valid=True, offset_arcmin=offset_arcmin,
                     offset_deg=offset_deg, target_pixel=(tx, ty),
                     in_frame=in_frame, uncertainty_reason='', axis=axis)
