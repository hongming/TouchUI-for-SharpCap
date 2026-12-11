"""Pure helpers for live frame binding and annotation overlays.

This module has no .NET imports so the binding and validation rules can be
unit-tested on CPython.  SharpCap objects are read only inside the adapter.
"""
import hashlib
import json
import math

from bridge.core import BridgeError

TARGET_LIMIT = 100


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BridgeError('invalid_params', '%s must be a finite number' % name)
    value = float(value)
    if not math.isfinite(value):
        raise BridgeError('invalid_params', '%s must be a finite number' % name)
    return value


def normalise_targets(targets):
    """Validate the small target list sent by the annotation client."""
    if not isinstance(targets, list):
        raise BridgeError('invalid_params', 'targets must be a list')
    if len(targets) > TARGET_LIMIT:
        raise BridgeError('invalid_params', 'targets may contain at most %d objects' % TARGET_LIMIT)
    result = []
    for index, target in enumerate(targets):
        if not isinstance(target, dict):
            raise BridgeError('invalid_params', 'targets[%d] must be an object' % index)
        if 'ra_deg' in target:
            ra = _finite(target['ra_deg'], 'ra_deg')
        elif 'ra_hours' in target:
            ra = _finite(target['ra_hours'], 'ra_hours') * 15.0
        else:
            raise BridgeError('invalid_params', 'targets[%d] needs ra_deg or ra_hours' % index)
        dec = _finite(target.get('dec_deg'), 'dec_deg')
        if not 0.0 <= ra < 360.0:
            raise BridgeError('out_of_range', 'targets[%d] RA is outside [0,360)' % index)
        if not -90.0 <= dec <= 90.0:
            raise BridgeError('out_of_range', 'targets[%d] Dec is outside [-90,90]' % index)
        epoch = str(target.get('epoch', 'J2000')).upper()
        if epoch not in ('J2000', 'JNOW'):
            raise BridgeError('invalid_params', 'targets[%d] epoch must be J2000 or JNOW' % index)
        result.append({
            'id': str(target.get('id', 'target-%d' % index)),
            'name': str(target.get('name', target.get('id', 'target-%d' % index))),
            'type': str(target.get('type', 'unknown')),
            'ra_deg': ra, 'dec_deg': dec, 'epoch': epoch,
            'source': str(target.get('source', 'client catalog')),
        })
    return result


def frame_binding(frame, orientation_deg=None, mirror=None):
    """Create the binding object; frame is the adapter's scalar metadata."""
    if not isinstance(frame, dict) or not frame.get('frame_end_utc') or frame.get('frame_index') is None:
        raise BridgeError('no_frame', 'A displayed frame with identity is required')
    identity = [frame.get('camera'), int(frame['frame_index']), str(frame['frame_end_utc']),
                int(frame.get('width', 0)), int(frame.get('height', 0)),
                int(frame.get('bit_depth', 0)), str(frame.get('colour_space', '')),
                frame.get('binning')]
    frame_id = frame.get('frame_id') or json.dumps(identity, separators=(',', ':'), sort_keys=True)
    binding = {
        'image_id': frame_id, 'frame_id': frame_id,
        'camera_id': str(frame.get('camera', '')),
        'frame_index': int(frame['frame_index']),
        'frame_end_utc': str(frame['frame_end_utc']),
        'width': int(frame.get('width', 0)), 'height': int(frame.get('height', 0)),
        'bit_depth': int(frame.get('bit_depth', 0)),
        'colour_space': str(frame.get('colour_space', '')),
        'binning': frame.get('binning'),
        'crop': frame.get('crop') or [0, 0, int(frame.get('width', 0)), int(frame.get('height', 0))],
        'orientation_deg': None if orientation_deg is None else float(orientation_deg),
        'mirror': mirror,
    }
    return frame_id, binding


def calibration_digest(frame_id, wcs):
    payload = json.dumps({'frame_id': frame_id, 'wcs': wcs}, sort_keys=True,
                         separators=(',', ':'), default=str)
    return 'cal-' + hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]


def geometry_binding(frame, orientation_deg=None, mirror=None):
    """Stable calibration geometry, deliberately excluding frame index/time.

    A calibration is allowed to outlive individual frames while the camera
    identity, sensor geometry and display geometry are unchanged.  The
    point-in-time frame_id remains available separately for diagnostics and
    for the one-frame transaction.
    """
    frame_id, binding = frame_binding(frame, orientation_deg, mirror)
    geometry = {
        'camera_id': binding['camera_id'],
        'width': binding['width'], 'height': binding['height'],
        'bit_depth': binding['bit_depth'], 'colour_space': binding['colour_space'],
        'binning': binding['binning'], 'crop': binding['crop'],
        'orientation_deg': binding['orientation_deg'], 'mirror': binding['mirror'],
    }
    key = json.dumps(geometry, sort_keys=True, separators=(',', ':'), default=str)
    return 'geom-' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:24], geometry


def geometry_calibration_digest(geometry, wcs):
    """Digest of the stable image-to-sky mapping, not of the pointing.

    SharpCap's provider WCS follows the mount (CRVAL1/CRVAL2) as it tracks,
    so hashing the exact centre would stale the calibration one frame after
    it was taken even though the mapping is unchanged.  Mount pointing is
    guarded separately (0.02 deg in annotation.overlay_calibrated); here only
    the plate scale/orientation/CRPIX part of the WCS is bound.
    """
    if wcs is not None:
        wcs = {key: value for key, value in wcs.items()
               if key not in ('CRVAL1', 'CRVAL2')}
    payload = json.dumps({'geometry': geometry, 'wcs': wcs}, sort_keys=True,
                         separators=(',', ':'), default=str)
    return 'cal-' + hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]


def angular_separation_deg(ra1, dec1, ra2, dec2):
    """Great-circle separation in degrees; used for pointing binding."""
    ra1, dec1, ra2, dec2 = map(math.radians, (ra1, dec1, ra2, dec2))
    dra = ra2 - ra1
    a = (math.cos(dec2) * math.sin(dra)) ** 2 + (
        math.cos(dec1) * math.sin(dec2) - math.sin(dec1) * math.cos(dec2) * math.cos(dra)) ** 2
    b = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(dra)
    return math.degrees(math.atan2(math.sqrt(a), b))


def stale_reason(expected_frame_id, expected_calibration_id, frame_id, calibration_id, can_map_pixel):
    """Return a machine-readable reason when a requested binding is stale."""
    if not can_map_pixel:
        return 'provider_unavailable'
    if expected_frame_id and expected_frame_id != frame_id:
        return 'frame_changed'
    if expected_calibration_id and expected_calibration_id != calibration_id:
        return 'calibration_changed'
    return None


def tan_world_to_pixel(wcs, ra_deg, dec_deg):
    """Convert ICRS/J2000 RA/Dec to SharpCap pixel coordinates.

    CDHeaderInfo exposes a standard TAN CD matrix.  SharpCap's pixel
    coordinates are 0-based (RefPoint for 1280x960 is 640,480), so CRPIX is
    used as a 0-based reference here; this is the convention verified by the
    provider MapPixel/MapCoordinate round-trip.  The live adapter uses the
    provider's own MapCoordinate for conversion; this helper is for offline
    validation and tests.
    """
    try:
        # CDHeaderInfo's CD values are degrees per pixel; xi/eta are radians.
        cd = [[math.radians(float(wcs['CD1_1'])), math.radians(float(wcs['CD1_2']))],
              [math.radians(float(wcs['CD2_1'])), math.radians(float(wcs['CD2_2']))]]
        crpix = [float(wcs['CRPIX1']), float(wcs['CRPIX2'])]
        crval = [float(wcs['CRVAL1']), float(wcs['CRVAL2'])]
    except (KeyError, TypeError, ValueError) as error:
        raise BridgeError('invalid_calibration', 'CD/TAN calibration is incomplete: %s' % error)
    ra0, dec0 = math.radians(crval[0]), math.radians(crval[1])
    ra, dec = math.radians(float(ra_deg)), math.radians(float(dec_deg))
    dra = ra - ra0
    cosc = math.sin(dec0) * math.sin(dec) + math.cos(dec0) * math.cos(dec) * math.cos(dra)
    if not math.isfinite(cosc) or abs(cosc) < 1e-12:
        raise BridgeError('out_of_range', 'Target is at the TAN projection singularity')
    xi = math.cos(dec) * math.sin(dra) / cosc
    eta = (math.cos(dec0) * math.sin(dec) - math.sin(dec0) * math.cos(dec) * math.cos(dra)) / cosc
    det = cd[0][0] * cd[1][1] - cd[0][1] * cd[1][0]
    if not math.isfinite(det) or abs(det) < 1e-20:
        raise BridgeError('invalid_calibration', 'CD matrix is singular')
    dx = (cd[1][1] * xi - cd[0][1] * eta) / det
    dy = (-cd[1][0] * xi + cd[0][0] * eta) / det
    return crpix[0] + dx, crpix[1] + dy


def target_pixels(wcs, targets):
    """Return target pixel results; off-image is reported, not hidden here."""
    result = []
    for target in targets:
        entry = dict(target)
        try:
            x, y = tan_world_to_pixel(wcs, target['ra_deg'], target['dec_deg'])
            entry.update({'pixel': {'x': x, 'y': y},
                          'inside': 0.0 <= x < float(wcs.get('NAXIS1', 0)) and
                                    0.0 <= y < float(wcs.get('NAXIS2', 0))})
        except BridgeError as error:
            entry.update({'pixel': None, 'inside': False, 'error': '%s: %s' % (error.code, str(error))})
        result.append(entry)
    return result
