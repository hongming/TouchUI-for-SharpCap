"""Launcher-side lifecycle for the USB touch display relay.

Wraps ``bridge.usb_link.UsbLinkRelay`` with the persistent paired-device
store, token loading and port discovery.  In the Windows launcher a single
``UsbRelayManager`` owns the relay independently of the pairing window so
closing that window keeps an authorized display connected.  The lower-level
``UsbTouchDisplaySession`` remains available for standalone/manual use.

Standard library only.  Secrets stay in the device store and relay memory;
lifecycle logs/status snapshots never include tokens, device secrets or
pairing codes.
"""
import json
import os
import threading
import time

from bridge import host_diagnostics, usb_link
from bridge.config import load_token, settings_path as default_settings_path
from bridge.edition import DATA_DIR_NAME

USB_RELAY_ENABLED_KEY = 'usb_relay_enabled'

STATE_DISABLED = 'disabled'
STATE_WAITING_DEVICE = 'waiting_device'
STATE_CONNECTING = 'connecting'
STATE_UNPAIRED = 'unpaired'
STATE_PAIRED = 'paired'
STATE_CONNECTED = 'connected'
STATE_PORT_BUSY = 'port_busy'
STATE_STOPPED = 'stopped'


def default_store_path():
    """Persistent paired-device store next to the long-term token."""
    root = os.environ.get('LOCALAPPDATA')
    if root:
        return os.path.join(root, DATA_DIR_NAME, 'usb_devices.json')
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, DATA_DIR_NAME, 'usb_devices.json')


def load_usb_relay_enabled(path=None):
    """Return the explicit USB relay preference (True/False) or None if unset."""
    path = path if path is not None else default_settings_path()
    if not path:
        return None
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            data = json.load(stream)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    value = data.get(USB_RELAY_ENABLED_KEY)
    return value if isinstance(value, bool) else None


def save_usb_relay_enabled(enabled, path=None):
    """Persist the USB relay opt-in/disable flag, preserving other settings."""
    path = path if path is not None else default_settings_path()
    if not path:
        return False
    try:
        data = {}
        try:
            with open(path, 'r', encoding='utf-8') as stream:
                loaded = json.load(stream)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
        data[USB_RELAY_ENABLED_KEY] = bool(enabled)
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        temporary = path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
        return True
    except Exception:
        return False


def _windows_espressif_ports():
    """COM ports of Espressif USB devices (VID 303A) via the registry.

    VID/PID is only a discovery hint, never authentication: a candidate port
    still has to speak the TouchUI protocol before it is considered usable.
    """
    try:
        import winreg
    except ImportError:
        return []
    ports = []
    try:
        usb = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r'SYSTEM\CurrentControlSet\Enum\USB')
    except OSError:
        return ports
    index = 0
    while True:
        try:
            name = winreg.EnumKey(usb, index)
            index += 1
        except OSError:
            break
        if not name.upper().startswith('VID_303A'):
            continue
        try:
            vendor = winreg.OpenKey(usb, name)
        except OSError:
            continue
        item = 0
        while True:
            try:
                instance = winreg.EnumKey(vendor, item)
                item += 1
            except OSError:
                break
            try:
                with winreg.OpenKey(vendor, instance + r'\Device Parameters') as params:
                    value, _kind = winreg.QueryValueEx(params, 'PortName')
                if isinstance(value, str) and value.upper().startswith('COM'):
                    ports.append(value)
            except OSError:
                continue
    return ports


def discover_ports():
    """Return candidate CDC-ACM serial ports (Espressif native USB)."""
    ports = []
    if os.name == 'nt':
        ports.extend(_windows_espressif_ports())
        try:
            from serial.tools import list_ports  # optional pyserial
            for info in list_ports.comports():
                if info.vid == 0x303A and info.device not in ports:
                    ports.append(info.device)
        except Exception:
            pass
        return ports
    try:
        names = sorted(os.listdir('/dev'))
    except OSError:
        return []
    for name in names:
        if name.startswith('cu.usbmodem'):
            ports.append('/dev/' + name)
    return ports


def _derive_state(snapshot):
    if not snapshot.get('alive'):
        if snapshot.get('probe_failed'):
            return 'probe_failed'
        return 'stopped'
    if not snapshot.get('transport_open'):
        return STATE_WAITING_DEVICE
    if snapshot.get('authenticated'):
        return STATE_CONNECTED
    if snapshot.get('paired_seen'):
        return STATE_PAIRED
    if snapshot.get('protocol_seen'):
        return STATE_UNPAIRED
    return STATE_CONNECTING


class UsbTouchDisplaySession(object):
    """Start/stop one relay and expose pairing actions to the UI.

    Kept for standalone pairing use and low-level tests.  The launcher uses
    ``UsbRelayManager`` so relay ownership outlives the pairing window.
    """

    def __init__(self, gateway_port=8080, gateway_host='127.0.0.1',
                 store_path=None, transport_factory=None, token_loader=None,
                 events=None, discover_ports_fn=None, probe_timeout=None,
                 clock=time.time, host_provider=None):
        self.gateway_port = gateway_port
        self.gateway_host = gateway_host
        self.host_provider = host_provider
        self.store_path = store_path or default_store_path()
        self.transport_factory = transport_factory or usb_link.open_serial
        self.token_loader = token_loader or load_token
        self.events = events
        self.discover_ports_fn = discover_ports_fn or discover_ports
        self.probe_timeout = probe_timeout
        self.clock = clock
        self._lock = threading.Lock()
        self._relay = None
        self._generation = 0
        self.port = None
        self.last_error = None

    @property
    def running(self):
        return self._relay is not None

    def start(self, port=None):
        """Open the serial port and start the relay; return True on success."""
        with self._lock:
            if self._relay is not None:
                return True
            self._generation += 1
            generation = self._generation
        try:
            token = self.token_loader()
        except (OSError, ValueError) as error:
            with self._lock:
                self.last_error = str(error)
            return False
        override = os.environ.get('TOUCHUI_USB_PORT')
        if port:
            candidates = [port]
        elif override:
            candidates = [override]
        else:
            try:
                candidates = list(self.discover_ports_fn())
            except Exception as error:
                candidates = []
                with self._lock:
                    self.last_error = str(error)
        last_error = None
        for candidate in candidates:
            try:
                transport = self.transport_factory(candidate)
            except Exception as error:
                last_error = str(error)
                continue
            relay = usb_link.UsbLinkRelay(
                transport,
                usb_link.GatewayForwarder(token, self.gateway_host,
                                          self.gateway_port),
                usb_link.DeviceStore(self.store_path),
                events=self.events,
                log=self._log,
                reopen=self._make_reopen(candidate),
                probe_timeout=self.probe_timeout,
                clock=self.clock,
                host_provider=self.host_provider)
            with self._lock:
                if self._generation != generation:
                    # stop() or another start() won while the port was opening.
                    try:
                        transport.close()
                    except Exception:
                        pass
                    return False
                if self._relay is not None:
                    # Another caller won the race; release the duplicate.
                    try:
                        transport.close()
                    except Exception:
                        pass
                    return True
                self._relay = relay
                self.port = candidate
                self.last_error = None
                relay.start()
            return True
        with self._lock:
            self.last_error = last_error or 'no USB touch display found'
        return False

    def _make_reopen(self, preferred):
        """Return a callable that reopens the CDC port after a device reset.

        Re-enumerating can briefly change or renumber the port, so the
        preferred path is tried first and discovery is repeated on failure.
        """
        def reopen():
            candidates = [preferred]
            try:
                discovered = list(self.discover_ports_fn())
            except Exception:
                discovered = []
            for port in discovered:
                if port not in candidates:
                    candidates.append(port)
            last_error = None
            for candidate in candidates:
                with self._lock:
                    if self._relay is None:
                        raise OSError('session stopped')
                try:
                    transport = self.transport_factory(candidate)
                    with self._lock:
                        if self._relay is None:
                            # Stop won the race while the port was opening.
                            try:
                                transport.close()
                            except Exception:
                                pass
                            raise OSError('session stopped')
                        self.port = candidate
                    return transport
                except Exception as error:
                    last_error = error
            raise last_error if last_error is not None else OSError('no port')
        return reopen

    def status(self):
        with self._lock:
            relay = self._relay
            port = self.port
            last_error = self.last_error
        if relay is None:
            return {'running': False, 'alive': False,
                    'state': STATE_WAITING_DEVICE if last_error else STATE_DISABLED,
                    'port': port, 'last_error': last_error,
                    'transport_open': False, 'protocol_seen': False,
                    'paired_seen': False, 'authenticated': False,
                    'device_id': None, 'probe_failed': False}
        snapshot = relay.snapshot()
        snapshot['running'] = True
        snapshot['port'] = port
        snapshot['last_error'] = last_error
        snapshot['state'] = _derive_state(snapshot)
        return snapshot

    def stop(self):
        with self._lock:
            self._generation += 1
            relay = self._relay
            self._relay = None
            self.port = None
        if relay is not None:
            relay.stop()

    def _log(self, name, **meta):
        if self.events is not None:
            try:
                self.events.log(name, **meta)
            except Exception:
                pass

    def pending(self):
        with self._lock:
            relay = self._relay
        return relay.pending_devices() if relay is not None else []

    def paired(self):
        with self._lock:
            relay = self._relay
        return relay.paired_devices() if relay is not None else \
            usb_link.DeviceStore(self.store_path).list()

    def confirm(self, device_id, label=''):
        with self._lock:
            relay = self._relay
        if relay is None:
            return False
        return relay.confirm_pairing(device_id, label)

    def revoke(self, device_id):
        with self._lock:
            relay = self._relay
        if relay is not None:
            if relay.revoke_device(device_id):
                return True
            if device_id in self.paired():
                # Relay not holding the record (for example after reconnect):
                # remove the record directly.
                return usb_link.DeviceStore(self.store_path).remove(device_id)
            return False
        return usb_link.DeviceStore(self.store_path).remove(device_id)


class UsbRelayManager(object):
    """Launcher-owned USB relay lifecycle supervisor.

    One manager owns at most one serial relay.  A small daemon supervisor
    starts/reopens the relay in the background with bounded retry/backoff,
    avoids blindly holding unrelated serial ports by requiring a bounded
    protocol handshake before claiming a candidate, and serializes lifecycle
    changes with a generation guard so a late open cannot overwrite a
    disable/shutdown.  It never kills processes, force-preempts a busy port
    or auto-approves an unknown device.
    """

    def __init__(self, gateway_port=8080, gateway_host='127.0.0.1',
                 store_path=None, settings_path=None, transport_factory=None,
                 token_loader=None, events=None, discover_ports_fn=None,
                 clock=time.time, probe_timeout=6.0, retry_min=0.5,
                 retry_max=5.0, incompatible_cooldown=30.0, host_probe=None,
                 diagnostics_interval_ready=4.0,
                 diagnostics_interval_degraded=1.0,
                 diagnostics_max_age=15.0,
                 diagnostics_failure_debounce=2):
        self.gateway_port = gateway_port
        self.gateway_host = gateway_host
        self.store_path = store_path or default_store_path()
        self.settings_path = (settings_path if settings_path is not None
                              else default_settings_path())
        self.transport_factory = transport_factory or usb_link.open_serial
        self.token_loader = token_loader or load_token
        self.events = events
        self.discover_ports_fn = discover_ports_fn or discover_ports
        self.clock = clock
        self.probe_timeout = float(probe_timeout)
        self.retry_min = max(0.02, float(retry_min))
        self.retry_max = max(self.retry_min, float(retry_max))
        self.incompatible_cooldown = max(0.0, float(incompatible_cooldown))
        self._pref = load_usb_relay_enabled(self.settings_path)
        self._manual = False
        self._paired_cache = bool(usb_link.DeviceStore(self.store_path).list())
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._supervisor = None
        self._session = None
        self._port = None
        self._state = STATE_DISABLED
        self._last_error = None
        self._device_id = None
        self._transport_open = False
        self._protocol_seen = False
        self._paired_seen = False
        self._authenticated = False
        self._retry_delay = self.retry_min
        self._next_attempt = 0.0
        self._port_cooldown = {}
        self._lifecycle_gen = 0
        # Phase 11: background host probe (Gateway health, SharpCap process,
        # adapter bridge) so the relay can answer host.diagnostics even while
        # the Gateway is unreachable.  None -> host layers stay unknown.
        self._diagnostics = None
        if host_probe is not None:
            self._diagnostics = host_diagnostics.HostDiagnosticsSampler(
                probe_fn=host_probe, interval_ready=diagnostics_interval_ready,
                interval_degraded=diagnostics_interval_degraded,
                max_age=diagnostics_max_age, clock=clock,
                log=self._log_signature,
                failure_debounce=diagnostics_failure_debounce)

    def _log_signature(self, name, **meta):
        self._log(name, **meta)

    def _host_snapshot(self):
        sampler = self._diagnostics
        if sampler is None:
            return None
        return sampler.snapshot()

    def diagnostics_snapshot(self):
        """Latest cached host probe snapshot (tests/diagnostics, no secrets)."""
        return self._host_snapshot()

    # -- public lifecycle API -------------------------------------------------

    @property
    def running(self):
        with self._lock:
            session = self._session
        return bool(session is not None and session.running)

    def start_auto(self):
        """Start the supervisor; active paired devices auto-restore."""
        with self._lock:
            if self._shutdown.is_set():
                return self._snapshot_locked()
            self._ensure_supervisor_locked()
            self._wake.set()
        return self.snapshot()

    def open_pairing(self):
        """Explicitly open the pairing UI, starting discovery if not disabled."""
        with self._lock:
            if self._shutdown.is_set():
                return self._snapshot_locked()
            if self._pref is False:
                return self._snapshot_locked()
            self._manual = True
            if self._next_attempt <= self.clock():
                self._next_attempt = 0.0
            self._ensure_supervisor_locked()
            self._wake.set()
        return self.snapshot()

    def set_enabled(self, enabled):
        """Persist and apply the user's explicit USB relay opt-in/disable."""
        enabled = bool(enabled)
        with self._lock:
            if self._shutdown.is_set():
                return self._snapshot_locked()
        if enabled:
            with self._lock:
                self._pref = True
                self._manual = True
                self._next_attempt = 0.0
                self._retry_delay = self.retry_min
                self._ensure_supervisor_locked()
                self._wake.set()
            save_usb_relay_enabled(True, self.settings_path)
            self._log('usb_relay_enabled')
            return self.snapshot()
        with self._lock:
            self._pref = False
            self._manual = False
            self._lifecycle_gen += 1
            session = self._session
            self._session = None
            self._port = None
            self._state = STATE_DISABLED
            self._last_error = None
            self._device_id = None
            self._transport_open = False
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
            self._next_attempt = 0.0
            self._retry_delay = self.retry_min
            self._wake.set()
        if self._diagnostics is not None:
            self._diagnostics.stop()
        if session is not None:
            self._stop_session(session)
        save_usb_relay_enabled(False, self.settings_path)
        self._log('usb_relay_disabled')
        return self.snapshot()

    def shutdown(self):
        """Stop the supervisor/relay and release our serial port.

        Paired records and the enabled preference are preserved for the next
        launcher start.  Only resources owned by this manager are touched.
        """
        with self._lock:
            self._shutdown.set()
            self._lifecycle_gen += 1
            self._wake.set()
            supervisor = self._supervisor
            session = self._session
            self._session = None
            self._port = None
            self._state = STATE_STOPPED
            self._last_error = None
            self._device_id = None
            self._transport_open = False
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
        if (supervisor is not None and supervisor.is_alive() and
                supervisor is not threading.current_thread()):
            supervisor.join(timeout=2.5)
        if self._diagnostics is not None:
            self._diagnostics.stop()
        if session is not None:
            self._stop_session(session)
        self._log('usb_relay_stopped')

    def snapshot(self):
        with self._lock:
            return self._snapshot_locked()

    def status(self):
        return self.snapshot()

    def pending(self):
        with self._lock:
            session = self._session
        if session is None:
            return []
        try:
            return session.pending()
        except Exception:
            return []

    def paired(self):
        with self._lock:
            session = self._session
        if session is not None:
            try:
                return session.paired()
            except Exception:
                pass
        return usb_link.DeviceStore(self.store_path).list()

    def confirm(self, device_id, label=''):
        with self._lock:
            session = self._session
        if session is None:
            return False
        if not session.confirm(device_id, label):
            return False
        with self._lock:
            self._pref = True
            self._manual = True
            self._paired_cache = True
            self._paired_seen = True
            self._last_error = None
        save_usb_relay_enabled(True, self.settings_path)
        self._log('usb_relay_paired')
        return True

    def revoke(self, device_id):
        with self._lock:
            session = self._session
        removed = False
        if session is not None:
            try:
                removed = session.revoke(device_id)
            except Exception:
                removed = False
        if not removed:
            removed = usb_link.DeviceStore(self.store_path).remove(device_id)
        if removed:
            with self._lock:
                if self._device_id == device_id:
                    self._paired_seen = False
                    self._authenticated = False
                    self._device_id = None
                self._paired_cache = bool(
                    usb_link.DeviceStore(self.store_path).list())
                # Keep the current launcher-owned relay alive long enough to
                # reject old authenticated requests and deliver the revoked
                # event when possible.  This is session-only; an explicit
                # disable preference still wins and a later launcher start
                # with no paired device and no pref returns to disabled.
                self._manual = True
            self._wake.set()
            self._log('usb_relay_revoked')
        return removed

    # -- supervisor -----------------------------------------------------------

    def _ensure_supervisor_locked(self):
        if self._diagnostics is not None:
            self._diagnostics.start()
        if self._supervisor is not None and self._supervisor.is_alive():
            return
        self._supervisor = threading.Thread(
            target=self._supervisor_loop, name='usb-relay-supervisor',
            daemon=True)
        self._supervisor.start()

    def _supervisor_loop(self):
        while not self._shutdown.is_set():
            try:
                delay = self._supervisor_step()
            except Exception as error:
                self._log('usb_relay_supervisor_error',
                          error=type(error).__name__)
                delay = self.retry_max
            if self._shutdown.is_set():
                break
            delay = max(0.02, float(delay))
            if self._wake.wait(delay):
                self._wake.clear()

    def _active_locked(self):
        if self._shutdown.is_set():
            return False
        if self._pref is False:
            return False
        if self._pref is True:
            return True
        return bool(self._manual or self._paired_cache)

    def _snapshot_locked(self):
        enabled = self._active_locked()
        state = self._state
        if not enabled:
            state = STATE_DISABLED
        elif self._shutdown.is_set():
            state = STATE_STOPPED
        session = self._session
        pending_count = 0
        if session is not None:
            try:
                pending_count = len(session.pending())
            except Exception:
                pending_count = 0
        try:
            paired_count = len(usb_link.DeviceStore(self.store_path).list())
        except Exception:
            paired_count = 0
        return {
            'enabled': enabled,
            'state': state,
            'port': self._port,
            'device_id': self._device_id,
            'last_error': self._last_error,
            'paired_count': paired_count,
            'pending_count': pending_count,
            'transport_open': self._transport_open,
            'protocol_seen': self._protocol_seen,
            'paired_seen': self._paired_seen,
            'authenticated': self._authenticated,
            'retry_in': max(0.0, self._next_attempt - self.clock()),
            'store_durable': self._store_durable(),
        }

    def _store_durable(self):
        try:
            summary = usb_link.DeviceStore(self.store_path).snapshot_durability()
        except Exception:
            return None
        return {
            'path_present': bool(summary.get('path_present')),
            'version': summary.get('version'),
            'device_count': int(summary.get('device_count') or 0),
            'last_error': summary.get('last_error'),
        }

    def _schedule_retry_locked(self, now):
        self._next_attempt = now + self._retry_delay
        self._retry_delay = min(self._retry_delay * 2.0, self.retry_max)

    def _candidates_locked(self, now):
        override = os.environ.get('TOUCHUI_USB_PORT')
        if override:
            raw = [override]
        else:
            try:
                raw = list(self.discover_ports_fn())
            except Exception:
                raw = []
        candidates = []
        for port in raw:
            until = self._port_cooldown.get(port, 0.0)
            if until and now < until:
                continue
            if port not in candidates:
                candidates.append(port)
        return candidates

    def _apply_status_locked(self, session, status):
        self._port = status.get('port') or session.port
        self._transport_open = bool(status.get('transport_open'))
        self._protocol_seen = bool(status.get('protocol_seen'))
        self._paired_seen = bool(status.get('paired_seen'))
        self._authenticated = bool(status.get('authenticated'))
        self._device_id = status.get('device_id')
        if not status.get('alive') or not self._transport_open:
            self._state = STATE_WAITING_DEVICE
            if not status.get('alive') and not status.get('probe_failed'):
                self._last_error = 'relay_stopped'
            elif not self._transport_open:
                self._last_error = 'device_disconnected'
            return
        if self._authenticated:
            self._state = STATE_CONNECTED
        elif self._paired_seen:
            self._state = STATE_PAIRED
        elif self._protocol_seen:
            self._state = STATE_UNPAIRED
        else:
            self._state = STATE_CONNECTING
        if self._state in (STATE_CONNECTED, STATE_PAIRED, STATE_UNPAIRED):
            self._last_error = None
            self._retry_delay = self.retry_min
            self._next_attempt = 0.0

    def _supervisor_step(self):
        now = self.clock()
        with self._lock:
            if self._shutdown.is_set():
                return 1.0
            active = self._active_locked()
            session = self._session
            gen = self._lifecycle_gen
            if not active:
                self._session = None
                self._port = None
                self._state = STATE_DISABLED
                self._last_error = None
                self._device_id = None
                self._transport_open = False
                self._protocol_seen = False
                self._paired_seen = False
                self._authenticated = False
                self._next_attempt = 0.0
                self._retry_delay = self.retry_min
            elif session is None:
                if now < self._next_attempt:
                    return max(0.02, self._next_attempt - now)
        if not active:
            if session is not None:
                self._stop_session(session)
            return 0.4

        if session is not None:
            status = session.status()
            stale = False
            drop_session = False
            with self._lock:
                if self._session is not session or self._lifecycle_gen != gen:
                    stale = True
                else:
                    self._apply_status_locked(session, status)
                    probe_failed = bool(status.get('probe_failed'))
                    alive = bool(status.get('alive'))
                    if probe_failed or not alive:
                        self._session = None
                        port = self._port
                        self._port = None
                        if port and probe_failed:
                            self._port_cooldown[port] = (
                                self.clock() + self.incompatible_cooldown)
                        self._state = STATE_WAITING_DEVICE
                        self._last_error = ('incompatible_device'
                                            if probe_failed else 'relay_stopped')
                        self._transport_open = False
                        self._protocol_seen = False
                        self._paired_seen = False
                        self._authenticated = False
                        self._device_id = None
                        self._retry_delay = self.retry_min
                        self._schedule_retry_locked(self.clock())
                        drop_session = True
                        delay = max(0.02, self._next_attempt - self.clock())
                    elif status.get('authenticated'):
                        delay = 0.25
                    elif status.get('state') == STATE_WAITING_DEVICE:
                        delay = 0.25
                    else:
                        delay = 0.2
            if stale:
                self._stop_session(session)
                return 0.05
            if drop_session:
                self._stop_session(session)
            return delay

        # No active session: try discovered candidates without holding the
        # manager lock across potentially blocking serial open calls.
        with self._lock:
            if self._shutdown.is_set() or not self._active_locked() or \
                    self._lifecycle_gen != gen:
                return 0.05
            now = self.clock()
            if now < self._next_attempt:
                return max(0.02, self._next_attempt - now)
            candidates = self._candidates_locked(now)
            if not candidates:
                self._state = STATE_WAITING_DEVICE
                self._transport_open = False
                self._protocol_seen = False
                self._paired_seen = False
                self._authenticated = False
                self._device_id = None
                if self._last_error not in ('incompatible_device',):
                    self._last_error = None
                self._schedule_retry_locked(now)
                return max(0.02, self._next_attempt - now)
            self._state = STATE_CONNECTING
        any_busy = False
        last_error = None
        for port in candidates:
            with self._lock:
                if self._shutdown.is_set() or not self._active_locked() or \
                        self._lifecycle_gen != gen:
                    return 0.05
            session = self._make_session()
            ok = False
            try:
                ok = session.start(port=port)
            except Exception as error:
                session.last_error = type(error).__name__
            if ok:
                stale = False
                with self._lock:
                    if (self._shutdown.is_set() or not self._active_locked() or
                            self._lifecycle_gen != gen or
                            self._session is not None):
                        stale = True
                    else:
                        self._session = session
                        self._port = port
                        self._state = STATE_CONNECTING
                        self._last_error = None
                        self._transport_open = True
                        self._protocol_seen = False
                        self._paired_seen = False
                        self._authenticated = False
                        self._device_id = None
                        self._next_attempt = 0.0
                        self._retry_delay = self.retry_min
                if stale:
                    self._stop_session(session)
                    return 0.05
                self._log('usb_relay_port_opened', port=port)
                return 0.2
            error = session.last_error or 'open failed'
            last_error = error
            if self._is_busy_error(error):
                any_busy = True
            self._log('usb_relay_open_failed', port=port, error=error)
        with self._lock:
            if self._shutdown.is_set() or self._lifecycle_gen != gen:
                return 0.05
            self._last_error = last_error
            self._state = STATE_PORT_BUSY if any_busy else STATE_WAITING_DEVICE
            self._transport_open = False
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
            self._device_id = None
            self._schedule_retry_locked(self.clock())
            return max(0.02, self._next_attempt - self.clock())

    def _make_session(self):
        return UsbTouchDisplaySession(
            gateway_port=self.gateway_port, gateway_host=self.gateway_host,
            store_path=self.store_path,
            transport_factory=self.transport_factory,
            token_loader=self.token_loader, events=self.events,
            discover_ports_fn=self.discover_ports_fn,
            probe_timeout=self.probe_timeout, clock=self.clock,
            host_provider=self._host_snapshot)

    @staticmethod
    def _is_busy_error(error):
        text = str(error or '').lower()
        return any(word in text for word in (
            'busy', 'denied', 'permission', 'access', 'cannot open',
            'in use', 'exclusive', 'lock'))

    def _stop_session(self, session):
        try:
            session.stop()
        except Exception as error:
            self._log('usb_relay_stop_error', error=type(error).__name__)

    def _log(self, name, **meta):
        if self.events is not None:
            try:
                self.events.log(name, **meta)
            except Exception:
                pass
