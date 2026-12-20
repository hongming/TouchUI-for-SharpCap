"""Capability-gated control for an already-running SharpCap Live Stacking session.

SharpCap's public scripting interface exposes the active live stack through
``IApplication.LiveStacking`` (``ILiveStackTransform``) and
``IApplication.IsLiveStacking``.  It can be paused, resumed, reset, adjusted
(auto stretch / auto white balance) and saved, but the public API has no method
to start or stop Live Stacking itself.  This controller therefore never tries
to start, stop or otherwise synthesize UI clicks; it only reads and acts on a
session the operator has already started in SharpCap.

Every read is defensive and every write is capability-gated.  Pause/resume and
reset confirm from SharpCap readback; save reports ``confirmed`` only after
SharpCap reports a new saved file that exists on disk with non-zero size.
Auto-stretch and auto-white-balance are dispatched actions without a public
readback value, so they are reported as dispatched rather than confirmed.
No filename is accepted from callers: SharpCap's default naming/location is
used.

Pure CPython so the rules are unit-testable with fake Live Stacking objects.
"""
import math
import os
import threading

from bridge.core import BridgeError


ACTION_NAMES = ('pause', 'resume', 'reset', 'auto_stretch', 'auto_white_balance')
ACTION_METHODS = {
    'pause': 'Pause',
    'resume': 'Resume',
    'auto_stretch': 'DoAutoStretch',
    'auto_white_balance': 'DoAutoWhiteBalance',
}
ALLOWED_BIT_DEPTHS = (8, 16)


def _safe_get(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _read_attr(obj, name, errors, key):
    """Return (attribute_present, value); record dynamic read failures."""
    if obj is None:
        return False, None
    try:
        return True, getattr(obj, name)
    except AttributeError:
        return False, None
    except Exception as error:
        errors[key] = str(error)
        return True, None


def _as_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _convert_bool(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('true', '1', 'yes', 'on'):
            return True
        if text in ('false', '0', 'no', 'off'):
            return False
    return None


def _convert_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    number = _as_float(value)
    if number is None or number != math.floor(number):
        return None
    return int(number)


def _convert_count(value):
    number = _convert_int(value)
    if number is None or number < 0:
        return None
    return number


def _drift_offset(value):
    if value is None or isinstance(value, bool):
        return None
    x = _as_float(_safe_get(value, 'X', None))
    y = _as_float(_safe_get(value, 'Y', None))
    if x is not None or y is not None:
        return {'x': x, 'y': y}
    number = _as_float(value)
    if number is not None:
        return {'x': number, 'y': None}
    return None


def _read_property(obj, name, converter, errors, key):
    present, raw = _read_attr(obj, name, errors, key)
    if not present or key in errors or raw is None:
        return None
    converted = converter(raw)
    if converted is None:
        errors[key] = 'invalid or unsupported value'
    return converted


def _saved_files(transform, errors):
    getter = _safe_get(transform, 'GetSavedFiles', None)
    if not callable(getter):
        return None
    try:
        raw = getter()
    except Exception as error:
        errors['saved_files'] = str(error)
        return None
    if raw is None:
        return []
    paths = []
    try:
        iterator = iter(raw)
    except TypeError:
        text = str(raw).strip()
        return [text] if text else []
    try:
        for item in iterator:
            if item is None:
                continue
            text = str(item).strip()
            if text and text not in paths:
                paths.append(text)
    except Exception as error:
        errors['saved_files'] = str(error)
        return None
    return paths


def _find_action(transform, action):
    method_name = ACTION_METHODS[action]
    actions = _safe_get(transform, 'Actions', None)
    if actions is not None:
        method = _safe_get(actions, method_name, None)
        if callable(method):
            return method, 'Actions.' + method_name
    method = _safe_get(transform, method_name, None)
    if callable(method):
        return method, method_name
    return None, None


def _empty_status(supported, reason):
    return {
        'supported': bool(supported),
        'active': None,
        'transform_present': False,
        'paused': None,
        'stacked_frames': None,
        'total_frames': None,
        'last_saved_at_frames': None,
        'drift_offset': None,
        'align_active': None,
        'can_pause': False,
        'can_resume': False,
        'can_reset': False,
        'can_auto_stretch': False,
        'can_auto_white_balance': False,
        'can_save_stack': False,
        'can_save_viewed': False,
        'save_stack_method': None,
        'save_viewed_method': None,
        'reason': reason,
        'errors': {},
    }


class LiveStackController(object):
    def __init__(self, application, clock=None):
        self.application = application
        self._lock = threading.RLock()

    def _transform_from_application(self, errors):
        present, transform = _read_attr(self.application, 'LiveStacking', errors,
                                        'live_stacking')
        if not present:
            return None
        return transform

    def _status_locked(self):
        errors = {}
        has_is, is_live_raw = _read_attr(self.application, 'IsLiveStacking', errors,
                                         'is_live_stacking')
        has_ls, transform = _read_attr(self.application, 'LiveStacking', errors,
                                       'live_stacking')
        supported = bool(has_is or has_ls)
        if not supported:
            status = _empty_status(False, 'unsupported')
            status['errors'] = errors
            return status
        status = _empty_status(True, None)
        if has_is:
            active = _convert_bool(is_live_raw)
        else:
            active = bool(transform is not None)
        transform_present = transform is not None
        status['active'] = active
        status['transform_present'] = transform_present

        if transform is not None:
            paused = _read_property(transform, 'IsPaused', _convert_bool,
                                    errors, 'paused')
            stacked = _read_property(transform, 'StackedFrames', _convert_count,
                                     errors, 'stacked_frames')
            total = _read_property(transform, 'TotalFrames', _convert_count,
                                   errors, 'total_frames')
            last_saved = _read_property(transform, 'LastSavedAtFrames', _convert_count,
                                        errors, 'last_saved_at_frames')
            align = _read_property(transform, 'AlignActive', _convert_bool,
                                   errors, 'align_active')
            drift = _read_property(transform, 'DriftOffset', _drift_offset,
                                   errors, 'drift_offset')
            status['paused'] = paused
            status['stacked_frames'] = stacked
            status['total_frames'] = total
            status['last_saved_at_frames'] = last_saved
            status['align_active'] = align
            status['drift_offset'] = drift

            save_frame = _safe_get(transform, 'SaveFrame', None)
            save_stack_method = 'SaveFrame' if callable(save_frame) else None
            save_viewed_method = None
            if callable(_safe_get(transform, 'SaveFrameAsSeen', None)):
                save_viewed_method = 'SaveFrameAsSeen'
            elif callable(_safe_get(transform, 'SaveImageWithDisplayStretch', None)):
                save_viewed_method = 'SaveImageWithDisplayStretch'
            status['save_stack_method'] = save_stack_method
            status['save_viewed_method'] = save_viewed_method
            if stacked is None and 'stacked_frames' not in errors:
                errors['stacked_frames'] = 'unavailable'

        if active is False:
            reason = 'not_active'
        elif active is None:
            reason = 'state_unavailable'
        elif not transform_present:
            reason = 'transform_unavailable'
        else:
            reason = None
        status['reason'] = reason

        active_confirmed = reason is None and transform is not None
        if active_confirmed:
            paused = status['paused']
            pause_method, _ = _find_action(transform, 'pause')
            resume_method, _ = _find_action(transform, 'resume')
            reset_method = _safe_get(transform, 'Reset', None)
            stretch_method, _ = _find_action(transform, 'auto_stretch')
            balance_method, _ = _find_action(transform, 'auto_white_balance')
            status['can_pause'] = bool(paused is False and callable(pause_method))
            status['can_resume'] = bool(paused is True and callable(resume_method))
            status['can_reset'] = callable(reset_method)
            status['can_auto_stretch'] = callable(stretch_method)
            status['can_auto_white_balance'] = callable(balance_method)
            frames_ready = status['stacked_frames'] is not None and status['stacked_frames'] > 0
            status['can_save_stack'] = bool(
                frames_ready and status['save_stack_method'] is not None)
            status['can_save_viewed'] = bool(
                frames_ready and status['save_viewed_method'] is not None)
        status['errors'] = errors
        return status

    def status(self):
        with self._lock:
            return self._status_locked()

    def _require_active(self):
        status = self._status_locked()
        if not status['supported']:
            raise BridgeError('unsupported', 'SharpCap Live Stacking API is unavailable')
        if status['reason'] == 'transform_unavailable':
            raise BridgeError('livestack_unavailable',
                              'SharpCap Live Stacking transform is unavailable')
        if status['reason'] == 'state_unavailable':
            raise BridgeError('livestack_state_unavailable',
                              'SharpCap Live Stacking state is unavailable')
        if status['active'] is not True or status['reason'] == 'not_active':
            raise BridgeError('livestack_inactive',
                              'Start Live Stacking in SharpCap first; TouchUI cannot start it')
        errors = {}
        transform = self._transform_from_application(errors)
        if transform is None:
            raise BridgeError('livestack_unavailable',
                              'SharpCap Live Stacking transform is unavailable')
        return status, transform

    def action(self, action):
        if not isinstance(action, str) or action not in ACTION_NAMES:
            raise BridgeError('invalid_params', 'action must be a supported Live Stacking action')
        with self._lock:
            status, transform = self._require_active()
            if action in ('pause', 'resume'):
                want_paused = action == 'pause'
                method, method_name = _find_action(transform, action)
                if not callable(method):
                    raise BridgeError('unsupported',
                                      'Live Stacking %s is unavailable' % action)
                paused = status['paused']
                if paused is None:
                    raise BridgeError('unsupported',
                                      'Live Stacking pause state is unavailable')
                if paused is want_paused:
                    raise BridgeError('invalid_state',
                                      'Live stacking is already paused' if want_paused
                                      else 'Live stacking is not paused')
                try:
                    method()
                except BridgeError:
                    raise
                except Exception as error:
                    raise BridgeError('livestack_action_failed',
                                      'Could not %s live stacking: %s' % (action, error))
                after = self._status_locked()
                confirmed = after['paused'] is want_paused
                return {'action': action, 'method': method_name,
                        'dispatched': True, 'confirmed': confirmed,
                        'readback_paused': after['paused'],
                        'livestack': after}

            if action == 'reset':
                method = _safe_get(transform, 'Reset', None)
                if not callable(method):
                    raise BridgeError('unsupported', 'Live Stacking Reset is unavailable')
                before_frames = status['stacked_frames']
                try:
                    method()
                except BridgeError:
                    raise
                except Exception as error:
                    raise BridgeError('livestack_action_failed',
                                      'Could not reset live stacking: %s' % error)
                after = self._status_locked()
                frames_after = after['stacked_frames']
                confirmed = frames_after == 0
                return {'action': action, 'method': 'Reset',
                        'dispatched': True, 'confirmed': confirmed,
                        'frames_before': before_frames,
                        'readback_stacked_frames': frames_after,
                        'livestack': after}

            method, method_name = _find_action(transform, action)
            if not callable(method):
                raise BridgeError('unsupported',
                                  'Live Stacking %s is unavailable' % action)
            try:
                method()
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('livestack_action_failed',
                                  'Could not run live stacking %s: %s' % (action, error))
            after = self._status_locked()
            return {'action': action, 'method': method_name,
                    'dispatched': True, 'confirmed': None,
                    'readback_paused': after['paused'],
                    'livestack': after}

    def _validate_save_params(self, params):
        if not isinstance(params, dict):
            raise BridgeError('invalid_params', 'livestack.save needs a parameter object')
        keys = set(params)
        if keys - {'mode', 'bit_depth'}:
            raise BridgeError('invalid_params', 'livestack.save accepts only mode and bit_depth')
        mode = params.get('mode')
        if mode not in ('stack', 'viewed'):
            raise BridgeError('invalid_params', "mode must be 'stack' or 'viewed'")
        if mode == 'viewed':
            if 'bit_depth' in params:
                raise BridgeError('invalid_params',
                                  'bit_depth is only valid when saving the stack')
            return 'viewed', None
        bit_depth = params.get('bit_depth', 16)
        if (isinstance(bit_depth, bool) or not isinstance(bit_depth, int) or
                bit_depth not in ALLOWED_BIT_DEPTHS):
            raise BridgeError('invalid_params', 'bit_depth must be 8 or 16')
        return 'stack', bit_depth

    def save(self, params):
        mode, bit_depth = self._validate_save_params(params)
        with self._lock:
            status, transform = self._require_active()
            stacked = status['stacked_frames']
            if stacked is None:
                raise BridgeError('livestack_state_unavailable',
                                  'Stacked frame count is unavailable; save refused')
            if stacked <= 0:
                raise BridgeError('empty_stack',
                                  'No frames have been stacked yet; nothing was saved')
            if mode == 'stack':
                save_method = _safe_get(transform, 'SaveFrame', None)
                method_name = 'SaveFrame'
                if not callable(save_method):
                    raise BridgeError('unsupported',
                                      'Live Stacking SaveFrame is unavailable')
            else:
                save_method = _safe_get(transform, 'SaveFrameAsSeen', None)
                method_name = 'SaveFrameAsSeen'
                if not callable(save_method):
                    save_method = _safe_get(transform, 'SaveImageWithDisplayStretch', None)
                    method_name = 'SaveImageWithDisplayStretch'
                if not callable(save_method):
                    raise BridgeError('unsupported',
                                      'Live Stacking displayed-view save is unavailable')

            list_errors = {}
            before_files = _saved_files(transform, list_errors)
            before_last_saved = status['last_saved_at_frames']
            try:
                if mode == 'stack':
                    return_value = save_method(bit_depth, None)
                else:
                    return_value = save_method(None)
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('livestack_save_failed',
                                  'Could not save live stack: %s' % error)

            after_list_errors = {}
            after_files = _saved_files(transform, after_list_errors)
            new_files = []
            if before_files is not None and after_files is not None:
                before_set = set(before_files)
                for path in after_files:
                    if path not in before_set and path not in new_files:
                        new_files.append(path)
            returned_path = None
            if isinstance(return_value, str):
                text = return_value.strip()
                if text:
                    returned_path = text
            if not new_files and returned_path:
                if not before_files or returned_path not in before_files:
                    new_files.append(returned_path)
            after = self._status_locked()
            file_path = new_files[-1] if new_files else None
            file_exists = None
            file_size = None
            file_error = None
            if file_path:
                try:
                    file_exists = bool(os.path.isfile(file_path))
                    if file_exists:
                        file_size = int(os.path.getsize(file_path))
                except Exception as error:
                    file_error = str(error)
            confirmed = bool(file_path and file_exists is True and
                             file_size is not None and file_size > 0)
            if confirmed:
                reason = None
            elif file_path and file_exists is False:
                reason = 'file_not_found'
            elif file_path and file_error:
                reason = 'file_check_failed'
            elif file_path and file_size == 0:
                reason = 'file_empty'
            elif before_files is None and after_files is not None:
                reason = 'saved_files_before_unavailable'
            elif after_files is None:
                reason = 'saved_files_unavailable'
            else:
                reason = 'no_new_file'
            return {
                'mode': mode,
                'bit_depth': bit_depth,
                'method': method_name,
                'dispatched': True,
                'confirmed': confirmed,
                'reason': reason,
                'file': file_path,
                'new_files': new_files,
                'file_exists': file_exists,
                'file_size': file_size,
                'file_error': file_error,
                'frames_before': stacked,
                'frames_after': after['stacked_frames'],
                'last_saved_at_frames_before': before_last_saved,
                'last_saved_at_frames_after': after['last_saved_at_frames'],
                'livestack': after,
            }
