"""Solve Assist transaction controller (Phase 09).

A user-triggered, bounded exposure temporary change for plate solving:

    original exposure -> temporary preset -> wait for a confirmed NEW frame
    -> SharpCap identify/solve -> restore original exposure -> verify

The controller is pure Python and owns the whole transaction so an ESP32
disconnect/reboot cannot abandon exposure restoration.  SharpCap/.NET access
is isolated behind a small host interface (short dispatcher callbacks); no
host call is made while holding the controller lock.  No mount/device command
is ever issued.  Only Exposure is changed; Gain and all other controls are
left untouched.
"""
import copy
import math
import threading
import time
import uuid

from bridge.core import BridgeError
from bridge.solve_validity import binding_from_frame, solution_geometry_key

PRESETS_MS = (500, 1000, 2000, 3000, 5000)
DEFAULT_PRESET_MS = 2000

STATE_IDLE = 'IDLE'
STATE_VALIDATING = 'VALIDATING'
STATE_SAVING_SETTINGS = 'SAVING_SETTINGS'
STATE_APPLYING_EXPOSURE = 'APPLYING_EXPOSURE'
STATE_WAITING_FOR_NEW_FRAME = 'WAITING_FOR_NEW_FRAME'
STATE_SOLVING = 'SOLVING'
STATE_RESTORING = 'RESTORING'
STATE_VERIFYING_RESTORE = 'VERIFYING_RESTORE'
STATE_COMPLETED = 'COMPLETED'
STATE_CANCELLED = 'CANCELLED'
STATE_FAILED = 'FAILED'
STATE_RESTORE_UNCONFIRMED = 'RESTORE_UNCONFIRMED'
TERMINAL_STATES = (STATE_COMPLETED, STATE_CANCELLED, STATE_FAILED,
                   STATE_RESTORE_UNCONFIRMED)
ACTIVE_STATES = (STATE_VALIDATING, STATE_SAVING_SETTINGS,
                 STATE_APPLYING_EXPOSURE, STATE_WAITING_FOR_NEW_FRAME,
                 STATE_SOLVING, STATE_RESTORING, STATE_VERIFYING_RESTORE)

DEFAULT_FRAME_WAIT_BASE_S = 8.0
DEFAULT_FRAME_WAIT_PER_EXPOSURE_S = 3.0
MAX_FRAME_WAIT_S = 120.0
SOLVE_CANCEL_GRACE_S = 75.0
POLL_INTERVAL_S = 0.2


def exposure_tolerance_ms(value_ms, resolution_ms=None):
    """Readback tolerance: 1% or half a device step, never below 0.05 ms."""
    try:
        value = abs(float(value_ms))
    except (TypeError, ValueError):
        value = 0.0
    tol = max(0.05, value * 0.01)
    try:
        res = float(resolution_ms)
        if math.isfinite(res) and res > 0:
            tol = max(tol, res * 0.51)
    except (TypeError, ValueError):
        pass
    return tol


def exposure_matches(actual_ms, expected_ms, resolution_ms=None):
    if actual_ms is None or expected_ms is None:
        return False
    try:
        actual = float(actual_ms)
        expected = float(expected_ms)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(actual) and math.isfinite(expected)):
        return False
    return abs(actual - expected) <= exposure_tolerance_ms(expected, resolution_ms)


def frame_wait_timeout_s(original_ms, target_ms):
    """Bounded wait accounting for original/target exposure and in-flight frame.

    Never a single camera-independent short delay: a long original exposure
    can have a large frame already in flight when the temporary value is set.
    """
    try:
        orig = max(0.0, float(original_ms)) / 1000.0
    except (TypeError, ValueError):
        orig = 0.0
    try:
        target = max(0.0, float(target_ms)) / 1000.0
    except (TypeError, ValueError):
        target = 0.0
    total = (DEFAULT_FRAME_WAIT_BASE_S +
             DEFAULT_FRAME_WAIT_PER_EXPOSURE_S * max(orig, target))
    return max(DEFAULT_FRAME_WAIT_BASE_S, min(MAX_FRAME_WAIT_S, total))


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def _preset_value(value):
    numeric = _finite_number(value)
    if numeric is None:
        return None
    for preset in PRESETS_MS:
        if abs(numeric - preset) <= 0.5:
            return preset
    return None


def _error_fields(error):
    code = getattr(error, 'code', None) or 'solve_assist_error'
    message = getattr(error, 'message', None) or str(error)
    return code, message


def _iso_increases(new_ts, old_ts):
    if not isinstance(new_ts, str) or not isinstance(old_ts, str):
        return False
    if not new_ts or not old_ts or new_ts == old_ts:
        return False
    return new_ts > old_ts


def _camera_identity(context):
    identity = context.get('identity') if isinstance(context, dict) else None
    if not isinstance(identity, dict):
        return None
    return copy.deepcopy(identity)


def _same_identity(recorded, current):
    return isinstance(recorded, dict) and isinstance(current, dict) and recorded == current


def _camera_identity_matches(recorded_identity, context, recorded_ref, recorded_gen):
    """Return True when the context still belongs to the recorded camera.

    Object-reference identity is authoritative when both sides provide it;
    the serializable identity tuple and the connection generation are also
    compared when available.  Unknown context is never treated as a match.
    """
    if not isinstance(context, dict):
        return False
    current_identity = _camera_identity(context)
    if not _same_identity(recorded_identity, current_identity):
        return False
    current_ref = context.get('camera_ref')
    if recorded_ref is not None and current_ref is not None and current_ref is not recorded_ref:
        return False
    if recorded_ref is not None and current_ref is None:
        return False
    gen = context.get('device_generation')
    if recorded_gen is not None and gen is not None and gen != recorded_gen:
        return False
    if recorded_gen is not None and gen is None:
        return False
    return True


def exposure_readiness(context):
    """Return (ok, code, message, exposure_summary) without side effects."""
    if not isinstance(context, dict):
        return False, 'camera_unavailable', 'Camera state is unavailable', {}
    if context.get('camera_error'):
        return False, 'camera_unavailable', str(context.get('camera_error')), {}
    if not context.get('camera_present', True):
        return False, 'no_camera', 'No camera selected in SharpCap', {}
    if not context.get('connected', False):
        return False, 'camera_disconnected', 'Camera is not connected in SharpCap', {}
    exp = context.get('exposure')
    if not isinstance(exp, dict) or exp.get('error'):
        return False, 'exposure_unavailable', 'Exposure control is unavailable', {}
    summary = {
        'available': bool(exp.get('available')),
        'connected': bool(exp.get('connected')),
        'read_only': bool(exp.get('read_only')),
        'automatic': bool(exp.get('automatic')),
        'manual_available': bool(exp.get('manual_available', True)),
        'current_ms': _finite_number(exp.get('value')),
        'min_ms': _finite_number(exp.get('min')),
        'max_ms': _finite_number(exp.get('max')),
        'resolution_ms': _finite_number(exp.get('resolution')),
    }
    if not summary['available'] or not summary['connected']:
        return False, 'exposure_unavailable', 'Exposure control is unavailable or disconnected', summary
    if summary['read_only'] or not summary['manual_available']:
        return False, 'exposure_read_only', 'Manual exposure control is unavailable', summary
    if summary['automatic']:
        return False, 'auto_exposure_enabled', \
            'Automatic exposure is active; disable it in SharpCap first', summary
    if summary['current_ms'] is None:
        return False, 'exposure_unreadable', 'Current exposure could not be read', summary
    low, high = summary['min_ms'], summary['max_ms']
    if low is None or high is None or low > high:
        return False, 'exposure_range_unreadable', 'Exposure range could not be read', summary
    return True, None, None, summary


def supported_presets(exposure_summary):
    low = exposure_summary.get('min_ms') if isinstance(exposure_summary, dict) else None
    high = exposure_summary.get('max_ms') if isinstance(exposure_summary, dict) else None
    if low is None or high is None or low > high:
        return []
    return [int(ms) for ms in PRESETS_MS if low <= ms <= high]


def _frame_ok_for_new_exposure(frame, baseline, target_ms, tolerance_ms):
    if not isinstance(frame, dict) or not isinstance(baseline, dict):
        return False, 'new_frame_unavailable'
    if frame.get('camera') != baseline.get('camera'):
        return False, 'frame_camera_changed'
    for key in ('width', 'height', 'bit_depth', 'colour_space', 'binning'):
        if frame.get(key) != baseline.get(key):
            return False, 'frame_geometry_changed'
    exposure = _finite_number(frame.get('exposure_ms'))
    if exposure is None:
        return False, 'frame_exposure_unavailable'
    if abs(exposure - target_ms) > tolerance_ms:
        return False, 'frame_exposure_mismatch'
    if not _iso_increases(frame.get('frame_end_utc'), baseline.get('frame_end_utc')):
        return False, 'frame_not_newer'
    if frame.get('frame_id') == baseline.get('frame_id'):
        return False, 'frame_not_newer'
    return True, None


class SolveAssistController(object):
    """Own the full temporary-exposure solve transaction for one process."""

    def __init__(self, host, clock=time.monotonic, wall_clock=time.time,
                 auto_thread=True, poll_interval=POLL_INTERVAL_S,
                 frame_wait_fn=None, max_solve_wait_s=90.0):
        self.host = host
        # Network/I/O helpers may block: never hold a lock across host calls.
        self._io_lock = threading.Lock()
        self.clock = clock
        self.wall_clock = wall_clock
        self.auto_thread = bool(auto_thread)
        self.poll_interval = max(0.01, float(poll_interval or POLL_INTERVAL_S))
        self.frame_wait_fn = frame_wait_fn or frame_wait_timeout_s
        self.max_solve_wait_s = float(max_solve_wait_s)
        self._lock = threading.RLock()
        self._job = None
        self._thread = None
        self._stop = threading.Event()
        self._step_busy = False

    # ---- public API ------------------------------------------------------
    def active(self):
        with self._lock:
            return bool(self._job is not None and
                        self._job.get('state') not in TERMINAL_STATES)

    def current_job_id(self):
        with self._lock:
            return None if self._job is None else self._job.get('id')

    def start(self, params):
        if params is None:
            params = {}
        if not isinstance(params, dict) or set(params) != {'exposure_ms'}:
            raise BridgeError('invalid_params',
                              'solve.assist.start needs exposure_ms')
        preset = _preset_value(params.get('exposure_ms'))
        if preset is None:
            raise BridgeError('invalid_params',
                              'exposure_ms must be one of 500/1000/2000/3000/5000')
        with self._lock:
            if self._job is not None and self._job.get('state') not in TERMINAL_STATES:
                raise BridgeError('busy', 'Solve Assist is already active')
            job_id = str(uuid.uuid4())
            now = self.clock()
            job = {
                'id': job_id,
                'state': STATE_VALIDATING,
                'requested_exposure_ms': float(preset),
                'preset_ms': int(preset),
                'started': now,
                'started_at_utc': self._utc_now(),
                'transitioned': now,
                'transitioned_at_utc': self._utc_now(),
                'finished': None,
                'finished_at_utc': None,
                'original_exposure_ms': None,
                'applied_exposure_ms': None,
                'exposure_action': None,
                'exposure_applied': False,
                'exposure_write_attempted': False,
                'exposure_apply_confirmed': False,
                'identity': None,
                'camera_ref': None,
                'device_generation': None,
                'baseline_frame': None,
                'baseline_frame_id': None,
                'baseline_geometry_key': None,
                'new_frame': None,
                'new_geometry_key': None,
                'binding': None,
                'frame_deadline': None,
                'apply_utc': None,
                'cancel_requested': False,
                'cancel_sent': False,
                'solve_job_id': None,
                'solve_state': 'idle',
                'solve_success': False,
                'solve_result': None,
                'solve_error': None,
                'solve_started': None,
                'solution_id': None,
                'validity_state': None,
                'exposure_summary': {},
                'presets_ms': list(PRESETS_MS),
                'last_context_exposure': {},
                'external_change': False,
                'error_code': None,
                'error_message': None,
                'restore': {
                    'state': 'pending',
                    'restored': False,
                    'unconfirmed': False,
                    'method': None,
                    'error_code': None,
                    'error_message': None,
                    'readback_ms': None,
                    'modified_after_apply': False,
                    'write_attempted': False,
                    'confirmed': False,
                    'write_error_code': None,
                    'write_error_message': None,
                },
                'outcome': None,
                'message': '',
                'cancel_wait_started': None,
            }
            self._job = job
            self._stop.clear()
            if self.auto_thread:
                self._thread = threading.Thread(target=self._run,
                                                name='solve-assist', daemon=True)
                self._thread.start()
            return self._public_job_locked(job, {})
        # unreachable

    def status(self, params=None):
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise BridgeError('invalid_params', 'solve.assist.status takes an object')
        if params and set(params) != {'job_id'}:
            raise BridgeError('invalid_params', 'solve.assist.status accepts only job_id')
        requested_id = params.get('job_id')
        with self._lock:
            job = self._job
            if job is None:
                job_id = None
            else:
                job_id = job.get('id')
            if requested_id is not None:
                if not isinstance(requested_id, str) or not requested_id:
                    raise BridgeError('invalid_params', 'job_id must be a non-empty string')
                if job is None or requested_id != job_id:
                    raise BridgeError('job_not_found', 'Solve Assist job not found')
            if job is not None:
                return self._public_job_locked(job, {})
        return self._idle_status()

    def cancel(self, params=None):
        if params is None:
            params = {}
        if not isinstance(params, dict) or (params and set(params) != {'job_id'}):
            raise BridgeError('invalid_params', 'solve.assist.cancel accepts only job_id')
        job_id = params.get('job_id')
        cancel_target = None
        with self._lock:
            job = self._job
            if job_id is not None:
                if not isinstance(job_id, str) or not job_id:
                    raise BridgeError('invalid_params', 'job_id must be a non-empty string')
                if job is None or job.get('id') != job_id:
                    raise BridgeError('job_not_found', 'Solve Assist job not found')
            if job is None:
                return self._idle_status()
            if job.get('state') in TERMINAL_STATES:
                return self._public_job_locked(job, {})
            job['cancel_requested'] = True
            if job.get('state') == STATE_SOLVING:
                job['message'] = 'Waiting for solve...'
            if (job.get('state') == STATE_SOLVING and
                    not job.get('cancel_sent') and job.get('solve_job_id')):
                job['cancel_sent'] = True
                cancel_target = job.get('solve_job_id')
        if cancel_target:
            try:
                self.host.cancel_identify(cancel_target)
            except Exception:
                # Keep waiting for the real solve terminal state; never claim
                # cancellation just because the cancel request returned.
                pass
        with self._lock:
            return self._public_job_locked(self._job, self._status_extra())

    def close(self):
        """Stop background polling; best-effort restore if exposure is active.

        Nothing is persisted: a later SharpCap/PC start never rewrites a
        historical exposure automatically.
        """
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(0.5)
            except Exception:
                pass
        if not self._io_lock.acquire(False):
            # A worker is still inside a host call; it owns the transaction
            # and will restore (or report) when that call returns.
            return
        try:
            with self._lock:
                job = self._job
                state = None if job is None else job.get('state')
                if state in TERMINAL_STATES or not (
                        job.get('exposure_applied') or job.get('exposure_write_attempted')):
                    return
                snapshot = self._restore_snapshot_locked(job)
            restored, detail = self._best_effort_restore(snapshot)
            with self._lock:
                job = self._job
                if job is None or job.get('id') != snapshot['id'] or \
                        job.get('state') in TERMINAL_STATES:
                    return
                restore = job['restore']
                restore['close_restore'] = detail
                if restored:
                    restore['state'] = 'restored'
                    restore['restored'] = True
                    restore['confirmed'] = True
                    restore['unconfirmed'] = False
                    restore['method'] = 'close_restore'
                    restore['error_code'] = None
                    restore['error_message'] = None
                    self._set_state_locked(job, STATE_VERIFYING_RESTORE)
                else:
                    restore['state'] = 'restore_unconfirmed'
                    restore['restored'] = False
                    restore['confirmed'] = False
                    restore['unconfirmed'] = True
                    restore['error_code'] = 'close_restore_unconfirmed'
                    restore['error_message'] = 'Restore was not confirmed during close'
                    self._finalize_locked(
                        job, STATE_RESTORE_UNCONFIRMED,
                        error_code='close_restore_unconfirmed',
                        error_message='Restore was not confirmed during close',
                        outcome=self._unconfirmed_outcome(job))
        finally:
            self._io_lock.release()

    def _restore_snapshot_locked(self, job):
        return {
            'id': job.get('id'),
            'state': job.get('state'),
            'exposure_action': job.get('exposure_action'),
            'exposure_applied': bool(job.get('exposure_applied')),
            'exposure_write_attempted': bool(job.get('exposure_write_attempted')),
            'identity': copy.deepcopy(job.get('identity')),
            'camera_ref': job.get('camera_ref'),
            'device_generation': job.get('device_generation'),
            'original_exposure_ms': job.get('original_exposure_ms'),
            'applied_exposure_ms': job.get('applied_exposure_ms'),
            'preset_ms': job.get('preset_ms'),
        }

    def _best_effort_restore(self, job):
        """Restore once during a clean adapter close if it is still safe.

        Process crash/next-start recovery is intentionally absent: nothing is
        persisted, so a later launch never rewrites a historical exposure.
        Returns (confirmed, reason).  "Confirmed" requires a read-back equal
        to the original exposure on the same camera identity and generation.
        """
        if job.get('exposure_action') == 'use_current':
            return False, 'not_needed'
        if not (job.get('exposure_applied') or job.get('exposure_write_attempted')):
            return False, 'not_needed'
        original = job.get('original_exposure_ms')
        applied = job.get('applied_exposure_ms')
        target = job.get('preset_ms')
        if original is None:
            return False, 'missing_original'
        try:
            context = self.host.read_context()
        except Exception:
            return False, 'read_back_failed'
        if not isinstance(context, dict) or not context.get('connected', False):
            return False, 'camera_disconnected'
        if not _camera_identity_matches(job.get('identity'), context,
                                        job.get('camera_ref'),
                                        job.get('device_generation')):
            return False, 'camera_changed'
        ok, _code, _message, summary = exposure_readiness(context)
        if not ok:
            return False, _code or 'exposure_unavailable'
        current = summary.get('current_ms')
        resolution = summary.get('resolution_ms')
        if exposure_matches(current, original, resolution):
            return True, 'already_original'
        expected_temp = applied if applied is not None else target
        if expected_temp is None or not exposure_matches(current, expected_temp, resolution):
            return False, 'exposure_changed'   # respect an external change / unknown later value
        guard = self._write_guard(job, expected_temp, original)
        try:
            self.host.apply_exposure(float(original), guard=guard)
        except Exception as error:
            code, _message = _error_fields(error)
            if getattr(error, 'write_attempted', None) is False:
                return False, code or 'restore_write_refused'
            # The write may have reached SharpCap before read-back failed.
            try:
                context = self.host.read_context()
            except Exception:
                return False, 'restore_readback_failed'
            if not isinstance(context, dict) or not context.get('connected', False):
                return False, 'camera_disconnected'
            if not _camera_identity_matches(job.get('identity'), context,
                                            job.get('camera_ref'),
                                            job.get('device_generation')):
                return False, 'camera_changed'
            ok, _code, _message, summary = exposure_readiness(context)
            if not ok:
                return False, _code or 'restore_readback_failed'
            if exposure_matches(summary.get('current_ms'), original,
                                summary.get('resolution_ms')):
                return True, 'write_and_readback'
            return False, 'restore_readback_failed'
        try:
            context = self.host.read_context()
        except Exception:
            return False, 'restore_readback_failed'
        if not isinstance(context, dict) or not context.get('connected', False):
            return False, 'camera_disconnected'
        if not _camera_identity_matches(job.get('identity'), context,
                                        job.get('camera_ref'),
                                        job.get('device_generation')):
            return False, 'camera_changed'
        ok, _code, _message, summary = exposure_readiness(context)
        if not ok:
            return False, _code or 'restore_readback_failed'
        if exposure_matches(summary.get('current_ms'), original,
                            summary.get('resolution_ms')):
            return True, 'write_and_readback'
        return False, 'restore_readback_failed'

    @staticmethod
    def _write_guard(job, expected_current_ms, target_ms):
        return {
            'identity': copy.deepcopy(job.get('identity')),
            'camera_ref': job.get('camera_ref'),
            'device_generation': job.get('device_generation'),
            'expected_current_ms': expected_current_ms,
            'target_ms': float(target_ms) if target_ms is not None else None,
        }

    # ---- background/step engine -----------------------------------------
    def tick_once(self):
        """Advance one transaction step (used by the worker thread and tests)."""
        with self._lock:
            if self._job is None or self._job.get('state') in TERMINAL_STATES:
                return
            if self._step_busy:
                return
            self._step_busy = True
        # One in-flight host interaction at a time; host calls happen outside
        # self._lock so a blocking read cannot stall status/cancel/close.
        if not self._io_lock.acquire(False):
            with self._lock:
                self._step_busy = False
            return
        try:
            self._step()
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                if job is None or job.get('state') in TERMINAL_STATES:
                    return
                if job.get('state') in (STATE_VALIDATING, STATE_SAVING_SETTINGS,
                                        STATE_APPLYING_EXPOSURE):
                    # If a write may already have happened, never skip restore.
                    if job.get('exposure_applied') or job.get('exposure_write_attempted'):
                        job['error_code'] = code
                        job['error_message'] = message
                        self._set_state_locked(job, STATE_RESTORING)
                    else:
                        self._finalize_locked(job, STATE_FAILED,
                                              error_code=code,
                                              error_message=message,
                                              outcome='Solve Assist unavailable')
                elif job.get('state') in (STATE_WAITING_FOR_NEW_FRAME, STATE_SOLVING):
                    job['error_code'] = code
                    job['error_message'] = message
                    self._set_state_locked(job, STATE_RESTORING)
                elif job.get('state') in (STATE_RESTORING, STATE_VERIFYING_RESTORE):
                    job['restore']['state'] = 'unconfirmed'
                    job['restore']['error_code'] = code
                    job['restore']['error_message'] = message
                    job['restore']['unconfirmed'] = True
                    self._finalize_locked(job, STATE_RESTORE_UNCONFIRMED,
                                          error_code=code,
                                          error_message=message,
                                          outcome=self._unconfirmed_outcome(job))
        finally:
            self._io_lock.release()
            with self._lock:
                self._step_busy = False

    def _run(self):
        while not self._stop.is_set():
            self.tick_once()
            with self._lock:
                job = self._job
                terminal = job is None or job.get('state') in TERMINAL_STATES
            if terminal:
                return
            self._stop.wait(self.poll_interval)

    def _step(self):
        with self._lock:
            job = self._job
            if job is None or job.get('state') in TERMINAL_STATES:
                return
            state = job.get('state')
        if state == STATE_VALIDATING:
            self._step_validate()
        elif state == STATE_SAVING_SETTINGS:
            self._step_save_settings()
        elif state == STATE_APPLYING_EXPOSURE:
            self._step_apply_exposure()
        elif state == STATE_WAITING_FOR_NEW_FRAME:
            self._step_wait_frame()
        elif state == STATE_SOLVING:
            self._step_solve()
        elif state == STATE_RESTORING:
            self._step_restore()
        elif state == STATE_VERIFYING_RESTORE:
            self._step_verify_restore()

    # ---- steps -----------------------------------------------------------
    def _step_validate(self):
        context = self.host.read_context()
        ok, code, message, summary = exposure_readiness(context)
        with self._lock:
            job = self._job
            job['exposure_summary'] = copy.deepcopy(summary)
            job['last_context_exposure'] = copy.deepcopy(summary)
            presets = supported_presets(summary)
            if presets:
                job['presets_ms'] = presets
        if not ok:
            self._fail_early(code, message)
            return
        preset = job['preset_ms']
        if preset not in presets:
            self._fail_early('exposure_out_of_range',
                             'Selected exposure is outside the camera range')
            return
        current = summary.get('current_ms')
        if current is None:
            self._fail_early('exposure_unreadable', 'Current exposure could not be read')
            return
        conflict = self._conflict(context)
        if conflict is not None:
            self._fail_early(*conflict)
            return
        frame = context.get('frame')
        if not isinstance(frame, dict) or not frame.get('frame_end_utc'):
            self._fail_early('no_frame', 'No displayed frame with identity is available')
            return
        try:
            geometry_key = solution_geometry_key(frame)
        except Exception:
            self._fail_early('no_frame', 'Displayed frame identity is incomplete')
            return
        with self._lock:
            job = self._job
            job['camera_ref'] = context.get('camera_ref')
            job['identity'] = _camera_identity(context)
            job['device_generation'] = context.get('device_generation')
            job['baseline_frame'] = copy.deepcopy(frame)
            job['baseline_frame_id'] = frame.get('frame_id')
            job['baseline_geometry_key'] = geometry_key
            job['original_exposure_ms'] = float(current)
            job['exposure_summary'] = copy.deepcopy(summary)
            self._set_state_locked(job, STATE_SAVING_SETTINGS)

    def _step_save_settings(self):
        with self._lock:
            job = self._job
            original = float(job['original_exposure_ms'])
            target = float(job['preset_ms'])
        if job.get('cancel_requested'):
            # Nothing has been written yet.
            with self._lock:
                job['restore']['state'] = 'not_needed'
                job['exposure_action'] = 'cancelled_before_apply'
                self._finalize_locked(job, STATE_CANCELLED,
                                      outcome='Cancelled / Exposure restored')
            return
        if original >= target:
            # Never shorten an exposure that is already at/above the selected
            # assist time: run the solve on the current exposure unchanged.
            with self._lock:
                job['exposure_action'] = 'use_current'
                job['applied_exposure_ms'] = float(original)
                job['restore']['state'] = 'not_needed'
                job['restore']['restored'] = True
                job['restore']['method'] = 'current_exposure_kept'
                # The baseline frame is already at/above the assist time.
                try:
                    binding = binding_from_frame(job['baseline_frame'])
                except Exception as error:
                    code, message = _error_fields(error)
                    job['error_code'] = code
                    job['error_message'] = message
                    self._finalize_locked(job, STATE_FAILED,
                                          error_code=code, error_message=message,
                                          outcome='Solve Assist unavailable')
                    return
                job['binding'] = binding
                self._set_state_locked(job, STATE_SOLVING)
            self._start_solve()
            return
        with self._lock:
            job['exposure_action'] = 'temporary'
            self._set_state_locked(job, STATE_APPLYING_EXPOSURE)

    def _step_apply_exposure(self):
        with self._lock:
            job = self._job
            target = float(job['preset_ms'])
        if job.get('cancel_requested'):
            with self._lock:
                job['restore']['state'] = 'not_needed'
                self._finalize_locked(job, STATE_CANCELLED,
                                      outcome='Cancelled / Exposure restored')
            return
        with self._lock:
            job = self._job
            guard = self._write_guard(job, job.get('original_exposure_ms'),
                                      job.get('preset_ms'))
            # Record the attempt before calling the host: if the callback
            # writes and then readback fails, restoration must not be skipped.
            job['exposure_write_attempted'] = True
            job['exposure_apply_confirmed'] = False
        try:
            result = self.host.apply_exposure(target, guard=guard)
        except BridgeError as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                job['error_code'] = code
                job['error_message'] = message
                if isinstance(getattr(error, 'context', None), dict):
                    job['last_context_exposure'] = copy.deepcopy(error.context)
                if getattr(error, 'write_attempted', None) is False:
                    self._handle_apply_guard_rejection_locked(job, code, message)
                else:
                    self._set_state_locked(job, STATE_RESTORING)
            return
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                job['error_code'] = code
                job['error_message'] = message
                self._set_state_locked(job, STATE_RESTORING)
            return
        context = result if isinstance(result, dict) else {}
        exp = context.get('exposure') if isinstance(context.get('exposure'), dict) else {}
        value = exp.get('value') if 'value' in exp else exp.get('current_ms')
        summary = {
            'available': bool(exp.get('available')),
            'connected': bool(exp.get('connected')),
            'read_only': bool(exp.get('read_only')),
            'automatic': bool(exp.get('automatic')),
            'manual_available': bool(exp.get('manual_available', True)),
            'current_ms': _finite_number(value),
            'min_ms': _finite_number(exp.get('min')),
            'max_ms': _finite_number(exp.get('max')),
            'resolution_ms': _finite_number(exp.get('resolution')),
        }
        actual = summary.get('current_ms')
        resolution = summary.get('resolution_ms')
        with self._lock:
            job = self._job
            job['last_context_exposure'] = copy.deepcopy(summary)
            job['exposure_applied'] = True
            job['exposure_apply_confirmed'] = bool(
                not exp.get('automatic') and actual is not None and
                exposure_matches(actual, target, resolution))
            job['apply_utc'] = self._utc_now()
            if actual is not None:
                job['applied_exposure_ms'] = float(actual)
            if exp.get('automatic'):
                job['error_code'] = 'auto_exposure_enabled'
                job['error_message'] = 'Automatic exposure became active during apply'
                self._set_state_locked(job, STATE_RESTORING)
                return
            if actual is None or not exposure_matches(actual, target, resolution):
                job['error_code'] = 'exposure_readback_mismatch'
                job['error_message'] = \
                    'Temporary exposure readback did not match requested value'
                self._set_state_locked(job, STATE_RESTORING)
                return
            job['applied_exposure_ms'] = float(actual)
            job['frame_deadline'] = self.clock() + float(self.frame_wait_fn(
                job.get('original_exposure_ms'), target))
            self._set_state_locked(job, STATE_WAITING_FOR_NEW_FRAME)

    def _handle_apply_guard_rejection_locked(self, job, code, message):
        """The host guard proved no write occurred; close or surface it."""
        if code in ('camera_changed', 'camera_disconnected', 'no_camera'):
            state_name = 'camera_changed' if code == 'camera_changed' else 'camera_disconnected'
            self._mark_restore_unconfirmed(
                job, code, message, state_name=state_name)
            return
        if code == 'exposure_changed':
            job['external_change'] = True
            job['restore']['state'] = 'external_change_detected'
            job['restore']['restored'] = False
            job['restore']['unconfirmed'] = False
            job['restore']['confirmed'] = False
            job['restore']['error_code'] = code
            job['restore']['error_message'] = message
            job['error_code'] = 'external_change_detected'
            job['error_message'] = message
            self._finalize_locked(job, STATE_CANCELLED,
                                  outcome='External change detected')
            return
        if code == 'auto_exposure_enabled':
            job['restore']['state'] = 'auto_exposure'
            job['restore']['restored'] = False
            job['restore']['unconfirmed'] = False
            job['restore']['error_code'] = code
            job['restore']['error_message'] = message
            self._finalize_locked(job, STATE_CANCELLED,
                                  outcome='External change detected')
            return
        # Conflict/refusal before write: nothing changed, task ends failed.
        job['restore']['state'] = 'not_needed'
        job['restore']['restored'] = True
        job['restore']['unconfirmed'] = False
        job['restore']['confirmed'] = False
        self._finalize_locked(job, STATE_FAILED, error_code=code,
                              error_message=message,
                              outcome='Solve Assist unavailable')

    def _step_wait_frame(self):
        with self._lock:
            job = self._job
            state = job.get('state')
            cancelled = bool(job.get('cancel_requested'))
        if cancelled:
            with self._lock:
                self._set_state_locked(self._job, STATE_RESTORING)
            return
        context = self.host.read_context()
        ok, code, message, summary = exposure_readiness(context)
        with self._lock:
            job = self._job
            job['last_context_exposure'] = copy.deepcopy(summary)
        if not ok:
            with self._lock:
                job = self._job
                job['error_code'] = code
                job['error_message'] = message
                if code in ('camera_disconnected', 'no_camera'):
                    self._set_state_locked(job, STATE_RESTORING)
                else:
                    self._set_state_locked(job, STATE_RESTORING)
            return
        with self._lock:
            job = self._job
            recorded_identity = job.get('identity')
            recorded_ref = job.get('camera_ref')
            recorded_gen = job.get('device_generation')
        if not _camera_identity_matches(recorded_identity, context,
                                         recorded_ref, recorded_gen):
            with self._lock:
                job = self._job
                job['error_code'] = 'camera_changed'
                job['error_message'] = 'Camera identity changed during Solve Assist'
                self._set_state_locked(job, STATE_RESTORING)
            return
        current = summary.get('current_ms')
        target = float(job['preset_ms'])
        resolution = summary.get('resolution_ms')
        with self._lock:
            applied = job.get('applied_exposure_ms')
        if not exposure_matches(current, applied if applied is not None else target,
                                resolution):
            if exposure_matches(current, job.get('original_exposure_ms'), resolution):
                with self._lock:
                    job['restore']['state'] = 'restored'
                    job['restore']['restored'] = True
                    job['restore']['method'] = 'already_original'
                    job['restore']['readback_ms'] = float(current)
                if job.get('cancel_requested'):
                    with self._lock:
                        self._finalize_locked(job, STATE_CANCELLED,
                                              outcome='Cancelled / Exposure restored')
                else:
                    with self._lock:
                        job['error_code'] = 'external_change_detected'
                        job['error_message'] = 'Exposure was changed externally'
                        self._finalize_locked(job, STATE_CANCELLED,
                                              outcome='External change detected')
                return
            with self._lock:
                job['external_change'] = True
                job['error_code'] = 'external_change_detected'
                job['error_message'] = 'Exposure was changed externally'
                self._set_state_locked(job, STATE_RESTORING)
            return
        frame = context.get('frame')
        baseline = job.get('baseline_frame') or {}
        tolerance = exposure_tolerance_ms(applied if applied is not None else target, resolution)
        ok_frame, why = _frame_ok_for_new_exposure(frame, baseline, target, tolerance)
        if ok_frame:
            try:
                geometry_key = solution_geometry_key(frame)
            except Exception:
                geometry_key = None
            with self._lock:
                job = self._job
                job['new_frame'] = copy.deepcopy(frame)
                job['new_geometry_key'] = geometry_key
                try:
                    binding = binding_from_frame(frame)
                except Exception as error:
                    code, message = _error_fields(error)
                    job['error_code'] = code
                    job['error_message'] = message
                    self._set_state_locked(job, STATE_RESTORING)
                    return
                job['binding'] = binding
                self._set_state_locked(job, STATE_SOLVING)
            self._start_solve()
            return
        with self._lock:
            job = self._job
            deadline = job.get('frame_deadline')
            expired = deadline is not None and self.clock() >= deadline
            if expired:
                job['error_code'] = 'new_frame_timeout'
                job['error_message'] = 'Timed out waiting for a confirmed new-exposure frame'
                job['error_message'] = job['error_message'] + (' (%s)' % (why or 'unconfirmed')
                                                                if why else '')
                self._set_state_locked(job, STATE_RESTORING)

    def _start_solve(self):
        with self._lock:
            job = self._job
            binding = copy.deepcopy(job.get('binding'))
            if job.get('cancel_requested'):
                self._set_state_locked(job, STATE_RESTORING)
                return
        try:
            started = self.host.start_identify(binding)
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                job['error_code'] = code
                job['error_message'] = message
                job['solve_state'] = 'failed'
                self._set_state_locked(job, STATE_RESTORING)
            return
        with self._lock:
            job = self._job
            job['solve_started'] = self.clock()
            job['solve_state'] = 'running'
            job['solve_job_id'] = (started.get('job_id') if isinstance(started, dict)
                                   else None)
            if job.get('cancel_requested'):
                job['cancel_sent'] = True
                cancel_id = job.get('solve_job_id')
            else:
                cancel_id = None
        if cancel_id:
            try:
                self.host.cancel_identify(cancel_id)
            except Exception:
                pass

    def _step_solve(self):
        with self._lock:
            job = self._job
            requested_id = job.get('solve_job_id')
            cancel_requested = bool(job.get('cancel_requested'))
            cancel_sent = bool(job.get('cancel_sent'))
            started = job.get('solve_started')
            state = job.get('state')
        if cancel_requested and not cancel_sent and requested_id:
            self._cancel_solve_now(requested_id)
        # While waiting for a real solve terminal, also verify the camera
        # identity/generation is still the one the temporary exposure was
        # written to.  Unknown context keeps waiting for the solve terminal.
        identity_changed = False
        try:
            context = self.host.read_context()
        except Exception:
            context = None
        if isinstance(context, dict):
            with self._lock:
                recorded_identity = self._job.get('identity')
                recorded_ref = self._job.get('camera_ref')
                recorded_gen = self._job.get('device_generation')
            if not context.get('connected', False) or not _camera_identity_matches(
                    recorded_identity, context, recorded_ref, recorded_gen):
                identity_changed = True
        status = self.host.identify_status()
        if not isinstance(status, dict):
            if identity_changed:
                with self._lock:
                    job = self._job
                    if job is not None and job.get('state') == STATE_SOLVING:
                        job['error_code'] = 'camera_changed'
                        job['error_message'] = 'Camera identity changed during Solve Assist'
                        self._set_state_locked(job, STATE_RESTORING)
            return
        solve_state = status.get('state') or 'idle'
        result = status.get('result')
        validity = status.get('validity')
        with self._lock:
            job = self._job
            if job.get('state') != STATE_SOLVING:
                return
            job['solve_state'] = solve_state
            if identity_changed and solve_state not in ('succeeded', 'failed', 'cancelled'):
                job['error_code'] = 'camera_changed'
                job['error_message'] = 'Camera identity changed during Solve Assist'
                self._set_state_locked(job, STATE_RESTORING)
                return
            if isinstance(result, dict):
                job['solve_result'] = copy.deepcopy(result)
                job['solve_success'] = bool(result.get('success'))
            if isinstance(validity, dict):
                job['solution_id'] = validity.get('solution_id')
                job['validity_state'] = validity.get('state')
            if solve_state in ('succeeded', 'failed', 'cancelled'):
                success = bool(job.get('solve_success'))
                if solve_state == 'failed' and success:
                    success = False
                job['solve_success'] = bool(success and solve_state == 'succeeded')
                job['solve_error'] = status.get('error')
                self._set_state_locked(job, STATE_RESTORING)
                return
            # If the solve is taking too long and wasn't cancel-requested,
            # request cancellation once but keep waiting for a real terminal.
            elapsed = self.clock() - (started if started is not None else self.clock())
            if (not cancel_requested and requested_id and
                    elapsed > self.max_solve_wait_s and not job.get('timeout_cancel_sent')):
                job['timeout_cancel_sent'] = True
                job['error_code'] = 'solve_timeout'
                job['error_message'] = 'Solve did not finish in time'
            need_cancel = (bool(job.get('timeout_cancel_sent')) and
                           not job.get('cancel_sent') and requested_id)
            if need_cancel:
                job['cancel_sent'] = True
        if need_cancel:
            try:
                self.host.cancel_identify(requested_id)
            except Exception:
                pass

    def _cancel_solve_now(self, job_id):
        with self._lock:
            job = self._job
            if job is not None:
                job['cancel_sent'] = True
        try:
            self.host.cancel_identify(job_id)
        except Exception:
            pass

    def _step_restore(self):
        with self._lock:
            job = self._job
            applied = bool(job.get('exposure_applied'))
            attempted = bool(job.get('exposure_write_attempted'))
            action = job.get('exposure_action')
            restore = job['restore']
        if action == 'use_current' or not (applied or attempted):
            with self._lock:
                job = self._job
                job['restore']['restored'] = True
                job['restore']['state'] = 'not_needed'
                job['restore']['unconfirmed'] = False
                job['restore']['confirmed'] = False
                self._finalize_after_restore(job)
            return
        with self._lock:
            original = float(job['original_exposure_ms'])
            applied_actual = job.get('applied_exposure_ms')
            recorded_identity = job.get('identity')
            recorded_ref = job.get('camera_ref')
            recorded_gen = job.get('device_generation')
        try:
            context = self.host.read_context()
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                job['restore']['readback_ms'] = None
                hint = ('Original exposure was %s ms; check Exposure in SharpCap'
                        % self._format_ms(original))
                self._mark_restore_unconfirmed(
                    self._job, code, '%s; %s' % (message, hint),
                    state_name='restore_readback_failed')
            return
        if not isinstance(context, dict) or context.get('camera_error'):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'camera_disconnected', 'Camera is disconnected; restore unconfirmed',
                    state_name='camera_disconnected')
            return
        if not context.get('camera_present', True) or not context.get('connected', False):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'camera_disconnected', 'Camera is disconnected; restore unconfirmed',
                    state_name='camera_disconnected')
            return
        if not _camera_identity_matches(recorded_identity, context,
                                         recorded_ref, recorded_gen):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'camera_changed',
                    'Camera changed; refusing to write original exposure to another camera',
                    state_name='camera_changed')
            return
        ok, code, message, summary = exposure_readiness(context)
        if not ok:
            with self._lock:
                job = self._job
                job['last_context_exposure'] = copy.deepcopy(summary)
                if code == 'auto_exposure_enabled':
                    job['restore']['state'] = 'auto_exposure'
                    job['restore']['error_code'] = code
                    job['restore']['error_message'] = message
                    self._finalize_locked(job, STATE_CANCELLED,
                                          outcome='External change detected')
                elif code in ('camera_disconnected', 'no_camera'):
                    self._mark_restore_unconfirmed(job, code, message,
                                                   state_name='camera_disconnected')
                else:
                    self._mark_restore_unconfirmed(job, code, message,
                                                   state_name='unavailable')
            return
        # Respect later operator actions (capture/stack/mount task) instead of
        # forcing a write; the native callback guard rechecks this atomically.
        if (context.get('capturing') or context.get('capturing_single_frame') or
                context.get('capture_busy')):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'capture_active',
                    'SharpCap capture/recording is active; exposure restore skipped',
                    state_name='capture_active')
            return
        if context.get('livestack_active'):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'livestack_active',
                    'Live Stacking is active; exposure restore skipped',
                    state_name='livestack_active')
            return
        if context.get('mount_active'):
            with self._lock:
                self._mark_restore_unconfirmed(
                    self._job, 'mount_active',
                    'A mount task or slew is active; exposure restore skipped',
                    state_name='mount_active')
            return
        current = summary.get('current_ms')
        resolution = summary.get('resolution_ms')
        with self._lock:
            job = self._job
            job['last_context_exposure'] = copy.deepcopy(summary)
        if exposure_matches(current, original, resolution):
            with self._lock:
                job = self._job
                job['restore']['state'] = 'restored'
                job['restore']['restored'] = True
                job['restore']['unconfirmed'] = False
                job['restore']['confirmed'] = True
                job['restore']['method'] = 'already_original'
                job['restore']['readback_ms'] = float(current)
                self._finalize_after_restore(job)
            return
        if applied_actual is not None and not exposure_matches(current, applied_actual, resolution):
            # Respect an external/user change; never overwrite it.
            with self._lock:
                job = self._job
                job['external_change'] = True
                job['restore']['state'] = 'external_change_detected'
                job['restore']['modified_after_apply'] = True
                job['restore']['readback_ms'] = float(current) if current is not None else None
                job['restore']['error_code'] = 'external_change_detected'
                job['restore']['error_message'] = 'Exposure changed outside Solve Assist'
                job['error_code'] = 'external_change_detected'
                job['error_message'] = 'Exposure changed outside Solve Assist'
                self._finalize_locked(job, STATE_CANCELLED,
                                      outcome='External change detected')
            return
        temp_expected = applied_actual if applied_actual is not None else job.get('preset_ms')
        if temp_expected is None or not exposure_matches(current, temp_expected, resolution):
            # The temporary write result was unknown and the current value
            # matches neither the original nor the requested temporary value.
            # Never overwrite a possible later manual adjustment.
            with self._lock:
                job = self._job
                job['restore']['readback_ms'] = float(current) if current is not None else None
                message = (
                    'Exposure restore unconfirmed: current %s ms is neither the '
                    'original %s ms nor the requested temporary %s ms; '
                    'check Exposure in SharpCap' % (
                        self._format_ms(current), self._format_ms(original),
                        self._format_ms(temp_expected)))
                self._mark_restore_unconfirmed(
                    job, 'write_result_unknown', message,
                    state_name='write_result_unknown')
            return
        with self._lock:
            job = self._job
            job['restore']['write_attempted'] = True
            job['restore']['confirmed'] = False
            guard = self._write_guard(job, temp_expected, original)
        try:
            self.host.apply_exposure(original, guard=guard)
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                job = self._job
                job['restore']['write_error_code'] = code
                job['restore']['write_error_message'] = message
                if getattr(error, 'write_attempted', None) is False:
                    if code == 'exposure_changed':
                        job['external_change'] = True
                        job['restore']['state'] = 'external_change_detected'
                        job['restore']['restored'] = False
                        job['restore']['unconfirmed'] = False
                        job['restore']['error_code'] = code
                        job['restore']['error_message'] = message
                        job['error_code'] = 'external_change_detected'
                        job['error_message'] = message
                        self._finalize_locked(job, STATE_CANCELLED,
                                              outcome='External change detected')
                        return
                    if code in ('camera_changed', 'camera_disconnected', 'no_camera'):
                        state_name = ('camera_changed' if code == 'camera_changed'
                                      else 'camera_disconnected')
                        self._mark_restore_unconfirmed(
                            job, code, message, state_name=state_name)
                        return
                    if code == 'auto_exposure_enabled':
                        job['restore']['state'] = 'auto_exposure'
                        job['restore']['restored'] = False
                        job['restore']['unconfirmed'] = False
                        job['restore']['error_code'] = code
                        job['restore']['error_message'] = message
                        self._finalize_locked(job, STATE_CANCELLED,
                                              outcome='External change detected')
                        return
                    if code in ('capture_active', 'livestack_active',
                                'mount_active', 'busy', 'exposure_read_only',
                                'exposure_unavailable', 'exposure_unreadable'):
                        self._mark_restore_unconfirmed(
                            job, code, message, state_name=code)
                        return
                    self._mark_restore_unconfirmed(
                        job, code, message, state_name='restore_write_failed')
                    return
                # The write may have reached the control before readback
                # failed; verify the actual value before reporting a result.
                self._set_state_locked(job, STATE_VERIFYING_RESTORE)
            return
        with self._lock:
            job = self._job
            job['restore']['write_error_code'] = None
            job['restore']['write_error_message'] = None
            self._set_state_locked(job, STATE_VERIFYING_RESTORE)

    def _step_verify_restore(self):
        with self._lock:
            job = self._job
            original = float(job['original_exposure_ms'])
        try:
            context = self.host.read_context()
        except Exception as error:
            code, message = _error_fields(error)
            with self._lock:
                hint = ('Original exposure was %s ms; check Exposure in SharpCap'
                        % self._format_ms(original))
                self._mark_restore_unconfirmed(
                    self._job, code, '%s; %s' % (message, hint),
                    state_name='restore_readback_failed')
            return
        ok, code, message, summary = exposure_readiness(context)
        with self._lock:
            job = self._job
            job['last_context_exposure'] = copy.deepcopy(summary)
            if not ok:
                if code == 'auto_exposure_enabled':
                    job['restore']['state'] = 'auto_exposure'
                    job['restore']['restored'] = False
                    job['restore']['unconfirmed'] = False
                    job['restore']['error_code'] = code
                    job['restore']['error_message'] = message
                    self._finalize_locked(job, STATE_CANCELLED,
                                          outcome='External change detected')
                else:
                    hint = ('Original exposure was %s ms; check Exposure in SharpCap'
                            % self._format_ms(original))
                    self._mark_restore_unconfirmed(
                        job, code, '%s; %s' % (message, hint),
                        state_name='restore_readback_failed')
                return
            current = summary.get('current_ms')
            if not _camera_identity_matches(job.get('identity'), context,
                                             job.get('camera_ref'),
                                             job.get('device_generation')):
                self._mark_restore_unconfirmed(
                    job, 'camera_changed',
                    'Camera changed while verifying exposure restore',
                    state_name='camera_changed')
                return
            if not exposure_matches(current, original, summary.get('resolution_ms')):
                restore = job['restore']
                restore['restored'] = False
                restore['unconfirmed'] = True
                restore['confirmed'] = False
                restore['readback_ms'] = float(current) if current is not None else None
                if restore.get('write_error_code') is not None:
                    err_code = restore.get('write_error_code')
                    err_msg = restore.get('write_error_message') or 'Restore write failed'
                    state_name = 'restore_write_failed'
                else:
                    err_code = 'restore_readback_failed'
                    err_msg = 'Restored exposure readback did not match original'
                    state_name = 'restore_readback_failed'
                message = (
                    '%s (original %s ms, current %s ms); check Exposure in SharpCap'
                    % (err_msg, self._format_ms(original), self._format_ms(current)))
                restore['state'] = state_name
                restore['error_code'] = err_code
                restore['error_message'] = message
                job['error_code'] = err_code
                job['error_message'] = message
                self._finalize_locked(job, STATE_RESTORE_UNCONFIRMED,
                                      error_code=err_code,
                                      error_message=message,
                                      outcome=self._unconfirmed_outcome(job))
                return
            job['restore']['state'] = 'restored'
            job['restore']['restored'] = True
            job['restore']['unconfirmed'] = False
            job['restore']['confirmed'] = True
            job['restore']['method'] = 'write_and_readback'
            job['restore']['readback_ms'] = float(current) if current is not None else None
            job['restore']['error_code'] = None
            job['restore']['error_message'] = None
            job['restore']['write_error_code'] = None
            job['restore']['write_error_message'] = None
            self._finalize_after_restore(job)

    # ---- terminal transitions -------------------------------------------
    def _fail_early(self, code, message):
        with self._lock:
            job = self._job
            if job is None or job.get('state') in TERMINAL_STATES:
                return
            job['error_code'] = code
            job['error_message'] = message
            job['restore']['state'] = 'not_needed'
            job['restore']['restored'] = True
            job['restore']['confirmed'] = False
            self._finalize_locked(job, STATE_FAILED, error_code=code,
                                  error_message=message, outcome='Solve Assist unavailable')

    def _finalize_after_restore(self, job):
        restore = job.get('restore') or {}
        if restore.get('state') == 'external_change_detected':
            self._finalize_locked(job, STATE_CANCELLED,
                                  outcome='External change detected')
            return
        if job.get('cancel_requested'):
            outcome = 'Cancelled / Exposure restored'
            self._finalize_locked(job, STATE_CANCELLED, outcome=outcome)
        elif job.get('solve_success'):
            if job.get('exposure_action') == 'use_current':
                outcome = 'Current exposure used / Solve succeeded'
            else:
                outcome = 'Solve succeeded / Exposure restored'
            self._finalize_locked(job, STATE_COMPLETED, outcome=outcome)
        else:
            outcome = 'Solve failed / Exposure restored'
            self._finalize_locked(job, STATE_FAILED, outcome=outcome)

    def _mark_restore_unconfirmed(self, job, code, message, state_name):
        job['restore']['state'] = state_name or 'unconfirmed'
        job['restore']['restored'] = False
        job['restore']['unconfirmed'] = True
        job['restore']['confirmed'] = False
        job['restore']['error_code'] = code
        job['restore']['error_message'] = message
        job['error_code'] = job.get('error_code') or code
        job['error_message'] = message
        outcome = self._unconfirmed_outcome(job)
        self._finalize_locked(job, STATE_RESTORE_UNCONFIRMED,
                              error_code=code, error_message=message,
                              outcome=outcome)

    def _unconfirmed_outcome(self, job):
        if job.get('cancel_requested'):
            return 'Cancelled / Restore unconfirmed'
        if job.get('solve_success'):
            return 'Solve succeeded / Restore unconfirmed'
        if job.get('error_code') == 'camera_disconnected' or \
                (job.get('restore') or {}).get('state') == 'camera_disconnected':
            return 'Camera disconnected'
        if job.get('error_code') == 'camera_changed' or \
                (job.get('restore') or {}).get('state') == 'camera_changed':
            return 'Camera changed / Restore unconfirmed'
        return 'Solve failed / Restore unconfirmed'

    def _set_state_locked(self, job, state):
        job['state'] = state
        job['transitioned'] = self.clock()
        job['transitioned_at_utc'] = self._utc_now()
        job['message'] = self._message_for_state(job, state)

    def _finalize_locked(self, job, state, error_code=None, error_message=None,
                         outcome=None):
        job['state'] = state
        job['transitioned'] = self.clock()
        job['transitioned_at_utc'] = self._utc_now()
        job['finished'] = self.clock()
        job['finished_at_utc'] = self._utc_now()
        if error_code is not None:
            job['error_code'] = error_code
        if error_message is not None:
            job['error_message'] = error_message
        if outcome is not None:
            job['outcome'] = outcome
        job['message'] = outcome or self._message_for_state(job, state)
        # Keep host validity mirrorable by the adapter wrapper; no persistence.
        if job.get('state') == STATE_COMPLETED:
            job['last_success_exposure_ms'] = job.get('preset_ms')

    def _conflict(self, context):
        if context.get('capturing') or context.get('capturing_single_frame'):
            return 'capture_active', 'A SharpCap capture or recording is active'
        if context.get('capture_busy'):
            return 'capture_active', 'A TouchUI capture or recording is active'
        if context.get('livestack_active'):
            return 'livestack_active', 'Live Stacking is active; stop it in SharpCap first'
        if context.get('identify_active') or context.get('solve_active'):
            return 'solve_active', 'A solve or identify task is active'
        if context.get('mount_active'):
            return 'mount_active', 'A mount task or jog is active'
        if context.get('other_conflict'):
            return 'busy', str(context['other_conflict'])
        return None

    def _message_for_state(self, job, state):
        if state == STATE_VALIDATING:
            return 'Checking camera...'
        if state == STATE_SAVING_SETTINGS:
            return 'Saving settings...'
        if state == STATE_APPLYING_EXPOSURE:
            return 'Setting assist exposure...'
        if state == STATE_WAITING_FOR_NEW_FRAME:
            return 'Waiting for new frame...'
        if state == STATE_SOLVING:
            if job.get('cancel_requested'):
                return 'Waiting for solve...'
            return 'Solving...'
        if state == STATE_RESTORING:
            return 'Restoring exposure...'
        if state == STATE_VERIFYING_RESTORE:
            return 'Verifying restore...'
        if state == STATE_RESTORE_UNCONFIRMED:
            return job.get('outcome') or 'Exposure unconfirmed'
        return job.get('outcome') or ''

    def _status_extra(self):
        return {}

    # ---- public snapshot / idle status ----------------------------------
    def _public_job_locked(self, job, extra):
        restore = copy.deepcopy(job.get('restore') or {})
        validity = None
        if isinstance(extra, dict):
            validity = extra.get('validity')
        public = {
            'job_id': job.get('id'),
            'state': job.get('state'),
            'active': job.get('state') not in TERMINAL_STATES,
            'terminal': job.get('state') in TERMINAL_STATES,
            'preset_ms': job.get('preset_ms'),
            'requested_exposure_ms': job.get('requested_exposure_ms'),
            'original_exposure_ms': job.get('original_exposure_ms'),
            'applied_exposure_ms': job.get('applied_exposure_ms'),
            'exposure_action': job.get('exposure_action'),
            'exposure_applied': bool(job.get('exposure_applied')),
            'exposure_write_attempted': bool(job.get('exposure_write_attempted')),
            'exposure_apply_confirmed': bool(job.get('exposure_apply_confirmed')),
            'camera_name': (job.get('identity') or {}).get('name')
            if isinstance(job.get('identity'), dict) else None,
            'identity_ok': True,
            'cancel_requested': bool(job.get('cancel_requested')),
            'cancelling': bool(job.get('cancel_requested') and
                               job.get('state') not in TERMINAL_STATES),
            'started_at_utc': job.get('started_at_utc'),
            'finished_at_utc': job.get('finished_at_utc'),
            'elapsed_seconds': round(max(0.0,
                (job.get('finished') if job.get('finished') is not None else self.clock()) -
                job.get('started')), 3),
            'error_code': job.get('error_code'),
            'error_message': job.get('error_message'),
            'outcome': job.get('outcome'),
            'message': job.get('message'),
            'solve': {
                'job_id': job.get('solve_job_id'),
                'state': job.get('solve_state'),
                'success': bool(job.get('solve_success')),
                'result': copy.deepcopy(job.get('solve_result')),
                'error': job.get('solve_error'),
                'solution_id': job.get('solution_id'),
                'validity': copy.deepcopy(job.get('validity_state')),
            },
            'solve_success': bool(job.get('solve_success')),
            'solve_state': job.get('solve_state'),
            'solve_result': copy.deepcopy(job.get('solve_result')),
            'solution_id': job.get('solution_id'),
            'validity_state': job.get('validity_state'),
            'restore': restore,
            'restore_state': restore.get('state'),
            'restored': bool(restore.get('restored')),
            'restore_unconfirmed': bool(restore.get('unconfirmed')),
            'presets_ms': list(job.get('presets_ms') or PRESETS_MS),
            'exposure': copy.deepcopy(job.get('last_context_exposure') or {}),
            'last_success_exposure_ms': job.get('last_success_exposure_ms'),
        }
        public['presets'] = self._preset_rows(public['presets_ms'],
                                              public['exposure'])
        if isinstance(extra, dict) and extra.get('validity') is not None:
            public['validity'] = copy.deepcopy(extra.get('validity'))
        return public

    def _preset_rows(self, presets, exposure):
        rows = []
        current = (exposure or {}).get('current_ms') if isinstance(exposure, dict) else None
        for ms in PRESETS_MS:
            rows.append({'ms': ms, 'available': ms in (presets or []),
                         'current_at_least': (current is not None and
                                              float(current) >= float(ms))})
        return rows

    def _idle_status(self):
        summary = {}
        frame = None
        presets = []
        ready = False
        code = None
        message = None
        conflict = None
        try:
            context = self.host.read_context()
            ok, code, message, summary = exposure_readiness(context)
            presets = supported_presets(summary)
            current = summary.get('current_ms')
            if ok:
                if current is None:
                    ready = False
                elif presets and current >= float(presets[0]):
                    ready = True
                elif presets:
                    # current below all presets is still valid; a preset can
                    # be selected as long as range supports it.
                    ready = True
                conflict = self._conflict(context)
                if conflict is not None:
                    ready = False
                    code, message = conflict[0], conflict[1]
        except Exception as error:
            code, message = _error_fields(error)
        return {
            'job_id': None,
            'state': STATE_IDLE,
            'active': False,
            'terminal': False,
            'ready': bool(ready and not conflict),
            'unavailable_reason': code if (code and not ready) else None,
            'message': message or '',
            'error_code': None,
            'error_message': None,
            'original_exposure_ms': summary.get('current_ms'),
            'current_exposure_ms': summary.get('current_ms'),
            'preset_ms': None,
            'presets_ms': presets,
            'presets': self._preset_rows(presets, summary),
            'exposure': summary,
            'presets_note': 'Gain unchanged',
            'restore': {'state': 'not_needed', 'restored': True,
                        'unconfirmed': False},
            'restore_state': 'not_needed',
            'restored': True,
            'restore_unconfirmed': False,
            'solve_success': False,
            'solve_state': 'idle',
            'solve': {'job_id': None, 'state': 'idle', 'success': False},
        }

    @staticmethod
    def _format_ms(value):
        number = _finite_number(value)
        if number is None:
            return 'unavailable'
        if abs(number - round(number)) < 0.0005:
            return '%.0f' % number
        return '%.3f' % number

    def _utc_now(self):
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.wall_clock()))
