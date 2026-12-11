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
    elif name in ('Binning', 'ColourSpace'):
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


def write_control(name, control, value):
    metadata = control_metadata(name, control)
    if not metadata['available'] or not metadata['connected']:
        raise BridgeError('unsupported', 'Control is unavailable or disconnected')
    if metadata['read_only'] or not metadata['manual_available']:
        raise BridgeError('read_only', 'Manual writes are unavailable')
    if metadata['automatic']:
        raise BridgeError('auto_enabled', 'Disable automatic mode in SharpCap before writing')
    if name == 'ColourSpace':
        if not isinstance(value, str) or value not in metadata['available_values']:
            raise BridgeError('invalid_params', 'Colour space must match an advertised option')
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



def _binning_value(camera):
    control = getattr(getattr(camera, 'Controls', None), 'Binning', None)
    if control is None:
        return 1
    try:
        value = int(float(control.Value))
    except (TypeError, ValueError):
        return 1
    return value if value > 0 else 1


def _advertised_sizes(resolution):
    try:
        values = [str(value) for value in resolution.AvailableValues]
    except Exception:
        return []
    sizes = []
    for value in values:
        match = re.fullmatch(r'\s*(\d+)\s*[x×]\s*(\d+)\s*', value)
        if match:
            sizes.append((int(match.group(1)), int(match.group(2))))
    return sizes


def _full_size_for_binning(camera, resolution, width, height):
    """SharpCap may report FullArea in binned output coordinates.

    The Resolution.Value control on the linked ASI585 stays in unbinned
    coordinates: at Binning 2 it accepts 3840x2160 and delivers a 1920x1080
    frame, while Resolution.FullArea reports 1920x1080.  When the binned
    FullArea multiplied by the binning factor is an advertised resolution,
    prefer that advertised full-sensor size.  If it is not advertised, keep
    the original FullArea (cameras whose FullArea is already unbinned).
    """
    factor = _binning_value(camera)
    if factor <= 1:
        return width, height
    scaled = (width * factor, height * factor)
    sizes = _advertised_sizes(resolution)
    if scaled in sizes:
        return scaled
    return width, height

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


def reset_capture_area(camera):
    """Restore the camera's full capture area after a binning change.

    SharpCap keeps the previous capture-area size when a binning change makes
    it valid in the new mode.  For example, with a 3840x2160 sensor, going
    from Binning 2 (1920x1080 capture area) back to Binning 1 leaves a centred
    1920x1080 area, so the "full field" high-resolution mode never returns to
    3840x2160.  The mode switch only writes Binning, so this helper also
    restores the area the camera advertises as full for the current binning.

    Returns a JSON-safe report; never raises for a missing control.
    """
    controls = getattr(camera, 'Controls', None)
    resolution = None if controls is None else getattr(controls, 'Resolution', None)
    if resolution is None:
        return {'ok': True, 'available': False}
    try:
        full = resolution.FullArea
        output_width, output_height = int(full.Width), int(full.Height)
        width, height = _full_size_for_binning(camera, resolution,
                                               output_width, output_height)
    except Exception as error:
        return {'ok': False, 'error': 'full area unavailable: %s' % error}
    if width <= 0 or height <= 0:
        return {'ok': False, 'error': 'full area is empty',
                'full_width': output_width, 'full_height': output_height}
    target = '%dx%d' % (width, height)
    try:
        available = [str(value) for value in resolution.AvailableValues]
    except Exception:
        available = []
    # Cameras spell resolutions differently ("3840x2160", "3840 x 2160",
    # "3840×2160").  Use an equivalent advertised spelling when possible; when
    # none is recognisable, leave the capture area alone instead of reporting a
    # failure that the page would show as a false warning.
    chosen = target
    if available:
        if target not in available:
            equivalent = None
            for value in available:
                match = re.fullmatch(r'\s*(\d+)\s*[x×]\s*(\d+)\s*', value)
                if match and int(match.group(1)) == width and int(match.group(2)) == height:
                    equivalent = value
                    break
            if equivalent is None:
                return {'ok': True, 'available': True, 'changed': False,
                        'skipped': 'full area not in an advertised WxH form',
                        'target': target, 'available': available[:20],
                        'full_width': output_width, 'full_height': output_height}
            chosen = equivalent
    try:
        current = str(resolution.Value)
    except Exception as error:
        return {'ok': False, 'error': 'cannot read capture area: %s' % error,
                'full_width': output_width, 'full_height': output_height}
    if current == chosen or _same_resolution(current, width, height):
        return {'ok': True, 'available': True, 'changed': False, 'value': current,
                'full_width': output_width, 'full_height': output_height, 'target': target}
    try:
        resolution.Value = chosen
    except Exception as error:
        return {'ok': False, 'error': 'cannot write capture area: %s' % error,
                'target': chosen, 'previous': current,
                'full_width': output_width, 'full_height': output_height}
    try:
        readback = str(resolution.Value)
    except Exception:
        readback = None
    return {'ok': _same_resolution(readback, width, height), 'available': True, 'changed': True,
            'previous': current, 'value': readback, 'target': chosen,
            'full_width': output_width, 'full_height': output_height}


def _same_resolution(text, width, height):
    match = re.fullmatch(r'\s*(\d+)\s*[x×]\s*(\d+)\s*', str(text))
    return bool(match) and int(match.group(1)) == width and int(match.group(2)) == height
