"""Version-specific SharpCap control mapping, testable without .NET."""
import math
import re
from bridge.core import BridgeError


def control_metadata(name, control):
    metadata = {'available': bool(control.Available), 'read_only': bool(control.ReadOnly),
                'connected': bool(control.Connected), 'unit': None}
    if not metadata['available']:
        return metadata
    if name == 'Exposure':
        metadata.update(value=float(control.ExposureMs), min=float(control.MinExposureMs),
                        max=float(control.MaxExposureMs), unit='ms', resolution=float(control.ResolutionMs))
    elif name in ('Binning', 'ColourSpace', 'OutputFormat'):
        # Camera drivers may expose a discrete string property whose proxy
        # advertises Minimum/Maximum but cannot implement those accessors.
        choices = [str(value) for value in control.AvailableValues]
        numeric = [int(value) for value in choices if name == 'Binning' and re.fullmatch(r'[1-9][0-9]*', value)]
        metadata.update(value=str(control.Value), available_values=choices,
                        numeric_values=numeric, numeric_write_supported=bool(numeric))
    else:
        metadata.update(value=control.Value, min=float(control.Minimum),
                        max=float(control.Maximum), step=int(control.Step))
    metadata['automatic'] = bool(control.Automatic) if control.AutoAvailable else False
    metadata['manual_available'] = bool(control.ManualAvailable)
    if name == 'Gain':
        metadata['gain_type'] = str(control.GainType)
    return metadata


DISCRETE_MANUAL_CONTROLS = frozenset(('Binning', 'ColourSpace', 'OutputFormat'))


def _leave_automatic_for_explicit_value(name, control, metadata):
    """Honour an explicit manual value for discrete capture-format controls.

    SharpCap can leave OutputFormat/ColourSpace/Binning in automatic mode
    (for example ``Output Format=SER file (*.ser)(Auto)`` in the saved camera
    profile).  An explicit operator write to one of these discrete controls is
    a manual selection: turn automatic mode off first, then let the normal
    manual-available/range checks and the value write proceed.  Exposure,
    Gain and thermal controls keep the strict automatic-mode refusal.
    """
    if not metadata['automatic']:
        return metadata
    if name not in DISCRETE_MANUAL_CONTROLS:
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    try:
        control.Automatic = False
    except Exception:
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    updated = control_metadata(name, control)
    if updated['automatic']:
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    if not updated['available'] or not updated['connected']:
        raise BridgeError('unsupported', 'Control is unavailable or disconnected')
    if updated['read_only'] or not updated['manual_available']:
        raise BridgeError('read_only', 'Manual writes are unavailable')
    return updated


def write_control(name, control, value):
    metadata = control_metadata(name, control)
    if not metadata['available'] or not metadata['connected']:
        raise BridgeError('unsupported', 'Control is unavailable or disconnected')
    if metadata['read_only'] or not metadata['manual_available']:
        raise BridgeError('read_only', 'Manual writes are unavailable')
    metadata = _leave_automatic_for_explicit_value(name, control, metadata)
    if name in ('ColourSpace', 'OutputFormat'):
        if not isinstance(value, str) or value not in metadata['available_values']:
            raise BridgeError('invalid_params', '%s must match an advertised option' % name)
        control.Value = value
        return
    if name == 'Binning' and metadata['numeric_write_supported']:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value not in metadata['numeric_values']:
            raise BridgeError('out_of_range', 'Binning must match an advertised integer option')
        control.Value = str(int(value))
        return
    if metadata.get('numeric_write_supported') is False:
        raise BridgeError('unsupported', 'Discrete controls need an explicit value mapping')
    if not isinstance(metadata['value'], (int, float)) or isinstance(metadata['value'], bool):
        raise BridgeError('unsupported', 'Non-numeric controls need an explicit value mapping')
    low, high = metadata['min'], metadata['max']
    if not (math.isfinite(low) and math.isfinite(high)) or low > high:
        raise BridgeError('unsupported', 'Invalid device range')
    if not low <= value <= high:
        raise BridgeError('out_of_range', 'Value outside device range')
    if name == 'Exposure':
        control.ExposureMs = float(value)
    else:
        control.Value = value


def read_capture_area(camera):
    """Read the current capture area and advertised full area; never writes."""
    controls = getattr(camera, 'Controls', None)
    resolution = None if controls is None else getattr(controls, 'Resolution', None)
    if resolution is None:
        return {'ok': True, 'available': False}
    result = {'ok': True, 'available': True}
    try:
        result['value'] = str(resolution.Value)
    except Exception as error:
        result['ok'] = False
        result['error'] = 'cannot read capture area: %s' % error
    try:
        full = resolution.FullArea
        # FullArea is the camera's output (binned) full size; mode confirmation
        # compares the first live frame against this, not the unbinned target.
        result['full_width'] = int(full.Width)
        result['full_height'] = int(full.Height)
        result['full'] = '%dx%d' % (result['full_width'], result['full_height'])
    except Exception as error:
        result['ok'] = False
        result['full_error'] = 'full area unavailable: %s' % error
    return result
