"""Solve-only task lifecycle. Native work is asynchronous; status never waits."""
import threading
import math
import time
import uuid

from bridge.core import BridgeError

TERMINAL = ('succeeded', 'failed', 'cancelled')


def native_start(solver):
    from System import Enum
    from System.Threading import CancellationTokenSource
    purpose_type = solver.GetType().GetMethod('SolveExAsync').GetParameters()[0].ParameterType
    purpose = Enum.Parse(purpose_type, 'Annotation')
    source = CancellationTokenSource()
    source.CancelAfter(60000)
    try:
        # Annotation purpose; no sync, no mount commands, no mapping updates.
        task = solver.SolveExAsync(purpose, source.Token, 180.0, None, False)
        return task, source
    except Exception:
        try:
            source.Cancel()
        finally:
            source.Dispose()
        raise


def native_identify_start(solver):
    """Start an annotation-purpose solve with MappingData populated.

    This is separate from solve.start: it never changes the existing Solve
    Only semantics and never issues mount commands.  The result is used only
    to let the caller request a read-only calibration capture afterwards.
    """
    from System import Enum
    from System.Threading import CancellationTokenSource
    purpose_type = solver.GetType().GetMethod('SolveExAsync').GetParameters()[0].ParameterType
    purpose = Enum.Parse(purpose_type, 'Annotation')
    source = CancellationTokenSource()
    source.CancelAfter(60000)
    try:
        task = solver.SolveExAsync(purpose, source.Token, 180.0, None, True)
        return task, source
    except Exception:
        try:
            source.Cancel()
        finally:
            source.Dispose()
        raise


def serialize_result(result):
    if result is None:
        return {'success': False, 'position': None, 'error_code': 'no_result',
                'error_message': 'SharpCap returned no solution; inspect its solve log and field-of-view settings'}
    def number(value):
        value = float(value)
        return value if math.isfinite(value) else None
    position = result.SolvedPosition
    fov = result.FieldSizeDegrees
    output = {'success': bool(result.Success), 'stars_found': int(result.StarsFound),
            'downscaled': bool(result.Downscaled), 'hi_res': bool(result.HiRes),
            'field_size_degrees': [number(fov.Width), number(fov.Height)],
            'orientation_raw': None if result.Orientation is None else number(result.Orientation),
            'error_message': None if result.ErrorMessage is None else str(result.ErrorMessage),
            'position': None if position is None else {
                'right_ascension_raw': number(position.RightAscension),
                'declination_raw': number(position.Declination), 'epoch': str(position.Epoch),
                'text': str(position), 'units_verified': False}}
    if output['success'] and (output['position'] is None or
            output['position']['right_ascension_raw'] is None or output['position']['declination_raw'] is None):
        output['success'] = False
        output['error_message'] = 'Solver returned missing or non-finite coordinates'
    return output


class SolveController(object):
    def __init__(self, application, invoke, snapshot, starter=None, trace=None,
                 require_test_camera=True, require_no_mount=True, extra_busy=None):
        self.application = application
        self.invoke = invoke
        self.snapshot = snapshot
        self.starter = starter or native_start
        self.lock = threading.RLock()
        self.current = None
        self.starting = False
        self.trace = trace or (lambda stage: None)
        self.require_test_camera = require_test_camera
        self.require_no_mount = require_no_mount
        self.extra_busy = extra_busy

    def has_active_snapshot(self):
        # Nonblocking check for manual script reload on the SharpCap UI thread.
        job = self.current
        return self.starting or (job is not None and not job['task'].IsCompleted)

    def _validate_params(self, params, allow_id=False):
        if set(params) - ({'job_id'} if allow_id else set()):
            raise BridgeError('invalid_params', 'Unsupported solve parameters')
        if allow_id and 'job_id' in params:
            if self.current is None or params['job_id'] != self.current['id']:
                raise BridgeError('job_not_found', 'Solve job not found')

    def _refresh(self):
        job = self.current
        if job is None or job['state'] in TERMINAL:
            return

        def read():
            task = job['task']
            if not task.IsCompleted:
                if getattr(job['source'], 'IsCancellationRequested', False):
                    job['state'] = 'cancelling'
                return None
            try:
                self.trace('task completed; reading terminal flags')
                if task.IsCanceled:
                    return 'cancelled', None, None
                if task.IsFaulted:
                    return 'failed', None, str(task.Exception.GetBaseException().Message)
                self.trace('reading Task.Result')
                native_result = task.Result
                # SharpCap can swallow TaskCanceledException while acquiring
                # the frame and complete normally with a null result.
                if native_result is None and getattr(job['source'], 'IsCancellationRequested', False):
                    return 'cancelled', None, None
                # Keep the public MappingData reference for an explicit
                # calibration step.  It is never serialized: the overlay uses
                # its public MapCoordinate method while the calibration is
                # valid, and refuses it after geometry/pointing changes.
                try:
                    mapping = getattr(native_result, 'MappingData', None)
                    job['mapping'] = mapping if mapping is not None and bool(mapping.HasMapping) else None
                except Exception:
                    job['mapping'] = None
                self.trace('serializing Task.Result')
                result = serialize_result(native_result)
                self.trace('serialized Task.Result')
                return ('succeeded' if result['success'] else 'failed'), result, result['error_message']
            except Exception as error:
                return 'failed', None, str(error)
            finally:
                self.trace('disposing cancellation source')
                job['source'].Dispose()
                self.trace('disposed cancellation source')
        completed = self.invoke(read)
        if completed is not None:
            job['state'], job['result'], job['error'] = completed
            job['finished'] = time.monotonic()
            job['finished_at_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            job['after'] = self.invoke(self.snapshot)

    def _public(self):
        if self.current is None:
            return {'state': 'idle'}
        job = self.current
        return {'job_id': job['id'], 'state': job['state'], 'purpose': 'Annotation',
                'sync_requested': False, 'mount_commands_issued': False,
                'mapping_available': job.get('mapping') is not None,
                'timeout_seconds': 60, 'elapsed_seconds': round((job.get('finished') or time.monotonic()) - job['started'], 3),
                'finished_at_utc': job.get('finished_at_utc'),
                'result': job.get('result'), 'error': job.get('error'),
                'before': job['before'], 'after': job.get('after')}

    def is_active(self):
        with self.lock:
            self._refresh()
            return self.current is not None and self.current['state'] not in TERMINAL

    def start(self, params):
        with self.lock:
            self._validate_params(params)
            self._refresh()
            if self.current is not None and self.current['state'] not in TERMINAL:
                raise BridgeError('busy', 'A solve is already active')

            def begin():
                camera = self.application.SelectedCamera
                if camera is None:
                    raise BridgeError('no_camera', 'No camera selected')
                if self.require_test_camera and not camera.IsTestCamera:
                    raise BridgeError('trial_restricted', 'Solve trial requires Test Camera')
                if bool(getattr(camera, 'Capturing', False)) or bool(
                        getattr(camera, 'CapturingSingleFrame', False)):
                    raise BridgeError('busy', 'Camera is recording or capturing a frame')
                if self.extra_busy is not None and self.extra_busy():
                    raise BridgeError('busy', 'Wait for the active capture or recording to finish')
                if self.require_no_mount and self.application.Mounts.SelectedMount is not None:
                    raise BridgeError('trial_restricted', 'Disconnect the selected mount before a solve trial')
                solver = self.application.BlindSolver
                if not solver.IsAvailable:
                    raise BridgeError('solver_unavailable', 'SharpCap reports solve-only is unavailable')
                before = self.snapshot()
                task, source = self.starter(solver)
                return before, task, source
            self.starting = True
            try:
                before, task, source = self.invoke(begin)
                self.current = {'id': str(uuid.uuid4()), 'state': 'running', 'before': before,
                                'task': task, 'source': source, 'started': time.monotonic()}
            finally:
                self.starting = False
            self._refresh()
            return self._public()

    def status(self, params):
        with self.lock:
            self._validate_params(params, allow_id=True)
            self._refresh()
            return self._public()

    def cancel(self, params):
        with self.lock:
            self._validate_params(params, allow_id=True)
            if not params.get('job_id'):
                raise BridgeError('invalid_params', 'job_id is required to cancel')
            self._refresh()
            if self.current['state'] not in TERMINAL:
                self.invoke(self.current['source'].Cancel)
                self.current['state'] = 'cancelling'
                self._refresh()
            return self._public()

    def clear_terminal(self):
        """Drop the last finished job and its public MappingData reference.

        The mapping object is owned by SharpCap; this intentionally does not
        call Dispose.  Dropping the reference lets .NET decide when it can be
        collected after a calibration is no longer in use.
        """
        with self.lock:
            job = self.current
            if job is not None and job['state'] in TERMINAL:
                job['mapping'] = None
                self.current = None
