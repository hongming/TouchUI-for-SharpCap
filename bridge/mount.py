"""Bounded ASCOM/ASCOM Alpaca mount control with asynchronous task state.

Connected ASCOM and ASCOM Alpaca mounts are supported by default.  Known
drivers retain exact-match jog convention overrides; other connected ASCOM /
ASCOM Alpaca drivers use the standard SharpCap/ASCOM defaults.  Non-ASCOM
mounts, disconnected mounts and unsupported capabilities are refused.  This
module deliberately has no .NET imports at module scope so its guard and task
logic can be unit-tested on CPython.  SharpCap/.NET objects are touched only
inside callbacks supplied by SharpCapAdapter.invoke.
"""
import math
import threading
import time
import uuid

from bridge.core import BridgeError

TERMINAL = ('succeeded', 'failed', 'cancelled')
GOTO_MIN_ALTITUDE_DEG = 30.0
SIDEREAL_RATE_DEG_PER_SECOND = 0.004178074623790057

# Exact-match overrides for drivers with directly measured MoveAxis quirks.
# These are not an allowlist: any other connected ASCOM / ASCOM Alpaca mount
# uses GENERIC_ASCOM_PROFILE below.
KNOWN_DRIVER_OVERRIDES = (
    {
        'key': 'omnisim',
        'name': 'Alpaca Telescope Simulator',
        'description': 'Software Telescope Simulator for ASCOM',
        'driver_prefix': 'TelescopeSimulator, Version=0.5.0.0',
        # Verified on OmniSim: positive ASCOM axis rate decreases both
        # displayed RA and Dec.  Its MoveAxis integer overload was driven with
        # the AxisRate sidereal multiple, not the degrees/second value.
        'jog_axis_sign': -1.0,
        'jog_rate_mode': 'sidereal_multiple',
    },
    {
        'key': 'sky_simulator_alpaca',
        'name': 'Mount Sky Simulator for ALPACA',
        'description': 'Sky simulator mount.',
        'driver_prefix': 'Sky simulator mount.',
        # Round 12 bounded probe: ASCOM Axis 0/1 positive rates both decrease
        # RA/Dec on this driver, so the UI direction is flipped.  MoveAxis
        # takes degrees/second, not OmniSim's sidereal multiple.
        'jog_axis_sign': -1.0,
        'jog_rate_mode': 'degrees_per_second',
        # SharpCap's MoveAxis(Int32, Double) treats its Double as a sidereal
        # multiple even for this Alpaca proxy: command 3.0 produced a measured
        # 0.01256 deg/s (3 x 0.004178).  Convert the UI's deg/s rate to that
        # unit; verified again with a bounded move before acceptance.
        'jog_rate_scale': 1.0 / SIDEREAL_RATE_DEG_PER_SECOND,
    },
    {
        'key': 'ioptron_ascom',
        'name': 'iOptron CEM120,70,40,26, GEM, HEM, HAE, HAZ series and SkyHunter Mount',
        'description': 'iOptron CEM120,70,40,26, GEM, HEM, HAE, HAZ series and SkyHunter Mount',
        'driver_prefix': 'iOptron CEM120,70,40,26, GEM, HEM, HAE, HAZ series and SkyHunter Mount Driver',
        # Real-hardware verification 2026-12-17: iOptron HAE 29C EC in
        # AltAz/AA mode with iOptron ASCOM driver V10.02.  Vertical axis 1 uses
        # standard positive ASCOM direction; horizontal axis 0 is reversed
        # relative to the UI right/left arrows (observed after a first pass
        # that made both axes positive and left/right remained inverted).
        # Other iOptron models/modes sharing this driver need separate checks.
        'jog_axis_signs': (-1.0, 1.0),
        'jog_rate_mode': 'degrees_per_second',
        'jog_rate_scale': 1.0 / SIDEREAL_RATE_DEG_PER_SECOND,
    },
)

def _profile_axis_signs(profile):
    """Return (axis0_sign, axis1_sign) for a driver profile."""
    signs = profile.get('jog_axis_signs')
    if signs is None:
        scalar = float(profile.get('jog_axis_sign', 1.0))
        return (scalar, scalar)
    if len(signs) != 2:
        raise ValueError('jog_axis_signs must contain two signs')
    return (float(signs[0]), float(signs[1]))

# Default profile for connected ASCOM / ASCOM Alpaca drivers that do not need
# one of the measured overrides above.  ASCOM MoveAxis uses positive axis rates
# to increase the commanded axis; this was verified on a real iOptron HAE 29C EC
# in AltAz/AA mode with iOptron ASCOM driver V10.02 on 2026-12-17 (the previous
# -1 assumption reversed all four UI arrows).  Simulator quirks remain isolated
# in KNOWN_DRIVER_OVERRIDES; the rate scale still converts UI degrees/second to
# SharpCap's sidereal-multiple MoveAxis convention.
GENERIC_ASCOM_PROFILE = {
    'key': 'ascom',
    'jog_axis_sign': 1.0,
    'jog_rate_mode': 'degrees_per_second',
    'jog_rate_scale': 1.0 / SIDEREAL_RATE_DEG_PER_SECOND,
}


def _text(obj, name):
    try:
        value = getattr(obj, name)
        return None if value is None else str(value)
    except Exception:
        return None


def _flag(obj, name):
    try:
        return bool(getattr(obj, name))
    except Exception:
        return False


def _flag_optional(obj, name):
    """Return (bool, readable).  Unknown state is never treated as False."""
    if obj is None:
        return None, False
    try:
        value = getattr(obj, name)
    except Exception:
        return None, False
    if value is None:
        return None, False
    try:
        return bool(value), True
    except Exception:
        return None, False


def _callable_optional(obj, name):
    try:
        return callable(getattr(obj, name, None))
    except Exception:
        return False


def _ascom_mount(mount):
    if mount is None:
        return None
    try:
        return getattr(mount, 'AscomMount', None)
    except Exception:
        return None


def _number(obj, name):
    try:
        value = getattr(obj, name)
        return None if value is None else float(value)
    except Exception:
        return None


def _error_text(error):
    """Render the full .NET exception chain instead of the generic wrapper."""
    parts, seen = [], set()

    def walk(item, depth):
        if item is None or depth > 6 or id(item) in seen:
            return
        seen.add(id(item))
        try:
            text = '%s: %s' % (str(item.GetType()), str(item.Message))
        except Exception:
            text = str(item)
        parts.append(text)
        children = None
        try:
            children = list(item.InnerExceptions)
        except Exception:
            children = None
        if children:
            for child in children:
                walk(child, depth + 1)
        else:
            walk(getattr(item, 'InnerException', None), depth + 1)

    walk(error, 0)
    return ' <- '.join(parts) or str(error)


def _device_key(identity):
    return tuple(identity.get(name) for name in (
        'mount_name', 'driver_name', 'driver_description', 'driver_info',
        'driver_version', 'ascom_type', 'mount_object_id', 'ascom_object_id'))


def device_key(identity):
    """Public device identity key used to bind mount tasks and calibration."""
    return _device_key(identity)


def _logical_device_key(identity):
    """Identity that survives a driver reconnect (proxy object IDs excluded).

    Round 14 showed the Sky Simulator Alpaca driver creates new SharpCap and
    ASCOM proxy objects on reconnect.  The physical/logical simulator is still
    the same when the stable driver fields match; the object IDs are not.
    """
    return tuple(identity.get(name) for name in (
        'mount_name', 'driver_name', 'driver_description', 'driver_info',
        'driver_version', 'ascom_type'))


def selected_mount(application):
    mounts = application.Mounts
    return mounts.SelectedMount if mounts is not None else None


def mount_identity(mount):
    ascom = _ascom_mount(mount)
    identity = {
        'mount_name': _text(mount, 'Name'),
        'mount_type': _text(mount, 'MountType'),
        'hardware_type': _text(mount, 'HardwareType'),
        'ascom_type': None,
        'driver_name': None,
        'driver_description': None,
        'driver_info': None,
        'driver_version': None,
        'connected': None,
        'sharpcap_connected': _flag(mount, 'Connected') if mount is not None else None,
        'mount_object_id': str(id(mount)) if mount is not None else None,
        'ascom_object_id': str(id(ascom)) if ascom is not None else None,
        'driver_key': None,
        'jog_axis_sign': None,
        'jog_axis_signs': None,
        'jog_rate_mode': None,
        'jog_rate_scale': 1.0,
        'allowed': False,
        'reason': 'No ASCOM/ASCOM Alpaca mount interface',
    }
    if ascom is not None:
        try:
            ascom_type = str(ascom.GetType())
        except Exception:
            ascom_type = None
        identity.update({
            'ascom_type': ascom_type,
            'driver_name': _text(ascom, 'Name'),
            'driver_description': _text(ascom, 'Description'),
            'driver_info': _text(ascom, 'DriverInfo'),
            'driver_version': _text(ascom, 'DriverVersion'),
            'connected': _flag(ascom, 'Connected'),
        })
        matched = None
        for driver in KNOWN_DRIVER_OVERRIDES:
            if (identity['driver_name'] == driver['name'] and
                    identity['driver_description'] == driver['description'] and
                    (identity['driver_info'] or '').startswith(driver['driver_prefix'])):
                matched = driver
                break
        if identity['connected'] or identity['sharpcap_connected']:
            profile = matched or GENERIC_ASCOM_PROFILE
            identity['allowed'] = True
            signs = _profile_axis_signs(profile)
            identity['driver_key'] = profile.get('key')
            identity['jog_axis_signs'] = [signs[0], signs[1]]
            identity['jog_axis_sign'] = (signs[0] if signs[0] == signs[1] else None)
            identity['jog_rate_mode'] = profile.get('jog_rate_mode', 'degrees_per_second')
            identity['jog_rate_scale'] = float(profile.get('jog_rate_scale', 1.0))
            identity['reason'] = ('Explicit measured driver override matched' if matched
                                  else 'Connected ASCOM/ASCOM Alpaca mount')
        else:
            identity['reason'] = 'ASCOM/ASCOM Alpaca mount is not connected'
    return identity


def guarded_mount(application):
    mount = selected_mount(application)
    if mount is None:
        raise BridgeError('mount_not_selected', 'No mount is selected')
    identity = mount_identity(mount)
    if not identity['allowed']:
        raise BridgeError('mount_not_allowed', identity['reason'])
    return mount, identity


def _connection_readback(mount):
    """Read mount connection and motion flags without guessing on errors."""
    ascom = _ascom_mount(mount)
    connected, connected_ok = _flag_optional(mount, 'Connected')
    is_connected, is_ok = _flag_optional(mount, 'IsConnected')
    ascom_connected, ascom_ok = _flag_optional(ascom, 'Connected')
    slewing, slewing_ok = _flag_optional(mount, 'Slewing')
    tracking, tracking_ok = _flag_optional(mount, 'Tracking')
    connected_confirmed = bool(
        connected_ok and connected is True and
        (not is_ok or is_connected is True) and
        (not ascom_ok or ascom_connected is True))
    disconnected_confirmed = bool(
        connected_ok and connected is False and
        (not is_ok or is_connected is False) and
        (not ascom_ok or ascom_connected is False))
    return {
        'connected': connected, 'connected_readable': connected_ok,
        'is_connected': is_connected, 'is_connected_readable': is_ok,
        'ascom_connected': ascom_connected, 'ascom_connected_readable': ascom_ok,
        'slewing': slewing, 'slewing_readable': slewing_ok,
        'tracking': tracking, 'tracking_readable': tracking_ok,
        'connected_confirmed': connected_confirmed,
        'disconnected_confirmed': disconnected_confirmed,
    }


def _mount_list_name(mount):
    if mount is None:
        return ''
    for attr in ('Name', 'Description'):
        value = _text(mount, attr)
        if value is not None and value.strip():
            return value.strip()
    try:
        return str(mount)
    except Exception:
        return ''


def _mount_collection_items(application):
    try:
        mounts = getattr(application, 'Mounts', None)
    except Exception:
        return None, None
    if mounts is None:
        return None, None
    items = None
    try:
        count = int(mounts.Count)
    except Exception:
        count = None
    if count is not None:
        if count < 0 or count > MAX_MOUNTS:
            return [], mounts
        items = []
        for index in range(count):
            try:
                item = mounts[index]
            except Exception:
                try:
                    item = mounts.get_Item(index)
                except Exception:
                    item = None
            if item is not None:
                items.append(item)
        return items, mounts
    try:
        items = []
        for item in mounts:
            if item is not None and len(items) < MAX_MOUNTS:
                items.append(item)
        return items, mounts
    except Exception:
        return None, mounts


MAX_MOUNTS = 64


def read_mount_list(application):
    """Read SharpCap's mount collection and selected mount without changing it."""
    items, mounts = _mount_collection_items(application)
    if items is None:
        return {'available': False, 'mounts': [], 'selected': None,
                'selected_index': None}
    try:
        selected = getattr(mounts, 'SelectedMount', None)
    except Exception:
        selected = None
    selected_index = None
    if selected is not None:
        for index, item in enumerate(items):
            if item is selected:
                selected_index = index
                break
        if selected_index is None:
            selected_name = _mount_list_name(selected)
            if selected_name:
                for index, item in enumerate(items):
                    if _mount_list_name(item) == selected_name:
                        selected_index = index
                        break
    entries = []
    for index, item in enumerate(items):
        connected, readable = _flag_optional(item, 'Connected')
        entries.append({
            'index': index,
            'name': _mount_list_name(item),
            'selected': index == selected_index,
            'connected': connected if readable else None,
            'ascom': _ascom_mount(item) is not None,
        })
    return {
        'available': True,
        'mounts': entries,
        'selected': _mount_list_name(selected) if selected is not None else None,
        'selected_index': selected_index,
    }


def _epoch_type():
    from SharpCap.Base import Epoch
    return Epoch


def _position_type():
    from SharpCap.Base import RADecPosition
    return RADecPosition


def _parse_epoch(value):
    Epoch = _epoch_type()
    if not isinstance(value, str):
        raise BridgeError('invalid_params', 'epoch must be J2000 or JNOW')
    key = value.strip().upper()
    if key == 'J2000':
        return Epoch.J2000
    if key == 'JNOW':
        return Epoch.JNOW
    raise BridgeError('invalid_params', 'epoch must be J2000 or JNOW')


def _validate_coordinates(ra_hours, dec_deg):
    if (isinstance(ra_hours, bool) or isinstance(dec_deg, bool) or
            not isinstance(ra_hours, (int, float)) or not isinstance(dec_deg, (int, float))):
        raise BridgeError('invalid_params', 'ra_hours and dec_deg must be numbers')
    ra, dec = float(ra_hours), float(dec_deg)
    if not math.isfinite(ra) or not math.isfinite(dec):
        raise BridgeError('invalid_params', 'Coordinates must be finite')
    if not 0.0 <= ra < 24.0:
        raise BridgeError('out_of_range', 'ra_hours must be in [0, 24)')
    if not -90.0 <= dec <= 90.0:
        raise BridgeError('out_of_range', 'dec_deg must be in [-90, 90]')
    return ra, dec


def target_altitude_deg(ra_hours, dec_deg, site_latitude_deg, sidereal_time_hours):
    """Geometric target altitude for the mount-reported site and sidereal time."""
    ra = float(ra_hours) % 24.0
    lst = float(sidereal_time_hours) % 24.0
    latitude = math.radians(float(site_latitude_deg))
    declination = math.radians(float(dec_deg))
    hour_angle = math.radians(((lst - ra) % 24.0) * 15.0)
    sin_altitude = (math.sin(latitude) * math.sin(declination) +
                    math.cos(latitude) * math.cos(declination) * math.cos(hour_angle))
    sin_altitude = max(-1.0, min(1.0, sin_altitude))
    return math.degrees(math.asin(sin_altitude))


def _finite_property(obj, name):
    if obj is None:
        return None
    value = _number(obj, name)
    if value is None or not math.isfinite(value):
        return None
    return value


def _read_site_position(mount):
    """Read only the mount's site coordinates and their origin."""
    ascom = _ascom_mount(mount)
    latitude = _finite_property(ascom, 'SiteLatitude')
    longitude = _finite_property(ascom, 'SiteLongitude')
    site_source = 'ascom-mount'
    if latitude is None or longitude is None:
        if latitude is None:
            latitude = _finite_property(mount, 'Latitude')
        if longitude is None:
            longitude = _finite_property(mount, 'Longitude')
        site_source = 'mount-proxy'
    if latitude is None or longitude is None:
        raise BridgeError('site_unavailable', 'Mount site latitude/longitude is unavailable')
    if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
        raise BridgeError('site_unavailable',
                          'Mount site latitude/longitude is outside the ASCOM range')
    return latitude, longitude, site_source


def read_mount_site(application, mount=None):
    """Return read-only site coordinates for display; never fails mount status."""
    if mount is None:
        mount = selected_mount(application)
    if mount is None:
        return {'selected': False, 'available': False, 'error': 'mount_not_selected'}
    try:
        latitude, longitude, site_source = _read_site_position(mount)
    except BridgeError as error:
        return {'selected': True, 'available': False,
                'error': error.code, 'reason': str(error)}
    return {
        'selected': True,
        'available': True,
        'latitude_deg': round(latitude, 6),
        'longitude_deg': round(longitude, 6),
        'site_source': site_source,
    }


def _read_sidereal_time(application, mount):
    sidereal_time = _finite_property(mount, 'SiderealTime')
    sidereal_source = 'mount'
    if sidereal_time is None:
        sidereal_time = _finite_property(application, 'SiderealTime')
        sidereal_source = 'application'
    if sidereal_time is None or not 0.0 <= sidereal_time <= 24.0:
        raise BridgeError('site_unavailable',
                          'Mount local sidereal time is unavailable or invalid')
    return sidereal_time % 24.0, sidereal_source


def read_goto_site(application, mount):
    """Read site coordinates and local sidereal time from the connected mount."""
    try:
        latitude, longitude, site_source = _read_site_position(mount)
    except BridgeError as error:
        raise BridgeError(error.code,
                          '%s; GoTo refused before driver call' % error)
    try:
        sidereal_time, sidereal_source = _read_sidereal_time(application, mount)
    except BridgeError as error:
        raise BridgeError(error.code,
                          '%s; GoTo refused before driver call' % error)
    return latitude, longitude, sidereal_time, site_source, sidereal_source


MAX_VISIBILITY_TARGETS = 400


def _validate_visibility_targets(targets):
    if not isinstance(targets, list) or len(targets) > MAX_VISIBILITY_TARGETS:
        raise BridgeError('invalid_params',
                          'visibility_targets must be a list of 1..%d targets'
                          % MAX_VISIBILITY_TARGETS)
    validated = []
    for item in targets:
        if not isinstance(item, dict):
            raise BridgeError('invalid_params', 'Each visibility target must be an object')
        if set(item) - {'id', 'ra_hours', 'dec_deg'}:
            raise BridgeError('invalid_params', 'Unsupported visibility target parameters')
        if 'ra_hours' not in item or 'dec_deg' not in item:
            raise BridgeError('invalid_params', 'Each visibility target needs ra_hours and dec_deg')
        ra_hours, dec_deg = _validate_coordinates(item['ra_hours'], item['dec_deg'])
        target_id = item.get('id')
        if target_id is not None and not isinstance(target_id, str):
            raise BridgeError('invalid_params', 'Visibility target id must be a string')
        validated.append((target_id, ra_hours, dec_deg))
    return validated


def targets_visibility(application, mount, targets):
    """Predict GoTo altitude for J2000 catalog targets with SharpCap's conversion.

    This is read-only and uses the same J2000->mount-epoch conversion, site and
    sidereal time as goto_preflight so list selection matches the real gate.
    """
    validated = _validate_visibility_targets(targets)
    unavailable_targets = [
        {'id': target_id, 'altitude_deg': None,
         'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
         'above_min_altitude': False}
        for target_id, _ra, _dec in validated]
    if mount is None:
        return {'available': False, 'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
                'error': {'code': 'mount_not_selected', 'message': 'No mount selected'},
                'targets': unavailable_targets}
    try:
        latitude, longitude, sidereal_time, site_source, sidereal_source = read_goto_site(
            application, mount)
    except BridgeError as error:
        return {'available': False, 'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
                'error': {'code': error.code, 'message': str(error)},
                'targets': unavailable_targets}
    computed = []
    if validated:
        # Read the mount epoch and resolve the SharpCap position type once per
        # batch instead of once per target; large catalog lists can contain
        # thousands of entries and mount epoch is an ASCOM driver property.
        target_epoch = getattr(mount, 'Epoch', None)
        if target_epoch is None or str(target_epoch).upper() == 'UNKNOWN':
            raise BridgeError('mount_epoch_unknown', 'Mount did not report a usable epoch')
        source_epoch = _parse_epoch('J2000')
        RADecPosition = _position_type()
        adjust = str(source_epoch) != str(target_epoch)
        # Precompute the site constants while keeping the exact
        # target_altitude_deg operation order for identical results.
        latitude_rad = math.radians(float(latitude))
        sin_latitude = math.sin(latitude_rad)
        cos_latitude = math.cos(latitude_rad)
        local_sidereal = float(sidereal_time) % 24.0
        for target_id, ra_hours, dec_deg in validated:
            position = RADecPosition(ra_hours, dec_deg, source_epoch, True)
            if adjust:
                position = position.AdjustToEpoch(target_epoch, True)
            ra = float(getattr(position, 'RightAscension')) % 24.0
            declination = math.radians(float(getattr(position, 'Declination')))
            hour_angle = math.radians(((local_sidereal - ra) % 24.0) * 15.0)
            sin_altitude = (sin_latitude * math.sin(declination) +
                            cos_latitude * math.cos(declination) * math.cos(hour_angle))
            sin_altitude = max(-1.0, min(1.0, sin_altitude))
            altitude = math.degrees(math.asin(sin_altitude))
            computed.append({
                'id': target_id,
                'altitude_deg': round(altitude, 3),
                'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
                'above_min_altitude': altitude >= GOTO_MIN_ALTITUDE_DEG,
            })
    return {
        'available': True,
        'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
        'latitude_deg': round(latitude, 6),
        'longitude_deg': round(longitude, 6),
        'sidereal_time_hours': round(sidereal_time, 6),
        'site_source': site_source,
        'sidereal_time_source': sidereal_source,
        'targets': computed,
    }


def goto_preflight(application, mount, position):
    """Refuse GoTo targets below the configured altitude before any driver call."""
    latitude, longitude, sidereal_time, site_source, sidereal_source = read_goto_site(
        application, mount)
    altitude = target_altitude_deg(float(getattr(position, 'RightAscension')),
                                   float(getattr(position, 'Declination')),
                                   latitude, sidereal_time)
    if altitude < GOTO_MIN_ALTITUDE_DEG:
        raise BridgeError(
            'below_horizon',
            'Target altitude %.1f deg is below the %.0f deg GoTo minimum; refused before driver call'
            % (altitude, GOTO_MIN_ALTITUDE_DEG))
    return {
        'target_altitude_deg': round(altitude, 3),
        'minimum_altitude_deg': GOTO_MIN_ALTITUDE_DEG,
        'site_latitude_deg': round(latitude, 6),
        'site_longitude_deg': round(longitude, 6),
        'sidereal_time_hours': round(sidereal_time, 6),
        'site_source': site_source,
        'sidereal_time_source': sidereal_source,
    }


def convert_coordinates(ra_hours, dec_deg, source_epoch, target_epoch):
    """Convert explicit RA/Dec hours/degrees between J2000 and JNOW."""
    ra, dec = _validate_coordinates(ra_hours, dec_deg)
    source = _parse_epoch(source_epoch)
    target = _parse_epoch(target_epoch)
    RADecPosition = _position_type()
    position = RADecPosition(ra, dec, source, True)
    if str(source) != str(target):
        position = position.AdjustToEpoch(target, True)
    return {'ra_hours': float(getattr(position, 'RightAscension')),
            'dec_deg': float(getattr(position, 'Declination')),
            'epoch': str(getattr(position, 'Epoch', target)),
            'source_epoch': str(source), 'target_epoch': str(target)}


def _position_for_mount(mount, ra_hours, dec_deg, epoch_name):
    """Build a J2000/JNOW position and precess it to the mount's epoch."""
    ra, dec = _validate_coordinates(ra_hours, dec_deg)
    source_epoch = _parse_epoch(epoch_name)
    target_epoch = getattr(mount, 'Epoch', None)
    if target_epoch is None or str(target_epoch).upper() == 'UNKNOWN':
        raise BridgeError('mount_epoch_unknown', 'Mount did not report a usable epoch')
    RADecPosition = _position_type()
    position = RADecPosition(ra, dec, source_epoch, True)
    if str(source_epoch) != str(target_epoch):
        position = position.AdjustToEpoch(target_epoch, True)
    return position, {
        'ra_hours': float(getattr(position, 'RightAscension')),
        'dec_deg': float(getattr(position, 'Declination')),
        'epoch': str(getattr(position, 'Epoch', target_epoch)),
        'input_ra_hours': ra, 'input_dec_deg': dec, 'input_epoch': str(source_epoch),
        'mount_epoch': str(target_epoch),
    }


def _property_text(obj, name):
    """Return (value, error) without turning an unimplemented property into a guess."""
    try:
        value = getattr(obj, name)
        return (None if value is None else str(value)), None
    except Exception as error:
        return None, _error_text(error)


def _mount_state(mount, identity):
    ascom = _ascom_mount(mount)
    alignment_mode, alignment_error = _property_text(ascom, 'AlignmentMode')
    tracking, tracking_readable = _flag_optional(mount, 'Tracking')
    slewing, slewing_readable = _flag_optional(mount, 'Slewing')
    connected, connected_readable = _flag_optional(mount, 'Connected')
    return {
        'identity': identity,
        'ra_hours': _number(mount, 'RA'),
        'dec_deg': _number(mount, 'Dec'),
        'epoch': _text(mount, 'Epoch'),
        'equatorial_system': _text(ascom, 'EquatorialSystem'),
        'alignment_mode': alignment_mode,
        'alignment_mode_available': alignment_error is None,
        'alignment_mode_error': alignment_error,
        'at_park': _flag(mount, 'Parked'),
        # Unknown/None/raising reads stay None and are never coerced to False.
        'tracking': tracking if tracking_readable else None,
        'tracking_readable': tracking_readable,
        'slewing': slewing if slewing_readable else None,
        'slewing_readable': slewing_readable,
        'can_goto': _flag(mount, 'CanGoto'),
        'can_sync': _flag(mount, 'CanSync'),
        'can_slew_async': _flag(ascom, 'CanSlewAsync'),
        'can_park': _flag(mount, 'CanParkUnpark'),
        'can_move_axis': _flag(mount, 'CanMoveAxis'),
        'can_stop': _callable_optional(mount, 'Stop'),
        'can_set_tracking': _flag(ascom, 'CanSetTracking'),
        'connected': connected if connected_readable else None,
        'connected_readable': connected_readable,
    }


def read_mount_snapshot(application):
    """Read the selected mount state without issuing any mount command."""
    mount = selected_mount(application)
    if mount is None:
        return {'selected': False, 'identity': mount_identity(None), 'state': None,
                'connection': None,
                'site': {'selected': False, 'available': False,
                         'error': 'mount_not_selected'}}
    identity = mount_identity(mount)
    return {'selected': True, 'identity': identity, 'state': _mount_state(mount, identity),
            'connection': _connection_readback(mount),
            'site': read_mount_site(application, mount)}


def _axis_number(axis):
    key = str(axis).strip().lower()
    if key in ('ra', 'rightascension', 'primary', '0'):
        return 0
    if key in ('dec', 'declination', 'secondary', '1'):
        return 1
    raise BridgeError('invalid_params', 'axis must be ra or dec')


def _rate_value(rate):
    for name in ('Rate', 'DegreesPerSecond', 'Value'):
        try:
            value = float(getattr(rate, name))
            if math.isfinite(value):
                return value
        except Exception:
            pass
    try:
        value = float(rate)
        if math.isfinite(value):
            return value
    except Exception:
        pass
    raise BridgeError('capability_unavailable', 'Slew rate value is not numeric')


def _rate_multiplier(rate, index):
    """Prefer the driver's sidereal multiple for MoveAxis(Int32, Double).

    SharpCap's AxisRate exposes MultipleOfSidereal and DegreesPerSecond.
    The integer-axis MoveAxis overload uses the sidereal multiple; the
    degrees-per-second value is retained for the UI readback.
    """
    try:
        value = getattr(rate, 'MultipleOfSidereal')
        if not callable(value):
            value = float(value)
            if math.isfinite(value) and value > 0:
                return value
    except Exception:
        pass
    value = _rate_value(rate)
    if value is not None and value > 0:
        return value / SIDEREAL_RATE_DEG_PER_SECOND
    return float(index + 1)


def _jog_command_rate(identity, rate_deg_s, sidereal_multiple):
    """Choose the value the driver's MoveAxis actually expects.

    SharpCap's AxisRate exposes both a sidereal multiple and a deg/s value.
    OmniSim uses the driver's sidereal multiple directly; the Sky Simulator
    Alpaca and generic ASCOM profiles convert UI degrees/second through
    SharpCap's sidereal-multiple MoveAxis convention.  Keep the explicit
    profiles separate so known driver conventions are not accidentally lost.
    """
    if identity.get('jog_rate_mode') == 'degrees_per_second':
        return float(rate_deg_s) * float(identity.get('jog_rate_scale', 1.0))
    return float(sidereal_multiple)


def _rate_label(rate, index):
    try:
        text = str(rate)
        if text and text not in ('None',):
            return text
    except Exception:
        pass
    return 'rate %d' % index


PENDING_STOP_RETRY_SECONDS = 1.0


def _utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _jog_expired(jog):
    return jog is not None and time.monotonic() >= jog['deadline']


def _stop_preserving_tracking(mount):
    """Stop motion and report whether an existing Tracking state survived.

    Some ASCOM drivers implement Stop() as a full motion stop and may clear
    Tracking.  Restore True only when it was already readably True before the
    Stop call; never enable tracking that was off or unreadable.  Every
    Tracking write and its verification result is reported for auditing; a
    failed/unconfirmed restore is never reported as preserved.
    """
    tracking_before, before_readable = _flag_optional(mount, 'Tracking')
    info = {
        'tracking_before': tracking_before,
        'tracking_before_readable': before_readable,
        'tracking_after_stop': None,
        'tracking_after_stop_readable': False,
        'tracking_write_attempted': False,
        'tracking_write_succeeded': None,
        'tracking_preserved': None,
        'tracking_after': None,
        'tracking_after_readable': False,
        'error': None,
    }
    stop_error = None
    try:
        mount.Stop()
    except Exception as error:
        stop_error = error
    after, after_readable = _flag_optional(mount, 'Tracking')
    info['tracking_after_stop'] = after
    info['tracking_after_stop_readable'] = after_readable
    info['tracking_after'] = after
    info['tracking_after_readable'] = after_readable
    if before_readable and tracking_before is True:
        if after_readable and after is True:
            info['tracking_preserved'] = True
        elif after_readable and after is False:
            info['tracking_write_attempted'] = True
            try:
                mount.Tracking = True
                verified, verified_ok = _flag_optional(mount, 'Tracking')
                info['tracking_after'] = verified
                info['tracking_after_readable'] = verified_ok
                info['tracking_write_succeeded'] = bool(verified_ok and verified is True)
                info['tracking_preserved'] = info['tracking_write_succeeded']
                if not info['tracking_preserved']:
                    info['error'] = 'tracking_restore_unconfirmed'
            except Exception as error:
                info['tracking_write_succeeded'] = False
                info['tracking_preserved'] = False
                info['error'] = 'tracking_restore_failed: ' + str(error)
        else:
            info['tracking_preserved'] = False
            info['error'] = 'tracking_readback_unknown'
    elif not before_readable:
        # Unreadable Tracking: never attempt an enabling write.
        info['tracking_preserved'] = None
        info['error'] = 'tracking_unreadable_no_write'
    else:
        # Originally readably False: Stop must not enable Tracking here.
        if after_readable and after is False:
            info['tracking_preserved'] = True
        else:
            info['tracking_preserved'] = False
            info['error'] = 'tracking_changed_while_initially_off'
    if stop_error is not None:
        raise stop_error
    return info


FINDER_SYNC_TRACKING_MESSAGE = '\u8bf7\u5148\u5728\u4e3b\u673a\u786e\u8ba4\u8ddf\u8e2a'


def finder_mount_signature(identity):
    """Stable non-secret mount identity fields bound to a Sync intent."""
    if not isinstance(identity, dict):
        return None
    return {
        'device_key': _device_key(identity),
        'mount_name': identity.get('mount_name'),
        'mount_type': identity.get('mount_type'),
        'hardware_type': identity.get('hardware_type'),
        'ascom_type': identity.get('ascom_type'),
        'driver_name': identity.get('driver_name'),
        'driver_description': identity.get('driver_description'),
        'driver_info': identity.get('driver_info'),
        'driver_version': identity.get('driver_version'),
        'mount_object_id': identity.get('mount_object_id'),
        'ascom_object_id': identity.get('ascom_object_id'),
    }


def mount_sync_prerequisites(mount, identity=None):
    """Strict read-only pre-submit checks shared by prepare and final guard.

    Unknown/unreadable required state is refused; Tracking is only read and
    never changed.  No driver command is issued here.
    """
    if identity is None:
        identity = mount_identity(mount)
    if not isinstance(identity, dict) or not identity.get('allowed'):
        raise BridgeError('mount_not_allowed',
                          (identity or {}).get('reason') or 'Mount is not allowed')
    can_sync, can_sync_readable = _flag_optional(mount, 'CanSync')
    if not can_sync_readable:
        raise BridgeError('capability_unavailable', 'Mount CanSync is unreadable')
    if can_sync is not True:
        raise BridgeError('capability_unavailable', 'Mount does not support Sync')
    connection = _connection_readback(mount)
    if not connection.get('connected_confirmed'):
        if connection.get('disconnected_confirmed'):
            raise BridgeError('mount_disconnected', 'Selected mount is not connected')
        raise BridgeError('connection_unreadable',
                          'Selected mount connection state is unreadable')
    tracking, tracking_readable = _flag_optional(mount, 'Tracking')
    if not tracking_readable or tracking is None:
        raise BridgeError('tracking_unreadable', 'Mount Tracking state is unreadable')
    if tracking is not True:
        raise BridgeError('tracking_required', FINDER_SYNC_TRACKING_MESSAGE)
    slewing, slewing_readable = _flag_optional(mount, 'Slewing')
    if not slewing_readable or slewing is None:
        raise BridgeError('slewing_unreadable', 'Mount Slewing state is unreadable')
    if slewing is not False:
        raise BridgeError('mount_slewing', 'Mount is slewing; Sync was refused')
    parked, parked_readable = _flag_optional(mount, 'Parked')
    if not parked_readable or parked is None:
        raise BridgeError('parked_unreadable', 'Mount Parked state is unreadable')
    if parked is not False:
        raise BridgeError('mount_parked', 'Mount is parked; Sync was refused')
    try:
        epoch = getattr(mount, 'Epoch', None)
        epoch_text = '' if epoch is None else str(epoch).strip()
    except Exception:
        epoch = None
        epoch_text = ''
    if not epoch_text or epoch_text.upper() == 'UNKNOWN':
        raise BridgeError('mount_epoch_unknown', 'Mount did not report a usable epoch')
    return {
        'identity': identity,
        'signature': finder_mount_signature(identity),
        'connection': connection,
        'tracking': tracking,
        'slewing': slewing,
        'parked': parked,
        'epoch': epoch_text,
        'can_sync': can_sync,
    }



class MountController(object):
    def __init__(self, application, invoke, trace=None):
        self.application = application
        self.invoke = invoke
        self.trace = trace or (lambda stage: None)
        self.lock = threading.RLock()
        self.current = None
        self.jog_lock = threading.RLock()
        self.jog = None
        self._last_jog_stop = None
        self._jog_watchdog_stop = threading.Event()
        self._jog_watchdog = threading.Thread(target=self._watch_jog, name='mount-jog-watchdog',
                                              daemon=True)
        self._jog_watchdog.start()

    def has_active_jog(self):
        with self.jog_lock:
            return self.jog is not None

    def has_active_task(self):
        with self.lock:
            self._refresh()
            return not self._idle_or_terminal()

    def close(self):
        """Stop the lease watchdog and any active jog before adapter replacement."""
        self._jog_watchdog_stop.set()
        with self.jog_lock:
            jog = self.jog
            self.jog = None
            if jog is not None:
                try:
                    self.invoke(lambda: self._stop_jog_native(jog))
                except Exception:
                    pass
        thread = self._jog_watchdog
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _validate(self, params, allowed):
        if set(params) - set(allowed):
            raise BridgeError('invalid_params', 'Unsupported mount parameters')

    def _idle_or_terminal(self):
        return self.current is None or self.current['state'] in TERMINAL

    def _read_mount(self):
        return read_mount_snapshot(self.application)

    def _camera_capture_active(self):
        """Read SharpCap's native capture flags on the UI thread.

        This is deliberately independent of CaptureController state so an
        externally started SharpCap recording is still a hard barrier for
        mount motion.  Unreadable capture state is conservative (busy).
        """
        camera = getattr(self.application, 'SelectedCamera', None)
        if camera is None:
            return False
        for name in ('Capturing', 'CapturingSingleFrame'):
            try:
                if bool(getattr(camera, name, False)):
                    return True
            except Exception:
                return True
        return False

    def _public(self):
        jog = self._jog_public(include_mount=False)
        if self.current is None:
            return {'state': 'idle', 'mount': self.invoke(self._read_mount),
                    'jog': jog}
        job = self.current
        return {
            'job_id': job['id'], 'state': job['state'], 'target': job['target'],
            'preflight': job.get('preflight'),
            'timeout_seconds': job['timeout_seconds'],
            'elapsed_seconds': round((job.get('finished') or time.monotonic()) - job['started'], 3),
            'error': job.get('error'), 'before': job.get('before'), 'after': job.get('after'),
            'mount': self.invoke(self._read_mount),
            'stop_requested': bool(job.get('stop_requested')),
            'task_state': job.get('task_state'), 'task_error': job.get('task_error'),
            'invalidated': job.get('invalidated'),
            'watcher_done': bool(job['watcher_done'].is_set()) if job.get('watcher_done') else None,
            'jog': jog,
        }

    def _refresh(self):
        job = self.current
        if job is None or job['state'] in TERMINAL:
            return

        def read():
            # Once the task device was lost, the old task is dead even if the
            # same driver reconnects later.  Do not let a later Stop touch the
            # reconnected or replacement device.
            if job.get('invalidated'):
                return ('failed', job['invalidated'] + ': task device is no longer valid')
            mount = selected_mount(self.application)
            identity = mount_identity(mount)
            if mount is None or _device_key(identity) != job['device_key']:
                job['invalidated'] = 'mount_changed'
                return ('failed', 'mount_changed: selected mount is no longer the task device')
            if not identity['connected'] and not identity['sharpcap_connected']:
                job['invalidated'] = 'mount_disconnected'
                return ('failed', 'mount_disconnected: task mount is not connected')
            task = job['task']
            if not job.get('task_done'):
                if not task.IsCompleted:
                    if getattr(job['source'], 'IsCancellationRequested', False):
                        job['state'] = 'cancelling'
                    return None
                try:
                    if task.IsCanceled:
                        task_state, task_error = 'cancelled', None
                    elif task.IsFaulted:
                        task_state, task_error = 'failed', _error_text(task.Exception)
                    else:
                        task_state, task_error = 'succeeded', None
                except Exception as error:
                    task_state, task_error = 'failed', str(error)
                job['task_done'] = True
                job['task_state'] = task_state
                job['task_error'] = task_error
            if job['task_state'] != 'succeeded':
                return (job['task_state'], job['task_error'])
            # StartSlewToAsync can complete at command hand-off on some
            # drivers.  Do not call the task complete until the mount reports
            # that it has actually stopped slewing.
            if _flag(mount, 'Slewing'):
                if time.monotonic() > job['deadline']:
                    return ('failed', 'Slew task completed but mount still slewing at deadline')
                return ('settling', None)
            return ('succeeded', None)
        outcome = self.invoke(read)
        if outcome is not None:
            job['state'], job['error'] = outcome
            if job['state'] in TERMINAL:
                job['finished'] = time.monotonic()
                job['after'] = self.invoke(self._read_mount)
                try:
                    job['source'].Dispose()
                except Exception:
                    pass

    def status(self, params):
        self._validate(params, ('job_id', 'visibility_targets'))
        job_id = params.get('job_id')
        if 'visibility_targets' in params:
            # Validate before entering the lock/invoke path.
            _validate_visibility_targets(params.get('visibility_targets'))
        with self.lock:
            self._refresh()
            if job_id is not None and (self.current is None or self.current['id'] != job_id):
                raise BridgeError('job_not_found', 'Mount job not found')
            result = self._public()
            if 'visibility_targets' in params:
                requested = params.get('visibility_targets')
                result['visibility'] = self.invoke(
                    lambda: targets_visibility(self.application,
                                               selected_mount(self.application),
                                               requested))
            return result

    def list_mounts(self, params):
        if params:
            raise BridgeError('invalid_params', 'mount.list takes no parameters')
        return self.invoke(lambda: read_mount_list(self.application))

    def start(self, params):
        self._validate(params, ('ra_hours', 'dec_deg', 'epoch', 'timeout_seconds'))
        if 'ra_hours' not in params or 'dec_deg' not in params:
            raise BridgeError('invalid_params', 'ra_hours and dec_deg are required')
        timeout = params.get('timeout_seconds', 120)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 600:
            raise BridgeError('invalid_params', 'timeout_seconds must be 1..600')
        if not self.lock.acquire(False):
            raise BridgeError('busy', 'A mount task is already active')
        try:
            # Fast refusal before any status refresh.  This is the overlap
            # path and must be a protocol busy, not a backend exception.
            if self.jog is not None:
                raise BridgeError('busy', 'A jog is active; stop it before a GoTo')
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            self._refresh()
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')

            def begin():
                if self._camera_capture_active():
                    raise BridgeError(
                        'busy', 'Stop the active capture or recording before moving the mount')
                mount, identity = guarded_mount(self.application)
                ascom = getattr(mount, 'AscomMount', None)
                if not bool(getattr(ascom, 'CanSlewAsync', False)):
                    raise BridgeError('capability_unavailable', 'ASCOM driver does not support asynchronous slew')
                _validate_coordinates(params['ra_hours'], params['dec_deg'])
                _parse_epoch(params.get('epoch', 'J2000'))
                position, target = _position_for_mount(
                    mount, params['ra_hours'], params['dec_deg'], params.get('epoch', 'J2000'))
                if not _flag(mount, 'Tracking'):
                    raise BridgeError('tracking_required',
                                      'Mount tracking is False; GoTo was refused before the driver call and tracking was not changed')
                preflight = goto_preflight(self.application, mount, position)
                from System.Threading import CancellationTokenSource
                source = CancellationTokenSource()
                source.CancelAfter(int(timeout * 1000))
                try:
                    task = mount.StartSlewToAsync(position, source.Token)
                except Exception as error:
                    raise BridgeError('mount_start_failed', _error_text(error))
                if task is None:
                    raise BridgeError('mount_start_failed', 'Driver returned no slew task')
                return {'identity': identity, 'target': target, 'preflight': preflight,
                        'before': _mount_state(mount, identity),
                        'task': task, 'source': source}

            started = self.invoke(begin)
            # Observe the native task even if no status poll arrives.  Without
            # Wait/Exception access, a faulted Task becomes an unobserved .NET
            # exception and can surface as a SharpCap finalizer popup.
            watcher_done = threading.Event()

            def watch_task(task):
                try:
                    task.Wait()
                except Exception:
                    pass
                finally:
                    watcher_done.set()
            threading.Thread(target=watch_task, args=(started['task'],),
                             name='mount-task-observer', daemon=True).start()
            started_at = time.monotonic()
            self.current = {'id': str(uuid.uuid4()), 'state': 'running', 'started': started_at,
                            'deadline': started_at + float(timeout),
                            'timeout_seconds': float(timeout), 'target': started['target'],
                            'preflight': started.get('preflight'),
                            'before': started['before'], 'task': started['task'],
                            'source': started['source'], 'identity': started['identity'],
                            'device_key': _device_key(started['identity']),
                            'task_done': False, 'task_state': None, 'task_error': None,
                            'stop_requested': False, 'error': None,
                            'watcher_done': watcher_done}
            return self._public()
        finally:
            self.lock.release()

    def stop(self, params):
        self._validate(params, ('job_id',))
        job_id = params.get('job_id')
        current = self.current
        if job_id is not None and (current is None or current['id'] != job_id):
            raise BridgeError('job_not_found', 'Mount job not found')
        # Observe a disconnect before deciding whether Stop is allowed.  This
        # is deliberately not under the task lock, so Stop remains schedulable
        # during long StartSlewToAsync work.
        if current is not None and not current.get('invalidated') and current['state'] not in TERMINAL:
            self._refresh()
        if current is not None and current.get('invalidated'):
            raise BridgeError(current['invalidated'],
                              'Task device was lost; refusing to operate a reconnected or replacement device')
        request_received = time.monotonic()
        callback_times = {}

        # Deliberately no task lock: Stop must be schedulable while a long
        # StartSlewToAsync task is in progress.
        def do_stop():
            callback_times['native_callback_entered'] = time.monotonic()
            mount, identity = guarded_mount(self.application)
            if current is not None and current.get('invalidated'):
                raise BridgeError(current['invalidated'],
                                  'Task device was lost; refusing to operate a reconnected or replacement device')
            if current is not None and _device_key(identity) != current['device_key']:
                raise BridgeError('mount_changed', 'Selected mount changed; refusing to stop another device')
            # This callback runs on the SharpCap UI dispatcher.  It must
            # never acquire jog_lock: a concurrent jog_stop holds that lock
            # while waiting for the same dispatcher, which would deadlock the
            # UI thread.  Clear the cleared jog on the request thread after
            # invoke() returns instead.
            jog = self.jog
            jog_stop = None
            stopped_jog = None
            if jog is not None:
                try:
                    self._stop_jog_native(jog, allow_reconnect=True)
                except BridgeError as error:
                    self._mark_jog_stop_pending(jog, error)
                    raise BridgeError(
                        'jog_stop_pending',
                        'Jog stop is pending; the mount did not confirm the axis cancel (%s)'
                        % error.code)
                jog_stop = {'reconnected': bool(jog.get('stop_on_reconnected_device')),
                            'attempts': int(jog.get('stop_attempts', 0)) + 1}
                stopped_jog = jog
            callback_times['native_enter'] = time.monotonic()
            try:
                tracking = _stop_preserving_tracking(mount)
            except Exception as error:
                callback_times['native_return'] = time.monotonic()
                raise BridgeError('mount_stop_failed', _error_text(error))
            callback_times['native_return'] = time.monotonic()
            if current is not None:
                current['stop_requested'] = True
                try:
                    current['source'].Cancel()
                except Exception:
                    pass
            return identity, mount, jog_stop, stopped_jog, tracking
        stop_started = time.monotonic()
        identity, _, jog_stop, stopped_jog, tracking = self.invoke(do_stop)
        if stopped_jog is not None:
            self._clear_jog(stopped_jog)
        stop_call_ms = round((time.monotonic() - stop_started) * 1000, 1)
        stopped = False
        reason = 'slewing_observation_timeout'
        deadline = time.monotonic() + 3.0
        while True:
            def observed():
                selected = selected_mount(self.application)
                if selected is None:
                    return 'mount_changed', None
                selected_identity = mount_identity(selected)
                if _device_key(selected_identity) != _device_key(identity):
                    return 'mount_changed', None
                if current is not None and _device_key(selected_identity) != current['device_key']:
                    return 'mount_changed', None
                # Confirm stop only on the same connected device/connection
                # generation; a disconnected or unreadable connection can
                # never prove Slewing=False is a fresh trustworthy read.
                connection = _connection_readback(selected)
                if connection['disconnected_confirmed']:
                    return 'disconnected', None
                if not connection['connected_confirmed']:
                    return 'connection_unreadable', None
                slewing, readable = _flag_optional(selected, 'Slewing')
                if not readable or slewing is None:
                    return 'unknown', None
                return 'read', slewing
            try:
                status_name, slewing = self.invoke(observed)
            except BridgeError as error:
                wrapped = BridgeError('mount_stop_failed', _error_text(error))
                # The native Stop call was already submitted; observation
                # failure must not become a pre-call refusal.
                wrapped.native_attempted = True
                raise wrapped
            except Exception as error:
                wrapped = BridgeError('mount_stop_failed', _error_text(error))
                wrapped.native_attempted = True
                raise wrapped
            if status_name == 'mount_changed':
                error = BridgeError('mount_changed',
                                    'Selected mount changed while observing Stop')
                # The native Stop call was already submitted; the adapter must
                # surface an unconfirmed result rather than a pre-call refusal.
                error.native_attempted = True
                raise error
            if status_name in ('disconnected', 'connection_unreadable'):
                # A lost connection cannot be re-confirmed as the same
                # generation inside this stop window; report unconfirmed.
                reason = ('mount_disconnected'
                          if status_name == 'disconnected'
                          else 'connection_unreadable')
                break
            if status_name == 'unknown':
                reason = 'slewing_unreadable'
            elif slewing is False:
                stopped = True
                reason = None
                break
            else:
                reason = 'still_slewing'
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if current is not None and current['state'] not in TERMINAL:
            if stopped:
                current['state'] = 'cancelled'
                current['task_state'] = 'cancelled'
                current['finished'] = time.monotonic()
                current['after'] = self.invoke(self._read_mount)
                try:
                    current['source'].Dispose()
                except Exception:
                    pass
            else:
                current['state'] = 'cancelling'
        return {'state': 'cancelled' if stopped else 'stopping', 'stopped': stopped,
                'unconfirmed': not stopped,
                'reason': reason,
                'stop_call_ms': stop_call_ms,
                'observe_ms': round((time.monotonic() - stop_started) * 1000 - stop_call_ms, 1),
                'jog_stop': jog_stop,
                'tracking': tracking,
                'timings': {
                    'request_received_to_callback_ms': round(
                        (callback_times.get('native_callback_entered', request_received) - request_received) * 1000, 3),
                    'callback_to_native_enter_ms': round(
                        (callback_times.get('native_enter', callback_times.get('native_callback_entered', request_received)) -
                         callback_times.get('native_callback_entered', request_received)) * 1000, 3),
                    'native_call_ms': round(
                        (callback_times.get('native_return', time.monotonic()) -
                         callback_times.get('native_enter', time.monotonic())) * 1000, 3),
                },
                'mount': self.invoke(self._read_mount), 'identity': identity}

    def _clear_jog(self, expected=None):
        with self.jog_lock:
            if expected is None or self.jog is expected:
                self.jog = None

    def _record_jog_stop(self, jog, identity, attempts=None):
        with self.jog_lock:
            self._last_jog_stop = {
                'completed_utc': _utc(),
                'axis': jog['axis'], 'direction': jog['direction'],
                'lease_id': jog['lease_id'],
                'attempts': int(attempts if attempts is not None
                                else jog.get('stop_attempts', 0)),
                'reconnected': bool(jog.get('stop_on_reconnected_device')),
                'device_key': _device_key(identity),
            }
            if self.jog is jog:
                self.jog = None

    def _mark_jog_stop_pending(self, jog, error):
        with self.jog_lock:
            if self.jog is not jog:
                return
            jog['state'] = 'stop_pending'
            jog.setdefault('stop_started_utc', _utc())
            jog['stop_attempts'] = int(jog.get('stop_attempts', 0)) + 1
            jog['last_stop_attempt_utc'] = _utc()
            jog['next_stop_attempt'] = time.monotonic() + PENDING_STOP_RETRY_SECONDS
            jog['last_stop_error'] = {'code': getattr(error, 'code', 'backend_error'),
                                      'message': str(error)}

    def _stop_jog_native(self, jog, allow_reconnect=False):
        mount, identity = guarded_mount(self.application)
        exact = _device_key(identity) == jog['device_key']
        same_simulator = (_logical_device_key(identity) ==
                          jog.get('logical_device_key'))
        if not exact:
            if not (allow_reconnect and same_simulator):
                raise BridgeError('mount_changed',
                                  'Selected mount changed; refusing to stop another device')
            # The same logical ASCOM mount was reconnected behind new proxy
            # objects.  Cancelling its axis is a stop, not a new motion task;
            # record it so the evidence shows a reconnected-device stop.
            jog['stop_on_reconnected_device'] = True
        if not _flag(mount, 'CanMoveAxis'):
            raise BridgeError(
                'capability_unavailable',
                'Mount does not support MoveAxis; cannot cancel the jog axis')
        try:
            # Stop() alone did not cancel a residual MoveAxis on the linked
            # Sky Simulator (Round 14).  Zero-rate MoveAxis is the required
            # axis cancel; Stop follows for drivers that also use Slewing.
            mount.MoveAxis(jog['axis_number'], 0.0)
        except Exception as error:
            try:
                _stop_preserving_tracking(mount)
            except Exception:
                pass
            raise BridgeError('mount_jog_stop_failed',
                              'Zero-rate MoveAxis failed: %s' % _error_text(error))
        try:
            _stop_preserving_tracking(mount)
        except Exception as error:
            raise BridgeError('mount_jog_stop_failed', _error_text(error))
        return identity

    def _jog_device_problem(self, jog):
        """Return a reason when the jog's device is gone or replaced."""
        def read():
            mount = selected_mount(self.application)
            if mount is None:
                return 'mount_not_selected'
            identity = mount_identity(mount)
            if not identity['allowed']:
                return identity.get('reason') or 'mount_not_allowed'
            if _device_key(identity) != jog['device_key']:
                return 'mount_changed'
            return None
        try:
            return self.invoke(read)
        except Exception as error:
            return getattr(error, 'code', 'backend_error')

    def _retry_pending_stop(self, jog):
        with self.jog_lock:
            if self.jog is not jog or jog.get('state') != 'stop_pending':
                return
            now = time.monotonic()
            if now < jog.get('next_stop_attempt', 0.0):
                return
            jog['stop_attempts'] = int(jog.get('stop_attempts', 0)) + 1
            jog['last_stop_attempt_utc'] = _utc()
            jog['next_stop_attempt'] = now + PENDING_STOP_RETRY_SECONDS
        try:
            identity = self.invoke(
                lambda: self._stop_jog_native(jog, allow_reconnect=True))
        except Exception as error:
            with self.jog_lock:
                if self.jog is jog:
                    jog['last_stop_error'] = {
                        'code': getattr(error, 'code', 'backend_error'),
                        'message': str(error)}
            return
        self._record_jog_stop(jog, identity)

    def _watch_jog(self):
        while not self._jog_watchdog_stop.wait(0.1):
            with self.jog_lock:
                jog = self.jog
                if jog is None:
                    continue
                check = False
                if jog['state'] == 'stop_pending':
                    attempt = True
                elif _jog_expired(jog):
                    # The lease expired.  Keep the stop obligation even when
                    # the device has disappeared: a disconnect must never
                    # silently clear an axis cancel that has not happened.
                    jog['state'] = 'stop_pending'
                    jog['stop_started_utc'] = _utc()
                    jog['stop_attempts'] = 0
                    jog['next_stop_attempt'] = 0.0
                    attempt = True
                else:
                    # A client that keeps heartbeating must not hold a lease
                    # on a device that SharpCap has lost.  Check the read-only
                    # connection/identity independently of the lease so the
                    # stop obligation starts within about one second.
                    now = time.monotonic()
                    attempt = False
                    if now >= jog.get('next_health_check', 0.0):
                        jog['next_health_check'] = now + PENDING_STOP_RETRY_SECONDS
                        check = True
            if check:
                reason = self._jog_device_problem(jog)
                if reason is not None:
                    with self.jog_lock:
                        if self.jog is jog and jog['state'] == 'moving':
                            jog['state'] = 'stop_pending'
                            jog['stop_started_utc'] = _utc()
                            jog['stop_attempts'] = 0
                            jog['next_stop_attempt'] = 0.0
                            jog['last_stop_error'] = {
                                'code': reason,
                                'message': 'Jog device lost; stop obligation retained'}
                    attempt = True
            if attempt:
                self._retry_pending_stop(jog)

    def _jog_public(self, include_mount=True):
        # Do not take the lease lock here: an explicit stop can hold it while
        # the SharpCap dispatcher is busy, and status reads must stay usable.
        jog = self.jog
        jog = dict(jog) if jog is not None else None
        last_stop = self._last_jog_stop
        if jog is None:
            result = {'state': 'idle'}
            if last_stop is not None:
                result['last_stop'] = dict(last_stop)
            return result
        result = {'state': jog['state'], 'lease_id': jog['lease_id'],
                'axis': jog['axis'], 'direction': jog['direction'],
                'rate_deg_s': jog['rate_deg_s'], 'rate_multiplier': jog['rate_multiplier'],
                'command_rate': jog.get('command_rate'), 'rate_index': jog['rate_index'],
                'rate_source': jog.get('rate_source'),
                'driver_rates_available': jog.get('driver_rates_available'),
                'lease_seconds': jog['lease_seconds'],
                'remaining_seconds': max(0.0, round(jog['deadline'] - time.monotonic(), 3)),
                'last_heartbeat_utc': jog['last_heartbeat_utc'],
                'stop_pending': jog['state'] == 'stop_pending',
                'stop_attempts': int(jog.get('stop_attempts', 0)),
                'stop_on_reconnected_device': bool(jog.get('stop_on_reconnected_device')),
                'stop_started_utc': jog.get('stop_started_utc'),
                'last_stop_attempt_utc': jog.get('last_stop_attempt_utc'),
                'last_stop_error': jog.get('last_stop_error')}
        if include_mount:
            result['mount'] = self.invoke(self._read_mount)
        return result

    def _jog_rate_entries(self, mount, identity):
        """Read driver rates, or return an explicitly labelled safe fallback.

        Some ASCOM/ASCOM Alpaca drivers advertise CanMoveAxis but report no
        slew rates (the Sky Simulator Alpaca driver is the tested example).
        For degrees_per_second profiles a conservative 0.05/0.2 deg/s fallback
        is exposed and labelled as fallback; it is never presented as a
        driver-advertised rate.
        """
        entries = []
        for index, rate in enumerate(list(mount.GetSlewRates())):
            entry = {'index': index, 'rate_deg_s': _rate_value(rate),
                     'label': _rate_label(rate, index), 'source': 'driver'}
            try:
                entry['rate_type'] = str(rate.GetType())
                entry['rate_members'] = sorted(name for name in dir(rate) if not name.startswith('_'))
            except Exception:
                pass
            try:
                entry['multiple_of_sidereal'] = float(rate.MultipleOfSidereal)
            except Exception:
                entry['multiple_of_sidereal'] = None
            entry['degrees_per_second'] = _rate_value(rate)
            entries.append(entry)
        if entries:
            return entries, True, None
        if identity.get('jog_rate_mode') != 'degrees_per_second':
            return entries, False, 'Driver advertises no slew rates'
        # Validated in Round 12 with a 0.9 s direct Alpaca MoveAxis probe:
        # 0.05 deg/s changed Dec by 0.05 deg and RA by 0.05 deg, then stopped.
        fallback = (0.05, 0.2)
        return ([{'index': index, 'rate_deg_s': value,
                  'label': '%.3f °/s（回退）' % value,
                  'source': 'fallback', 'degrees_per_second': value,
                  'multiple_of_sidereal': None}
                 for index, value in enumerate(fallback)], False,
                'Driver reports no slew rates; bounded 0.05/0.2 deg/s fallbacks are used')

    def jog_rates(self, params):
        if params:
            raise BridgeError('invalid_params', 'mount.jog.rates takes no parameters')

        def read():
            mount, identity = guarded_mount(self.application)
            if not _flag(mount, 'CanMoveAxis'):
                raise BridgeError('capability_unavailable', 'Mount does not support MoveAxis')
            rates, driver_rates_available, reason = self._jog_rate_entries(mount, identity)
            return {'available': bool(rates), 'rates': rates,
                    'driver_rates_available': driver_rates_available,
                    'rate_source': 'driver' if driver_rates_available else 'fallback',
                    'rate_note': reason,
                    'rate_mode': identity.get('jog_rate_mode'), 'identity': identity}
        return self.invoke(read)

    def jog_status(self, params):
        self._validate(params, ())
        return self._jog_public()

    def jog_start(self, params):
        self._validate(params, ('axis', 'direction', 'rate_index', 'lease_seconds'))
        if not self.jog_lock.acquire(False):
            raise BridgeError('busy', 'A jog request is already active')
        try:
            if self.jog is not None:
                raise BridgeError('busy', 'A jog is already active')
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            axis = params.get('axis')
            axis_number = _axis_number(axis)
            direction = params.get('direction')
            if isinstance(direction, bool) or direction not in (-1, 1):
                raise BridgeError('invalid_params', 'direction must be -1 or 1')
            rate_index = params.get('rate_index', 1)
            if (isinstance(rate_index, bool) or not isinstance(rate_index, int) or
                    not 0 <= rate_index <= 31):
                raise BridgeError('invalid_params', 'rate_index must be an integer 0..31')
            lease = params.get('lease_seconds', 2.0)
            if (isinstance(lease, bool) or not isinstance(lease, (int, float)) or
                    not 0.5 <= float(lease) <= 5.0):
                raise BridgeError('invalid_params', 'lease_seconds must be 0.5..5.0')

            def begin():
                if self._camera_capture_active():
                    raise BridgeError(
                        'busy', 'Stop the active capture or recording before moving the mount')
                mount, identity = guarded_mount(self.application)
                if not _flag(mount, 'CanMoveAxis'):
                    raise BridgeError('capability_unavailable', 'Mount does not support MoveAxis')
                if _flag(mount, 'Slewing'):
                    raise BridgeError('busy', 'Mount is already slewing')
                rate_entries, driver_rates_available, rate_note = self._jog_rate_entries(mount, identity)
                if not 0 <= rate_index < len(rate_entries):
                    raise BridgeError('invalid_params', 'rate_index is not available from the driver or fallback')
                entry = rate_entries[rate_index]
                rate = float(entry['rate_deg_s'])
                multiplier = entry.get('multiple_of_sidereal')
                if multiplier is None:
                    multiplier = _rate_multiplier(list(mount.GetSlewRates())[0], 0) if list(mount.GetSlewRates()) else rate
                command_rate = _jog_command_rate(identity, rate, multiplier)
                signs = identity.get('jog_axis_signs')
                if not (isinstance(signs, (list, tuple)) and len(signs) == 2):
                    scalar = float(identity.get('jog_axis_sign') or 1.0)
                    signs = (scalar, scalar)
                axis_sign = float(signs[axis_number])
                try:
                    mount.MoveAxis(axis_number, float(direction) * axis_sign * command_rate)
                except Exception as error:
                    raise BridgeError('mount_jog_failed', _error_text(error))
                return (identity, _mount_state(mount, identity), rate, multiplier,
                        command_rate, entry.get('source'), driver_rates_available)

            (identity, state, rate, multiplier, command_rate,
             rate_source, driver_rates_available) = self.invoke(begin)
            now = time.monotonic()
            self.jog = {
                'state': 'moving', 'lease_id': str(uuid.uuid4()), 'axis': str(axis).lower(),
                'axis_number': axis_number, 'direction': int(direction),
                'rate_deg_s': rate, 'rate_multiplier': multiplier,
                'command_rate': command_rate, 'rate_index': rate_index,
                'rate_source': rate_source,
                'driver_rates_available': driver_rates_available,
                'lease_seconds': float(lease), 'deadline': now + float(lease),
                'last_heartbeat': now,
                'last_heartbeat_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'device_key': _device_key(identity),
                'logical_device_key': _logical_device_key(identity),
                'next_health_check': 0.0,
            }
            return dict(self._jog_public(), mount={'selected': True, 'identity': identity,
                                                    'state': state})
        finally:
            self.jog_lock.release()

    def jog_heartbeat(self, params):
        self._validate(params, ('lease_id', 'lease_seconds'))
        lease_id = params.get('lease_id')
        if not isinstance(lease_id, str):
            raise BridgeError('invalid_params', 'lease_id is required')
        if not self.jog_lock.acquire(False):
            raise BridgeError('busy', 'A jog request is already active')
        try:
            jog = self.jog
            if jog is None or jog['lease_id'] != lease_id:
                raise BridgeError('jog_not_found', 'Jog lease not found')
            if jog['state'] == 'stop_pending':
                raise BridgeError('jog_stop_pending',
                                  'Jog stop is pending; the lease cannot be renewed')
            if _jog_expired(jog):
                raise BridgeError('jog_expired', 'Jog lease has expired')
            lease = params.get('lease_seconds', jog['lease_seconds'])
            if (isinstance(lease, bool) or not isinstance(lease, (int, float)) or
                    not 0.5 <= float(lease) <= 5.0):
                raise BridgeError('invalid_params', 'lease_seconds must be 0.5..5.0')
            jog['lease_seconds'] = float(lease)
            jog['last_heartbeat'] = time.monotonic()
            jog['last_heartbeat_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            jog['deadline'] = jog['last_heartbeat'] + float(lease)
            # A heartbeat is a lease ack, not a status refresh.  Reading the
            # mount here would hold the jog lock for a dispatcher round-trip
            # and could let the lease expire between heartbeats.
            return {'state': jog['state'], 'lease_id': jog['lease_id'],
                    'axis': jog['axis'], 'direction': jog['direction'],
                    'lease_seconds': jog['lease_seconds'],
                    'remaining_seconds': max(0.0, round(jog['deadline'] - time.monotonic(), 3)),
                    'last_heartbeat_utc': jog['last_heartbeat_utc']}
        finally:
            self.jog_lock.release()

    def jog_stop(self, params):
        self._validate(params, ('lease_id',))
        lease_id = params.get('lease_id')
        # A heartbeat can briefly hold the state lock when the finger is
        # released.  Stop is a priority command: wait for that short critical
        # section instead of returning busy and leaving motion to the lease.
        if not self.jog_lock.acquire(timeout=1.0):
            raise BridgeError('busy', 'A jog request is already active')
        try:
            jog = self.jog
            if jog is None:
                return {'state': 'idle', 'stopped': True}
            if lease_id is not None and lease_id != jog['lease_id']:
                raise BridgeError('jog_not_found', 'Jog lease not found')
            try:
                identity = self.invoke(
                    lambda: self._stop_jog_native(jog, allow_reconnect=True))
            except BridgeError as error:
                self._mark_jog_stop_pending(jog, error)
                raise BridgeError(
                    'jog_stop_pending',
                    'Jog stop is pending; the mount did not confirm the axis cancel (%s)'
                    % error.code)
            except Exception as error:
                wrapped = BridgeError('mount_jog_stop_failed', _error_text(error))
                self._mark_jog_stop_pending(jog, wrapped)
                raise BridgeError(
                    'jog_stop_pending',
                    'Jog stop is pending; the mount did not confirm the axis cancel')
            reconnected = bool(jog.get('stop_on_reconnected_device'))
            attempts = int(jog.get('stop_attempts', 0)) + 1
            self._record_jog_stop(jog, identity, attempts=attempts)
            return {'state': 'idle', 'stopped': True, 'identity': identity,
                    'reconnected': reconnected, 'attempts': attempts}
        finally:
            self.jog_lock.release()

    def set_tracking(self, params):
        """Explicitly set Tracking on a connected ASCOM/ASCOM Alpaca mount.

        This is the only operation that changes Tracking.  GoTo, Sync, Stop and
        jog never change it.  Refuse while a task/jog/slew is active, require
        the driver's CanSetTracking capability, and verify the readback value.
        """
        self._validate(params, ('tracking',))
        desired = params.get('tracking')
        if not isinstance(desired, bool):
            raise BridgeError('invalid_params', 'tracking must be true or false')
        if not self.lock.acquire(False):
            raise BridgeError('busy', 'A mount task is already active')
        try:
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            self._refresh()
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            if not self.jog_lock.acquire(False):
                raise BridgeError('busy', 'A jog request is already active')
            try:
                if self.jog is not None:
                    raise BridgeError('busy', 'A jog is active; stop it before changing Tracking')

                def apply():
                    mount, identity = guarded_mount(self.application)
                    ascom = getattr(mount, 'AscomMount', None)
                    if not _flag(ascom, 'CanSetTracking'):
                        raise BridgeError('capability_unavailable',
                                          'ASCOM driver does not support changing Tracking')
                    before = _mount_state(mount, identity)
                    if _flag(mount, 'Slewing'):
                        raise BridgeError('busy', 'Mount is slewing; wait or stop before changing Tracking')
                    if bool(before.get('tracking')) == desired:
                        return {'identity': identity, 'before': before, 'after': before,
                                'changed': False, 'requested': desired,
                                'mount': {'selected': True, 'identity': identity,
                                          'state': before}}
                    try:
                        mount.Tracking = desired
                    except Exception as error:
                        raise BridgeError('mount_tracking_failed', _error_text(error))
                    after = _mount_state(mount, identity)
                    if bool(after.get('tracking')) != desired:
                        raise BridgeError('mount_tracking_failed',
                                          'Mount Tracking readback did not match the request')
                    return {'identity': identity, 'before': before, 'after': after,
                            'changed': True, 'requested': desired,
                            'mount': {'selected': True, 'identity': identity,
                                      'state': after}}

                return self.invoke(apply)
            finally:
                self.jog_lock.release()
        finally:
            self.lock.release()

    def finder_sync_submit(self, precheck, commit):
        """Protected Finder Sync submission used only by simulation binding.

        ``precheck(mount, identity)`` runs on SharpCap's UI dispatcher and
        must re-run all read-only capability/identity/15D checks.  The host
        ``_position_for_mount`` conversion happens once after precheck.
        ``commit(identity, mount, target)`` is the short atomic submission
        boundary immediately before ``mount.SyncTo(position)``; it must not
        block on STOP.  STOP never acquires ``self.lock`` so it remains
        schedulable while this call waits or a driver call blocks.
        """
        if not callable(precheck) or not callable(commit):
            raise BridgeError('invalid_params', 'Sync guards are required')
        if not self.lock.acquire(False):
            raise BridgeError('busy', 'A mount task is already active')
        try:
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            self._refresh()
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            if self.has_active_jog():
                raise BridgeError('busy', 'A jog is active; stop it before Sync')

            def do_sync():
                mount, identity = guarded_mount(self.application)
                if self.jog is not None:
                    raise BridgeError('busy', 'A jog is active; stop it before Sync')
                checked = precheck(mount, identity)
                if not isinstance(checked, dict):
                    raise BridgeError('invalid_params', 'Sync precheck returned no target')
                ra_hours = checked.get('ra_hours')
                dec_deg = checked.get('dec_deg')
                epoch_name = checked.get('epoch', 'J2000')
                _validate_coordinates(ra_hours, dec_deg)
                _parse_epoch(epoch_name)
                position, target = _position_for_mount(
                    mount, ra_hours, dec_deg, epoch_name)
                commit(identity, mount, target)
                before = _mount_state(mount, identity)
                try:
                    mount.SyncTo(position)
                except Exception as error:
                    wrapped = BridgeError('mount_sync_failed', _error_text(error))
                    wrapped.native_attempted = True
                    raise wrapped
                return {'identity': identity, 'target': target,
                        'before': before,
                        'after': _mount_state(mount, identity),
                        'native_attempted': True}
            return self.invoke(do_sync)
        finally:
            self.lock.release()

    def sync(self, params):
        self._validate(params, ('ra_hours', 'dec_deg', 'epoch'))
        if 'ra_hours' not in params or 'dec_deg' not in params:
            raise BridgeError('invalid_params', 'ra_hours and dec_deg are required')
        if not self.lock.acquire(False):
            raise BridgeError('busy', 'A mount task is already active')
        try:
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')
            self._refresh()
            if not self._idle_or_terminal():
                raise BridgeError('busy', 'A mount task is already active')

            def do_sync():
                mount, identity = guarded_mount(self.application)
                if not bool(getattr(mount, 'CanSync', False)):
                    raise BridgeError('capability_unavailable', 'Mount does not support Sync')
                _validate_coordinates(params['ra_hours'], params['dec_deg'])
                _parse_epoch(params.get('epoch', 'J2000'))
                position, target = _position_for_mount(
                    mount, params['ra_hours'], params['dec_deg'], params.get('epoch', 'J2000'))
                if not _flag(mount, 'Tracking'):
                    raise BridgeError('tracking_required',
                                      'Mount tracking is False; Sync was refused before the driver call and tracking was not changed')
                before = _mount_state(mount, identity)
                try:
                    mount.SyncTo(position)
                except Exception as error:
                    raise BridgeError('mount_sync_failed', _error_text(error))
                return {'identity': identity, 'target': target, 'before': before,
                        'after': _mount_state(mount, identity)}
            return self.invoke(do_sync)
        finally:
            self.lock.release()
