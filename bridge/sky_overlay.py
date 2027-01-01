"""Read-only sky overlay targets for the Control edition.

After a successful SharpCap plate solve (``annotation.identify.start``), the
PixelPositionProvider exposes a J2000 CD/TAN mapping for the displayed frame.
This module picks nearby objects from the offline static catalog, maps them
through the provider into camera-frame pixels and returns a small bounded
list for a client-side overlay (the ESP32-P4 touch display draws it on its
own preview).  Nothing here moves the mount, changes Tracking, writes files
or exposes Observing-only calibration/solve state.

The pure parts accept duck-typed provider/frame readers so they run on
CPython; the .NET imports happen only in the default mapping helpers.
"""
import math

from bridge import catalog
from bridge.annotation import (calibration_digest, frame_binding, geometry_binding,
                               stale_reason)
from bridge.core import BridgeError

from bridge.solve_validity import STATE_FRESH, STATE_SOLVING, solution_geometry_key

MAG_LIMIT_MIN = 5.0
MAG_LIMIT_MAX = 14.0
MAG_LIMIT_DEFAULT = 9.0
TARGET_LIMIT_MIN = 1
TARGET_LIMIT_MAX = 80
TARGET_LIMIT_DEFAULT = 40
CATALOG_SCAN_LIMIT = 2000
STALE_FRAME_ERRORS = ('no_frame', 'camera_disconnected')

# Smart-overlay category priority (Phase 04): Messier -> other deep-sky ->
# bright stars.  Within a category, closer to the solved optical axis (field
# centre, a pixel-space proxy for angular separation) wins, then brighter mag.
CATEGORY_MESSIER = 'messier'
CATEGORY_DEEP_SKY = 'deep-sky'
CATEGORY_STAR = 'star'
CATEGORY_OTHER = 'other'
CATEGORY_PRIORITY = {CATEGORY_MESSIER: 0, CATEGORY_DEEP_SKY: 1,
                     CATEGORY_STAR: 2, CATEGORY_OTHER: 3}


def target_category(target):
    kind = str((target or {}).get('kind') or '').lower()
    if kind == CATEGORY_MESSIER:
        return CATEGORY_MESSIER
    if kind == CATEGORY_DEEP_SKY:
        return CATEGORY_DEEP_SKY
    if kind == CATEGORY_STAR:
        return CATEGORY_STAR
    return CATEGORY_OTHER


def priority_rank(target):
    return CATEGORY_PRIORITY[target_category(target)]


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BridgeError('invalid_params', '%s must be a finite number' % name)
    value = float(value)
    if not math.isfinite(value):
        raise BridgeError('invalid_params', '%s must be a finite number' % name)
    return value


def parse_params(params):
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise BridgeError('invalid_params', 'Expected a parameter object')
    unexpected = set(params) - {'mag_limit', 'limit'}
    if unexpected:
        raise BridgeError('invalid_params', 'Unsupported parameters: %s' %
                          ', '.join(sorted(str(name) for name in unexpected)))
    mag_limit = _finite(params.get('mag_limit', MAG_LIMIT_DEFAULT), 'mag_limit')
    if not MAG_LIMIT_MIN <= mag_limit <= MAG_LIMIT_MAX:
        raise BridgeError('out_of_range', 'mag_limit must be %.0f..%.0f' %
                          (MAG_LIMIT_MIN, MAG_LIMIT_MAX))
    limit = params.get('limit', TARGET_LIMIT_DEFAULT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not TARGET_LIMIT_MIN <= limit <= TARGET_LIMIT_MAX:
        raise BridgeError('invalid_params', 'limit must be an integer %d..%d' %
                          (TARGET_LIMIT_MIN, TARGET_LIMIT_MAX))
    return mag_limit, limit


def wcs_from_header(header, width, height):
    """Return scalar WCS values with frame NAXIS sizes, or None if unusable."""
    if not isinstance(header, dict):
        return None
    try:
        values = dict(header)
        values['NAXIS1'] = int(width)
        values['NAXIS2'] = int(height)
        for name in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2', 'CRPIX1', 'CRPIX2',
                     'CRVAL1', 'CRVAL2'):
            value = float(values[name])
            if not math.isfinite(value):
                return None
            values[name] = value
    except (KeyError, TypeError, ValueError):
        return None
    return values


def field_radius_deg(wcs):
    """Radius covering all four frame corners from the CD matrix (degrees)."""
    half_w = float(wcs['NAXIS1']) / 2.0
    half_h = float(wcs['NAXIS2']) / 2.0
    radius = 0.0
    for dx, dy in ((half_w, half_h), (half_w, -half_h),
                   (-half_w, half_h), (-half_w, -half_h)):
        ra_off = wcs['CD1_1'] * dx + wcs['CD1_2'] * dy
        dec_off = wcs['CD2_1'] * dx + wcs['CD2_2'] * dy
        radius = max(radius, math.hypot(ra_off, dec_off))
    return min(10.0, max(0.01, radius * 1.05))


def select_targets(wcs, mag_limit, limit):
    """Pick bright catalog objects within the frame; cap at ``limit``."""
    return select_targets_by_center(wcs['CRVAL1'], wcs['CRVAL2'],
                                    field_radius_deg(wcs), mag_limit, limit)


def select_targets_by_center(ra_deg, dec_deg, radius_deg, mag_limit, limit):
    """Pick bright catalog objects within a sky circle; cap at ``limit``."""
    found = catalog.query({'ra_deg': ra_deg, 'dec_deg': dec_deg, 'radius_deg': radius_deg,
                           'limit': CATALOG_SCAN_LIMIT})
    candidates = []
    for target in found.get('targets', []):
        magnitude = target.get('mag')
        if magnitude is None or float(magnitude) > mag_limit:
            continue
        candidates.append(target)
    candidates.sort(key=lambda target: (
        priority_rank(target),
        float(target.get('separation_deg', 99.0)),
        float(target.get('mag', 99.0)) if target.get('mag') is not None else 99.0,
        str(target.get('id', ''))))
    return candidates[:limit]


def _default_read_header(provider):
    from SharpCap.Base import Epoch
    from bridge.discovery import _scalar_members
    header = provider.GetCDHeaderInfo(Epoch.J2000)
    if isinstance(header, dict):
        return dict(header)
    return _scalar_members(header)


def _default_map_point(provider, ra_deg, dec_deg):
    from SharpCap.Base import Epoch, RADecPosition
    position = RADecPosition(ra_deg / 15.0, dec_deg, Epoch.J2000, True)
    point = provider.MapCoordinate(position)
    if point is None:
        return None
    return float(point.X), float(point.Y)


def solve_job_fallback(job):
    """Mapping info from a succeeded annotation solve job, or None.

    SharpCap's PixelPositionProvider mapping is gated by mount proximity
    ("Plate solve results too far from mount position, please resync").  The
    solve task's public MappingData is populated by annotation solves and
    can still map sky coordinates to frame pixels after a fresh solve, even
    when the mount has not been synced.  Like Observing's calibration
    fallback, only the public HasMapping/MapCoordinate members are used and
    the object is never serialized.
    """
    if not isinstance(job, dict) or job.get('state') != 'succeeded':
        return None
    mapping = job.get('mapping')
    if mapping is None:
        return None
    try:
        if not bool(mapping.HasMapping):
            return None
    except Exception:
        return None
    result = job.get('result') or {}
    if not result.get('success'):
        return None
    position = result.get('position') or {}
    fov = result.get('field_size_degrees') or [None, None]
    try:
        ra_deg = float(position.get('right_ascension_raw')) * 15.0
        dec_deg = float(position.get('declination_raw'))
        fov_w = float(fov[0])
        fov_h = float(fov[1])
        orientation = result.get('orientation_raw')
        orientation = None if orientation is None else float(orientation)
    except (TypeError, ValueError):
        return None
    values = [ra_deg, dec_deg, fov_w, fov_h]
    if not all(math.isfinite(value) for value in values):
        return None
    if not -90.0 <= dec_deg <= 90.0 or fov_w <= 0.0 or fov_h <= 0.0:
        return None
    radius = min(10.0, max(0.01, 0.5 * math.hypot(fov_w, fov_h) * 1.05))
    return {'mapping': mapping, 'ra_deg': ra_deg % 360.0, 'dec_deg': dec_deg,
            'radius_deg': radius, 'field_size_degrees': [fov_w, fov_h],
            'orientation_deg': orientation if orientation is None or math.isfinite(orientation) else None,
            'source': 'SolveResults.MappingData'}


def _mapping_map_point(mapping, ra_deg, dec_deg):
    from SharpCap.Base import Epoch, RADecPosition
    position = RADecPosition(ra_deg / 15.0, dec_deg, Epoch.J2000, True)
    point = mapping.MapCoordinate(position)
    if point is None:
        return None
    return float(point.X), float(point.Y)


def _empty_result(reason, frame=None, validity=None):
    result = {'stale': True, 'reason': reason, 'frame': frame, 'frame_id': None,
              'calibration': None, 'targets': [], 'target_count': 0}
    if validity is not None:
        result['validity'] = validity
    return result


def _validity_unavailable(snapshot):
    """Mark a fresh solve temporarily UNKNOWN when no mapping source works."""
    if snapshot is None or snapshot.get('state') != STATE_FRESH:
        return snapshot
    updated = dict(snapshot)
    updated.update({'state': 'UNKNOWN', 'reason': 'mapping_unavailable',
                    'usable_for_overlay': False})
    return updated


def annotation_targets(application, read_frame, params=None, read_header=None,
                       map_point=None, solve_fallback=None, validity=None):
    """Map nearby static-catalog objects onto the current solved frame.

    ``read_frame`` returns the adapter's frame payload
    ``{'frame': {...metadata...}, 'frame_id': str}``.  Returns ``stale: True``
    with no targets whenever a fresh mapping cannot be guaranteed; callers
    must hide labels in that state.  ``solve_fallback`` is the optional
    :func:`solve_job_fallback` result used when SharpCap's provider mapping
    is gated by the mount-position check.  ``validity`` is the optional
    :class:`bridge.solve_validity.SolveValidityTracker`; when supplied, the
    result also carries a ``validity`` snapshot and targets are only returned
    in the FRESH state (geometry + short TTL + known invalidation events).
    """
    mag_limit, limit = parse_params(params)
    validity_snapshot = None
    try:
        payload = read_frame()
    except BridgeError as error:
        if error.code in STALE_FRAME_ERRORS:
            if validity is not None:
                if error.code == 'camera_disconnected' and hasattr(validity, 'invalidate'):
                    validity.invalidate('camera_disconnected')
                validity_snapshot = validity.snapshot()
            return _empty_result(error.code, validity=validity_snapshot)
        raise
    frame = payload['frame']
    frame_id = payload['frame_id']

    provider = getattr(application, 'PixelPositionProvider', None)
    can_map = False
    failure_message = None
    orientation = None
    if provider is not None:
        try:
            can_map = bool(provider.CanMapPixel())
        except Exception:
            can_map = False
        try:
            failure_message = provider.FailureMessage
            failure_message = None if failure_message is None else str(failure_message)
        except Exception:
            failure_message = None
        try:
            orientation = provider.Orientation_UpDegreesEastOfNorth
            orientation = None if orientation is None else float(orientation)
        except Exception:
            orientation = None
    header_values = None
    if can_map and provider is not None:
        try:
            header_values = wcs_from_header(read_header(provider) if read_header
                                            else _default_read_header(provider),
                                            frame['width'], frame['height'])
        except Exception as error:
            failure_message = 'GetCDHeaderInfo(J2000): %s' % error
            header_values = None
    mapping_mode = None
    if can_map and header_values is not None:
        mapping_mode = 'provider_wcs'
    elif solve_fallback is not None:
        mapping_mode = 'solve_mapping'
    mirror = None
    if header_values is not None:
        mirror = (header_values['CD1_1'] * header_values['CD2_2'] -
                  header_values['CD1_2'] * header_values['CD2_1'] < 0)
    if mapping_mode == 'solve_mapping':
        provider_failure = failure_message
        failure_message = None
        if orientation is None:
            orientation = solve_fallback.get('orientation_deg')
    else:
        provider_failure = None
    try:
        _bound_id, binding = frame_binding(frame, orientation, mirror)
        geometry_key, _geometry = geometry_binding(frame, orientation, mirror)
    except BridgeError as error:
        if error.code in STALE_FRAME_ERRORS:
            return _empty_result(error.code)
        raise
    calibration_id = None
    if header_values is not None:
        calibration_id = calibration_digest(frame_id, header_values)
    source = ('PixelPositionProvider.GetCDHeaderInfo(J2000)'
              if mapping_mode == 'provider_wcs'
              else solve_fallback.get('source') if mapping_mode == 'solve_mapping'
              else 'PixelPositionProvider.GetCDHeaderInfo(J2000)')
    calibration = {'source': source, 'epoch': 'J2000',
                   'can_map_pixel': mapping_mode is not None,
                   'failure_message': failure_message,
                   'provider_failure_message': provider_failure,
                   'mapping_mode': mapping_mode,
                   'calibration_id': calibration_id,
                   'wcs': header_values, 'orientation_deg': orientation,
                   'mirror': mirror, 'binding': binding}
    reason = stale_reason(None, None, frame_id, calibration_id,
                          mapping_mode is not None)
    result = {'stale': reason is not None, 'reason': reason, 'frame': frame,
              'frame_id': frame_id, 'binding': binding, 'calibration': calibration,
              'mapping_mode': mapping_mode, 'mag_limit': mag_limit, 'limit': limit,
              'targets': [], 'target_count': 0}
    if validity is not None:
        validity_snapshot = validity.check(
            geometry_key=solution_geometry_key(frame), frame_id=frame_id)
        result['validity'] = validity_snapshot
        if validity_snapshot.get('state') != STATE_FRESH:
            v_reason = validity_snapshot.get('reason')
            if validity_snapshot.get('state') == STATE_SOLVING and not v_reason:
                v_reason = 'solve_in_progress'
            result.update({'stale': True, 'reason': v_reason or 'solution_not_fresh',
                           'mapping_mode': mapping_mode, 'targets': [], 'target_count': 0})
            return result
    if reason is not None:
        if validity is not None:
            result['validity'] = _validity_unavailable(validity_snapshot)
        return result

    if mapping_mode == 'solve_mapping':
        selected = select_targets_by_center(solve_fallback['ra_deg'],
                                            solve_fallback['dec_deg'],
                                            solve_fallback['radius_deg'],
                                            mag_limit, limit)
        if map_point is None:
            mapping = solve_fallback['mapping']
            map_point = lambda provider, ra, dec: _mapping_map_point(mapping, ra, dec)
    else:
        selected = select_targets(header_values, mag_limit, limit)
        if map_point is None:
            map_point = _default_map_point
    width, height = float(frame['width']), float(frame['height'])
    targets = []
    for target in selected:
        category = target_category(target)
        rank = CATEGORY_PRIORITY[category]
        entry = {
            'id': str(target['id']),
            'name': str(target.get('name') or target['id']),
            'designation': str(target.get('designation') or target['id']),
            'kind': str(target.get('kind') or ''),
            'type': str(target.get('type') or ''),
            'category': category,
            'priority_rank': rank,
            'mag': None if target.get('mag') is None else float(target['mag']),
            'ra_deg': float(target['ra_deg']),
            'dec_deg': float(target['dec_deg']),
            'epoch': 'J2000',
            'axis_distance_px': None,
        }
        try:
            point = map_point(provider if mapping_mode == 'provider_wcs' else None,
                              entry['ra_deg'], entry['dec_deg'])
        except Exception as error:
            entry.update({'pixel': None, 'inside': False, 'error': str(error)})
        else:
            if point is None:
                entry.update({'pixel': None, 'inside': False,
                              'error': 'provider returned no pixel'})
            else:
                x, y = float(point[0]), float(point[1])
                entry.update({'pixel': {'x': x, 'y': y},
                              'inside': 0.0 <= x < width and 0.0 <= y < height})
                entry['axis_distance_px'] = round(
                    math.hypot(x - width / 2.0, y - height / 2.0), 2)
        targets.append(entry)
    result['targets'] = targets
    result['target_count'] = len(targets)
    if validity is not None:
        validity.note_mapping_source(source)
        result['validity'] = validity.snapshot()

    # Do not annotate pixels computed for a different camera geometry.  Live
    # frames advance every exposure while the camera/crop/scale stay the
    # same; the provider's mapping is still for that geometry, so a new
    # frame index alone does not invalidate the pixel positions.  A camera
    # switch, crop, binning or colour-space change does.
    try:
        after = read_frame()
        after_geometry_key, _after_geometry = geometry_binding(
            after['frame'], orientation, mirror)
        if after_geometry_key != geometry_key:
            result.update({'stale': True, 'reason': 'frame_changed', 'targets': [],
                           'target_count': 0})
            if validity is not None:
                validity.invalidate('geometry_changed')
                result['validity'] = validity.snapshot()
    except BridgeError as error:
        result.update({'stale': True, 'reason': error.code, 'targets': [],
                       'target_count': 0})
        if validity is not None:
            if error.code == 'camera_disconnected':
                validity.invalidate('camera_disconnected')
            result['validity'] = validity.snapshot()
    except (KeyError, TypeError):
        result.update({'stale': True, 'reason': 'no_frame', 'targets': [],
                       'target_count': 0})
        if validity is not None:
            result['validity'] = validity.snapshot()
    return result
