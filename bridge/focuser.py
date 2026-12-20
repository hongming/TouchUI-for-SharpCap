"""Capability-gated electric focuser readback and explicit movement.

SharpCap exposes the selected ASCOM focuser through
``SharpCap.Focusers.SelectedFocuser``.  Driver capabilities vary: a focuser may
be absent, disconnected, relative-only, missing a travel range, or lack a stop
command.  This module reads those capabilities defensively and only sends
``Move`` after proving the focuser is connected, idle, absolutely positioned,
has a readable range and exposes a callable ``Move``.  It never moves a focuser
automatically and never touches mount tracking or camera controls.

Movement is non-blocking on the SharpCap side, and SharpCap's ``IsMoving`` can
briefly report false during an internal overshoot/backlash leg.  The controller
tracks a short-lived pending target until readback confirms arrival (or a
bounded timeout expires and reports the move unconfirmed) so a second move is
not queued into the same motion.

Device identity is checked before and after every move/stop and on every
readback.  A different focuser (even one with the same display name), a
disconnect, or an unreadable motion flag can never confirm an earlier action.

Boundary (S11): SharpCap API calls are marshalled onto SharpCap's UI dispatcher
by the adapter.  If an ASCOM driver's ``Move`` blocks that thread, a later
``stop`` command cannot preempt it and waits until the driver returns.  The UI
surfaces a delayed-response warning and never claims a stop the readback has
not confirmed.  Pure CPython so the rules are unit-testable with fake focuser
objects.
"""
import math
import threading
import time

from bridge.core import BridgeError


PENDING_TIMEOUT_SECONDS = 30.0
STOP_METHOD_NAMES = ('Halt', 'Stop', 'StopMove', 'Abort')


def _safe_get(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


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
    if isinstance(value, bool):
        return value
    number = _as_float(value)
    if number in (0.0, 1.0):
        return bool(number)
    return None


def _convert_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    number = _as_float(value)
    if number is None:
        return None
    if number != math.floor(number):
        return None
    return int(number)


def _convert_float(value):
    return _as_float(value)


def _read_converted(focuser, ascom, names, converter, errors, key):
    for obj, prefix in ((focuser, ''), (ascom, 'ascom.')):
        if obj is None:
            continue
        for name in names:
            try:
                raw = getattr(obj, name, None)
            except Exception as error:
                errors[prefix + key] = str(error)
                continue
            if raw is None:
                continue
            converted = converter(raw)
            if converted is not None:
                return converted
            errors[prefix + key] = 'invalid or unsupported value'
    return None


def _find_stop(focuser, ascom):
    for name in STOP_METHOD_NAMES:
        method = _safe_get(focuser, name, None)
        if callable(method):
            return method, name
    if ascom is not None:
        for name in ('Halt', 'Stop', 'Abort'):
            method = _safe_get(ascom, name, None)
            if callable(method):
                return method, 'AscomFocuser.' + name
    return None, None


def _focuser_name(focuser):
    if focuser is None:
        return None
    for name in ('Name', 'DeviceName', 'Description'):
        value = _safe_get(focuser, name, None)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _identity(focuser):
    """Internal identity: retain the object reference so id() cannot be reused."""
    if focuser is None:
        return None
    return (focuser, _focuser_name(focuser))


def _same_identity(focuser, name, entry):
    return (entry is not None and focuser is not None and
            entry.get('focuser') is focuser and entry.get('name') == name)


def _pending_entry(focuser, name, target, started=None):
    entry = {'focuser': focuser, 'name': name, 'target': target}
    if started is not None:
        entry['started'] = started
    return entry


def _empty_status(reason):
    return {
        'available': False,
        'name': None,
        'connected': None,
        'position': None,
        'is_moving': None,
        'raw_is_moving': None,
        'move_pending': False,
        'target_position': None,
        'move_unconfirmed': False,
        'last_requested_position': None,
        'temperature_available': False,
        'temperature_c': None,
        'min_position': None,
        'max_step': None,
        'step_size_um': None,
        'absolute_supported': None,
        'can_move': False,
        'can_stop': False,
        'stop_method': None,
        'move_reason': reason,
        'reason': reason,
        'errors': {},
    }


class FocuserController(object):
    def __init__(self, application, clock=None):
        self.application = application
        self.clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._pending = None
        self._unconfirmed = None

    def _selected_focuser(self):
        collection = _safe_get(self.application, 'Focusers', None)
        if collection is None:
            return None
        return _safe_get(collection, 'SelectedFocuser', None)

    def _clear_pending(self):
        self._pending = None
        self._unconfirmed = None

    def _demote_pending_to_unconfirmed(self):
        pending = self._pending
        if pending is not None:
            self._unconfirmed = _pending_entry(
                pending['focuser'], pending['name'], pending['target'])
        self._pending = None

    def status(self):
        with self._lock:
            return self._status_locked()

    def _status_locked(self):
        now = self.clock()
        focuser = self._selected_focuser()
        if focuser is None:
            # Keep pending/unconfirmed state internally: a transient selection
            # loss must not erase an unresolved movement warning.
            return _empty_status('no_focuser')
        errors = {}
        name = _focuser_name(focuser)
        ascom = _safe_get(focuser, 'AscomFocuser', None)
        connected = _read_converted(focuser, ascom, ('Connected',),
                                    _convert_bool, errors, 'connected')
        position = _read_converted(focuser, ascom, ('Position',),
                                   _convert_int, errors, 'position')
        raw_moving = _read_converted(focuser, ascom, ('IsMoving',),
                                     _convert_bool, errors, 'is_moving')
        temperature = _read_converted(focuser, ascom, ('Temperature',),
                                      _convert_float, errors, 'temperature')
        max_step = _read_converted(focuser, ascom, ('MaxStep',),
                                   _convert_int, errors, 'max_step')
        step_size = _read_converted(focuser, ascom, ('StepSize',),
                                    _convert_float, errors, 'step_size')
        absolute = _read_converted(focuser, ascom, ('Absolute',),
                                   _convert_bool, errors, 'absolute')
        move_method = _safe_get(focuser, 'Move', None)
        move_callable = callable(move_method)
        stop_method, stop_name = _find_stop(focuser, ascom)

        # A different selected focuser (including a same-named replacement)
        # never inherits a pending target or confirms arrival from its state.
        if self._pending is not None and not _same_identity(focuser, name, self._pending):
            self._demote_pending_to_unconfirmed()
        if connected is False:
            # Losing the connection cannot confirm motion either way.  Preserve
            # any unresolved target as an explicit unconfirmed warning.
            self._demote_pending_to_unconfirmed()
        elif connected is True:
            if self._pending is not None and _same_identity(focuser, name, self._pending):
                target = self._pending['target']
                if position is not None and position == target and raw_moving is False:
                    self._pending = None
                    self._unconfirmed = None
                elif raw_moving is True:
                    self._unconfirmed = None
                elif (raw_moving is not True and
                      now - self._pending['started'] > PENDING_TIMEOUT_SECONDS):
                    self._unconfirmed = _pending_entry(focuser, name, target)
                    self._pending = None
            if (self._unconfirmed is not None and
                    _same_identity(focuser, name, self._unconfirmed)):
                target = self._unconfirmed['target']
                if position is not None and position == target and raw_moving is False:
                    self._unconfirmed = None
                elif raw_moving is True:
                    self._unconfirmed = None

        move_pending = self._pending is not None
        if raw_moving is True or move_pending:
            effective_moving = True
        elif raw_moving is False:
            effective_moving = False
        else:
            effective_moving = None

        if connected is False:
            move_reason = 'disconnected'
        elif connected is None:
            move_reason = 'connection_unknown'
        elif not move_callable:
            move_reason = 'move_unavailable'
        elif absolute is False:
            move_reason = 'relative_only'
        elif position is None:
            move_reason = 'position_unavailable'
        elif max_step is None or max_step < 0:
            move_reason = 'range_unavailable'
        elif raw_moving is None:
            move_reason = 'motion_state_unavailable'
        else:
            move_reason = None
        can_move = move_reason is None
        can_stop = bool(connected is True and stop_method is not None)
        requested = None
        if move_pending:
            requested = self._pending['target']
        elif self._unconfirmed is not None:
            requested = self._unconfirmed['target']
        return {
            'available': True,
            'name': name,
            'connected': connected,
            'position': position,
            'is_moving': effective_moving,
            'raw_is_moving': raw_moving,
            'move_pending': move_pending,
            'target_position': self._pending['target'] if move_pending else None,
            'move_unconfirmed': self._unconfirmed is not None,
            'last_requested_position': requested,
            'temperature_available': temperature is not None,
            'temperature_c': temperature,
            'min_position': 0 if max_step is not None and max_step >= 0 else None,
            'max_step': max_step,
            'step_size_um': step_size,
            'absolute_supported': absolute,
            'can_move': can_move,
            'can_stop': can_stop,
            'stop_method': stop_name,
            'move_reason': move_reason,
            'reason': None,
            'errors': errors,
        }

    def move(self, position):
        if isinstance(position, bool) or not isinstance(position, int):
            raise BridgeError('invalid_params', 'position must be an integer step value')
        with self._lock:
            status = self._status_locked()
            if not status['available']:
                raise BridgeError('no_focuser', 'No focuser selected in SharpCap')
            if status['connected'] is False:
                raise BridgeError('focuser_disconnected',
                                  'Focuser is not connected in SharpCap')
            if status['connected'] is not True:
                raise BridgeError('focuser_connection_unknown',
                                  'Focuser connection state is unavailable')
            if not status['can_move']:
                messages = {
                    'move_unavailable': 'Focuser does not expose a Move method',
                    'relative_only': 'Focuser does not support absolute positioning',
                    'position_unavailable': 'Focuser position is unavailable',
                    'range_unavailable': 'Focuser travel range is unavailable',
                    'motion_state_unavailable': 'Focuser motion state is unavailable',
                }
                raise BridgeError('unsupported', messages.get(
                    status['move_reason'], 'Focuser cannot be moved safely'))
            if status['is_moving'] is True:
                raise BridgeError('busy', 'Focuser is already moving')
            if position < 0 or position > status['max_step']:
                raise BridgeError('out_of_range',
                                  'Focuser position must be between 0 and %d' % status['max_step'])
            focuser = self._selected_focuser()
            if focuser is None:
                raise BridgeError('no_focuser', 'No focuser selected in SharpCap')
            before_position = status['position']
            name_before = status['name']
            self._unconfirmed = None
            if position == before_position:
                self._pending = None
                after = self._status_locked()
                return {'requested_position': position,
                        'before_position': before_position,
                        'readback_position': after['position'],
                        'arrived': True, 'accepted': True, 'changed': False,
                        'moving': after['is_moving'], 'focuser': after}
            move_method = _safe_get(focuser, 'Move', None)
            if not callable(move_method):
                raise BridgeError('unsupported', 'Focuser does not expose a Move method')
            try:
                move_method(position)
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('focuser_move_failed',
                                  'Could not move focuser: %s' % error)
            after_focuser = self._selected_focuser()
            if (after_focuser is None or after_focuser is not focuser or
                    _focuser_name(after_focuser) != name_before):
                self._pending = None
                self._unconfirmed = _pending_entry(focuser, name_before, position)
                raise BridgeError('focuser_changed',
                                  'Selected focuser changed during the move')
            after = self._status_locked()
            arrived = bool(
                after['connected'] is True and
                after['position'] == position and
                after['raw_is_moving'] is False)
            if after['connected'] is not True:
                self._pending = None
                self._unconfirmed = _pending_entry(focuser, name_before, position)
                after = self._status_locked()
            elif not arrived:
                self._pending = _pending_entry(
                    focuser, name_before, position, started=self.clock())
                self._unconfirmed = None
                after = self._status_locked()
            else:
                self._pending = None
                self._unconfirmed = None
                after = self._status_locked()
            return {'requested_position': position,
                    'before_position': before_position,
                    'readback_position': after['position'],
                    'arrived': arrived, 'accepted': True, 'changed': True,
                    'moving': after['is_moving'], 'focuser': after}

    def stop(self):
        with self._lock:
            focuser = self._selected_focuser()
            if focuser is None:
                raise BridgeError('no_focuser', 'No focuser selected in SharpCap')
            status = self._status_locked()
            if status['connected'] is False:
                raise BridgeError('focuser_disconnected',
                                  'Focuser is not connected in SharpCap')
            if status['connected'] is not True:
                raise BridgeError('focuser_connection_unknown',
                                  'Focuser connection state is unavailable')
            before_name = _focuser_name(focuser)
            ascom = _safe_get(focuser, 'AscomFocuser', None)
            stop_method, stop_name = _find_stop(focuser, ascom)
            if stop_method is None:
                raise BridgeError('unsupported',
                                  'Focuser driver does not expose a stop command')
            before_position = status['position']
            try:
                stop_method()
            except BridgeError:
                raise
            except Exception as error:
                raise BridgeError('focuser_stop_failed',
                                  'Could not stop focuser: %s' % error)
            after_focuser = self._selected_focuser()
            if (after_focuser is None or after_focuser is not focuser or
                    _focuser_name(after_focuser) != before_name):
                # The selection changed while the stop was being sent.  Do not
                # inspect the replacement device as evidence for the old one.
                self._demote_pending_to_unconfirmed()
                after = self._status_locked()
                return {'requested': 'stop',
                        'stop_method': stop_name,
                        'before_position': before_position,
                        'readback_position': after.get('position'),
                        'moving': after.get('is_moving'),
                        'confirmed': False,
                        'device_changed': True,
                        'focuser': after}
            after = self._status_locked()
            confirmed = bool(
                after['connected'] is True and
                after['name'] == before_name and
                after['raw_is_moving'] is False)
            if confirmed:
                self._clear_pending()
            else:
                # A same-device readback that is still moving or unreadable is
                # not stop confirmation.  Clear the old target but never claim
                # the device stopped.
                self._pending = None
            after = self._status_locked()
            return {'requested': 'stop',
                    'stop_method': stop_name,
                    'before_position': before_position,
                    'readback_position': after['position'],
                    'moving': after['is_moving'],
                    'confirmed': confirmed,
                    'device_changed': False,
                    'focuser': after}
