"""Eyepiece true-field calculation and WCS-sampled FOV geometry.

Pure standard-library Python (compatible with CPython and SharpCap's
IronPython).  No SharpCap/.NET imports and no device/mount/camera commands:
this module only turns PC-authoritative optics profile parameters plus a
read-only solved WCS into display-ready eyepiece metrics and camera-frame
field-of-view boundary samples.

Coordinate conventions:
- Eyepiece TFOV uses the field-stop formula when a field stop is configured;
  otherwise the AFOV / magnification estimate and marks ``estimated=True``.
- ``effective_focal_length_mm`` is authoritative and already includes any
  Barlow/reducer; optional ``focal_length_multiplier`` is descriptive only
  and is never multiplied into the focal length again.
- Frame pixel coordinates are SharpCap's 0-based camera frame pixels.
- CD/TAN matrix values are degrees per pixel, CRPIX is 0-based, matching the
  convention verified in ``bridge.annotation.tan_world_to_pixel``.
"""
import hashlib
import json
import math
import threading

RAD_TO_DEG = 180.0 / math.pi
DEFAULT_FOV_SAMPLES = 96
MIN_EFFECTIVE_FOCAL_MM = 1.0
MAX_EFFECTIVE_FOCAL_MM = 100000.0
MIN_APERTURE_MM = 0.1
MAX_APERTURE_MM = 5000.0
MIN_EYEPIECE_FL_MM = 0.1
MAX_EYEPIECE_FL_MM = 500.0
MIN_AFOV_DEG = 0.1
MAX_AFOV_DEG = 180.0
MIN_FIELD_STOP_MM = 0.1
MAX_FIELD_STOP_MM = 200.0
MIN_PIXEL_SCALE_ARCSEC = 0.001
MAX_PIXEL_SCALE_ARCSEC = 3600.0
MIN_MULTIPLIER = 0.05
MAX_MULTIPLIER = 100.0

# Phase 07R fixed angular reference rings (diameters in true sky degrees).
ANGULAR_RETICLE_DIAMETERS_DEG = (0.25, 0.5, 1.0, 2.0, 4.0)
SCALE_SOLVED = 'SCALE_SOLVED'
SCALE_CACHED = 'SCALE_CACHED'
SCALE_ESTIMATED = 'SCALE_ESTIMATED'
SCALE_UNKNOWN = 'SCALE_UNKNOWN'
ANGULAR_SCALE_STATES = (SCALE_SOLVED, SCALE_CACHED, SCALE_ESTIMATED, SCALE_UNKNOWN)


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    return value


def compute_eyepiece_metrics(optics, eyepiece):
    """Return magnification / TFOV / exit-pupil metrics or None if incomplete.

    ``effective_focal_length_mm`` is used exactly as supplied.  The optional
    ``focal_length_multiplier`` is never applied here (it is descriptive
    metadata only), preventing Barlow/reducer double-counting.
    """
    if not isinstance(optics, dict) or not isinstance(eyepiece, dict):
        return None
    effective_fl = _finite_number(optics.get('effective_focal_length_mm'))
    ep_fl = _finite_number(eyepiece.get('focal_length_mm'))
    afov = _finite_number(eyepiece.get('afov_deg'))
    if (effective_fl is None or ep_fl is None or ep_fl <= 0.0 or
            afov is None or effective_fl <= 0.0):
        return None
    magnification = effective_fl / ep_fl
    if not math.isfinite(magnification) or magnification <= 0.0:
        return None
    field_stop = eyepiece.get('field_stop_mm')
    field_stop_value = None if field_stop is None else _finite_number(field_stop)
    if field_stop is not None and (field_stop_value is None or field_stop_value <= 0.0):
        return None
    if field_stop_value is not None:
        tfov = RAD_TO_DEG * field_stop_value / effective_fl
        method = 'field_stop'
        estimated = False
    else:
        tfov = afov / magnification
        method = 'afov_estimate'
        estimated = True
    if not math.isfinite(tfov) or tfov <= 0.0:
        return None
    aperture = _finite_number(optics.get('telescope_aperture_mm'))
    exit_pupil = None
    if aperture is not None and aperture > 0.0:
        exit_pupil = aperture / magnification
        if not math.isfinite(exit_pupil):
            exit_pupil = None
    multiplier = _finite_number(optics.get('focal_length_multiplier'))
    return {
        'id': str(eyepiece.get('id') or ''),
        'name': str(eyepiece.get('name') or ''),
        'focal_length_mm': round(ep_fl, 6),
        'afov_deg': round(afov, 6),
        'field_stop_mm': None if field_stop_value is None else round(field_stop_value, 6),
        'telescope_aperture_mm': None if aperture is None else round(aperture, 6),
        'effective_focal_length_mm': round(effective_fl, 6),
        'focal_length_multiplier': (1.0 if multiplier is None else round(multiplier, 6)),
        'focal_length_multiplier_applied': False,
        'magnification': round(magnification, 6),
        'tfov_deg': round(tfov, 8),
        'true_fov_deg': round(tfov, 8),
        'estimated': bool(estimated),
        'method': method,
        'exit_pupil_mm': None if exit_pupil is None else round(exit_pupil, 6),
    }


def wcs_values(header, width, height):
    """Normalise a CD/TAN header with explicit frame dimensions, or None."""
    if not isinstance(header, dict):
        return None
    try:
        values = dict(header)
        values['NAXIS1'] = int(width)
        values['NAXIS2'] = int(height)
        if values['NAXIS1'] <= 0 or values['NAXIS2'] <= 0:
            return None
        for name in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2', 'CRPIX1', 'CRPIX2',
                     'CRVAL1', 'CRVAL2'):
            value = float(values[name])
            if not math.isfinite(value):
                return None
            values[name] = value
    except (KeyError, TypeError, ValueError):
        return None
    det = values['CD1_1'] * values['CD2_2'] - values['CD1_2'] * values['CD2_1']
    if not math.isfinite(det) or abs(det) < 1e-20:
        return None
    return values


def pixel_to_world(wcs, x, y):
    """Inverse TAN projection: 0-based pixel -> (RA deg, Dec deg)."""
    cd = [[math.radians(float(wcs['CD1_1'])), math.radians(float(wcs['CD1_2']))],
          [math.radians(float(wcs['CD2_1'])), math.radians(float(wcs['CD2_2']))]]
    dx = float(x) - float(wcs['CRPIX1'])
    dy = float(y) - float(wcs['CRPIX2'])
    xi = cd[0][0] * dx + cd[0][1] * dy
    eta = cd[1][0] * dx + cd[1][1] * dy
    rho = math.hypot(xi, eta)
    ra0 = math.radians(float(wcs['CRVAL1']))
    dec0 = math.radians(float(wcs['CRVAL2']))
    if rho < 1e-18:
        return (float(wcs['CRVAL1']) % 360.0, float(wcs['CRVAL2']))
    c = math.atan(rho)
    sin_c, cos_c = math.sin(c), math.cos(c)
    dec = math.asin(max(-1.0, min(1.0, cos_c * math.sin(dec0) +
                                  eta * sin_c * math.cos(dec0) / rho)))
    ra = ra0 + math.atan2(xi * sin_c,
                          rho * math.cos(dec0) * cos_c - eta * math.sin(dec0) * sin_c)
    return (math.degrees(ra) % 360.0, math.degrees(dec))


def world_to_pixel(wcs, ra_deg, dec_deg):
    """Forward TAN projection: (RA deg, Dec deg) -> 0-based pixel (x, y)."""
    cd = [[math.radians(float(wcs['CD1_1'])), math.radians(float(wcs['CD1_2']))],
          [math.radians(float(wcs['CD2_1'])), math.radians(float(wcs['CD2_2']))]]
    crpix = [float(wcs['CRPIX1']), float(wcs['CRPIX2'])]
    crval = [float(wcs['CRVAL1']), float(wcs['CRVAL2'])]
    ra0, dec0 = math.radians(crval[0]), math.radians(crval[1])
    ra, dec = math.radians(float(ra_deg)), math.radians(float(dec_deg))
    dra = ra - ra0
    cosc = math.sin(dec0) * math.sin(dec) + math.cos(dec0) * math.cos(dec) * math.cos(dra)
    if not math.isfinite(cosc) or abs(cosc) < 1e-12:
        raise ValueError('TAN projection singularity')
    xi = math.cos(dec) * math.sin(dra) / cosc
    eta = (math.cos(dec0) * math.sin(dec) - math.sin(dec0) * math.cos(dec) * math.cos(dra)) / cosc
    det = cd[0][0] * cd[1][1] - cd[0][1] * cd[1][0]
    if not math.isfinite(det) or abs(det) < 1e-20:
        raise ValueError('CD matrix is singular')
    dx = (cd[1][1] * xi - cd[0][1] * eta) / det
    dy = (-cd[1][0] * xi + cd[0][0] * eta) / det
    return crpix[0] + dx, crpix[1] + dy


def offset_world(ra_deg, dec_deg, bearing_rad, angular_deg):
    """Spherical destination point from bearing (0=N, pi/2=E) and distance."""
    ra1 = math.radians(float(ra_deg))
    dec1 = math.radians(float(dec_deg))
    bearing = float(bearing_rad)
    angle = math.radians(float(angular_deg))
    sin_dec2 = (math.sin(dec1) * math.cos(angle) +
                math.cos(dec1) * math.sin(angle) * math.cos(bearing))
    dec2 = math.asin(max(-1.0, min(1.0, sin_dec2)))
    y = math.sin(bearing) * math.sin(angle) * math.cos(dec1)
    x = math.cos(angle) - math.sin(dec1) * math.sin(dec2)
    ra2 = ra1 + math.atan2(y, x)
    return (math.degrees(ra2) % 360.0, math.degrees(dec2))


def angular_separation_deg(ra1, dec1, ra2, dec2):
    ra1, dec1, ra2, dec2 = map(math.radians, (ra1, dec1, ra2, dec2))
    dra = ra2 - ra1
    a = (math.cos(dec2) * math.sin(dra)) ** 2 + (
        math.cos(dec1) * math.sin(dec2) - math.sin(dec1) * math.cos(dec2) * math.cos(dra)) ** 2
    b = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(dra)
    return math.degrees(math.atan2(math.sqrt(a), b))


def sample_fov_boundary(wcs, center_x, center_y, radius_deg,
                        samples=DEFAULT_FOV_SAMPLES):
    """Sample a true angular circle around a frame-pixel centre via TAN WCS.

    Returns a list of ``(x, y)`` camera-frame pixel samples, or None if the
    projection fails.  Sampling captures non-square pixels, CD rotation/mirror
    and TAN projection distortion instead of assuming a perfect pixel circle.
    """
    if not isinstance(wcs, dict):
        return None
    if not isinstance(samples, int) or samples < 8 or samples > 256:
        return None
    radius = _finite_number(radius_deg)
    if radius is None or radius <= 0.0 or radius >= 89.0:
        return None
    try:
        ra_c, dec_c = pixel_to_world(wcs, center_x, center_y)
        points = []
        for i in range(samples):
            bearing = 2.0 * math.pi * float(i) / float(samples)
            ra, dec = offset_world(ra_c, dec_c, bearing, radius)
            x, y = world_to_pixel(wcs, ra, dec)
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            points.append((x, y))
        return points
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError):
        return None


def boundary_exceeds_frame(points, frame_w, frame_h, tolerance=0.01):
    """True when any boundary sample falls outside the camera frame."""
    if not isinstance(points, list) or not points:
        return False
    fw = float(frame_w)
    fh = float(frame_h)
    for x, y in points:
        if (x < -tolerance or y < -tolerance or
                x > fw + tolerance or y > fh + tolerance):
            return True
    return False


def estimated_circle_boundary(center_x, center_y, radius_px, samples=DEFAULT_FOV_SAMPLES):
    """Circular boundary in frame pixels for a validated pixel-scale estimate."""
    if not isinstance(samples, int) or samples < 8 or samples > 256:
        return None
    cx = _finite_number(center_x)
    cy = _finite_number(center_y)
    r = _finite_number(radius_px)
    if cx is None or cy is None or r is None or r <= 0.0:
        return None
    points = []
    for i in range(samples):
        angle = 2.0 * math.pi * float(i) / float(samples)
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return points


def wcs_pixel_scale_arcsec(wcs):
    """Mean pixel scale from CD matrix determinant (arcsec/pixel), or None."""
    try:
        det_deg2 = (float(wcs['CD1_1']) * float(wcs['CD2_2']) -
                    float(wcs['CD1_2']) * float(wcs['CD2_1']))
        if not math.isfinite(det_deg2) or abs(det_deg2) < 1e-20:
            return None
        return math.sqrt(abs(det_deg2)) * 3600.0
    except (KeyError, TypeError, ValueError):
        return None


def wcs_direction_vectors(wcs, center_x, center_y, radius_deg):
    """Local unit pixel vectors for celestial North and East at a pixel.

    The vectors are in camera-frame pixel space and include any WCS mirror
    or rotation.  They are unit-length in frame pixels; the display layer
    maps both endpoints through the same orientation/view transform as the
    image.  Returns ((ndx, ndy), (edx, edy)) or None.
    """
    try:
        ra_c, dec_c = pixel_to_world(wcs, center_x, center_y)
        step = min(0.01, max(0.0001, float(radius_deg) / 1000.0))
        ra_n, dec_n = offset_world(ra_c, dec_c, 0.0, step)
        ra_e, dec_e = offset_world(ra_c, dec_c, math.pi * 0.5, step)
        xn, yn = world_to_pixel(wcs, ra_n, dec_n)
        xe, ye = world_to_pixel(wcs, ra_e, dec_e)
        ndx, ndy = xn - float(center_x), yn - float(center_y)
        edx, edy = xe - float(center_x), ye - float(center_y)
        nlen = math.hypot(ndx, ndy)
        elen = math.hypot(edx, edy)
        if (not math.isfinite(nlen) or not math.isfinite(elen) or
                nlen < 1e-12 or elen < 1e-12):
            return None
        return ((ndx / nlen, ndy / nlen), (edx / elen, edy / elen))
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError):
        return None


def _fov_unavailable(fov, reason):
    fov.update({
        'available': False,
        'reason': reason,
        'source': 'none',
        'estimated': False,
        'trusted_wcs': False,
        'center': None,
        'angular_radius_deg': None,
        'radius_px': None,
        'samples': [],
        'exceeds_frame': False,
        'north': None,
        'east': None,
        'pixel_scale_arcsec_per_px': None,
    })
    return fov


def build_fov_response(profile_entry, geometry, frame, wcs=None, validity=None,
                       wcs_reason=None, samples=DEFAULT_FOV_SAMPLES):
    """Build the compact ``optics.fov`` response for the firmware display.

    ``profile_entry`` is one profile entry from ``OpticsProfileStore.describe``
    (contains ``optics``, ``state``, ``active_point``).  ``wcs`` must only be
    supplied when the adapter has verified a FRESH solve and a trusted
    provider CD/TAN header; ``validity`` is included for diagnostics/local
    staleness gating.  The returned object is JSON-serialisable and bounded
    well below the USB link's 8 KiB response limit.
    """
    optics = profile_entry.get('optics') if isinstance(profile_entry, dict) else None
    if not isinstance(optics, dict):
        optics = {}
    eyepieces = optics.get('eyepieces') if isinstance(optics.get('eyepieces'), list) else []
    active_id = str(optics.get('active_eyepiece_id') or '')
    active_ep = None
    for item in eyepieces:
        if isinstance(item, dict) and str(item.get('id') or '') == active_id:
            active_ep = item
            break
    if active_ep is None and eyepieces and isinstance(eyepieces[0], dict):
        active_ep = eyepieces[0]
    metrics = compute_eyepiece_metrics(optics, active_ep) if active_ep is not None else None
    geometry_key = ''
    frame_w = frame_h = 0
    if isinstance(geometry, dict):
        geometry_key = str(geometry.get('geometry_key') or '')
        frame_w = int(geometry.get('image_width') or 0)
        frame_h = int(geometry.get('image_height') or 0)
    if isinstance(frame, dict):
        if not frame_w:
            try:
                frame_w = int(frame.get('width') or 0)
                frame_h = int(frame.get('height') or 0)
            except (TypeError, ValueError):
                frame_w = frame_h = 0
    state = str(profile_entry.get('state') or 'unavailable') if isinstance(profile_entry, dict) else 'unavailable'
    reason = str(profile_entry.get('reason') or '') if isinstance(profile_entry, dict) else ''
    point = profile_entry.get('active_point') if isinstance(profile_entry, dict) else None
    axis = None
    if isinstance(point, dict) and state == 'calibrated':
        try:
            axis = {'x': float(point['x']), 'y': float(point['y'])}
            if not (math.isfinite(axis['x']) and math.isfinite(axis['y'])):
                axis = None
        except (KeyError, TypeError, ValueError):
            axis = None
    calibration = {
        'state': state,
        'reason': reason,
        'point_valid': axis is not None,
        'axis': axis,
    }
    fov = {}
    if metrics is None:
        _fov_unavailable(fov, 'no_eyepiece_configured' if not active_ep else 'optics_incomplete')
    elif axis is None:
        _fov_unavailable(fov, state if state in ('recalibration_required',
                                                  'confirmation_required', 'unavailable')
                         else 'not_calibrated')
    elif frame_w <= 0 or frame_h <= 0:
        _fov_unavailable(fov, 'camera_unavailable')
    else:
        tfov = float(metrics['tfov_deg'])
        radius_deg = tfov * 0.5
        fov.update({
            'angular_radius_deg': round(radius_deg, 8),
            'center': {'x': round(axis['x'], 4), 'y': round(axis['y'], 4)},
        })
        boundary = None
        source = 'none'
        trusted = False
        estimated = False
        pixel_scale = None
        north = east = None
        radius_px = None
        wcs_ok = False
        if isinstance(wcs, dict) and wcs_reason is None:
            boundary = sample_fov_boundary(wcs, axis['x'], axis['y'], radius_deg, samples)
            if boundary is not None:
                source = 'wcs'
                trusted = True
                wcs_ok = True
                pixel_scale = wcs_pixel_scale_arcsec(wcs)
                vecs = wcs_direction_vectors(wcs, axis['x'], axis['y'], radius_deg)
                if vecs is not None:
                    (ndx, ndy), (edx, edy) = vecs
                    north = {'dx': round(ndx, 6), 'dy': round(ndy, 6)}
                    east = {'dx': round(edx, 6), 'dy': round(edy, 6)}
        if not wcs_ok:
            configured_scale = _finite_number(optics.get('pixel_scale_arcsec_per_px'))
            if (configured_scale is not None and
                    MIN_PIXEL_SCALE_ARCSEC <= configured_scale <= MAX_PIXEL_SCALE_ARCSEC):
                pixel_scale = configured_scale
                radius_px = (radius_deg * 3600.0) / configured_scale
                boundary = estimated_circle_boundary(axis['x'], axis['y'], radius_px, samples)
                if boundary is not None:
                    source = 'pixel_scale_estimate'
                    estimated = True
                    trusted = False
        if boundary is None:
            if not isinstance(wcs, dict):
                reason_code = ('wcs_stale' if isinstance(validity, dict) and
                               validity.get('state') not in (None, 'FRESH') and
                               validity.get('state') not in ('NO_SOLUTION',) else
                               (wcs_reason or 'wcs_unavailable_no_pixel_scale'))
                if reason_code == 'no_solution':
                    reason_code = 'wcs_unavailable_no_pixel_scale'
            else:
                reason_code = 'projection_failed'
            _fov_unavailable(fov, reason_code)
        else:
            exceeds = boundary_exceeds_frame(boundary, frame_w, frame_h)
            fov.update({
                'available': True,
                'reason': '',
                'source': source,
                'estimated': bool(estimated),
                'trusted_wcs': bool(trusted),
                'center': {'x': round(axis['x'], 4), 'y': round(axis['y'], 4)},
                'angular_radius_deg': round(radius_deg, 8),
                'radius_px': None if radius_px is None else round(radius_px, 3),
                'samples': [[round(float(x), 2), round(float(y), 2)] for x, y in boundary],
                'exceeds_frame': bool(exceeds),
                'north': north if trusted else None,
                'east': east if trusted else None,
                'pixel_scale_arcsec_per_px': None if pixel_scale is None else round(pixel_scale, 6),
            })
    response = {
        'schema_version': 1,
        'profile_id': str(profile_entry.get('id') or '') if isinstance(profile_entry, dict) else '',
        'profile_name': str(profile_entry.get('name') or '') if isinstance(profile_entry, dict) else '',
        'geometry_key': geometry_key,
        'frame': {'width': frame_w, 'height': frame_h},
        'calibration': calibration,
        'eyepiece': metrics,
        'fov': fov,
        'validity': (None if not isinstance(validity, dict) else {
            'state': validity.get('state'),
            'reason': validity.get('reason'),
            'field_motion_verified': False,
        }),
    }
    return response


# ---- Phase 07R: angular scale (independent of eyepiece FOV simulation) ----

def _valid_angular_scale(scale):
    value = _finite_number(scale)
    if value is None:
        return None
    if value < MIN_PIXEL_SCALE_ARCSEC or value > MAX_PIXEL_SCALE_ARCSEC:
        return None
    return value


def scale_profile_fingerprint(optics):
    """Short digest of the optical-device fields that affect pixel scale.

    Eyepiece selection/FOV parameters are intentionally excluded: the fixed
    angular rings describe camera pixels, not an eyepiece TFOV.  The digest
    still changes when the operator edits focal length / multiplier /
    aperture / configured pixel-scale estimate or switches profile.
    """
    core = {}
    if isinstance(optics, dict):
        for key in ('telescope_aperture_mm', 'effective_focal_length_mm',
                    'focal_length_multiplier', 'pixel_scale_arcsec_per_px'):
            core[key] = optics.get(key)
    raw = json.dumps(core, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def angular_scale_cache_key(profile_entry, geometry, frame=None):
    """Binding key for a reusable verified pixel scale, or '' if unavailable.

    Includes camera/ROI/binning/resolution geometry (via geometry_key),
    active optics profile and optical fields.  Display rotation, mirror,
    zoom and pan are display-only and never change this key.  A camera
    switch, binning/ROI/resolution change or profile/optics edit changes the
    key, so the old scale is discarded and must be re-verified.
    """
    if not isinstance(geometry, dict):
        return ''
    geometry_key = str(geometry.get('geometry_key') or '')
    try:
        width = int(geometry.get('image_width') or 0)
        height = int(geometry.get('image_height') or 0)
    except (TypeError, ValueError):
        width = height = 0
    if isinstance(frame, dict):
        try:
            fw = int(frame.get('width') or 0)
            fh = int(frame.get('height') or 0)
        except (TypeError, ValueError):
            fw = fh = 0
        if fw != width or fh != height:
            return ''
    if not geometry_key or width <= 0 or height <= 0:
        return ''
    profile_id = str(profile_entry.get('id') or '') if isinstance(profile_entry, dict) else ''
    optics = profile_entry.get('optics') if isinstance(profile_entry, dict) else None
    return '%s|%s|%s|%dx%d' % (geometry_key, profile_id,
                               scale_profile_fingerprint(optics),
                               width, height)


class AngularScaleCache(object):
    """In-memory cache of the last WCS-verified camera pixel angular scale.

    Kept separate from solve position validity: once a fresh CD/TAN WCS has
    supplied a scale for a given geometry/profile binding, moving the
    telescope or letting the solve expire must not hide the fixed angular
    rings.  The cache never supplies sky coordinates, overlay targets or
    N/E pointing; those remain governed by Phase 04 solve validity.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entry = None

    def observe(self, key):
        """Invalidate cached scale when geometry/profile binding changes."""
        if not key:
            return
        with self._lock:
            if self._entry is not None and self._entry.get('key') != key:
                self._entry = None

    def get(self, key):
        if not key:
            return None
        with self._lock:
            entry = self._entry
            if entry is not None and entry.get('key') == key:
                return dict(entry)
            return None

    def remember(self, key, scale_arcsec_per_px):
        scale = _valid_angular_scale(scale_arcsec_per_px)
        if not key or scale is None:
            return False
        with self._lock:
            self._entry = {
                'key': key,
                'source': 'wcs',
                'pixel_scale_arcsec_per_px': round(scale, 6),
            }
        return True

    def clear(self):
        with self._lock:
            self._entry = None

    def snapshot(self):
        with self._lock:
            return None if self._entry is None else dict(self._entry)


def _scale_response(profile_id, geometry_key, frame_w, frame_h, validity):
    position_valid = (isinstance(validity, dict) and
                      validity.get('state') == 'FRESH')
    return {
        'schema_version': 1,
        'state': SCALE_UNKNOWN,
        'available': False,
        'source': 'none',
        'estimated': False,
        'cached': False,
        'pixel_scale_arcsec_per_px': None,
        'reason': '',
        'profile_id': profile_id,
        'geometry_key': geometry_key,
        'frame': {'width': frame_w, 'height': frame_h},
        'position_valid': position_valid,
        'validity': {
            'state': (validity.get('state') if isinstance(validity, dict) else None),
            'reason': (validity.get('reason') if isinstance(validity, dict) else None),
        },
    }


def build_angular_scale_response(profile_entry, geometry, frame,
                                 wcs=None, validity=None, wcs_reason=None,
                                 cached=None):
    """Build the compact ``optics.angular_scale`` response.

    Priority: fresh verified WCS (SCALE_SOLVED) -> previously verified WCS
    scale under the same geometry/profile binding (SCALE_CACHED) -> explicit
    profile pixel-scale estimate (SCALE_ESTIMATED) -> SCALE_UNKNOWN.  Expired
    sky coordinates are never returned.  ``cached`` is the dict returned by
    ``AngularScaleCache.get(key)`` (or None).
    """
    profile_id = str(profile_entry.get('id') or '') if isinstance(profile_entry, dict) else ''
    optics = profile_entry.get('optics') if isinstance(profile_entry, dict) else None
    if not isinstance(optics, dict):
        optics = {}
    geometry_key = ''
    frame_w = frame_h = 0
    if isinstance(geometry, dict):
        geometry_key = str(geometry.get('geometry_key') or '')
        try:
            frame_w = int(geometry.get('image_width') or 0)
            frame_h = int(geometry.get('image_height') or 0)
        except (TypeError, ValueError):
            frame_w = frame_h = 0
    if isinstance(frame, dict):
        try:
            fw = int(frame.get('width') or 0)
            fh = int(frame.get('height') or 0)
        except (TypeError, ValueError):
            fw = fh = 0
        if frame_w and frame_h and (fw, fh) != (frame_w, frame_h):
            geometry_key = ''
        if not frame_w and not frame_h:
            frame_w, frame_h = fw, fh
    response = _scale_response(profile_id, geometry_key, frame_w, frame_h, validity)
    if not geometry_key or frame_w <= 0 or frame_h <= 0:
        response['reason'] = 'camera_unavailable'
        return response
    key = angular_scale_cache_key(profile_entry, geometry, frame)
    if not key:
        response['reason'] = 'camera_unavailable'
        return response
    if isinstance(wcs, dict) and wcs_reason is None:
        scale = _valid_angular_scale(wcs_pixel_scale_arcsec(wcs))
        if scale is not None:
            response.update({
                'state': SCALE_SOLVED,
                'available': True,
                'source': 'wcs',
                'pixel_scale_arcsec_per_px': round(scale, 6),
                'reason': '',
            })
            return response
    if isinstance(cached, dict) and cached.get('key') == key:
        cached_scale = _valid_angular_scale(cached.get('pixel_scale_arcsec_per_px'))
        if cached_scale is not None:
            response.update({
                'state': SCALE_CACHED,
                'available': True,
                'source': 'cached_wcs',
                'cached': True,
                'pixel_scale_arcsec_per_px': round(cached_scale, 6),
                'reason': '',
            })
            return response
    configured = _valid_angular_scale(optics.get('pixel_scale_arcsec_per_px'))
    profile_state = str(profile_entry.get('state') or '') if isinstance(profile_entry, dict) else ''
    if configured is not None and profile_state not in ('recalibration_required',
                                                        'confirmation_required',
                                                        'unavailable'):
        response.update({
            'state': SCALE_ESTIMATED,
            'available': True,
            'source': 'pixel_scale_estimate',
            'estimated': True,
            'pixel_scale_arcsec_per_px': round(configured, 6),
            'reason': '',
        })
        return response
    if profile_state == 'recalibration_required':
        response['reason'] = 'recalibration_required'
    elif profile_state == 'confirmation_required':
        response['reason'] = 'confirmation_required'
    elif isinstance(wcs, dict) and wcs_reason is None:
        response['reason'] = 'wcs_unavailable'
    elif wcs_reason and isinstance(validity, dict) and validity.get('state') == 'FRESH':
        response['reason'] = str(wcs_reason)
    elif isinstance(validity, dict) and validity.get('state') not in (None, 'NO_SOLUTION'):
        response['reason'] = str(validity.get('reason') or 'solve_for_scale')
    else:
        response['reason'] = 'no_solution'
    return response
