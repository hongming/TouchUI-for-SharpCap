"""Capability-gated camera temperature and cooling controls.

SharpCap exposes thermal controls through the selected camera's ``Controls``
collection, and the set of available controls depends on the camera driver.
Uncooled cameras may expose only a read-only sensor temperature, may expose no
thermal controls at all, or may expose controls that are currently unavailable.
This module therefore treats every control as optional:

* reads never raise for missing/unavailable controls and are reported as
  explicit capability flags;
* writes first prove that the exact control is present, available, connected,
  writable and has a compatible value/range before touching ``Value``;
* unsupported or read-only cameras get a structured refusal, never a best-effort
  write to a different control.

Pure CPython so the rules can be unit-tested with fake control objects.
"""
import math

from bridge.core import BridgeError


FALLBACK_NAMES = {
    'Temperature': ('Temperature',),
    'HeatSinkTemperature': ('Heat Sink Temperature', 'HeatSinkTemperature'),
    'CoolerOnOff': ('Cooler', 'Cooler On/Off', 'CoolerOnOff'),
    'CoolerPower': ('Cooler Power', 'CoolerPower'),
    'TargetTemperature': ('Target Temperature', 'TargetTemperature'),
}


def _safe_get(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _as_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_bool_state(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = _as_number(value)
        if number is None:
            return None
        return number != 0.0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('on', 'true', 'yes', '1', 'enabled', 'active'):
            return True
        if text in ('off', 'false', 'no', '0', 'disabled', 'inactive'):
            return False
    return None


def find_thermal_control(controls, key):
    """Find one thermal control by SharpCap 4.1 property name or display name."""
    if controls is None:
        return None
    direct = _safe_get(controls, key, None)
    if direct is not None:
        return direct
    finder = _safe_get(controls, 'FindByName', None)
    if not callable(finder):
        return None
    for name in FALLBACK_NAMES.get(key, (key,)):
        try:
            found = finder(name)
        except Exception:
            continue
        if found is not None:
            return found
    return None


def _control_ready(control):
    if control is None:
        return False
    try:
        if not bool(control.Available):
            return False
    except Exception:
        return False
    connected = _safe_get(control, 'Connected', True)
    try:
        if connected is not None and not bool(connected):
            return False
    except Exception:
        pass
    return True


def _control_read_only(control):
    try:
        return bool(control.ReadOnly)
    except Exception:
        return True


def _control_manual_available(control):
    try:
        return bool(getattr(control, 'ManualAvailable', True))
    except Exception:
        return False


def _control_automatic(control):
    try:
        available = bool(getattr(control, 'AutoAvailable', False))
        return bool(getattr(control, 'Automatic', False)) if available else False
    except Exception:
        return False


def _available_values(control):
    raw = _safe_get(control, 'AvailableValues', None)
    if raw is None:
        return []
    values = []
    try:
        for item in raw:
            text = str(item)
            if text not in values:
                values.append(text)
    except Exception:
        return []
    return values


def _numeric_bounds(control):
    low = _as_number(_safe_get(control, 'Minimum', None))
    high = _as_number(_safe_get(control, 'Maximum', None))
    if low is None or high is None or low > high:
        return None
    return low, high


def _numeric_step(control):
    step = _as_number(_safe_get(control, 'Step', None))
    if step is None or step <= 0:
        return None
    return step


def _read_raw(control):
    try:
        return control.Value, None
    except Exception as error:
        return None, str(error)


def _cooler_write_value(control, desired):
    """Return a compatible value for CoolerOnOff, or None when incompatible."""
    desired = bool(desired)
    current, _ = _read_raw(control)
    options = _available_values(control)
    if options:
        for option in options:
            if _as_bool_state(option) is desired:
                return option
        return None
    if isinstance(current, bool):
        return desired
    if isinstance(current, int):
        return 1 if desired else 0
    if isinstance(current, float):
        return 1.0 if desired else 0.0
    if isinstance(current, str):
        lower = current.strip().lower()
        pairs = {
            'on': ('On', 'Off'), 'off': ('On', 'Off'),
            'true': ('True', 'False'), 'false': ('True', 'False'),
            'yes': ('Yes', 'No'), 'no': ('Yes', 'No'),
            'enabled': ('Enabled', 'Disabled'), 'disabled': ('Enabled', 'Disabled'),
            '1': ('1', '0'), '0': ('1', '0'),
        }
        pair = pairs.get(lower)
        if pair is not None:
            return pair[0] if desired else pair[1]
    return None


def _empty_status(reason):
    return {
        'available': False,
        'cooling_supported': False,
        'temperature_available': False,
        'temperature_c': None,
        'heat_sink_available': False,
        'heat_sink_temperature_c': None,
        'cooler_on': None,
        'cooler_on_controllable': False,
        'cooler_power_percent': None,
        'target_temperature_c': None,
        'target_temperature_controllable': False,
        'target_min_c': None,
        'target_max_c': None,
        'target_step_c': None,
        'reason': reason,
        'errors': {},
    }


def read_thermal_status(camera):
    """Read thermal capability and values without ever writing a control."""
    if camera is None:
        return _empty_status('no_camera')
    controls = _safe_get(camera, 'Controls', None)
    if controls is None:
        return _empty_status('no_thermal_controls')
    status = _empty_status(None)
    errors = status['errors']

    temperature = find_thermal_control(controls, 'Temperature')
    if _control_ready(temperature):
        raw, error = _read_raw(temperature)
        value = _as_number(raw)
        if value is not None:
            status['temperature_available'] = True
            status['temperature_c'] = value
        else:
            errors['temperature'] = error or 'non-numeric temperature value'

    heat_sink = find_thermal_control(controls, 'HeatSinkTemperature')
    if _control_ready(heat_sink):
        raw, error = _read_raw(heat_sink)
        value = _as_number(raw)
        if value is not None:
            status['heat_sink_available'] = True
            status['heat_sink_temperature_c'] = value
        else:
            errors['heat_sink_temperature'] = error or 'non-numeric heat sink temperature value'

    cooler_on = find_thermal_control(controls, 'CoolerOnOff')
    if _control_ready(cooler_on):
        status['cooling_supported'] = True
        raw, error = _read_raw(cooler_on)
        state = _as_bool_state(raw)
        if state is None:
            errors['cooler_on'] = error or 'unrecognized cooler state value'
        else:
            status['cooler_on'] = state
        writable = (not _control_read_only(cooler_on) and
                    _control_manual_available(cooler_on) and
                    not _control_automatic(cooler_on))
        if writable:
            status['cooler_on_controllable'] = (
                _cooler_write_value(cooler_on, True) is not None and
                _cooler_write_value(cooler_on, False) is not None)

    cooler_power = find_thermal_control(controls, 'CoolerPower')
    if _control_ready(cooler_power):
        status['cooling_supported'] = True
        raw, error = _read_raw(cooler_power)
        value = _as_number(raw)
        if value is not None:
            status['cooler_power_percent'] = value
        else:
            errors['cooler_power'] = error or 'non-numeric cooler power value'

    target = find_thermal_control(controls, 'TargetTemperature')
    if _control_ready(target):
        status['cooling_supported'] = True
        bounds = _numeric_bounds(target)
        if bounds is not None:
            status['target_min_c'] = bounds[0]
            status['target_max_c'] = bounds[1]
        step = _numeric_step(target)
        if step is not None:
            status['target_step_c'] = step
        raw, error = _read_raw(target)
        value = _as_number(raw)
        if value is not None:
            status['target_temperature_c'] = value
        else:
            errors['target_temperature'] = error or 'non-numeric target temperature value'
        writable = (not _control_read_only(target) and
                    _control_manual_available(target) and
                    not _control_automatic(target))
        status['target_temperature_controllable'] = bool(
            writable and bounds is not None and value is not None)

    status['available'] = bool(
        status['temperature_available'] or status['heat_sink_available'] or
        status['cooling_supported'] or status['cooler_on'] is not None or
        status['cooler_power_percent'] is not None or
        status['target_temperature_c'] is not None)
    if not status['available'] and not status['cooling_supported']:
        status['reason'] = 'no_thermal_controls'
    elif not status['cooling_supported']:
        status['reason'] = 'cooling_unsupported'
    return status


def _require_camera(camera):
    if camera is None:
        raise BridgeError('no_camera', 'No camera selected')


def _control_unavailable_message(camera, what):
    status = read_thermal_status(camera)
    if not status['cooling_supported']:
        return 'Camera does not expose cooling controls; cooling commands were not sent'
    return '%s is not available on this camera' % what


def set_target_temperature(camera, value):
    """Write TargetTemperature only when that exact control is writable."""
    _require_camera(camera)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BridgeError('invalid_params', 'target_temperature must be a finite number')
    try:
        requested = float(value)
    except (OverflowError, ValueError, TypeError):
        raise BridgeError('invalid_params', 'target_temperature must be a finite number')
    if not math.isfinite(requested):
        raise BridgeError('invalid_params', 'target_temperature must be a finite number')
    controls = _safe_get(camera, 'Controls', None)
    control = find_thermal_control(controls, 'TargetTemperature')
    if not _control_ready(control):
        raise BridgeError('unsupported', _control_unavailable_message(camera, 'Target temperature'))
    if _control_read_only(control) or not _control_manual_available(control):
        raise BridgeError('read_only', 'Target temperature control is read-only')
    if _control_automatic(control):
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    bounds = _numeric_bounds(control)
    if bounds is None:
        raise BridgeError('unsupported', 'Target temperature range is unavailable on this camera')
    low, high = bounds
    if not low <= requested <= high:
        raise BridgeError('out_of_range',
                          'Target temperature must be between %s and %s C' % (low, high))
    before_raw, before_error = _read_raw(control)
    before = _as_number(before_raw)
    if before is None:
        raise BridgeError('unsupported', 'Target temperature value is not readable')
    try:
        control.Value = requested
    except Exception as error:
        raise BridgeError('thermal_write_failed',
                          'Could not set target temperature: %s' % error)
    readback_raw, readback_error = _read_raw(control)
    readback = _as_number(readback_raw)
    confirmed = readback is not None and abs(readback - requested) <= 0.1
    return {
        'requested_temperature_c': requested,
        'before_temperature_c': before,
        'readback_temperature_c': readback,
        'confirmed': confirmed,
        'thermal': read_thermal_status(camera),
    }


def set_cooler_on(camera, enabled):
    """Write CoolerOnOff only when that exact control is writable."""
    _require_camera(camera)
    if not isinstance(enabled, bool):
        raise BridgeError('invalid_params', 'cooler_on must be true or false')
    controls = _safe_get(camera, 'Controls', None)
    control = find_thermal_control(controls, 'CoolerOnOff')
    if not _control_ready(control):
        raise BridgeError('unsupported', _control_unavailable_message(camera, 'Cooler switch'))
    if _control_read_only(control) or not _control_manual_available(control):
        raise BridgeError('read_only', 'Cooler switch is read-only')
    if _control_automatic(control):
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    target_value = _cooler_write_value(control, enabled)
    if target_value is None:
        raise BridgeError('unsupported',
                          'Driver does not advertise a compatible cooler state value')
    before_raw, before_error = _read_raw(control)
    before = _as_bool_state(before_raw)
    try:
        control.Value = target_value
    except Exception as error:
        raise BridgeError('thermal_write_failed',
                          'Could not change cooler state: %s' % error)
    readback_raw, readback_error = _read_raw(control)
    readback = _as_bool_state(readback_raw)
    return {
        'requested_cooler_on': enabled,
        'before_cooler_on': before,
        'readback_cooler_on': readback,
        'confirmed': readback is enabled,
        'thermal': read_thermal_status(camera),
    }
