"""Phase 15E simulation-only explicit Solve & Sync protocol and intent authority.

The default Control Gateway, SharpCap adapter, relay and firmware never expose
these commands.  They are registered only when the explicit Phase 15B/15E
simulation binding (``sim_finder_stop`` + ``bridge.finder_sim``) is present.
No command accepts coordinates, mount identity, session identity, simulation
flags or trusted-source flags from the device.  The host owns the main-axis
J2000 coordinate, the one-time intent, expiry, generation checks and the only
protected SyncTo submission path.

Pure standard-library Python; imported by the SharpCap Control adapter, so it
must remain CPython/IronPython compatible and must not import device modules.
"""
import copy
import math
import re
import threading
import time
import uuid

FINDER_SYNC_PREPARE_COMMAND = 'finder.sync.prepare'
FINDER_SYNC_CONFIRM_COMMAND = 'finder.sync.confirm'
FINDER_SYNC_CANCEL_COMMAND = 'finder.sync.cancel'
FINDER_SYNC_STATUS_COMMAND = 'finder.sync.status'
FINDER_SYNC_COMMANDS = frozenset((
    FINDER_SYNC_PREPARE_COMMAND,
    FINDER_SYNC_CONFIRM_COMMAND,
    FINDER_SYNC_CANCEL_COMMAND,
    FINDER_SYNC_STATUS_COMMAND,
))

PREPARE_PARAM_KEYS = frozenset(('solution_id', 'operation_id'))
CONFIRM_PARAM_KEYS = frozenset(('intent_id', 'operation_id'))
CANCEL_INTENT_KEYS = frozenset(('intent_id', 'operation_id'))
CANCEL_FLOW_KEYS = frozenset(('solution_id', 'operation_id'))
STATUS_PARAM_KEYS = frozenset(('operation_id',))
# Phase 15R2: every finder.sync.* write must carry the same authenticated
# simulation capability binding as finder.stop (validated by the relay
# against the current signed channel and re-checked by the adapter).
SYNC_BINDING_KEYS = frozenset(('finder_sim_version', 'finder_sim_request'))
_HEX32 = re.compile(r'^[0-9a-f]{32}$')
FINDER_SIM_VERSION = 1

HEX_ID_LEN = 32
SOLUTION_ID_MAX = 128
HEX_ID_PATTERN = re.compile(r'^[0-9a-f]{32}$')
SOLUTION_ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$')

MAX_CONFIRM_SECONDS = 15.0
MAX_RECORDS = 64
MAX_ACTIVE_INTENTS = 16
TERMINAL_STATES = frozenset(('accepted', 'unconfirmed', 'rejected',
                             'cancelled', 'expired'))
SUBMITTED_STATES = frozenset(('submitting', 'accepted', 'unconfirmed'))

SYNC_LABEL = 'Main scope center \u00b7 J2000'
SYNC_ACCEPTED_MESSAGE = 'Sync accepted \u00b7 Solve again'
SYNC_UNCONFIRMED_MESSAGE = 'Sync unconfirmed \u00b7 Check mount'
SYNC_UNAVAILABLE_MESSAGE = 'Sync unavailable \u2014 no trusted WCS'
SYNC_TRACKING_REQUIRED_MESSAGE = '\u8bf7\u5148\u5728\u4e3b\u673a\u786e\u8ba4\u8ddf\u8e2a'
SYNC_WILL_UPDATE_TEXT = 'Mount pointing coordinates will be updated'
SYNC_EXPIRED_MESSAGE = 'Sync confirmation expired'
SYNC_CANCELLED_MESSAGE = 'Sync confirmation cancelled'


class FinderSyncError(ValueError):
    """Protocol/ownership/state error from the host authority."""

    def __init__(self, code):
        ValueError.__init__(self, str(code))
        self.code = str(code)


class FinderSyncProtocolError(FinderSyncError):
    pass


def _hex_id(value):
    if not isinstance(value, str) or HEX_ID_PATTERN.match(value) is None:
        return None
    return value


def validate_operation_id(value):
    checked = _hex_id(value)
    if checked is None:
        raise FinderSyncProtocolError('invalid operation_id')
    return checked


def validate_intent_id(value):
    checked = _hex_id(value)
    if checked is None:
        raise FinderSyncProtocolError('invalid intent_id')
    return checked


def validate_solution_id(value):
    if not isinstance(value, str) or SOLUTION_ID_PATTERN.match(value) is None:
        raise FinderSyncProtocolError('invalid solution_id')
    return value


def _exact_dict(params, keys, message):
    if not isinstance(params, dict) or set(params) != set(keys):
        raise FinderSyncProtocolError(message)
    return params


def validate_sync_binding(params):
    """Validate finder_sim_version / finder_sim_request on a Sync request."""
    if not isinstance(params, dict):
        raise FinderSyncProtocolError('invalid finder sync parameters')
    version = params.get('finder_sim_version')
    if isinstance(version, bool) or not isinstance(version, int) or \
            version != FINDER_SIM_VERSION:
        raise FinderSyncProtocolError('invalid finder_sim_version')
    request_key = params.get('finder_sim_request')
    if not isinstance(request_key, str) or _HEX32.match(request_key) is None:
        raise FinderSyncProtocolError('invalid finder_sim_request')
    return request_key


def _bound(validated, params):
    validated['finder_sim_version'] = FINDER_SIM_VERSION
    validated['finder_sim_request'] = params['finder_sim_request']
    return validated


def validate_prepare_params(params):
    _exact_dict(params, PREPARE_PARAM_KEYS | SYNC_BINDING_KEYS,
                'invalid finder.sync.prepare parameters')
    validate_sync_binding(params)
    return _bound({
        'solution_id': validate_solution_id(params['solution_id']),
        'operation_id': validate_operation_id(params['operation_id']),
    }, params)


def validate_confirm_params(params):
    _exact_dict(params, CONFIRM_PARAM_KEYS | SYNC_BINDING_KEYS,
                'invalid finder.sync.confirm parameters')
    validate_sync_binding(params)
    return _bound({
        'intent_id': validate_intent_id(params['intent_id']),
        'operation_id': validate_operation_id(params['operation_id']),
    }, params)


def validate_cancel_params(params):
    if not isinstance(params, dict):
        raise FinderSyncProtocolError('invalid finder.sync.cancel parameters')
    validate_sync_binding(params)
    keys = set(params)
    if keys == set(CANCEL_INTENT_KEYS | SYNC_BINDING_KEYS):
        return _bound({
            'intent_id': validate_intent_id(params['intent_id']),
            'operation_id': validate_operation_id(params['operation_id']),
        }, params)
    if keys == set(CANCEL_FLOW_KEYS | SYNC_BINDING_KEYS):
        return _bound({
            'solution_id': validate_solution_id(params['solution_id']),
            'operation_id': validate_operation_id(params['operation_id']),
        }, params)
    raise FinderSyncProtocolError('invalid finder.sync.cancel parameters')


def validate_status_params(params):
    _exact_dict(params, STATUS_PARAM_KEYS | SYNC_BINDING_KEYS,
                'invalid finder.sync.status parameters')
    validate_sync_binding(params)
    return _bound(
        {'operation_id': validate_operation_id(params['operation_id'])},
        params)


_VALIDATORS = {
    FINDER_SYNC_PREPARE_COMMAND: validate_prepare_params,
    FINDER_SYNC_CONFIRM_COMMAND: validate_confirm_params,
    FINDER_SYNC_CANCEL_COMMAND: validate_cancel_params,
    FINDER_SYNC_STATUS_COMMAND: validate_status_params,
}


def validate_command_params(command, params):
    validator = _VALIDATORS.get(command)
    if validator is None:
        raise FinderSyncProtocolError('not a finder sync command')
    return validator(params)


def parse_sync_document(document):
    """Validate an exact {command, params} document for a sync command.

    Returns (command, validated_params).  Extra top-level keys (for example
    ``priority``, ``sim``, ``trusted`` or ``source``), unknown commands,
    missing keys and wrong types are refused.
    """
    if not isinstance(document, dict) or set(document) != set(('command', 'params')):
        raise FinderSyncProtocolError('invalid finder sync document')
    command = document.get('command')
    if command not in FINDER_SYNC_COMMANDS:
        raise FinderSyncProtocolError('not a finder sync command')
    return command, validate_command_params(command, document.get('params'))


def is_sync_document(document):
    if not isinstance(document, dict) or set(document) != set(('command', 'params')):
        return False
    return document.get('command') in FINDER_SYNC_COMMANDS


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _reject_result(operation_id, reason, message=None, intent_id=None,
                   solution_id=None, job_id=None, device_id=None,
                   session_id=None, write_generation=0, stop_serial=0):
    return {
        'ready': False,
        'operation_id': operation_id,
        'intent_id': intent_id,
        'solution_id': solution_id,
        'job_id': job_id,
        'device_id': device_id,
        'session_id': session_id,
        'state': 'rejected',
        'accepted': False,
        'unconfirmed': False,
        'cancelled': False,
        'reason': str(reason or 'rejected'),
        'message': message,
        'ra_hours': None,
        'dec_deg': None,
        'epoch': None,
        'sync_to_calls': 0,
        'native_call': {'attempted': False, 'entered': False,
                        'sync_to_calls': 0, 'target': None},
        'invalidated_solve': False,
        'write_generation': int(write_generation),
        'stop_serial': int(stop_serial),
    }


def rejection_result(operation_id, reason, message=None, intent_id=None,
                     solution_id=None, job_id=None, device_id=None,
                     session_id=None, write_generation=0, stop_serial=0):
    """Public helper for host-side pre-intent rejections (no intent exists)."""
    return _reject_result(operation_id, reason, message=message,
                          intent_id=intent_id, solution_id=solution_id,
                          job_id=job_id, device_id=device_id,
                          session_id=session_id,
                          write_generation=write_generation,
                          stop_serial=stop_serial)


class FinderSyncAuthority(object):
    """Short-lived, host-owned, one-time confirmation intents.

    All methods use short critical sections; none calls a device, driver,
    dispatcher or network.  Generations and stop serials are checked under the
    same lock so STOP can revoke unsubmitted intents and late prepare/confirm
    requests cannot revive them.
    """

    def __init__(self, binding, clock=None, token_factory=None,
                 max_confirm_seconds=MAX_CONFIRM_SECONDS):
        if not isinstance(binding, dict) or set(binding) != set(('device_id', 'session_id')):
            raise ValueError('simulation binding is required')
        self.device_id = str(binding.get('device_id'))
        self.session_id = str(binding.get('session_id'))
        if not self.device_id or not self.session_id:
            raise ValueError('simulation binding is required')
        self._clock = clock or time.monotonic
        self._token_factory = token_factory or (lambda: uuid.uuid4().hex)
        self._max_confirm = float(max_confirm_seconds)
        if not math.isfinite(self._max_confirm) or self._max_confirm <= 0.0:
            raise ValueError('max_confirm_seconds must be positive')
        self._lock = threading.RLock()
        self._generation = 0
        self._stop_serial = 0
        self._intents = {}
        self._operations = {}
        self._order = []

    # -- generation --------------------------------------------------------

    @property
    def current_generation(self):
        with self._lock:
            return self._generation

    @property
    def current_stop_serial(self):
        with self._lock:
            return self._stop_serial

    def pending_count(self):
        with self._lock:
            self._expire_locked(self._clock())
            return len([item for item in self._intents.values()
                        if item.get('state') in ('prepared', 'claimed')])

    def _next_id_locked(self):
        for _attempt in range(8):
            value = self._token_factory()
            if hasattr(value, 'hex'):
                value = value.hex()
            value = str(value)
            if _hex_id(value) is not None and value not in self._intents:
                return value
        raise FinderSyncError('intent_id_unavailable')

    def _touch_order_locked(self, key):
        try:
            self._order.remove(key)
        except ValueError:
            pass
        self._order.append(key)

    def _prune_locked(self):
        now = self._clock()
        stale = []
        for intent_id, intent in list(self._intents.items()):
            if intent.get('state') in TERMINAL_STATES:
                updated = float(intent.get('updated_monotonic') or 0.0)
                if now - updated > 300.0:
                    stale.append(intent_id)
        for intent_id in stale:
            intent = self._intents.pop(intent_id, None)
            if intent is None:
                continue
            op_id = intent.get('operation_id')
            op = self._operations.get(op_id)
            if op is not None and op.get('intent_id') == intent_id:
                self._operations.pop(op_id, None)
            try:
                self._order.remove(intent_id)
            except ValueError:
                pass
        while len(self._intents) >= MAX_RECORDS:
            removed = False
            for intent_id in list(self._order):
                intent = self._intents.get(intent_id)
                if intent is not None and intent.get('state') in TERMINAL_STATES:
                    self._intents.pop(intent_id, None)
                    try:
                        self._order.remove(intent_id)
                    except ValueError:
                        pass
                    op_id = intent.get('operation_id')
                    op = self._operations.get(op_id)
                    if op is not None and op.get('intent_id') == intent_id:
                        self._operations.pop(op_id, None)
                    removed = True
                    break
            if not removed:
                break

    def _expire_locked(self, now):
        expired = []
        for intent in self._intents.values():
            state = intent.get('state')
            if state in ('prepared', 'claimed') and now >= float(intent['expires_monotonic']):
                intent['state'] = 'expired'
                intent['reason'] = 'confirmation_expired'
                intent['updated_monotonic'] = now
                result = self._result_locked(intent, 'expired',
                                             reason='confirmation_expired',
                                             message=SYNC_EXPIRED_MESSAGE)
                self._store_operation_result_locked(intent, result)
                expired.append((intent.get('intent_id'), result))
        return expired

    def _result_locked(self, intent, state, accepted=False, unconfirmed=False,
                       reason=None, message=None, native_target=None,
                       cancelled=False):
        sync_calls = int(intent.get('sync_to_calls') or 0)
        native = dict(intent.get('native_target') or {}) if intent.get('native_target') else None
        if native_target is not None:
            native = copy.deepcopy(native_target)
            intent['native_target'] = copy.deepcopy(native_target)
        return {
            'ready': state == 'prepared',
            'operation_id': intent['operation_id'],
            'intent_id': intent['intent_id'],
            'solution_id': intent['solution_id'],
            'job_id': intent['job_id'],
            'device_id': self.device_id,
            'session_id': self.session_id,
            'state': state,
            'accepted': bool(accepted),
            'unconfirmed': bool(unconfirmed),
            'cancelled': bool(cancelled),
            'reason': reason,
            'message': message,
            'ra_hours': intent['ra_hours'],
            'dec_deg': intent['dec_deg'],
            'epoch': intent['epoch'],
            'preview': copy.deepcopy(intent.get('preview')) if state == 'prepared' else None,
            'expires_in_seconds': (
                max(0.0, round(float(intent['expires_monotonic']) - self._clock(), 3))
                if state in ('prepared', 'claimed') else 0.0),
            'expires_in_ms': (
                max(0, int(round((float(intent['expires_monotonic']) - self._clock()) * 1000.0)))
                if state in ('prepared', 'claimed') else 0),
            'solve_age_seconds': intent.get('solve_age_seconds'),
            'confirm_ttl_seconds': intent.get('confirm_ttl_seconds'),
            'sync_to_calls': sync_calls,
            'native_call': {
                'attempted': sync_calls > 0,
                'entered': bool(intent.get('native_attempted')),
                'sync_to_calls': sync_calls,
                'target': copy.deepcopy(native),
            },
            'invalidated_solve': bool(intent.get('invalidated_solve')),
            'write_generation': int(intent.get('write_generation') or 0),
            'stop_serial': int(intent.get('stop_serial') or 0),
        }

    def _store_operation_result_locked(self, intent, result):
        op_id = intent['operation_id']
        op = self._operations.get(op_id)
        if op is None:
            op = {'operation_id': op_id, 'intent_id': intent['intent_id'],
                  'created_monotonic': intent['created_monotonic']}
            self._operations[op_id] = op
        op['intent_id'] = intent['intent_id']
        op['state'] = result['state']
        op['solution_id'] = intent['solution_id']
        op['job_id'] = intent['job_id']
        op['updated_monotonic'] = self._clock()
        op['result'] = copy.deepcopy(result)

    # -- prepare -----------------------------------------------------------

    def prepare(self, operation_id, solution_id, data,
                expected_generation=None):
        operation_id = validate_operation_id(operation_id)
        solution_id = validate_solution_id(solution_id)
        if not isinstance(data, dict):
            raise FinderSyncProtocolError('prepare data must be an object')
        required = ('job_id', 'ra_hours', 'dec_deg', 'epoch',
                    'preview', 'solve_expires_in_seconds', 'binding')
        for key in required:
            if key not in data:
                raise FinderSyncProtocolError('prepare data missing %s' % key)
        ra_hours = _finite_number(data.get('ra_hours'))
        dec_deg = _finite_number(data.get('dec_deg'))
        if ra_hours is None or not 0.0 <= ra_hours < 24.0:
            raise FinderSyncProtocolError('invalid main-axis ra_hours')
        if dec_deg is None or not -90.0 <= dec_deg <= 90.0:
            raise FinderSyncProtocolError('invalid main-axis dec_deg')
        if data.get('epoch') != 'J2000':
            raise FinderSyncProtocolError('main-axis epoch must be J2000')
        if not isinstance(data.get('binding'), dict):
            raise FinderSyncProtocolError('prepare binding must be an object')
        if not isinstance(data.get('preview'), dict):
            raise FinderSyncProtocolError('prepare preview must be an object')
        solve_remaining = _finite_number(data.get('solve_expires_in_seconds'))
        if solve_remaining is None:
            raise FinderSyncProtocolError('invalid solve remaining validity')
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            self._prune_locked()
            if expected_generation is not None:
                if (isinstance(expected_generation, bool) or
                        not isinstance(expected_generation, int) or
                        expected_generation != self._generation):
                    return _reject_result(
                        operation_id, 'generation_changed', SYNC_CANCELLED_MESSAGE,
                        solution_id=solution_id, device_id=self.device_id,
                        session_id=self.session_id,
                        write_generation=self._generation,
                        stop_serial=self._stop_serial)
            existing = self._operations.get(operation_id)
            if existing is not None:
                return _reject_result(
                    operation_id, 'operation_reused',
                    'Sync unavailable \u2014 operation id already used',
                    intent_id=existing.get('intent_id'),
                    solution_id=solution_id,
                    device_id=self.device_id, session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
            active = len([item for item in self._intents.values()
                          if item.get('state') in ('prepared', 'claimed')])
            if active >= MAX_ACTIVE_INTENTS:
                return _reject_result(
                    operation_id, 'sync_busy', SYNC_UNAVAILABLE_MESSAGE,
                    solution_id=solution_id, device_id=self.device_id,
                    session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
            if solve_remaining <= 0.0:
                return _reject_result(
                    operation_id, 'solve_expired', SYNC_UNAVAILABLE_MESSAGE,
                    solution_id=solution_id, device_id=self.device_id,
                    session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
            ttl = min(self._max_confirm, solve_remaining)
            if ttl <= 0.0:
                return _reject_result(
                    operation_id, 'confirmation_window_zero',
                    SYNC_UNAVAILABLE_MESSAGE, solution_id=solution_id,
                    device_id=self.device_id, session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
            intent_id = self._next_id_locked()
            preview = copy.deepcopy(data.get('preview'))
            preview.setdefault('label', SYNC_LABEL)
            preview.setdefault('epoch', 'J2000')
            preview.setdefault('will_update', SYNC_WILL_UPDATE_TEXT)
            preview.setdefault('cancel_default', True)
            preview['ra_hours'] = ra_hours
            preview['dec_deg'] = dec_deg
            preview['confirm_ttl_seconds'] = round(ttl, 3)
            intent = {
                'intent_id': intent_id,
                'operation_id': operation_id,
                'solution_id': solution_id,
                'job_id': str(data.get('job_id')),
                'device_id': self.device_id,
                'session_id': self.session_id,
                'ra_hours': ra_hours,
                'dec_deg': dec_deg,
                'epoch': 'J2000',
                'binding': copy.deepcopy(data.get('binding')),
                'preview': preview,
                'solve_age_seconds': data.get('solve_age_seconds'),
                'confirm_ttl_seconds': ttl,
                'solve_remaining_seconds': solve_remaining,
                'created_monotonic': now,
                'updated_monotonic': now,
                'expires_monotonic': now + ttl,
                'write_generation': self._generation,
                'stop_serial': self._stop_serial,
                'state': 'prepared',
                'reason': None,
                'sync_to_calls': 0,
                'native_attempted': False,
                'native_target': None,
                'invalidated_solve': False,
            }
            result = self._result_locked(intent, 'prepared')
            self._intents[intent_id] = intent
            self._touch_order_locked(intent_id)
            self._store_operation_result_locked(intent, result)
            return result

    # -- confirm claim / submit boundary / finish --------------------------

    def claim_confirm(self, operation_id, intent_id):
        operation_id = validate_operation_id(operation_id)
        intent_id = validate_intent_id(intent_id)
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            op = self._operations.get(operation_id)
            if op is None:
                return {'claimed': False,
                        'result': _reject_result(
                            operation_id, 'operation_not_found',
                            SYNC_UNAVAILABLE_MESSAGE,
                            intent_id=intent_id,
                            device_id=self.device_id,
                            session_id=self.session_id,
                            write_generation=self._generation,
                            stop_serial=self._stop_serial)}
            intent = self._intents.get(intent_id)
            if intent is None or op.get('intent_id') != intent_id:
                return {'claimed': False,
                        'result': _reject_result(
                            operation_id, 'intent_mismatch',
                            SYNC_CANCELLED_MESSAGE, intent_id=intent_id,
                            solution_id=op.get('solution_id'),
                            job_id=op.get('job_id'),
                            device_id=self.device_id,
                            session_id=self.session_id,
                            write_generation=self._generation,
                            stop_serial=self._stop_serial)}
            if intent.get('state') != 'prepared':
                result = copy.deepcopy(op.get('result'))
                if result is None:
                    result = self._result_locked(
                        intent, intent.get('state') or 'rejected',
                        reason=intent.get('reason'))
                if result.get('state') != 'rejected':
                    result = copy.deepcopy(result)
                if intent.get('state') in ('claimed', 'submitting', 'accepted',
                                           'unconfirmed') and not result.get('reason'):
                    result['reason'] = 'intent_consumed'
                return {'claimed': False, 'result': result}
            if now >= float(intent['expires_monotonic']):
                # _expire_locked above should already have handled this.
                return {'claimed': False,
                        'result': self._operations[operation_id]['result']}
            if int(intent.get('write_generation') or 0) != self._generation or \
                    int(intent.get('stop_serial') or 0) != self._stop_serial:
                intent['state'] = 'rejected'
                intent['reason'] = 'generation_changed'
                intent['updated_monotonic'] = now
                result = self._result_locked(
                    intent, 'rejected', reason='generation_changed',
                    message=SYNC_CANCELLED_MESSAGE)
                self._store_operation_result_locked(intent, result)
                return {'claimed': False, 'result': result}
            intent['state'] = 'claimed'
            intent['updated_monotonic'] = now
            result = self._result_locked(intent, 'claimed')
            self._store_operation_result_locked(intent, result)
            return {'claimed': True, 'intent': copy.deepcopy(intent),
                    'result': result}

    def mark_submitting(self, intent_id, operation_id, expected_generation,
                        expected_stop_serial):
        """Atomic boundary immediately before the native SyncTo call.

        Returns (True, None) only if this exact intent is still claimed, not
        expired, and the control/STOP generations are unchanged.  STOP either
        wins here (returns False, zero native call) or has already been
        accepted after this boundary (SYNC_TO=1, STOP does not claim to revoke).
        """
        intent_id = validate_intent_id(intent_id)
        operation_id = validate_operation_id(operation_id)
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            intent = self._intents.get(intent_id)
            if intent is None or intent.get('operation_id') != operation_id:
                return False, 'intent_mismatch'
            if intent.get('state') != 'claimed':
                return False, intent.get('reason') or intent.get('state') or 'rejected'
            if now >= float(intent['expires_monotonic']):
                return False, 'confirmation_expired'
            if (int(intent.get('write_generation') or 0) != int(expected_generation) or
                    int(expected_generation) != self._generation or
                    int(intent.get('stop_serial') or 0) != int(expected_stop_serial) or
                    int(expected_stop_serial) != self._stop_serial):
                intent['state'] = 'rejected'
                intent['reason'] = 'generation_changed'
                intent['updated_monotonic'] = now
                result = self._result_locked(
                    intent, 'rejected', reason='generation_changed',
                    message=SYNC_CANCELLED_MESSAGE)
                self._store_operation_result_locked(intent, result)
                return False, 'generation_changed'
            intent['state'] = 'submitting'
            intent['native_attempted'] = True
            intent['sync_to_calls'] = 1
            intent['invalidated_solve'] = True
            intent['updated_monotonic'] = now
            result = self._result_locked(intent, 'submitting')
            self._store_operation_result_locked(intent, result)
            return True, None

    def finish(self, intent_id, operation_id, outcome, reason=None,
               message=None, native_target=None):
        intent_id = validate_intent_id(intent_id)
        operation_id = validate_operation_id(operation_id)
        if outcome not in ('accepted', 'unconfirmed', 'rejected'):
            raise FinderSyncError('invalid outcome')
        now = self._clock()
        with self._lock:
            intent = self._intents.get(intent_id)
            if intent is None or intent.get('operation_id') != operation_id:
                raise FinderSyncError('intent_not_found')
            state = intent.get('state')
            if state in TERMINAL_STATES or state == 'cancelled':
                op = self._operations.get(operation_id)
                if op is not None and isinstance(op.get('result'), dict):
                    return copy.deepcopy(op['result'])
                return self._result_locked(intent, state or 'rejected',
                                           reason=intent.get('reason'))
            if outcome == 'accepted':
                if state != 'submitting':
                    outcome = 'rejected'
                    reason = reason or 'not_submitted'
                else:
                    intent['state'] = 'accepted'
                    intent['reason'] = None
                    intent['updated_monotonic'] = now
                    result = self._result_locked(
                        intent, 'accepted', accepted=True,
                        message=SYNC_ACCEPTED_MESSAGE,
                        native_target=native_target)
                    self._store_operation_result_locked(intent, result)
                    return result
            if outcome == 'unconfirmed':
                if state != 'submitting':
                    # Do not turn a pre-submit failure into an unconfirmed write.
                    outcome = 'rejected'
                    reason = reason or 'not_submitted'
                else:
                    intent['state'] = 'unconfirmed'
                    intent['reason'] = reason or 'sync_unconfirmed'
                    intent['updated_monotonic'] = now
                    result = self._result_locked(
                        intent, 'unconfirmed', unconfirmed=True,
                        reason=intent['reason'], message=SYNC_UNCONFIRMED_MESSAGE,
                        native_target=native_target)
                    self._store_operation_result_locked(intent, result)
                    return result
            # rejected pre-submit (or converted above); never overwrite a
            # cancelled/expired terminal state.
            intent['state'] = 'rejected'
            intent['reason'] = reason or 'rejected'
            intent['updated_monotonic'] = now
            result = self._result_locked(
                intent, 'rejected', reason=intent['reason'],
                message=message if message is not None else SYNC_UNAVAILABLE_MESSAGE,
                native_target=native_target)
            self._store_operation_result_locked(intent, result)
            return result

    # -- cancel / status / invalidation -----------------------------------

    def cancel(self, operation_id, intent_id=None, solution_id=None):
        operation_id = validate_operation_id(operation_id)
        if intent_id is not None:
            intent_id = validate_intent_id(intent_id)
        if solution_id is not None:
            solution_id = validate_solution_id(solution_id)
        if intent_id is None and solution_id is None:
            raise FinderSyncProtocolError('cancel needs intent_id or solution_id')
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            op = self._operations.get(operation_id)
            if op is None:
                base = _reject_result(
                    operation_id, 'operation_not_found',
                    SYNC_CANCELLED_MESSAGE, intent_id=intent_id,
                    solution_id=solution_id,
                    device_id=self.device_id, session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
                base['state'] = 'unknown'
                base['cancelled'] = False
                return base
            bound_intent_id = op.get('intent_id')
            intent = self._intents.get(bound_intent_id) if bound_intent_id else None
            if intent is None:
                result = copy.deepcopy(op.get('result')) or _reject_result(
                    operation_id, 'intent_not_found', SYNC_CANCELLED_MESSAGE,
                    solution_id=op.get('solution_id'), job_id=op.get('job_id'),
                    device_id=self.device_id, session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
                result['cancelled'] = False
                return result
            if intent_id is not None and intent_id != bound_intent_id:
                result = _reject_result(
                    operation_id, 'intent_mismatch', SYNC_CANCELLED_MESSAGE,
                    intent_id=intent_id, solution_id=op.get('solution_id'),
                    job_id=op.get('job_id'), device_id=self.device_id,
                    session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
                result['cancelled'] = False
                return result
            if solution_id is not None and solution_id != intent.get('solution_id'):
                result = _reject_result(
                    operation_id, 'intent_mismatch', SYNC_CANCELLED_MESSAGE,
                    intent_id=bound_intent_id,
                    solution_id=solution_id, job_id=op.get('job_id'),
                    device_id=self.device_id, session_id=self.session_id,
                    write_generation=self._generation,
                    stop_serial=self._stop_serial)
                result['cancelled'] = False
                return result
            state = intent.get('state')
            if state in ('prepared', 'claimed'):
                intent['state'] = 'cancelled'
                intent['reason'] = 'cancelled_by_client'
                intent['updated_monotonic'] = now
                result = self._result_locked(
                    intent, 'cancelled', reason='cancelled_by_client',
                    message=SYNC_CANCELLED_MESSAGE, cancelled=True)
                self._store_operation_result_locked(intent, result)
                return result
            result = copy.deepcopy(op.get('result'))
            if result is None:
                result = self._result_locked(
                    intent, state or 'rejected', reason=intent.get('reason'))
            result['cancelled'] = False
            return result

    def status(self, operation_id):
        operation_id = validate_operation_id(operation_id)
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            op = self._operations.get(operation_id)
            if op is None or not isinstance(op.get('result'), dict):
                raise FinderSyncError('operation_not_found')
            result = copy.deepcopy(op['result'])
            result['read_only'] = True
            return result

    def invalidate(self, reason, stop=False):
        """Advance generation; revoke every unsubmitted same-scope intent.

        Intents already marked ``submitting`` were handed to the protected
        native call path and are NOT claimed as revoked.  The caller still
        submits STOP to the driver separately.
        """
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            self._generation += 1
            if stop:
                self._stop_serial += 1
            cancelled = 0
            submitted = 0
            for intent in self._intents.values():
                state = intent.get('state')
                if state in ('prepared', 'claimed'):
                    intent['state'] = 'cancelled'
                    intent['reason'] = str(reason or 'invalidated')
                    intent['updated_monotonic'] = now
                    result = self._result_locked(
                        intent, 'cancelled', reason=str(reason or 'invalidated'),
                        message=SYNC_CANCELLED_MESSAGE, cancelled=True)
                    self._store_operation_result_locked(intent, result)
                    cancelled += 1
                elif state in SUBMITTED_STATES:
                    submitted += 1
            return {
                'write_generation': self._generation,
                'stop_serial': self._stop_serial,
                'cancelled': cancelled,
                'submitted_not_revoked': submitted,
            }
