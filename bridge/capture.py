"""Real SharpCap capture: raw still frames and bounded native video recording.

This module coordinates SharpCap's public capture APIs rather than exporting the
display-stretched preview (DisplayStretch.SaveAsViewed).  It has no .NET imports
at module scope so the state machine and guards can be unit-tested on CPython;
SharpCap/.NET calls happen inside callbacks supplied by the adapter's UI
dispatcher.
"""
import math
import os
import re
import threading
import time
import uuid

from bridge.core import BridgeError

STILL_FORMATS = {'png': '.png', 'fits': '.fits', 'fit': '.fits'}
VIDEO_FORMATS = {'avi': '.avi', 'ser': '.ser'}
TERMINAL_STILL = ('saved', 'failed', 'cancelled')
ACTIVE_STILL = ('capturing', 'cancelling')
TERMINAL_RECORDING = ('stopped', 'failed')
ACTIVE_RECORDING = ('starting', 'start_unconfirmed', 'recording', 'stopping')
MAX_RECORDING_SECONDS = 3600.0
START_CONFIRM_TIMEOUT_SECONDS = 2.0
START_UNCONFIRMED_TIMEOUT_SECONDS = 30.0


def parse_output_format(value):
    """Classify SharpCap's OutputFormat string without guessing beyond FITS/PNG/AVI/SER."""
    raw = '' if value is None else str(value).strip()
    ext = None
    if raw:
        match = re.search(r'\(\s*\*?\.?([A-Za-z0-9]+)\s*\)', raw)
        if match:
            ext = match.group(1).lower()
        if ext is None:
            match = re.search(r'\.([A-Za-z0-9]+)\b', raw)
            if match:
                ext = match.group(1).lower()
        if ext is None:
            match = re.search(r'\b(png|fits?|avi|ser)\b', raw, re.IGNORECASE)
            if match:
                ext = match.group(1).lower()
    if ext in STILL_FORMATS:
        label = 'FITS' if ext in ('fits', 'fit') else ext.upper()
        return {'value': raw, 'kind': 'still', 'extension': STILL_FORMATS[ext], 'format': label}
    if ext in VIDEO_FORMATS:
        return {'value': raw, 'kind': 'video', 'extension': VIDEO_FORMATS[ext],
                'format': ext.upper()}
    return {'value': raw, 'kind': None, 'extension': None, 'format': None}


def _utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _flag_optional(obj, name):
    if obj is None:
        return None, False
    try:
        return bool(getattr(obj, name)), True
    except Exception:
        return None, False


def _flag_or_default(obj, name, default):
    value, ok = _flag_optional(obj, name)
    return value if ok else default


def _int_optional(obj, name):
    if obj is None:
        return None
    try:
        value = getattr(obj, name)
        if value is None:
            return None
        return int(value)
    except Exception:
        return None


def _text_optional(obj, name):
    if obj is None:
        return None
    try:
        value = getattr(obj, name)
    except Exception:
        return None
    if value is None:
        return None
    try:
        text = str(value).strip()
    except Exception:
        return None
    return text or None


def _error_text(error):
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


def _output_format_from_camera(camera):
    controls = getattr(camera, 'Controls', None) if camera is not None else None
    control = getattr(controls, 'OutputFormat', None) if controls is not None else None
    if control is None:
        return parse_output_format(None)
    try:
        value = getattr(control, 'Value', None)
    except Exception as error:
        raise BridgeError('capture_format_unavailable', _error_text(error))
    return parse_output_format(value)


def _safe_text(obj, name):
    if obj is None:
        return None
    try:
        value = getattr(obj, name, None)
    except Exception:
        return None
    if value is None:
        return None
    try:
        text = str(value).strip()
    except Exception:
        return None
    return text or None


def _camera_identity(camera):
    """Internal device identity snapshot.

    The object reference is retained so Python cannot reuse its id while the
    recording is active.  Different objects are only considered the same
    device when both expose the same non-empty VideoDeviceId and compatible
    names; a same-name replacement without a unique id is rejected.
    """
    if camera is None:
        return None
    name = _safe_text(camera, 'DeviceName') or _safe_text(camera, 'Name')
    try:
        text = str(camera).strip() or None
    except Exception:
        text = None
    video_id = _safe_text(camera, 'VideoDeviceId')
    return {
        'ref': camera,
        'object_id': id(camera),
        'name': name or text,
        'video_device_id': video_id,
        'text': text,
    }


def _same_camera_identity(left, right):
    if not left or not right:
        return False
    if left.get('ref') is not None and left.get('ref') is right.get('ref'):
        return True
    left_id = left.get('video_device_id')
    right_id = right.get('video_device_id')
    if not left_id or not right_id or left_id != right_id:
        return False
    left_name = left.get('name')
    right_name = right.get('name')
    if left_name and right_name and left_name != right_name:
        return False
    return True


def _native_snapshot(camera, application):
    result = {
        'camera': None, 'connected': False,
        'capturing': None, 'capturing_single_frame': None,
        'can_capture': None, 'can_still_capture': None,
        'captured_frame_count': None,
        'capture_status': None, 'capture_provider': None,
        'last_filename': None,
        'output_format': None, 'output_format_kind': None,
        'output_format_label': None, 'output_format_extension': None,
    }
    result['_camera_identity'] = _camera_identity(camera)
    if camera is not None:
        try:
            result['camera'] = str(camera)
        except Exception:
            result['camera'] = None
        result['connected'] = _flag_or_default(camera, 'IsOpen', False)
        for key, attr in (('capturing', 'Capturing'),
                          ('capturing_single_frame', 'CapturingSingleFrame'),
                          ('can_capture', 'CanCapture')):
            value, ok = _flag_optional(camera, attr)
            result[key] = value if ok else None
        still_value, still_ok = _flag_optional(camera, 'CanStillCapture')
        if not still_ok:
            still_value, still_ok = _flag_optional(camera, 'CanRunInStillMode')
        result['can_still_capture'] = still_value if still_ok else None
        result['captured_frame_count'] = _int_optional(camera, 'CapturedFrameCount')
        result['capture_status'] = _text_optional(camera, 'CaptureStatus')
        result['capture_provider'] = _text_optional(camera, 'CaptureProviderDescription')
        try:
            info = _output_format_from_camera(camera)
        except BridgeError:
            info = parse_output_format(None)
        result['output_format'] = info['value'] or None
        result['output_format_kind'] = info['kind']
        result['output_format_label'] = info['format']
        result['output_format_extension'] = info['extension']
    if application is not None:
        getter = getattr(application, 'GetLastCaptureFilename', None)
        if callable(getter):
            try:
                value = getter()
                if value is not None:
                    text = str(value).strip()
                    result['last_filename'] = text or None
            except Exception:
                pass
    return result


def native_still_start(camera, path):
    """Start SharpCap's public single-frame capture, preferring the async API."""
    from System.Threading import CancellationTokenSource
    async_method = getattr(camera, 'CaptureSingleFrameToAsync', None)
    if callable(async_method):
        source = CancellationTokenSource()
        try:
            try:
                task = async_method(path, source.Token, False)
            except TypeError:
                # Some builds expose only the (path, allowPreviousFrame) overload.
                try:
                    source.Dispose()
                except Exception:
                    pass
                source = None
                task = async_method(path, False)
            if task is None:
                raise BridgeError('capture_start_failed', 'SharpCap returned no capture task')
            return task, source
        except Exception:
            if source is not None:
                try:
                    source.Cancel()
                except Exception:
                    pass
                try:
                    source.Dispose()
                except Exception:
                    pass
            raise
    sync_method = getattr(camera, 'CaptureSingleFrameTo', None)
    if callable(sync_method):
        outcome = sync_method(path)
        if outcome is False:
            raise BridgeError('capture_failed', 'SharpCap did not capture the still frame')
        return None, None
    raise BridgeError('unsupported', 'SharpCap single-frame capture API is unavailable')


def native_limit_type():
    try:
        from SharpCap.UI import CaptureLimitType
        return CaptureLimitType
    except Exception:
        return None


def native_time_span(seconds):
    from System import TimeSpan
    return TimeSpan.FromSeconds(float(seconds))


class CaptureController(object):
    """Own SharpCap still/recording jobs without holding locks across invoke().

    ``self.lock`` protects in-memory state only.  Every SharpCap UI callback is
    invoked after releasing the lock, and its result is committed only if the
    same job id is still current.  This prevents the status polling thread and
    SharpCap's UI thread from deadlocking on a state lock.
    """

    def __init__(self, application, invoke, trace=None, still_starter=None,
                 limit_type_resolver=None, time_span_factory=None, clock=None):
        self.application = application
        self.invoke = invoke
        self.trace = trace or (lambda stage: None)
        self.still_starter = still_starter or native_still_start
        self.limit_type_resolver = limit_type_resolver or native_limit_type
        self.time_span_factory = time_span_factory or native_time_span
        self.clock = clock or time.monotonic
        self.lock = threading.RLock()
        self.current = None
        self.recording = None
        self.starting = False
        self._epoch = 0
        self._accepted_epoch = 0
        self._last_native = {}

    def busy(self):
        with self.lock:
            if self.starting:
                return True
            still_active = (self.current is not None and
                            self.current['state'] in ACTIVE_STILL)
            rec = self.recording
            rec_active = rec is not None and rec['state'] in ACTIVE_RECORDING
            return bool(still_active or rec_active)

    def _capture_folder(self):
        try:
            folder = getattr(self.application, 'CaptureFolder', None)
        except Exception as error:
            raise BridgeError('capture_folder_unavailable', _error_text(error))
        if folder is None or not str(folder).strip():
            raise BridgeError('capture_folder_unavailable', 'SharpCap CaptureFolder is empty')
        return str(folder)

    def _make_path(self, folder, info):
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as error:
            raise BridgeError('capture_folder_failed', str(error))
        stamp = time.strftime('%Y%m%d_%H%M%S', time.localtime())
        for _ in range(8):
            candidate = os.path.join(
                folder, 'TouchUI_%s_%s%s' % (stamp, uuid.uuid4().hex[:8], info['extension']))
            if not os.path.exists(candidate):
                return candidate
        raise BridgeError('capture_path_failed', 'Could not allocate a unique capture path')

    def _file_info(self, path):
        try:
            if not os.path.isfile(path):
                return {'exists': False, 'size': 0}
            return {'exists': True, 'size': int(os.path.getsize(path))}
        except Exception as error:
            return {'exists': False, 'size': 0, 'error': str(error)}

    def _finish_still_locked(self, job, outcome, error):
        if outcome == 'cancelled':
            job['state'] = 'cancelled'
            job['saved'] = False
            job['error'] = None
        elif outcome == 'failed':
            job['state'] = 'failed'
            job['saved'] = False
            job['error'] = error or 'capture_failed'
        else:
            info = self._file_info(job['path'])
            job['file_size'] = info['size'] if info['exists'] else None
            if info['exists'] and info['size'] > 0:
                job['state'] = 'saved'
                job['saved'] = True
                job['error'] = None
            else:
                job['state'] = 'failed'
                job['saved'] = False
                job['error'] = ('capture_file_empty' if info['exists']
                                else 'capture_file_missing')
                if info.get('error'):
                    job['file_error'] = info['error']
        job['finished'] = self.clock()
        job['finished_utc'] = _utc()

    def _read_still_task(self, task, source):
        def read():
            try:
                if not task.IsCompleted:
                    cancelled = False
                    if source is not None:
                        try:
                            cancelled = bool(getattr(source, 'IsCancellationRequested', False))
                        except Exception:
                            cancelled = False
                    return ('pending_cancel' if cancelled else 'pending'), None
                if task.IsCanceled:
                    return 'cancelled', None
                if task.IsFaulted:
                    return 'failed', _error_text(getattr(task, 'Exception', None) or 'capture failed')
                return 'done', None
            except Exception as error:
                return 'failed', _error_text(error)
            finally:
                try:
                    if task.IsCompleted and source is not None:
                        try:
                            source.Dispose()
                        except Exception:
                            pass
                except Exception:
                    pass

        outcome, error = self.invoke(read)
        return outcome, error

    def _refresh_still(self):
        with self.lock:
            job = self.current
            if job is None or job['state'] in TERMINAL_STILL:
                return
            job_id = job['id']
            task = job.get('task')
            source = job.get('source')
            if task is None:
                if job['state'] not in TERMINAL_STILL:
                    self._finish_still_locked(job, 'done', None)
                return
        outcome, error = self._read_still_task(task, source)
        with self.lock:
            if self.current is not job or job['id'] != job_id:
                return
            if job['state'] in TERMINAL_STILL:
                return
            if outcome == 'pending_cancel':
                if job['state'] == 'capturing':
                    job['state'] = 'cancelling'
                return
            if outcome == 'pending':
                return
            self._finish_still_locked(job, outcome, error)

    def _read_native(self):
        def read():
            try:
                camera = self.application.SelectedCamera
            except Exception:
                camera = None
            return _native_snapshot(camera, self.application)
        return self.invoke(read)

    def _begin_native_read(self):
        with self.lock:
            self._epoch += 1
            ticket = self._epoch
        try:
            native = self._read_native()
        except Exception:
            # The ticket was never applied; leave the accepted epoch untouched.
            raise
        return native, ticket

    def _set_command_epoch_locked(self):
        self._epoch += 1
        self._accepted_epoch = self._epoch
        return self._epoch

    def _apply_native_locked(self, native, ticket=None):
        if ticket is not None and ticket < self._accepted_epoch:
            return False
        if ticket is not None:
            self._accepted_epoch = ticket
        self._last_native = native
        self._observe_recording_locked(native)
        return True

    def _external_recording(self, native, now, state='recording'):
        return {
            'id': str(uuid.uuid4()), 'state': state, 'confirmed': state == 'recording',
            'observed_capturing': state == 'recording',
            'capturing': native.get('capturing'),
            'external': True,
            'format': native.get('output_format_label'),
            'output_format': native.get('output_format'),
            'duration_seconds': None, 'started': now, 'started_utc': _utc(),
            'deadline': None, 'finished': None, 'finished_utc': None,
            'stop_requested': False, 'stop_confirmed': None, 'error': None,
            'last_filename': native.get('last_filename'),
            'initial_last_filename': None, 'overdue': False,
            'frame_count': native.get('captured_frame_count'),
            'camera': native.get('camera'),
            'camera_identity': native.get('_camera_identity'),
            'identity_changed': False,
        }

    def _observe_recording_locked(self, native):
        now = self.clock()
        rec = self.recording
        capturing = native.get('capturing')
        connected = native.get('connected') is True
        identity = native.get('_camera_identity')
        if rec is not None and rec['state'] not in ACTIVE_RECORDING:
            if capturing is True and connected and identity is not None:
                # A native recording started outside TouchUI after our job ended.
                rec = None
            else:
                return
        if rec is None:
            if not (capturing is True and connected and identity is not None):
                return
            rec = self._external_recording(native, now)
            self.recording = rec

        same_camera = (connected and
                       _same_camera_identity(rec.get('camera_identity'), identity))
        if not same_camera:
            # Never use another camera's idle state (or a disconnected camera)
            # as evidence that the original recording stopped.
            rec['confirmed'] = False
            rec['identity_changed'] = True
            rec['capturing'] = None
            if rec['state'] == 'stopping':
                rec['stop_confirmed'] = False
            return
        rec['identity_changed'] = False
        state = rec['state']
        rec['capturing'] = capturing
        if state in ACTIVE_RECORDING:
            if capturing is True:
                rec['observed_capturing'] = True
                rec['confirmed'] = True
                rec['error'] = None
                if state in ('starting', 'start_unconfirmed'):
                    rec['state'] = 'recording'
                if state == 'stopping':
                    rec['stop_confirmed'] = False
                rec['overdue'] = bool(
                    rec.get('deadline') is not None and now > rec['deadline'] + 5.0)
            elif capturing is False:
                if state in ('recording', 'stopping') or rec.get('observed_capturing'):
                    rec['state'] = 'stopped'
                    rec['confirmed'] = True
                    rec['stop_confirmed'] = True
                    rec['overdue'] = False
                    rec['finished'] = now
                    rec['finished_utc'] = _utc()
                elif state == 'starting':
                    if now - rec['started'] >= START_CONFIRM_TIMEOUT_SECONDS:
                        rec['state'] = 'start_unconfirmed'
                        rec['confirmed'] = False
                        rec['error'] = 'recording_start_unconfirmed'
                elif state == 'start_unconfirmed':
                    if now - rec['started'] >= START_UNCONFIRMED_TIMEOUT_SECONDS:
                        rec['state'] = 'failed'
                        rec['confirmed'] = False
                        rec['error'] = 'SharpCap did not confirm recording started'
                        rec['finished'] = now
                        rec['finished_utc'] = _utc()
            else:
                rec['confirmed'] = False
                if state == 'stopping':
                    rec['stop_confirmed'] = False
        filename = native.get('last_filename')
        if filename:
            initial = rec.get('initial_last_filename')
            if rec.get('last_filename') is None:
                if filename != initial or rec.get('observed_capturing') or capturing is False:
                    rec['last_filename'] = filename
            elif filename != initial:
                rec['last_filename'] = filename
        if native.get('captured_frame_count') is not None:
            rec['frame_count'] = native.get('captured_frame_count')

    def start_still(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.capture.still takes no parameters')
        self._refresh_still()
        with self.lock:
            if self.starting:
                raise BridgeError('busy', 'Another capture start is already active')
            if self.current is not None and self.current['state'] in ACTIVE_STILL:
                raise BridgeError('busy', 'A still capture is already active')
            if self.recording is not None and self.recording['state'] in ACTIVE_RECORDING:
                raise BridgeError('busy', 'Stop recording before taking a still capture')
            self.starting = True

        def prepare():
            camera = self.application.SelectedCamera
            if camera is None:
                raise BridgeError('camera_disconnected', 'No camera selected')
            if not _flag_or_default(camera, 'IsOpen', True):
                raise BridgeError('camera_disconnected', 'Selected camera is not open')
            capturing, _ = _flag_optional(camera, 'Capturing')
            single, _ = _flag_optional(camera, 'CapturingSingleFrame')
            if capturing is True or single is True:
                raise BridgeError('busy', 'Stop the active SharpCap capture before taking a still')
            for name in ('CanStillCapture', 'CanRunInStillMode'):
                can, ok = _flag_optional(camera, name)
                if ok and can is False:
                    raise BridgeError('capability_unavailable',
                                      'SharpCap reports still capture is unavailable')
            if (not callable(getattr(camera, 'CaptureSingleFrameToAsync', None)) and
                    not callable(getattr(camera, 'CaptureSingleFrameTo', None))):
                raise BridgeError('unsupported', 'SharpCap single-frame capture API is unavailable')
            info = _output_format_from_camera(camera)
            if info['kind'] != 'still':
                raise BridgeError(
                    'capture_format_unsupported',
                    'Select PNG or FITS in SharpCap OutputFormat for a still capture')
            folder = self._capture_folder()
            path = self._make_path(folder, info)
            try:
                task, source = self.still_starter(camera, path)
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('capture_start_failed', _error_text(error))
            if task is None and source is not None:
                try:
                    source.Dispose()
                except Exception:
                    pass
                source = None
            return {'camera': str(camera), 'camera_identity': _camera_identity(camera),
                    'path': path, 'format': info['format'],
                    'output_format': info['value'], 'task': task, 'source': source}

        try:
            try:
                started = self.invoke(prepare)
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('capture_start_failed', _error_text(error))
            now = self.clock()
            job = {'id': str(uuid.uuid4()), 'state': 'capturing',
                   'path': started['path'], 'format': started['format'],
                   'output_format': started['output_format'],
                   'camera': started['camera'],
                   'camera_identity': started.get('camera_identity'),
                   'task': started['task'],
                   'source': started['source'], 'started': now,
                   'started_utc': _utc(), 'finished': None,
                   'finished_utc': None, 'error': None, 'saved': False,
                   'file_size': None}
            with self.lock:
                self.current = job
                if started['task'] is None:
                    self._finish_still_locked(job, 'done', None)
        finally:
            with self.lock:
                self.starting = False
        return self.status({})

    def cancel_still(self, params):
        if not isinstance(params, dict) or set(params) != {'capture_id'}:
            raise BridgeError('invalid_params', 'capture_id is required')
        capture_id = params.get('capture_id')
        if not isinstance(capture_id, str) or not capture_id:
            raise BridgeError('invalid_params', 'capture_id must be a non-empty string')
        self._refresh_still()
        with self.lock:
            job = self.current
            if job is None or job['id'] != capture_id:
                raise BridgeError('capture_not_found', 'Still capture job not found')
            if job['state'] in TERMINAL_STILL:
                source = None
                task = None
            else:
                source = job.get('source')
                task = job.get('task')
                if task is None or source is None:
                    raise BridgeError('unsupported', 'This capture cannot be cancelled')
        if source is not None:
            def cancel():
                try:
                    source.Cancel()
                except Exception as error:
                    raise BridgeError('capture_cancel_failed', _error_text(error))
            self.invoke(cancel)
            with self.lock:
                job = self.current
                if (job is not None and job['id'] == capture_id and
                        job['state'] not in TERMINAL_STILL):
                    job['state'] = 'cancelling'
        return self.status({})

    def start_recording(self, params):
        if not isinstance(params, dict) or set(params) != {'duration_seconds'}:
            raise BridgeError('invalid_params', 'duration_seconds is required')
        raw_seconds = params.get('duration_seconds')
        if (isinstance(raw_seconds, bool) or
                not isinstance(raw_seconds, (int, float)) or
                not math.isfinite(float(raw_seconds)) or
                not 1.0 <= float(raw_seconds) <= MAX_RECORDING_SECONDS):
            raise BridgeError('invalid_params', 'duration_seconds must be between 1 and 3600')
        seconds = float(raw_seconds)
        self._refresh_still()
        with self.lock:
            if self.starting:
                raise BridgeError('busy', 'Another capture start is already active')
            if self.current is not None and self.current['state'] in ACTIVE_STILL:
                raise BridgeError('busy', 'Wait for the still capture to finish before recording')
            if self.recording is not None and self.recording['state'] in ACTIVE_RECORDING:
                raise BridgeError('busy', 'A recording is already active')
            self.starting = True

        def prepare():
            camera = self.application.SelectedCamera
            if camera is None:
                raise BridgeError('camera_disconnected', 'No camera selected')
            if not _flag_or_default(camera, 'IsOpen', True):
                raise BridgeError('camera_disconnected', 'Selected camera is not open')
            capturing, ok = _flag_optional(camera, 'Capturing')
            if not ok:
                raise BridgeError('camera_state_unknown',
                                  'Cannot read SharpCap Capturing state')
            if capturing is True:
                raise BridgeError('busy', 'SharpCap is already capturing')
            single, _ = _flag_optional(camera, 'CapturingSingleFrame')
            if single is True:
                raise BridgeError('busy', 'A single-frame capture is active')
            can_capture, can_ok = _flag_optional(camera, 'CanCapture')
            if can_ok and can_capture is False:
                raise BridgeError('capability_unavailable',
                                  'SharpCap reports video capture is unavailable')
            for name in ('PrepareToCapture', 'RunCapture', 'StopCapture'):
                if not callable(getattr(camera, name, None)):
                    raise BridgeError('unsupported',
                                      'SharpCap recording API is unavailable (%s)' % name)
            info = _output_format_from_camera(camera)
            if info['kind'] != 'video':
                raise BridgeError(
                    'capture_format_unsupported',
                    'Select AVI or SER in SharpCap OutputFormat for recording')
            config = getattr(camera, 'CaptureConfig', None)
            if config is None:
                raise BridgeError('unsupported', 'SharpCap CaptureConfig is unavailable')
            try:
                limit_type = self.limit_type_resolver()
            except Exception as error:
                raise BridgeError('recording_config_failed', _error_text(error))
            if limit_type is None or not hasattr(limit_type, 'TimeLimited'):
                raise BridgeError('recording_config_failed',
                                  'SharpCap CaptureLimitType.TimeLimited is unavailable')
            try:
                config.CaptureLimitType = getattr(limit_type, 'TimeLimited')
                if hasattr(config, 'CaptureLimitTime'):
                    config.CaptureLimitTime = self.time_span_factory(seconds)
                    time_property = 'CaptureLimitTime'
                elif hasattr(config, 'CaptureLimitValue'):
                    config.CaptureLimitValue = seconds
                    time_property = 'CaptureLimitValue'
                else:
                    raise BridgeError('recording_config_failed',
                                      'SharpCap CaptureConfig has no time limit setting')
                readback_value = getattr(config, 'CaptureLimitType', None)
                readback = str(readback_value or '')
                try:
                    accepted = bool(readback_value == getattr(limit_type, 'TimeLimited'))
                except Exception:
                    accepted = None
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('recording_config_failed', _error_text(error))
            if accepted is False:
                raise BridgeError('recording_config_failed',
                                  'SharpCap did not accept TimeLimited capture config')
            before = _native_snapshot(camera, self.application)
            prepared = False
            try:
                camera.PrepareToCapture()
                prepared = True
                camera.RunCapture()
            except Exception as error:
                code = 'recording_start_failed' if prepared else 'recording_prepare_failed'
                cleanup = (('CancelCapture', 'StopCapture') if prepared
                           else ('StopCapture', 'CancelCapture'))
                for name in cleanup:
                    method = getattr(camera, name, None)
                    if callable(method):
                        try:
                            method()
                        except Exception:
                            pass
                        else:
                            break
                raise BridgeError(code, _error_text(error))
            after = _native_snapshot(camera, self.application)
            return {
                'camera': str(camera), 'camera_identity': _camera_identity(camera),
                'format': info['format'],
                'output_format': info['value'],
                'duration_seconds': seconds,
                'time_property': time_property, 'limit_type': readback,
                'capturing': after.get('capturing'),
                'initial_last_filename': before.get('last_filename'),
                'frame_count': after.get('captured_frame_count'),
            }

        try:
            try:
                details = self.invoke(prepare)
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('recording_start_failed', _error_text(error))
            now = self.clock()
            capturing = details.get('capturing')
            rec = {
                'id': str(uuid.uuid4()),
                'state': 'recording' if capturing is True else 'starting',
                'confirmed': capturing is True,
                'observed_capturing': capturing is True,
                'capturing': capturing,
                'external': False,
                'format': details['format'],
                'output_format': details['output_format'],
                'duration_seconds': seconds,
                'started': now, 'started_utc': _utc(),
                'deadline': now + seconds,
                'finished': None, 'finished_utc': None,
                'stop_requested': False, 'stop_confirmed': None,
                'error': None, 'last_filename': None,
                'initial_last_filename': details.get('initial_last_filename'),
                'frame_count': details.get('frame_count'),
                'overdue': False,
                'time_property': details.get('time_property'),
                'limit_type': details.get('limit_type'),
                'camera': details.get('camera'),
                'camera_identity': details.get('camera_identity'),
                'identity_changed': False,
            }
            with self.lock:
                self.recording = rec
                self._set_command_epoch_locked()
        finally:
            with self.lock:
                self.starting = False
        native, ticket = self._begin_native_read()
        with self.lock:
            if ticket >= self._accepted_epoch:
                self._apply_native_locked(native, ticket)
            else:
                native = self._last_native
            return self._public_locked(native)

    def stop_recording(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.recording.stop takes no parameters')
        native, ticket = self._begin_native_read()
        with self.lock:
            if ticket >= self._accepted_epoch:
                self._apply_native_locked(native, ticket)
            else:
                native = self._last_native
            rec = self.recording
            active = rec is not None and rec['state'] in ACTIVE_RECORDING
            native_cap = native.get('capturing')
            if native_cap is False and not active:
                return self._public_locked(native)
            expected_identity = (rec.get('camera_identity') if rec is not None
                                 else native.get('_camera_identity'))
            rec_id = rec['id'] if rec is not None else None

        def stop_native():
            camera = self.application.SelectedCamera
            if camera is None:
                raise BridgeError('camera_disconnected', 'No camera selected')
            current_identity = _camera_identity(camera)
            if (expected_identity is not None and
                    not _same_camera_identity(current_identity, expected_identity)):
                raise BridgeError(
                    'camera_changed',
                    'Selected camera changed; stop the recording on the original camera in SharpCap')
            if not _flag_or_default(camera, 'IsOpen', True):
                raise BridgeError('camera_disconnected', 'Selected camera is not open')
            method = getattr(camera, 'StopCapture', None)
            if not callable(method):
                raise BridgeError('unsupported', 'SharpCap StopCapture is unavailable')
            try:
                method()
            except Exception as error:
                raise BridgeError('recording_stop_failed', _error_text(error))
            return _native_snapshot(camera, self.application)

        try:
            native = self.invoke(stop_native)
        except BridgeError:
            raise
        except Exception as error:
            raise BridgeError('recording_stop_failed', _error_text(error))
        with self.lock:
            ticket = self._set_command_epoch_locked()
            rec = self.recording
            if rec is None:
                rec = self._external_recording(native, self.clock(), state='stopping')
                rec['confirmed'] = False
                self.recording = rec
            if rec_id is not None and rec['id'] != rec_id:
                rec = self.recording
            if rec['state'] not in TERMINAL_RECORDING:
                rec['state'] = 'stopping'
                rec['stop_requested'] = True
                if native.get('capturing') is not False:
                    rec['stop_confirmed'] = False
            self._apply_native_locked(native, ticket)
            target_id = rec['id']
        deadline = self.clock() + 3.0
        last_native = native
        while self.clock() < deadline:
            with self.lock:
                rec = self.recording
                if (rec is None or rec['id'] != target_id or
                        rec['state'] not in ACTIVE_RECORDING):
                    break
            time.sleep(0.15)
            try:
                last_native, poll_ticket = self._begin_native_read()
            except Exception:
                break
            with self.lock:
                if poll_ticket >= self._accepted_epoch:
                    self._apply_native_locked(last_native, poll_ticket)
                else:
                    last_native = self._last_native
        try:
            final_native, final_ticket = self._begin_native_read()
        except Exception:
            final_native, final_ticket = None, None
        with self.lock:
            if final_native is not None and final_ticket >= self._accepted_epoch:
                self._apply_native_locked(final_native, final_ticket)
                last_native = final_native
            else:
                last_native = self._last_native
            return self._public_locked(last_native)

    def status(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.capture.status takes no parameters')
        self._refresh_still()
        for _ in range(2):
            native, ticket = self._begin_native_read()
            with self.lock:
                if ticket >= self._accepted_epoch:
                    self._apply_native_locked(native, ticket)
                    return self._public_locked(native)
        with self.lock:
            return self._public_locked(self._last_native)

    def _still_public_locked(self):
        job = self.current
        if job is None:
            return {'capture_id': None, 'state': 'idle', 'path': None,
                    'format': None, 'output_format': None, 'saved': False,
                    'file_size': None, 'error': None, 'elapsed_seconds': 0.0,
                    'started_utc': None, 'finished_utc': None,
                    'cancelling': False, 'cancelled': False}
        end = job.get('finished') or self.clock()
        return {
            'capture_id': job['id'], 'state': job['state'], 'path': job['path'],
            'format': job['format'], 'output_format': job['output_format'],
            'saved': bool(job.get('saved')), 'file_size': job.get('file_size'),
            'error': job.get('error'),
            'elapsed_seconds': round(max(0.0, end - job['started']), 3),
            'started_utc': job.get('started_utc'),
            'finished_utc': job.get('finished_utc'),
            'cancelling': job['state'] == 'cancelling',
            'cancelled': job['state'] == 'cancelled',
        }

    def _recording_public_locked(self, native):
        rec = self.recording
        native_cap = native.get('capturing')
        if rec is None:
            return {
                'capture_id': None, 'state': 'idle', 'active': False,
                'external': native_cap is True, 'confirmed': (native_cap is False
                                                              if native_cap is not None else None),
                'capturing': native_cap,
                'format': native.get('output_format_label'),
                'output_format': native.get('output_format'),
                'duration_seconds': None, 'elapsed_seconds': 0.0,
                'remaining_seconds': None, 'overdue': False,
                'last_filename': native.get('last_filename'),
                'frame_count': native.get('captured_frame_count'),
                'stop_requested': False,
                'stop_confirmed': True if native_cap is False else None,
                'error': None, 'started_utc': None, 'finished_utc': None,
                'camera_changed': False, 'start_unconfirmed': False,
            }
        now = self.clock()
        active = rec['state'] in ACTIVE_RECORDING
        end = rec.get('finished') or now
        elapsed = round(max(0.0, end - rec['started']), 3)
        remaining = None
        if active and rec.get('deadline') is not None:
            remaining = round(max(0.0, rec['deadline'] - now), 3)
        capturing = rec.get('capturing') if 'capturing' in rec else native.get('capturing')
        return {
            'capture_id': rec['id'], 'state': rec['state'], 'active': active,
            'external': bool(rec.get('external')),
            'confirmed': bool(rec.get('confirmed')),
            'capturing': capturing,
            'format': rec.get('format'), 'output_format': rec.get('output_format'),
            'duration_seconds': rec.get('duration_seconds'),
            'elapsed_seconds': elapsed,
            'remaining_seconds': remaining,
            'overdue': bool(rec.get('overdue')),
            'last_filename': rec.get('last_filename'),
            'frame_count': rec.get('frame_count'),
            'stop_requested': bool(rec.get('stop_requested')),
            'stop_confirmed': rec.get('stop_confirmed'),
            'error': rec.get('error'),
            'started_utc': rec.get('started_utc'),
            'finished_utc': rec.get('finished_utc'),
            'camera_changed': bool(rec.get('identity_changed')),
            'start_unconfirmed': rec['state'] == 'start_unconfirmed',
        }

    @staticmethod
    def _public_native(native):
        return dict((key, value) for key, value in (native or {}).items()
                    if not key.startswith('_'))

    def _public_locked(self, native):
        return {'still': self._still_public_locked(),
                'recording': self._recording_public_locked(native),
                'native': self._public_native(native)}

    def close(self):
        with self.lock:
            job = self.current
            source = (job.get('source')
                      if job is not None and job['state'] in ACTIVE_STILL else None)
            rec = self.recording
            active = rec is not None and rec['state'] in ACTIVE_RECORDING
            expected_identity = rec.get('camera_identity') if active else None
        if source is not None:
            try:
                self.invoke(lambda: source.Cancel())
            except Exception:
                pass
        if active:
            def stop_native():
                camera = self.application.SelectedCamera
                if camera is None:
                    return
                if (expected_identity is not None and
                        not _same_camera_identity(_camera_identity(camera),
                                                  expected_identity)):
                    return
                if not _flag_or_default(camera, 'IsOpen', True):
                    return
                for name in ('StopCapture', 'CancelCapture'):
                    method = getattr(camera, name, None)
                    if callable(method):
                        try:
                            method()
                            return
                        except Exception:
                            pass
            try:
                self.invoke(stop_native)
            except Exception:
                pass
