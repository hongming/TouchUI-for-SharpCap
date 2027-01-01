"""Phase 15B narrow, simulation-only Finder STOP protocol helpers.

The default Control Gateway/adapter/relay never expose this command.  Only an
explicit host-side simulation environment (``bridge.finder_sim``) plus a
firmware test build may enable the exact ``finder.stop`` command.  The device
never supplies arbitrary commands, driver names, addresses or methods.
"""
import hashlib
import json
import re

from bridge import finder_sync

FINDER_STOP_COMMAND = 'finder.stop'
STOP_PARAM_KEYS = frozenset(('stop_id', 'device_id', 'session_id',
                            'link_generation', 'finder_sim_version',
                            'finder_sim_request'))
STOP_ID_HEX_LEN = 32
SESSION_ID_MAX = 64
DEVICE_ID_MIN = 8
DEVICE_ID_MAX = 64

# Phase 15R2: explicit, authenticated simulation capability.
# HELLO is for discovery/pairing only and never grants any write capability.
# A relay that explicitly hosts a Finder simulation channel (and only then)
# declares the capability in the signed host.diagnostics reply.  The reply
# binds the authenticated device, this session (session id + per-connection
# transport epoch + per-connection request binding) and the capability version.
FINDER_SIM_VERSION = 1
FINDER_SIM_REQUEST_KEY = 'finder_sim_request'
FINDER_SIM_REQUEST_MAX = 64
_HEX32 = re.compile(r'^[0-9a-f]{32}$')


class FinderStopProtocolError(ValueError):
    pass


def _printable(value, minimum, maximum):
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        return False
    for char in value:
        code = ord(char)
        if code < 0x21 or code > 0x7E:
            return False
    return True


def validate_stop_id(value):
    if (not isinstance(value, str) or len(value) != STOP_ID_HEX_LEN or
            any(char not in '0123456789abcdef' for char in value)):
        raise FinderStopProtocolError('invalid stop_id')
    return value


def validate_device_id(value):
    if not _printable(value, DEVICE_ID_MIN, DEVICE_ID_MAX):
        raise FinderStopProtocolError('invalid device_id')
    return value


def validate_session_id(value):
    if not _printable(value, 1, SESSION_ID_MAX):
        raise FinderStopProtocolError('invalid session_id')
    return value


def validate_link_generation(value):
    if (isinstance(value, bool) or not isinstance(value, int) or
            value < 0 or value > 0xFFFFFFFF):
        raise FinderStopProtocolError('invalid link_generation')
    return value


# Phase 15R2 capability binding fields every Finder write carries.  They are
# validated as exact literals bound to the current authenticated session; the
# host still re-checks the device/session/relay binding at dispatch.
STOP_PARAM_REQUIRED_KEYS = frozenset(('stop_id', 'device_id', 'session_id',
                                      'link_generation'))
STOP_PARAM_OPTIONAL_KEYS = frozenset(('finder_sim_version',
                                      'finder_sim_request'))
FINDER_SIM_BINDING_KEYS = frozenset(('finder_sim_version',
                                     'finder_sim_request'))
_STOP_PARAM_LEGACY = STOP_PARAM_REQUIRED_KEYS | STOP_PARAM_OPTIONAL_KEYS


def validate_finder_sim_binding(params):
    """Validate the capability binding fields carried by every Finder write."""
    if not isinstance(params, dict):
        raise FinderStopProtocolError('invalid finder parameters')
    version = params.get('finder_sim_version')
    if isinstance(version, bool) or not isinstance(version, int) or \
            version != FINDER_SIM_VERSION:
        raise FinderStopProtocolError('invalid finder_sim_version')
    request_key = params.get(FINDER_SIM_REQUEST_KEY)
    if not isinstance(request_key, str) or \
            _HEX32.match(request_key) is None:
        raise FinderStopProtocolError('invalid finder_sim_request')
    return request_key


def validate_stop_params_legacy(params, command='finder.stop'):
    """Pre-15R2 exact STOP shape (without capability binding fields)."""
    if not isinstance(params, dict) or set(params) != STOP_PARAM_REQUIRED_KEYS:
        raise FinderStopProtocolError('invalid %s parameters' % command)
    return {
        'stop_id': validate_stop_id(params['stop_id']),
        'device_id': validate_device_id(params['device_id']),
        'session_id': validate_session_id(params['session_id']),
        'link_generation': validate_link_generation(params['link_generation']),
    }


def validate_stop_params(params):
    """Validate the exact STOP parameter shape; extra keys are refused.

    Phase 15R2: the capability binding fields (finder_sim_version and
    finder_sim_request) are mandatory and part of the exact shape.  Requests
    without them are refused.
    """
    if not isinstance(params, dict) or set(params) != _STOP_PARAM_LEGACY:
        raise FinderStopProtocolError('invalid finder.stop parameters')
    validate_finder_sim_binding(params)
    return {
        'stop_id': validate_stop_id(params['stop_id']),
        'device_id': validate_device_id(params['device_id']),
        'session_id': validate_session_id(params['session_id']),
        'link_generation': validate_link_generation(params['link_generation']),
        'finder_sim_version': FINDER_SIM_VERSION,
        FINDER_SIM_REQUEST_KEY: params[FINDER_SIM_REQUEST_KEY],
    }


def validate_stop_params_for_legacy_relay(params):
    """Old-protocol shape: pre-15R2 relays do not know the binding fields."""
    return validate_stop_params_legacy(params)


def parse_stop_document(document):
    """Return validated params for an exact finder.stop command document.

    Raises FinderStopProtocolError for any other command, extra field such as
    a generic ``priority`` flag, or malformed parameters.
    """
    if not isinstance(document, dict) or set(document) != set(('command', 'params')):
        raise FinderStopProtocolError('invalid finder.stop document')
    if document.get('command') != FINDER_STOP_COMMAND:
        raise FinderStopProtocolError('not finder.stop')
    return validate_stop_params(document.get('params'))


def is_stop_document(document):
    return (isinstance(document, dict) and
            set(document) == set(('command', 'params')) and
            document.get('command') == FINDER_STOP_COMMAND)


def make_session_id(token_factory):
    """Hex session identifier for the simulation relay/HELLO binding."""
    value = token_factory()
    if hasattr(value, 'hex'):
        value = value.hex()
    else:
        value = str(value)
    return validate_session_id(value)


class FinderStopSimulationChannel(object):
    """Dedicated loopback HTTP channel used only by the simulation relay.

    The ordinary GatewayForwarder deliberately refuses ``finder.stop``.  This
    object is injected explicitly only by ``bridge.finder_sim``/tests and
    carries the host simulation session binding.
    """

    def __init__(self, token, host, port, binding, timeout=5.0,
                 enable_sync=False):
        if not isinstance(binding, dict):
            raise ValueError('simulation binding is required')
        self.token = token
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.device_id = validate_device_id(binding.get('device_id'))
        self.session_id = validate_session_id(binding.get('session_id'))
        self.sync_enabled = bool(enable_sync)
        # Per-connection key bound by the last accepted challenge of this
        # channel instance (None until the relay/device bind one).
        self._bound_request_key = None

    @property
    def supports_sync(self):
        return self.sync_enabled

    def check_sync_request(self, command, params, authenticated_device_id,
                           session_id=None, request_key=None):
        """Validate a simulation-only Finder Sync request after HMAC auth.

        Phase 15R2: the request must carry the capability binding and match
        the bound device, session and request key; a STOP-only channel
        (sync_enabled False) refuses every Sync command.
        """
        if not self.sync_enabled:
            return 'finder sync path disabled'
        if authenticated_device_id != self.device_id:
            return 'authenticated device mismatch'
        try:
            finder_sync.validate_command_params(command, params)
        except finder_sync.FinderSyncProtocolError as error:
            raise FinderStopProtocolError(str(error))
        # Sync requests carry no device/session ids (by exact-shape design);
        # the device and session binding come from the authenticated
        # connection, and the request key + finder_sim_request must match
        # the capability bound for this connection.
        if session_id is not None and session_id != self.session_id:
            return 'session binding mismatch'
        if request_key is None or request_key != self._bound_request_key:
            return 'request binding mismatch'
        if params.get(FINDER_SIM_REQUEST_KEY) != request_key:
            return 'request binding mismatch'
        return None

    def capability(self):
        """Business capabilities this explicitly started channel provides.

        Only a FinderStopSimulationChannel instance can produce this; the
        production relay, Gateway, adapter and default process never hold
        one.  STOP and Sync are declared separately.
        """
        return {
            'version': FINDER_SIM_VERSION,
            'stop': True,
            'sync': bool(self.sync_enabled),
        }

    def finder_sim_request_key(self):
        """Deterministic non-secret binding key for this channel (32 hex).

        Derived from the bound device, session, host and port only; the
        per-connection proof is the MAC over the board challenge below.
        """
        seed = '%s|%s|%s|%d|%d' % (
            self.device_id, self.session_id, self.host, self.port,
            FINDER_SIM_VERSION)
        return hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]

    def bound_request_key(self):
        """The per-connection request key bound by the last accepted
        challenge (None until bound).  The adapter checks every write
        request against this key; the relay validates the same key."""
        return self._bound_request_key

    def bind_simulation_capability(self, secret, transport_epoch, nonce=None,
                                   seq=1, link_generation=1, request_key=None):
        """Test/development helper: run the exact challenge -> signed
        announcement path for this channel (same code the relay uses when
        the authenticated device's host.diagnostics challenge arrives) and
        return the capability dict.  The channel accepts only its own
        device/session and a valid request key; the real relay additionally
        requires the challenge to arrive on the authenticated connection."""
        import secrets as _secrets
        request_key = request_key or self.finder_sim_connection_key(
            transport_epoch)
        if request_key is None:
            raise FinderStopProtocolError('invalid transport_epoch')
        challenge = self.parse_finder_sim_challenge({'finder_sim_challenge': {
            'version': FINDER_SIM_VERSION, 'seq': int(seq),
            'link_generation': int(link_generation),
            'device_id': self.device_id, 'session_id': self.session_id,
            'transport_epoch': int(transport_epoch),
            'nonce': nonce or _secrets.token_hex(16),
            'request_key': request_key}})
        if challenge is None:
            raise FinderStopProtocolError('invalid challenge')
        answer = self.finder_sim_announcement(self.device_id, challenge,
                                              secret)
        if answer is None:
            raise FinderStopProtocolError('binding refused')
        return answer['finder_sim']

    def finder_sim_connection_key(self, transport_epoch):
        """Per-connection request key (Phase 15R2).

        The device declares this key in its challenge; the relay echoes it
        in the signed MAC and requires it on every bound STOP/Sync request.
        It changes with the relay transport epoch, so a binding or a request
        captured on an older connection can never be replayed on a new one.
        """
        if isinstance(transport_epoch, bool) or not isinstance(
                transport_epoch, int) or transport_epoch <= 0:
            return None
        seed = '%s|%d' % (self.finder_sim_request_key(), transport_epoch)
        return hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]

    def finder_sim_mac(self, device_id, session_id, transition, epoch, nonce,
                       request_key, stop, sync, secret):
        """HMAC-SHA256 (first 16 bytes hex) over the canonical binding string."""
        import hmac as _hmac
        message = 'finder_sim|%d|%s|%s|%s|%d|%s|%s|%s|%s' % (
            FINDER_SIM_VERSION, device_id, session_id, str(transition),
            int(epoch), str(nonce), str(request_key),
            'true' if stop else 'false', 'true' if sync else 'false')
        digest = _hmac.new(bytes(secret), message.encode('utf-8'),
                           hashlib.sha256).hexdigest()
        return digest[:STOP_ID_HEX_LEN]

    def parse_finder_sim_challenge(self, params):
        """Return the validated challenge dict from host.diagnostics params."""
        if not isinstance(params, dict):
            return None
        challenge = params.get('finder_sim_challenge')
        if not isinstance(challenge, dict):
            return None
        keys = ('version', 'seq', 'link_generation', 'device_id',
                'session_id', 'transport_epoch', 'nonce', 'request_key')
        if set(challenge) != set(keys):
            return None
        version = challenge.get('version')
        if isinstance(version, bool) or version != FINDER_SIM_VERSION:
            return None
        for name in ('seq', 'link_generation', 'transport_epoch'):
            value = challenge.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or \
                    value < 0 or value > 0xFFFFFFFF:
                return None
        for name in ('nonce', 'request_key'):
            if not isinstance(challenge.get(name), str) or \
                    _HEX32.match(challenge[name]) is None:
                return None
        if challenge['device_id'] != self.device_id or \
                challenge['session_id'] != self.session_id:
            return None
        # The per-connection request key is declared by the authenticated
        # device (its finite sha256(frame_key|epoch)); the relay echoes it
        # in the signed MAC and requires the same key on every bound request,
        # so it is bound to this challenge and this connection.
        return dict(challenge)

    def finder_sim_announcement(self, authenticated_device_id,
                                challenge, secret):
        """Build the echo + signed capability for this challenge, or None.

        None unless every binding matches: authenticated device, the
        challenge device/session/epoch/nonce/request key of THIS channel.
        """
        if authenticated_device_id != self.device_id or secret is None:
            return None
        if not isinstance(challenge, dict):
            return None
        if challenge.get('device_id') != self.device_id or \
                challenge.get('session_id') != self.session_id:
            return None
        if not isinstance(challenge.get('request_key'), str) or \
                _HEX32.match(challenge['request_key']) is None:
            return None
        stop = True
        sync = bool(self.sync_enabled)
        mac = self.finder_sim_mac(
            self.device_id, self.session_id, 'accept',
            challenge['transport_epoch'], challenge['nonce'],
            challenge['request_key'], stop, sync, secret)
        self._bound_request_key = challenge['request_key']
        echo = {'seq': int(challenge['seq']),
                'link_generation': int(challenge['link_generation'])}
        cap = {'version': FINDER_SIM_VERSION, 'stop': stop, 'sync': sync,
               'device_id': self.device_id,
               'session_id': self.session_id,
               'transport_epoch': int(challenge['transport_epoch']),
               'request_key': challenge['request_key'], 'mac': mac}
        return {'echo': echo, 'finder_sim': cap}

    def check_request(self, params, authenticated_device_id,
                      session_id=None, request_key=None):
        """Validate a finder.stop request after HMAC authentication.

        Device, session and the per-connection request key must all match
        the explicitly bound simulation channel.
        """
        try:
            checked = validate_stop_params(params)
        except FinderStopProtocolError as error:
            return str(error)
        return self.check_binding(checked, authenticated_device_id,
                                  session_id=session_id,
                                  request_key=request_key)

    def check_binding(self, params, authenticated_device_id,
                      session_id=None, request_key=None):
        """Return an error string, or None when the binding is consistent."""
        device_id = params.get('device_id')
        if device_id != self.device_id:
            return 'device binding mismatch'
        if authenticated_device_id != self.device_id:
            return 'authenticated device mismatch'
        if session_id is not None and session_id != self.session_id:
            return 'session binding mismatch'
        if params.get('session_id') != self.session_id:
            return 'session binding mismatch'
        # The per-connection key must equal the key bound for THIS
        # connection; it is never accepted from a different epoch.
        if request_key is None or request_key != self._bound_request_key:
            return 'request binding mismatch'
        if params.get(FINDER_SIM_REQUEST_KEY) != request_key:
            return 'request binding mismatch'
        return None

    def _post_document(self, document, timeout=None):
        import http.client
        body = json.dumps(document, separators=(',', ':')).encode('utf-8')
        connection = http.client.HTTPConnection(
            self.host, self.port, timeout=self.timeout if timeout is None else timeout)
        try:
            connection.request('POST', '/api/command', body=body,
                               headers={'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                return 502, {'Content-Type': 'application/json'}, b'{"error":"response too large"}'
            headers = {key: value for key, value in response.getheaders()
                       if key.lower().startswith('x-') or key.lower() == 'content-type'}
            return response.status, headers, data
        except (OSError, http.client.HTTPException) as error:
            return 502, {'Content-Type': 'application/json',
                         'X-Relay-Error': 'gateway_unavailable'}, json.dumps(
                {'error': 'gateway unavailable', 'detail': str(error)},
                separators=(',', ':')).encode('utf-8')
        finally:
            connection.close()

    def forward_stop(self, params, timeout=None):
        """POST finder.stop over an independent loopback HTTP connection."""
        checked = validate_stop_params(params)
        return self._post_document(
            {'command': FINDER_STOP_COMMAND, 'params': checked,
             'token': self.token}, timeout=timeout)

    def forward_sync(self, command, params, timeout=None):
        """POST one validated finder.sync.* command in simulation mode only."""
        if not self.sync_enabled:
            raise finder_sync.FinderSyncProtocolError('finder sync path disabled')
        checked = finder_sync.validate_command_params(command, params)
        return self._post_document(
            {'command': command, 'params': checked, 'token': self.token},
            timeout=timeout)
