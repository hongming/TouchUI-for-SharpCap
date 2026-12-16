"""Explicit, ID'd viewing-mode switch task.

The page used to send a plain `camera.set {Binning}` with retries.  If the
response was lost the page could resend the same state change while the first
write was still running, and a plain control write also silently reset the
capture area to full frame.  This controller serializes the explicit
smooth/HD switch by request id and keeps its state readable after an HTTP
timeout.  It never retries by itself.

Completion is confirmed with real frame geometry (the page reports the first
live frame's camera size and binning back through `camera.mode.confirm`),
not merely with a property readback.
"""
import re
import threading
import time
import uuid

from bridge.core import BridgeError
from bridge.controls import read_capture_area, write_control

MODES = {'smooth': 2, 'hd': 1}
ACTIVE = ('running',)
KEEP_TASKS = 8


def _now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


class ModeController(object):
    def __init__(self, invoke, camera, snapshot, frame_reader, control_lock,
                 active_solve, active_identify, clock=time.monotonic):
        self.invoke = invoke
        self.camera = camera
        self.snapshot = snapshot
        self.frame_reader = frame_reader
        self.control_lock = control_lock
        self.active_solve = active_solve
        self.active_identify = active_identify
        self.clock = clock
        self.lock = threading.RLock()
        self.current = None
        self.tasks = {}
        self.order = []

    def _public(self, task):
        return {
            'request_id': task['request_id'],
            'mode': task['mode'],
            'target_binning': task['target_binning'],
            'state': task['state'],
            'started_utc': task['started_utc'],
            'finished_utc': task.get('finished_utc'),
            'elapsed_seconds': round((task.get('finished') or self.clock()) - task['started'], 3),
            'steps': list(task['steps']),
            'expected': task.get('expected'),
            'capture_area': task.get('capture_area'),
            'frame': task.get('frame'),
            'before': task.get('before'),
            'after': task.get('after'),
            'confirmed': task.get('confirmed'),
            'error': task.get('error'),
        }

    def _prune(self):
        while len(self.order) > KEEP_TASKS:
            old = self.order.pop(0)
            if old != self.current:
                self.tasks.pop(old, None)

    def status(self, params):
        if set(params) - {'request_id'}:
            raise BridgeError('invalid_params', 'Unsupported mode status parameters')
        request_id = params.get('request_id')
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise BridgeError('invalid_params', 'request_id must be an 8..128 character string')
        with self.lock:
            task = self.tasks.get(request_id)
            if task is None:
                if self.current is not None:
                    return {'request_id': request_id, 'state': 'unknown',
                            'running_request_id': self.current['request_id'],
                            'running_state': self.current['state']}
                return {'request_id': request_id, 'state': 'unknown'}
            return self._public(task)

    def start(self, params):
        if set(params) - {'request_id', 'mode'}:
            raise BridgeError('invalid_params', 'Unsupported mode switch parameters')
        request_id = params.get('request_id')
        mode = params.get('mode')
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise BridgeError('invalid_params', 'request_id must be an 8..128 character string')
        if mode not in MODES:
            raise BridgeError('invalid_params', 'mode must be smooth or hd')
        with self.lock:
            existing = self.tasks.get(request_id)
            if existing is not None:
                # Same id means the caller is asking about work it already
                # started; never repeat the camera write.
                return self._public(existing)
            running = self.current
            if running is not None and running['state'] in ACTIVE:
                raise BridgeError('busy', 'Another mode switch (%s) is %s' %
                                  (running['request_id'][:8], running['state']))
            task = {
                'request_id': request_id, 'mode': mode, 'target_binning': MODES[mode],
                'state': 'running', 'started': self.clock(), 'started_utc': _now_iso(),
                'steps': [], 'error': None,
            }
            self.tasks[request_id] = task
            self.order.append(request_id)
            self.current = task
            self._prune()
        try:
            self.invoke(lambda: self._run(task))
        except BridgeError as error:
            with self.lock:
                if task['state'] == 'running':
                    task['state'] = 'failed'
                    task['error'] = '%s: %s' % (error.code, error)
                    task['finished'] = self.clock()
                    task['finished_utc'] = _now_iso()
            raise
        except Exception as error:
            with self.lock:
                if task['state'] == 'running':
                    task['state'] = 'failed'
                    task['error'] = 'backend error: %s' % error
                    task['finished'] = self.clock()
                    task['finished_utc'] = _now_iso()
            raise
        with self.lock:
            return self._public(task)

    def _actual(self, camera, stage):
        snapshot = self.snapshot()
        try:
            frame = self.frame_reader()
        except Exception as error:
            frame = {'error': str(error)}
        try:
            area = read_capture_area(camera)
        except Exception as error:
            area = {'available': False, 'error': str(error)}
        return {'stage': stage, 'binning': (snapshot.get('controls', {})
                                            .get('Binning', {}).get('value')),
                'capture_area': area, 'frame': frame}

    def _run(self, task):
        # Called on the SharpCap dispatcher by an explicit mode command.
        if not self.control_lock.acquire(False):
            task['state'] = 'failed'
            task['error'] = 'busy: camera control or solve is already active'
            task['finished'] = self.clock()
            task['finished_utc'] = _now_iso()
            return
        try:
            if self.active_solve():
                raise BridgeError('busy', 'Do not change modes while solving')
            if self.active_identify():
                raise BridgeError('busy', 'Do not change modes while identifying')
            camera = self.camera()
            if camera is None or not bool(getattr(camera, 'IsOpen', True)):
                raise BridgeError('camera_disconnected', 'Selected camera is not open')
            if bool(getattr(camera, 'Capturing', False)):
                raise BridgeError('busy', 'Do not change modes during a capture')
            task['before'] = self._actual(camera, 'before')
            task['steps'].append({'stage': 'before', 'utc': _now_iso(),
                                  'binning': task['before']['binning']})
            control = getattr(camera.Controls, 'Binning', None)
            if control is None:
                raise BridgeError('unsupported', 'Binning control is unavailable')
            write_control('Binning', control, task['target_binning'])
            task['steps'].append({'stage': 'binning_written', 'utc': _now_iso()})
            area = reset_capture_area(camera)
            task['capture_area'] = area
            task['steps'].append({'stage': 'full_area_restored', 'utc': _now_iso(),
                                  'ok': area.get('ok'), 'value': area.get('value')})
            task['after'] = self._actual(camera, 'after')
            task['frame'] = task['after']['frame']
            full_width = area.get('full_width')
            full_height = area.get('full_height')
            if full_width is None or full_height is None:
                current = task['after']['capture_area']
                full_width = current.get('full_width')
                full_height = current.get('full_height')
            task['expected'] = {
                'mode': task['mode'],
                'binning': task['target_binning'],
                'width': full_width,
                'height': full_height,
                'capture_area': area.get('target') or area.get('value'),
            }
            if area.get('ok') is False:
                task['state'] = 'failed'
                task['error'] = 'capture_area: %s' % (area.get('error') or 'restore failed')
            else:
                # The page confirms with the first live frame's real geometry.
                task['state'] = 'written'
        except BridgeError as error:
            task['state'] = 'failed'
            task['error'] = '%s: %s' % (error.code, error)
            try:
                camera = self.camera()
                if camera is not None:
                    task['after'] = self._actual(camera, 'after_failure')
                    task['frame'] = task['after']['frame']
                    task['capture_area'] = task['after']['capture_area']
            except Exception:
                pass
        except Exception as error:
            task['state'] = 'failed'
            task['error'] = 'backend error: %s' % error
            try:
                camera = self.camera()
                if camera is not None:
                    task['after'] = self._actual(camera, 'after_failure')
                    task['frame'] = task['after']['frame']
                    task['capture_area'] = task['after']['capture_area']
            except Exception:
                pass
        finally:
            task['finished'] = self.clock()
            task['finished_utc'] = _now_iso()
            self.control_lock.release()
            task['steps'].append({'stage': task['state'], 'utc': _now_iso()})

    def confirm(self, params):
        if set(params) - {'request_id', 'width', 'height', 'binning'}:
            raise BridgeError('invalid_params', 'Unsupported mode confirm parameters')
        request_id = params.get('request_id')
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise BridgeError('invalid_params', 'request_id must be an 8..128 character string')
        try:
            width = int(params.get('width'))
            height = int(params.get('height'))
            binning = int(params.get('binning'))
        except (TypeError, ValueError):
            raise BridgeError('invalid_params', 'width, height and binning must be integers')
        with self.lock:
            task = self.tasks.get(request_id)
            if task is None:
                raise BridgeError('not_found', 'Unknown mode request')
            if task['state'] == 'running':
                raise BridgeError('busy', 'Mode switch is still running')
            if task['state'] == 'done':
                return self._public(task)
            expected = task.get('expected') or {}
            actual = {'width': width, 'height': height, 'binning': binning}
            task['confirmed'] = actual
            size_ok = True
            if expected.get('width') is not None and expected.get('height') is not None:
                size_ok = width == expected.get('width') and height == expected.get('height')
            ok = binning == task['target_binning'] and size_ok
            if ok:
                task['state'] = 'done'
                task['error'] = None
            else:
                task['state'] = 'failed'
                task['error'] = ('frame_geometry: expected %sx%s Binning %s, observed %sx%s Binning %s' %
                                 (expected.get('width'), expected.get('height'),
                                  task['target_binning'], width, height, binning))
            task['finished'] = self.clock()
            task['finished_utc'] = _now_iso()
            return self._public(task)

    def close(self):
        with self.lock:
            self.current = None
            self.tasks = {}
            self.order = []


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
