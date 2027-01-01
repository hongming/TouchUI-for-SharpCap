"""V0.4 Phase 11 — host diagnostics and layered device health (PC side).

The ESP32 finder cannot see Windows directly.  This module gathers a small,
secret-free host status snapshot (Gateway health, SharpCap process evidence,
SharpCap adapter bridge probe) in a background sampler and turns it into the
fixed diagnostics payload that the USB relay answers locally, independent of
the Gateway being reachable.

Design rules (see internal/esp32-finder/17_PHASE11_HOST_DIAGNOSTICS.md):

* Evidence only.  A failed probe reports ``unknown``/``unavailable``; it never
  claims a downstream component is stopped.  SharpCap is only reported as
  ``offline`` when the launcher's process enumeration is reliable; otherwise
  ``unknown`` is reported and the adapter bridge probe decides.
* No secrets or paths.  Only short enum values and sanitized build/backend/
  camera names leave the host.  Tokens, pairing codes, device secrets, user
  directories and process lists are never included.
* Independent of the Gateway.  The relay answers ``host.diagnostics`` from its
  own lifecycle state plus this cached sampler snapshot; a Gateway outage is
  reported as ``gateway_status: unavailable`` instead of a dead diagnostics
  channel.
* Standard library only.
"""
import re
import threading
import time

DIAGNOSTICS_COMMAND = 'host.diagnostics'
DIAGNOSTICS_PROTOCOL_VERSION = 1

STATUS_UNKNOWN = 'unknown'
STATUS_STARTING = 'starting'
STATUS_READY = 'ready'
STATUS_UNAVAILABLE = 'unavailable'
STATUS_ERROR = 'error'
STATUS_RECOVERING = 'recovering'

GATEWAY_STATUSES = ('ready', 'starting', 'unavailable', 'unknown')
SHARPCAP_STATUSES = ('running', 'offline', 'unknown')
ADAPTER_STATUSES = ('ready', 'unavailable', 'unknown')
CAMERA_STATUSES = ('ready', 'no_camera', 'disconnected', 'unknown')
PREVIEW_STATUSES = ('active', 'idle', 'unknown')
ERROR_CATEGORIES = ('gateway_unavailable', 'adapter_unavailable',
                    'request_failed', 'preview_unavailable')

# Relay lifecycle (UsbRelayManager / UsbTouchDisplaySession / relay snapshot)
# mapped to the coarse diagnostics vocabulary understood by the device.
RELAY_STATE_TO_DIAGNOSTICS = {
    'connected': 'ready',
    'ready': 'ready',
    'paired': 'paired',
    'unpaired': 'starting',
    'connecting': 'starting',
    'starting': 'starting',
    'waiting_device': 'waiting',
    'waiting': 'waiting',
    'port_busy': 'unavailable',
    'disabled': 'unavailable',
    'stopped': 'unavailable',
    'probe_failed': 'unavailable',
    'unavailable': 'unavailable',
}
RELAY_DIAGNOSTIC_STATUSES = ('ready', 'paired', 'starting', 'waiting',
                             'unavailable', 'unknown')

_TOKEN_RE = re.compile(r'^[A-Za-z0-9._+-]{1,48}$')
_CAMERA_ALLOWED = set('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
                      '0123456789 ._+-()#')


def sanitize_token(value, max_len=48):
    """Return a short safe identifier (build/backend) or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > max_len or not _TOKEN_RE.match(text):
        return None
    return text


def sanitize_camera_name(value, max_len=64):
    """Return a short printable camera name or None (never a path)."""
    if not isinstance(value, str):
        return None
    text = ''.join(char for char in value if char in _CAMERA_ALLOWED)
    text = ' '.join(text.split())[:max_len].strip()
    return text or None


def _pick(value, allowed, fallback='unknown'):
    return value if isinstance(value, str) and value in allowed else fallback


def normalize_relay_status(state):
    if not isinstance(state, str):
        return STATUS_UNKNOWN
    return RELAY_STATE_TO_DIAGNOSTICS.get(state, STATUS_UNKNOWN)


def normalize_host(raw, expected_build=None):
    """Validate a raw launcher probe into the fixed host diagnostics shape.

    ``raw`` mirrors what ``LauncherBackend.diagnostics_probe`` returns::

        {'gateway': {'status': ..., 'build': ...},
         'sharpcap': {'status': ...},          # process evidence only
         'adapter': {'status': ..., 'backend': ...}}
    """
    raw = raw if isinstance(raw, dict) else {}
    gateway_raw = raw.get('gateway') if isinstance(raw.get('gateway'), dict) else {}
    sharpcap_raw = raw.get('sharpcap') if isinstance(raw.get('sharpcap'), dict) else {}
    adapter_raw = raw.get('adapter') if isinstance(raw.get('adapter'), dict) else {}

    gateway_status = _pick(gateway_raw.get('status'), GATEWAY_STATUSES)
    gateway_build = sanitize_token(gateway_raw.get('build'))
    adapter_status = _pick(adapter_raw.get('status'), ADAPTER_STATUSES)
    adapter_backend = sanitize_token(adapter_raw.get('backend'))
    sharpcap_process = _pick(sharpcap_raw.get('status'), SHARPCAP_STATUSES)

    # Adapter bridge replies come from inside SharpCap: that is direct
    # evidence SharpCap is running even when process enumeration is unknown.
    if adapter_status == 'ready':
        sharpcap_status = 'running'
    elif sharpcap_process in ('running', 'offline'):
        sharpcap_status = sharpcap_process
    else:
        sharpcap_status = 'unknown'

    build_matches = None
    if expected_build and gateway_build:
        build_matches = gateway_build == expected_build
    return {
        'gateway_status': gateway_status,
        'gateway_build': gateway_build,
        'gateway_build_matches': build_matches,
        'sharpcap_status': sharpcap_status,
        'sharpcap_process': sharpcap_process,
        'adapter_status': adapter_status,
        'adapter_backend': adapter_backend,
    }


def unknown_host():
    return {
        'gateway_status': 'unknown',
        'gateway_build': None,
        'gateway_build_matches': None,
        'sharpcap_status': 'unknown',
        'sharpcap_process': 'unknown',
        'adapter_status': 'unknown',
        'adapter_backend': None,
        'fresh': False,
        'age_s': None,
    }


class HostDiagnosticsSampler(object):
    """Low-frequency background host probe with a cached, debounced snapshot.

    Healthy status is sampled at ``interval_ready`` (default 4 s, matching the
    device camera poll); any degraded layer switches to ``interval_degraded``.
    A good -> bad transition for Gateway/Adapter/SharpCap must be observed
    ``failure_debounce`` times in a row before it is published, so a single
    missed TCP probe does not flash a false outage on the device.  Recovery is
    published immediately.  Snapshots older than ``max_age`` degrade to
    ``unknown`` instead of presenting stale state as current.
    """

    def __init__(self, probe_fn=None, interval_ready=4.0, interval_degraded=1.0,
                 max_age=15.0, clock=time.time, log=None, failure_debounce=2,
                 expected_build=None):
        self.probe_fn = probe_fn
        self.interval_ready = max(0.05, float(interval_ready))
        self.interval_degraded = max(0.05, float(interval_degraded))
        self.max_age = max(self.interval_ready, float(max_age))
        self.clock = clock
        self.log = log or (lambda *args, **kwargs: None)
        self.failure_debounce = max(1, int(failure_debounce))
        self.expected_build = expected_build
        self._lock = threading.Lock()
        self._latest = None          # normalized dict including 'checked_at'
        self._reported = None        # debounced normalized dict
        self._streak = {'gateway_status': 0, 'adapter_status': 0,
                        'sharpcap_status': 0}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    # -- lifecycle ----------------------------------------------------------

    def start(self):
        if self.probe_fn is None:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name='host-diagnostics-sampler', daemon=True)
            self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if (thread is not None and thread.is_alive() and
                thread is not threading.current_thread()):
            thread.join(timeout=1.5)

    def refresh(self):
        self._wake.set()

    # -- sampling -----------------------------------------------------------

    def _loop(self):
        while not self._stop.is_set():
            try:
                data = self.sample_once()
            except Exception as error:  # never let one failed probe kill the sampler
                self.log('host_diagnostics_error', error=type(error).__name__)
                data = None
            delay = (self.interval_ready if self._is_healthy(data)
                     else self.interval_degraded)
            self._wake.wait(delay)
            self._wake.clear()

    @staticmethod
    def _is_healthy(data):
        if not isinstance(data, dict):
            return False
        return (data.get('gateway_status') == 'ready' and
                data.get('adapter_status') == 'ready' and
                data.get('sharpcap_status') == 'running')

    def _debounce(self, normalized):
        previous = self._reported
        if previous is None:
            self._reported = dict(normalized)
            return dict(normalized)
        result = dict(normalized)
        good_value = {'gateway_status': 'ready', 'adapter_status': 'ready',
                      'sharpcap_status': 'running'}
        for key, good in good_value.items():
            old = previous.get(key, 'unknown')
            new = normalized.get(key, 'unknown')
            if new == old:
                self._streak[key] = 0
                continue
            if old == good and new != good:
                self._streak[key] += 1
                if self._streak[key] < self.failure_debounce:
                    result[key] = old
                    continue
            self._streak[key] = 0
        self._reported = dict(result)
        return result

    def sample_once(self, now=None):
        """Run one probe synchronously and publish (debounced) the result."""
        if self.probe_fn is None:
            return unknown_host()
        now = self.clock() if now is None else now
        try:
            raw = self.probe_fn()
        except Exception as error:
            self.log('host_probe_error', error=type(error).__name__)
            data = unknown_host()
            data.pop('fresh', None)
            data.pop('age_s', None)
            with self._lock:
                self._reported = None
                self._latest = {'data': data, 'checked_at': now}
            return self.snapshot(now)
        normalized = normalize_host(raw, expected_build=self.expected_build)
        with self._lock:
            data = self._debounce(normalized)
            self._latest = {'data': data, 'checked_at': now}
        return self.snapshot(now)

    def snapshot(self, now=None):
        now = self.clock() if now is None else now
        with self._lock:
            latest = self._latest
            if latest is None:
                return unknown_host()
            age = max(0.0, now - latest['checked_at'])
            if age > self.max_age:
                data = unknown_host()
                data['age_s'] = round(age, 1)
                return data
            data = dict(latest['data'])
            data['fresh'] = True
            data['age_s'] = round(age, 1)
            return data


def build_payload(relay_status, host, tracker, now):
    """Build the fixed, secret-free diagnostics payload for one device reply.

    ``tracker`` holds relay-observed facts from forwarded traffic:
    ``transport_epoch``, ``camera_status``, ``camera_name``,
    ``adapter_build``, ``preview_status``, ``last_frame_ms``,
    ``last_error_category``.
    """
    tracker = tracker if isinstance(tracker, dict) else {}
    host = host if isinstance(host, dict) else {}
    last_frame_ms = tracker.get('last_frame_ms')
    last_frame_age = None
    if isinstance(last_frame_ms, (int, float)) and last_frame_ms > 0 and now >= last_frame_ms:
        last_frame_age = int(now - last_frame_ms)
    error = tracker.get('last_error_category')
    if error not in ERROR_CATEGORIES:
        error = None
    camera_status = _pick(tracker.get('camera_status'), CAMERA_STATUSES)
    preview_status = _pick(tracker.get('preview_status'), PREVIEW_STATUSES)
    payload = {
        'protocol_version': DIAGNOSTICS_PROTOCOL_VERSION,
        'transport_epoch': int(tracker.get('transport_epoch') or 0) & 0xFFFFFFFF,
        'relay_status': normalize_relay_status(relay_status),
        'gateway_status': _pick(host.get('gateway_status'), GATEWAY_STATUSES),
        'gateway_build': sanitize_token(host.get('gateway_build')),
        'sharpcap_status': _pick(host.get('sharpcap_status'), SHARPCAP_STATUSES),
        'adapter_status': _pick(host.get('adapter_status'), ADAPTER_STATUSES),
        'adapter_build': sanitize_token(tracker.get('adapter_build')),
        'camera_status': camera_status,
        'camera_name': sanitize_camera_name(tracker.get('camera_name')),
        'preview_status': preview_status,
        'last_frame_age': last_frame_age,
        'last_error_category': error,
    }
    # Phase 15R2: optional explicit simulation capability.  Only a relay that
    # explicitly hosts a Finder simulation channel and received a valid
    # board challenge puts a validated binding object into the tracker; the
    # default relay/Gateway/adapter never do, so the field is absent there.
    echo = sanitize_finder_sim_echo(tracker.get('finder_sim_echo'))
    finder_sim = sanitize_finder_sim_capability(tracker.get('finder_sim'))
    if echo is not None and finder_sim is not None:
        payload['finder_sim_echo'] = echo
        payload['finder_sim'] = finder_sim
    return payload


def sanitize_finder_sim_echo(value):
    """Validate the echoed board challenge ack {seq, link_generation}."""
    if not isinstance(value, dict) or set(value) != {'seq',
                                                     'link_generation'}:
        return None
    for name in ('seq', 'link_generation'):
        item = value.get(name)
        if isinstance(item, bool) or not isinstance(item, int) or \
                item < 0 or item > 0xFFFFFFFF:
            return None
    return {'seq': int(value['seq']),
            'link_generation': int(value['link_generation'])}


_FINDER_SIM_HEX32 = re.compile(r'^[0-9a-f]{32}$')


def sanitize_finder_sim_capability(value):
    """Validate an explicitly bound simulation capability object.

    Only ``bool`` STOP/Sync flags, the supported integer version and the
    bound device/session/epoch/request key/MAC are accepted; anything else
    (unknown version, string booleans, missing fields, wrong types) yields
    None so the declaration is omitted entirely.
    """
    if not isinstance(value, dict):
        return None
    required = ('version', 'stop', 'sync', 'device_id', 'session_id',
                'transport_epoch', 'request_key', 'mac')
    if set(value) != set(required):
        return None
    version = value.get('version')
    if isinstance(version, bool) or not isinstance(version, int) or \
            version != 1:
        return None
    if not isinstance(value.get('stop'), bool) or \
            not isinstance(value.get('sync'), bool):
        return None
    device_id = value.get('device_id')
    session_id = value.get('session_id')
    if not isinstance(device_id, str) or not 8 <= len(device_id) <= 64:
        return None
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 64:
        return None
    epoch = value.get('transport_epoch')
    if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch <= 0 \
            or epoch > 0xFFFFFFFF:
        return None
    request_key = value.get('request_key')
    mac = value.get('mac')
    if not isinstance(request_key, str) or \
            _FINDER_SIM_HEX32.match(request_key) is None:
        return None
    if not isinstance(mac, str) or _FINDER_SIM_HEX32.match(mac) is None:
        return None
    return {
        'version': 1,
        'stop': value['stop'],
        'sync': value['sync'],
        'device_id': device_id,
        'session_id': session_id,
        'transport_epoch': int(epoch),
        'request_key': request_key,
        'mac': mac,
    }
