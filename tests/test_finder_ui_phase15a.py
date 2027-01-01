"""Phase 15A simulator bench: fixtures and deterministic baseline repros.

All tests here are L1 simulation only.  They use in-memory serial transports,
an isolated loopback HTTP server on an ephemeral port, a simulated UI
dispatcher and a recording fake ASCOM mount.  No real serial port, existing
Gateway/adapter service, camera, mount, profile or credential is touched.

The two ``test_repro_*`` tests pin current baseline defects discovered in
Phase 15A.  They are expected to change into safety assertions when Phase 15B
implements the preemptible STOP path.
"""
import http.server
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path

import bridge.mount as mount_module
import bridge.usb_link as usb_link
from bridge.core import BridgeError

ROOT = Path(__file__).resolve().parents[1]


def _now_s():
    """15R4B-7: high-resolution host clock in seconds for fake-gateway/mount
    event stamps (Windows time.monotonic() ticks at 15.625 ms, so a 1 ms
    STOP chain produced equal stamps and strict order checks failed)."""
    if sys.platform == 'win32':
        return time.perf_counter_ns() / 1e9
    return time.monotonic()


TOKEN = 'phase15a-sim-token-0123456789abcdef'
DEVICE_ID = 'phase15a-sim-device-0001'
SECRET = b'\x5a' * 32
EVIDENCE_DIR = os.environ.get('PHASE15A_EVIDENCE_DIR')


def write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


# --- L1 fixture: bidirectional scripted serial ------------------------------

class ScriptedSerialTransport(object):
    """In-memory serial transport with scripted reads, writes and reconnects.

    - feed() returns arbitrary byte chunks (fragments / half frames).
    - pause_reads()/resume_reads() stop and release the read side.
    - feed_later(event, ...) delivers a late chunk only after an Event.
    - script error tuples raise on read (for reconnect/reopen).
    - write_fragment_size splits outgoing writes for peer-side reassembly.
    """

    def __init__(self, name='serial', write_fragment_size=None):
        self.name = name
        self.write_fragment_size = write_fragment_size
        self._condition = threading.Condition()
        self._reads = deque()
        self._reads_enabled = True
        self.closed = False
        self.read_calls = 0
        self.write_calls = 0
        self.writes = []
        self.sent_chunks = []

    def feed(self, *items):
        with self._condition:
            self._reads.extend(items)
            self._condition.notify_all()

    def feed_later(self, event, *items, timeout=5.0):
        def deliver():
            if event.wait(timeout):
                self.feed(*items)
        thread = threading.Thread(target=deliver, name=self.name + '-late',
                                  daemon=True)
        thread.start()
        return thread

    def pause_reads(self):
        with self._condition:
            self._reads_enabled = False
            self._condition.notify_all()

    def resume_reads(self):
        with self._condition:
            self._reads_enabled = True
            self._condition.notify_all()

    def pending_reads(self):
        with self._condition:
            return len(self._reads)

    def wait_pending_empty(self, timeout=3.0):
        with self._condition:
            return self._condition.wait_for(lambda: not self._reads, timeout)

    def read(self, timeout=0.1):
        deadline = _now_s() + max(0.0, timeout)
        with self._condition:
            self.read_calls += 1
            while True:
                if self._reads_enabled and self._reads:
                    item = self._reads.popleft()
                    self._condition.notify_all()
                    break
                if self.closed:
                    raise OSError('scripted serial closed')
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return b''
                self._condition.wait(remaining)
        if isinstance(item, tuple):
            if item and item[0] == 'error':
                raise item[1]
            raise ValueError('unsupported scripted read item')
        return bytes(item)

    def write(self, data):
        data = bytes(data)
        if self.write_fragment_size:
            size = int(self.write_fragment_size)
            fragments = [data[index:index + size]
                         for index in range(0, len(data), size)]
        else:
            fragments = [data]
        with self._condition:
            self.write_calls += 1
            self.writes.append(data)
            self.sent_chunks.extend(fragments)
            self._condition.notify_all()

    def wait_writes(self, count, timeout=3.0):
        with self._condition:
            return self._condition.wait_for(lambda: len(self.writes) >= count,
                                            timeout)

    def sent_bytes(self):
        with self._condition:
            return b''.join(self.sent_chunks)

    def close(self):
        with self._condition:
            self.closed = True
            self._reads.clear()
            self._condition.notify_all()


# --- L1 fixture: isolated loopback HTTP barrier -----------------------------

class BlockingGateway(object):
    """Isolated loopback Gateway with an Event barrier for chosen commands."""

    def __init__(self, blocked=()):
        self.blocked = set(blocked)
        self._condition = threading.Condition()
        self.calls = []
        self.events = []
        self._entered = {}
        self._gates = {}
        self._released_at = {}
        for command in self.blocked:
            self._entered[command] = threading.Event()
            self._gates[command] = threading.Event()
        gateway = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, document):
                body = json.dumps(document, separators=(',', ':')).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == '/health':
                    self._reply(200, {'ok': True, 'build': 'phase15a-sim'})
                    return
                self._reply(404, {'error': 'not found'})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length)
                try:
                    document = json.loads(raw.decode('utf-8'))
                except (ValueError, UnicodeDecodeError):
                    self._reply(400, {'error': 'invalid JSON'})
                    return
                command = document.get('command') if isinstance(document, dict) else None
                authorized = (isinstance(document, dict) and
                              document.get('token') == TOKEN)
                entered_at = _now_s()
                with gateway._condition:
                    gateway.calls.append({
                        'command': command, 'path': self.path,
                        'authorized': authorized, 'entered_at': entered_at})
                    gateway.events.append({
                        'event': 'http_enter', 'command': command,
                        'at': entered_at, 'authorized': authorized})
                    gateway._condition.notify_all()
                if not authorized or self.path != '/api/command':
                    self._reply(401, {'error': 'unauthorized'})
                    return
                blocked_here = command in gateway.blocked
                if blocked_here:
                    gateway._entered[command].set()
                    gateway._gates[command].wait(10.0)
                finished_at = _now_s()
                with gateway._condition:
                    gateway.events.append({
                        'event': 'http_reply', 'command': command,
                        'at': finished_at, 'blocked': blocked_here})
                    gateway._condition.notify_all()
                self._reply(200, {'id': document.get('id'),
                                  'ok': True,
                                  'result': {'sim_command': command,
                                             'blocked_until_release': blocked_here}})

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, name='phase15a-http',
            daemon=True)
        self.thread.start()

    def wait_entered(self, command, timeout=3.0):
        gate = self._entered.get(command)
        if gate is None:
            raise KeyError(command)
        return gate.wait(timeout)

    def release(self, command):
        with self._condition:
            self._released_at[command] = _now_s()
            self.events.append({'event': 'barrier_release', 'command': command,
                                'at': self._released_at[command]})
            self._condition.notify_all()
        gate = self._gates.get(command)
        if gate is not None:
            gate.set()

    def wait_event(self, event_name, command=None, timeout=3.0):
        deadline = _now_s() + timeout
        with self._condition:
            while True:
                for item in self.events:
                    if item.get('event') == event_name and (
                            command is None or item.get('command') == command):
                        return True
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)

    def commands(self):
        with self._condition:
            return [call['command'] for call in self.calls]

    def snapshot(self):
        with self._condition:
            return {'port': self.port,
                    'calls': [dict(item) for item in self.calls],
                    'events': [dict(item) for item in self.events]}

    def close(self):
        for gate in self._gates.values():
            gate.set()
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()


# --- L1 fixture: fake Dispatcher --------------------------------------------

class SimulatedDispatcher(object):
    """Single-thread dispatcher distinguishing queued from native-entered.

    ``events`` records queued/enter/return separately.  An ordinary callback
    can hold the single UI thread while another request is merely queued.
    """

    def __init__(self):
        self._queue = queue.Queue()
        self._condition = threading.Condition()
        self.events = []
        self._counter = 0
        self.thread = threading.Thread(
            target=self._run, name='phase15a-dispatcher', daemon=True)
        self.thread.start()

    def _record(self, kind, label, item_id):
        with self._condition:
            self.events.append({'kind': kind, 'label': label,
                                'id': item_id, 'at': _now_s()})
            self._condition.notify_all()

    def _run(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            item_id, label, callback, done, outcome = item
            self._record('enter', label, item_id)
            try:
                outcome['value'] = callback()
            except BaseException as error:  # propagated to invoke caller
                outcome['error'] = error
            finally:
                self._record('return', label, item_id)
                done.set()

    def invoke(self, callback):
        label = getattr(callback, '__name__', callback.__class__.__name__)
        with self._condition:
            self._counter += 1
            item_id = self._counter
        self._record('queued', label, item_id)
        done = threading.Event()
        outcome = {}
        self._queue.put((item_id, label, callback, done, outcome))
        if not done.wait(5.0):
            raise TimeoutError('simulated dispatcher invoke timed out')
        if 'error' in outcome:
            raise outcome['error']
        return outcome.get('value')

    def wait_for(self, predicate, timeout=3.0):
        deadline = _now_s() + timeout
        with self._condition:
            while True:
                if predicate(list(self.events)):
                    return True
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)

    def snapshot(self):
        with self._condition:
            return [dict(item) for item in self.events]

    def close(self):
        self._queue.put(None)
        self.thread.join(timeout=2.0)


# --- L1 fixture: recording fake ASCOM mount ---------------------------------

class Phase15FakeAscom(object):
    def __init__(self, mount):
        self._mount = mount
        self.Name = 'Phase15A Simulated ASCOM Mount'
        self.Description = 'Phase15A isolated simulator'
        self.DriverInfo = 'Phase15A.SimMount, Version=1.0.0.0'
        self.DriverVersion = '1.0.0.0'
        self.Connected = True
        self.CanSlewAsync = True
        self.CanSync = True
        self.CanSetTracking = True
        self.CanMoveAxis = True
        self.CanParkUnpark = True
        self.EquatorialSystem = 'Topocentric'
        self.AlignmentMode = 'GermanPolar'
        self.SiteLatitude = 0.0
        self.SiteLongitude = 0.0

    def GetType(self):
        return 'SharpCap.MountProxy.ASCOM.MountInterceptionProxy'


class Phase15FakeEpoch(object):
    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


class Phase15FakePosition(object):
    def __init__(self, ra, dec, epoch, normalize):
        self.RightAscension = ra
        self.Declination = dec
        self.Epoch = epoch
        self.normalize = normalize

    def AdjustToEpoch(self, epoch, normalize):
        return Phase15FakePosition(self.RightAscension + 0.5,
                                   self.Declination + 0.5, epoch, normalize)


class Phase15FakeMount(object):
    """Records every native method call, argument, order and Tracking write.

    Supports raising read properties, unknown (None) state and explicit
    device-generation changes.  No native ASCOM object is used.
    """

    def __init__(self, name='Phase15A Sim Mount', tracking=True, slewing=False,
                 generation=1):
        self._lock = threading.RLock()
        self.events = []
        self._sequence = 0
        self.generation = generation
        self.Name = name
        self.MountType = 'Equatorial'
        self.HardwareType = 'Telescope'
        self.AscomMount = Phase15FakeAscom(self)
        self.Connected = True
        self.IsConnected = True
        self.RA = 10.0
        self.Dec = 20.0
        self.Epoch = Phase15FakeEpoch('JNOW')
        self.Parked = False
        self.CanGoto = True
        self.CanSync = True
        self.CanParkUnpark = True
        self.CanMoveAxis = True
        self.SiderealTime = 0.0
        self._tracking = bool(tracking)
        self._tracking_read_mode = 'bool'
        self._tracking_exception = RuntimeError('simulated Tracking read failure')
        self._slewing_state = bool(slewing)
        self._slewing_read_mode = 'bool'
        self._slewing_exception = RuntimeError('simulated Slewing read failure')
        self.clear_tracking_on_stop = False
        self.stop_leaves_slewing = False
        self.stop_calls = 0
        self.sync_calls = []
        self.move_axis_calls = []
        self.start_calls = []
        self.tracking_writes = []

    def _record(self, kind, name, *args, **details):
        with self._lock:
            self._sequence += 1
            self.events.append({'seq': self._sequence, 'kind': kind,
                                'name': name, 'args': list(args),
                                'generation': self.generation,
                                'at': _now_s(), **details})

    def native_events(self):
        with self._lock:
            return [dict(item) for item in self.events]

    def methods(self, name=None):
        with self._lock:
            return [item['name'] for item in self.events
                    if item['kind'] == 'method' and
                    (name is None or item['name'] == name)]

    def arguments(self, name):
        with self._lock:
            return [item['args'] for item in self.events
                    if item['kind'] == 'method' and item['name'] == name]

    @property
    def Tracking(self):
        mode = self._tracking_read_mode
        if mode == 'raise':
            self._record('property_error', 'Tracking.read')
            raise self._tracking_exception
        value = None if mode == 'none' else bool(self._tracking)
        self._record('property', 'Tracking.read', value)
        return value

    @Tracking.setter
    def Tracking(self, value):
        value = bool(value)
        self.tracking_writes.append(value)
        self._record('method', 'Tracking.write', value)
        self._tracking = value

    @property
    def Slewing(self):
        mode = self._slewing_read_mode
        if mode == 'raise':
            self._record('property_error', 'Slewing.read')
            raise self._slewing_exception
        if mode == 'none':
            self._record('property', 'Slewing.read', None)
            return None
        self._record('property', 'Slewing.read', bool(self._slewing_state))
        return bool(self._slewing_state)

    @Slewing.setter
    def Slewing(self, value):
        self._slewing_state = bool(value)

    def Stop(self):
        self.stop_calls += 1
        self._record('method', 'Stop')
        if self.clear_tracking_on_stop:
            self._tracking = False
        if not self.stop_leaves_slewing:
            self._slewing_state = False

    def SyncTo(self, position):
        args = (getattr(position, 'RightAscension', None),
                getattr(position, 'Declination', None),
                str(getattr(position, 'Epoch', None)))
        self.sync_calls.append(position)
        self._record('method', 'SyncTo', *args)
        self.RA = getattr(position, 'RightAscension', self.RA)
        self.Dec = getattr(position, 'Declination', self.Dec)

    def StartSlewToAsync(self, position, token):
        self.start_calls.append((position, token))
        self._record('method', 'StartSlewToAsync', position.RightAscension,
                     position.Declination, str(position.Epoch))
        self._slewing_state = True
        return None

    def MoveAxis(self, axis, rate):
        self.move_axis_calls.append((axis, rate))
        self._record('method', 'MoveAxis', axis, rate)
        self._slewing_state = bool(rate)

    def new_generation(self):
        with self._lock:
            self.generation += 1
            self._record('generation', 'generation')
            return self.generation

    def set_read_failure(self, name, enabled=True):
        if name == 'Slewing':
            self._slewing_read_mode = 'raise' if enabled else 'bool'
        elif name == 'Tracking':
            self._tracking_read_mode = 'raise' if enabled else 'bool'
        else:
            raise ValueError(name)


class Phase15FakeMountCollection(object):
    def __init__(self, mount):
        self.SelectedMount = mount


class Phase15FakeApplication(object):
    def __init__(self, mount, dispatcher=None):
        self.Mounts = Phase15FakeMountCollection(mount)
        self.SelectedCamera = None
        self.Dispatcher = dispatcher


# --- helpers ----------------------------------------------------------------

def request_frame(seq, command, params=None):
    request = {
        'device_id': DEVICE_ID,
        'method': 'POST',
        'path': '/api/command',
        'body': {'command': command, 'params': params or {}},
        'headers': {},
    }
    return usb_link.encode_request(seq, DEVICE_ID, request, SECRET)


def decode_relay_responses(transport):
    responses = []
    decoder = usb_link.FrameDecoder()
    for payload in decoder.feed(transport.sent_bytes()):
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=SECRET)
        parsed = json.loads(body.decode('utf-8')) if body else None
        responses.append({'type': frame_type, 'seq': seq, 'flags': flags,
                          'body': parsed})
    return responses


class Phase15ASimulationTests(unittest.TestCase):
    def _start_relay(self, first, second=None, blocked=()):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name,
                                                  'usb_devices.json'))
        store.add(DEVICE_ID, 'Phase15A simulator', SECRET)
        gateway = BlockingGateway(blocked=blocked)
        forwarder = usb_link.GatewayForwarder(
            TOKEN, '127.0.0.1', gateway.port, timeout=5.0)
        logs = []
        reopen = (lambda: second) if second is not None else None
        relay = usb_link.UsbLinkRelay(
            first, forwarder, store, reopen=reopen,
            log=lambda name, **kwargs: logs.append((name, dict(kwargs))))
        self.addCleanup(relay.stop)
        self.addCleanup(gateway.close)
        self.addCleanup(first.resume_reads)
        if second is not None:
            self.addCleanup(second.resume_reads)
        relay.start()
        return relay, gateway, logs

    def _controller(self, mount, dispatcher):
        app = Phase15FakeApplication(mount, dispatcher)
        controller = mount_module.MountController(app, dispatcher.invoke)
        self.addCleanup(controller.close)
        return controller, app

    # -- fixture + serial tests ---------------------------------------------

    def test_scripted_serial_fragmented_half_frame_is_not_processed_early(self):
        transport = ScriptedSerialTransport('half-frame',
                                            write_fragment_size=7)
        _relay, gateway, _logs = self._start_relay(transport)
        wire = request_frame(11, 'camera.get')
        half = len(wire) // 2
        transport.feed(wire[:half])
        self.assertTrue(transport.wait_pending_empty())
        # Even with the first half consumed, no complete frame exists yet.
        self.assertFalse(gateway.wait_event('http_enter', timeout=0.15))
        self.assertEqual(gateway.commands(), [])
        self.assertEqual(transport.writes, [])
        transport.feed(wire[half:])
        self.assertTrue(gateway.wait_event('http_enter', 'camera.get'))
        self.assertTrue(transport.wait_writes(1))
        responses = decode_relay_responses(transport)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]['seq'], 11)
        self.assertEqual(responses[0]['body']['status'], 200)
        # Peer-side half-frame: outgoing bytes are split into 7-byte chunks;
        # a decoder only emits the response after the final chunk arrives.
        chunks = list(transport.sent_chunks)
        self.assertGreater(len(chunks), 1)
        peer = usb_link.FrameDecoder()
        frames = []
        for index, chunk in enumerate(chunks):
            decoded = peer.feed(chunk)
            if index < len(chunks) - 1:
                self.assertEqual(decoded, [])
            frames.extend(decoded)
        self.assertEqual(len(frames), 1)
        write_evidence('fixture_serial_half_frame.json', {
            'input_bytes': len(wire), 'first_half_bytes': half,
            'outgoing_chunks': len(chunks), 'responses': len(responses),
            'gateway_events': gateway.snapshot()['events'],
        })

    def test_scripted_serial_stop_reading_late_and_reconnect(self):
        first = ScriptedSerialTransport('first')
        second = ScriptedSerialTransport('second')
        relay, gateway, logs = self._start_relay(first, second=second)
        first.pause_reads()
        first.feed(request_frame(21, 'camera.get'))
        self.assertEqual(first.pending_reads(), 1)
        self.assertFalse(gateway.wait_event('http_enter', timeout=0.15))
        first.resume_reads()
        self.assertTrue(gateway.wait_event('http_enter', 'camera.get'))
        self.assertTrue(first.wait_writes(1))
        self.assertEqual(decode_relay_responses(first)[0]['seq'], 21)

        late_event = threading.Event()
        first.feed_later(late_event, request_frame(22, 'scope.status'))
        self.assertFalse(gateway.wait_event('http_enter', 'scope.status',
                                            timeout=0.15))
        late_event.set()
        self.assertTrue(gateway.wait_event('http_enter', 'scope.status'))
        self.assertTrue(first.wait_writes(2))

        # Reconnect: simulated read error triggers reopen to the second port.
        first.feed(('error', OSError('simulated unplug')))
        deadline = _now_s() + 3.0
        while _now_s() < deadline and not any(
                name == 'usb_link_reopened' for name, _kw in logs):
            time.sleep(0.01)
        self.assertTrue(any(name == 'usb_link_reopened' for name, _kw in logs))
        self.assertTrue(relay.snapshot()['transport_open'])
        second.feed(request_frame(23, 'camera.get'))
        self.assertTrue(second.wait_writes(1))
        self.assertEqual(decode_relay_responses(second)[0]['seq'], 23)
        write_evidence('fixture_serial_controls.json', {
            'logs': [name for name, _kw in logs],
            'gateway_commands': gateway.commands(),
            'first_writes': len(first.writes),
            'second_writes': len(second.writes),
        })

    def test_scripted_serial_same_seq_timing_attribution_across_reconnect(self):
        first = ScriptedSerialTransport('first')
        second = ScriptedSerialTransport('second')
        relay, gateway, logs = self._start_relay(first, second=second)
        first.feed(request_frame(7, 'camera.get'))
        self.assertTrue(first.wait_writes(1))
        before = relay.timing_snapshot(limit=32)
        first.feed(('error', OSError('simulated unplug')))
        deadline = _now_s() + 3.0
        while _now_s() < deadline and not any(
                name == 'usb_link_reopened' for name, _kw in logs):
            time.sleep(0.01)
        second.feed(request_frame(7, 'scope.status'))
        self.assertTrue(second.wait_writes(1))
        after = relay.timing_snapshot(limit=32)
        # Baseline: timing records are keyed on the 16-bit seq only.  The
        # second session's seq 7 overwrote the first record; no transport
        # epoch or connection generation is stored in the timing record.
        self.assertEqual([record['seq'] for record in before], [7])
        self.assertEqual([record['seq'] for record in after], [7])
        self.assertEqual(after[0]['kind'], 'command')
        self.assertNotIn('transport_epoch', after[0])
        self.assertNotIn('generation', after[0])
        write_evidence('fixture_serial_seq_attribution.json', {
            'before': before, 'after': after,
            'transport_epoch': relay._transport_epoch,
            'gateway_commands': gateway.commands(),
        })

    # -- repro (a): ordinary request occupies the chain ----------------------

    def test_repro_ordinary_request_blocks_second_request_in_relay(self):
        transport = ScriptedSerialTransport('ordinary-block')
        relay, gateway, _logs = self._start_relay(
            transport, blocked=('sky.annotation.targets',))
        ordinary_wire = request_frame(41, 'sky.annotation.targets')
        second_wire = request_frame(42, 'camera.get')
        transport.feed(ordinary_wire)
        self.assertTrue(gateway.wait_entered('sky.annotation.targets'))
        entered_at = gateway.snapshot()['events'][0]['at']
        self.assertFalse(gateway.wait_event('http_reply',
                                            'sky.annotation.targets',
                                            timeout=0.05))
        # The relay read loop is synchronously inside the ordinary forward.
        # Feed a second complete request while the barrier is still closed.
        second_fed_at = _now_s()
        transport.feed(second_wire[:len(second_wire) // 2])
        transport.feed(second_wire[len(second_wire) // 2:])
        self.assertEqual(transport.pending_reads(), 2)
        self.assertEqual(gateway.commands(), ['sky.annotation.targets'])
        self.assertEqual(decode_relay_responses(transport), [])
        # Hold the ordinary barrier closed and verify the second request is
        # still absent from the Gateway; it stays in the serial queue.
        second_entered_while_blocked = gateway.wait_event(
            'http_enter', 'camera.get', timeout=0.25)
        while_blocked = {
            'ordinary_entered_at': entered_at,
            'second_fed_at': second_fed_at,
            'second_chunks_pending_in_serial': transport.pending_reads(),
            'gateway_commands_while_blocked': gateway.commands(),
            'relay_responses_while_blocked': 0,
            'probe_window_ms': 250,
            'second_entered_during_probe_window': second_entered_while_blocked,
        }
        self.assertFalse(second_entered_while_blocked)
        release_at = _now_s()
        gateway.release('sky.annotation.targets')
        self.assertTrue(gateway.wait_event('http_enter', 'camera.get'))
        self.assertTrue(transport.wait_writes(2))
        snapshot = gateway.snapshot()
        events = snapshot['events']
        by_kind = {}
        for event in events:
            by_kind.setdefault((event['event'], event.get('command')), []).append(event)
        second_enter = by_kind[('http_enter', 'camera.get')][0]['at']
        released = by_kind[('barrier_release', 'sky.annotation.targets')][0]['at']
        self.assertEqual(gateway.commands(),
                         ['sky.annotation.targets', 'camera.get'])
        self.assertGreaterEqual(second_enter, released)
        responses = decode_relay_responses(transport)
        self.assertEqual([item['seq'] for item in responses], [41, 42])
        self.assertEqual([item['body']['status'] for item in responses],
                         [200, 200])
        write_evidence('repro_ordinary_occupancy.json', {
            'timeline': events,
            'while_blocked': while_blocked,
            'release_at': release_at,
            'second_request_http_enter_at': second_enter,
            'delay_second_http_enter_ms': round((second_enter - second_fed_at) * 1000, 3),
            'second_entered_after_release': bool(second_enter >= released),
            'response_seqs': [item['seq'] for item in responses],
            'response_statuses': [item['body']['status'] for item in responses],
            'note': 'Baseline relay reads and forwards synchronously in _read_loop; '
                    'second request stays in the serial queue until ordinary HTTP returns.',
        })

    # -- repro (b): Slewing exception / None misread as stopped --------------

    def test_repro_slewing_read_exception_misread_as_stopped(self):
        mount = Phase15FakeMount(tracking=True, slewing=True)
        mount.stop_leaves_slewing = True
        mount.set_read_failure('Slewing', True)
        dispatcher = SimulatedDispatcher()
        self.addCleanup(dispatcher.close)
        controller, app = self._controller(mount, dispatcher)
        result = controller.stop({})
        snapshot = mount_module.read_mount_snapshot(app)
        # Phase 15B safety fix: a raising Slewing readback must never confirm
        # stop.  The old baseline returned stopped=True/cancelled here.
        self.assertFalse(result['stopped'])
        self.assertTrue(result['unconfirmed'])
        self.assertEqual(result['state'], 'stopping')
        self.assertEqual(result['reason'], 'slewing_unreadable')
        self.assertIsNone(snapshot['state']['slewing'])
        self.assertFalse(snapshot['state']['slewing_readable'])
        self.assertFalse(snapshot['connection']['slewing_readable'])
        self.assertIsNone(snapshot['connection']['slewing'])
        self.assertEqual(mount.stop_calls, 1)
        write_evidence('repro_slewing_exception.json', {
            'stop_result': {'state': result['state'],
                            'stopped': result['stopped'],
                            'stop_call_ms': result.get('stop_call_ms'),
                            'observe_ms': result.get('observe_ms')},
            'snapshot_state_slewing': snapshot['state']['slewing'],
            'connection_slewing': snapshot['connection']['slewing'],
            'connection_slewing_readable': snapshot['connection']['slewing_readable'],
            'native_events': mount.native_events(),
            'phase15a_baseline_defect': 'stopped=True with unreadable Slewing',
            'phase15b_fixed': 'stopped=False/unconfirmed; unknown read never confirms stop',
        })

    def test_repro_slewing_none_also_collapses_to_false(self):
        mount = Phase15FakeMount(tracking=True, slewing=False)
        mount._slewing_read_mode = 'none'
        dispatcher = SimulatedDispatcher()
        self.addCleanup(dispatcher.close)
        controller, app = self._controller(mount, dispatcher)
        result = controller.stop({})
        snapshot = mount_module.read_mount_snapshot(app)
        # Phase 15B safety fix: None is unknown, not False.  The old baseline
        # coerced it to False with readable=True and reported stopped.
        self.assertFalse(result['stopped'])
        self.assertTrue(result['unconfirmed'])
        self.assertEqual(result['state'], 'stopping')
        self.assertEqual(result['reason'], 'slewing_unreadable')
        self.assertFalse(snapshot['connection']['slewing_readable'])
        self.assertIsNone(snapshot['connection']['slewing'])
        self.assertIsNone(snapshot['state']['slewing'])
        self.assertFalse(snapshot['state']['slewing_readable'])
        write_evidence('repro_slewing_none.json', {
            'stop_result': {'state': result['state'],
                            'stopped': result['stopped']},
            'connection_slewing': snapshot['connection']['slewing'],
            'connection_slewing_readable': snapshot['connection']['slewing_readable'],
            'state_slewing': snapshot['state']['slewing'],
            'native_events': mount.native_events(),
            'phase15a_baseline_defect': 'None read became False with readable=True',
            'phase15b_fixed': 'None stays unknown/unreadable; stopped=False/unconfirmed',
        })

    def test_fake_mount_records_calls_tracking_writes_and_generation(self):
        mount = Phase15FakeMount(tracking=True, slewing=True)
        mount.clear_tracking_on_stop = True
        dispatcher = SimulatedDispatcher()
        self.addCleanup(dispatcher.close)
        controller, app = self._controller(mount, dispatcher)
        result = controller.stop({})
        self.assertTrue(result['stopped'])
        self.assertEqual(mount.methods('Stop'), ['Stop'])
        self.assertEqual(mount.tracking_writes, [True])
        methods = [item['name'] for item in mount.native_events()
                   if item['kind'] in ('method', 'property_error')]
        self.assertIn('Stop', methods)
        self.assertIn('Tracking.write', methods)
        self.assertLess(methods.index('Stop'), methods.index('Tracking.write'))
        self.assertEqual(mount.generation, 1)
        mount.new_generation()
        replacement = Phase15FakeMount(name=mount.Name, generation=2)
        self.assertNotEqual(
            mount_module.device_key(mount_module.mount_identity(mount)),
            mount_module.device_key(mount_module.mount_identity(replacement)))
        write_evidence('fixture_fake_mount.json', {
            'stop_result': result['stopped'],
            'stop_calls': mount.stop_calls,
            'tracking_writes': mount.tracking_writes,
            'native_events': mount.native_events(),
            'generation_after_change': mount.generation,
        })

    # -- adapter boundary: Dispatcher queued vs native-entered ---------------

    def test_dispatcher_distinguishes_queued_from_native_entered(self):
        mount = Phase15FakeMount(tracking=True, slewing=True)
        dispatcher = SimulatedDispatcher()
        self.addCleanup(dispatcher.close)
        controller, app = self._controller(mount, dispatcher)
        gate = threading.Event()
        ordinary_entered = threading.Event()

        def ordinary_blocker():
            ordinary_entered.set()
            gate.wait(3.0)

        ordinary_thread = threading.Thread(target=dispatcher.invoke,
                                           args=(ordinary_blocker,), daemon=True)
        ordinary_thread.start()
        self.assertTrue(ordinary_entered.wait(2.0))
        stop_result = {}

        def run_stop():
            try:
                stop_result['value'] = controller.stop({})
            except BaseException as error:
                stop_result['error'] = error

        stop_thread = threading.Thread(target=run_stop, daemon=True)
        stop_thread.start()
        self.assertTrue(dispatcher.wait_for(
            lambda events: any(item['label'] == 'do_stop' and
                               item['kind'] == 'queued' for item in events)))
        events = dispatcher.snapshot()
        self.assertFalse(any(item['label'] == 'do_stop' and
                             item['kind'] == 'enter' for item in events))
        self.assertEqual(mount.stop_calls, 0)
        queued_snapshot = {'events': events,
                           'stop_native_calls_while_ui_held': mount.stop_calls}
        gate.set()
        ordinary_thread.join(timeout=2.0)
        stop_thread.join(timeout=3.0)
        self.assertFalse(stop_thread.is_alive())
        self.assertNotIn('error', stop_result)
        events = dispatcher.snapshot()
        stop_index = next(index for index, item in enumerate(events)
                          if item['label'] == 'do_stop')
        self.assertTrue(any(item['label'] == 'do_stop' and item['kind'] == 'enter'
                            for item in events[stop_index:]))
        self.assertEqual(mount.stop_calls, 1)
        write_evidence('fixture_dispatcher_boundary.json', {
            'queued_while_ui_held': queued_snapshot,
            'events_after_release': events,
            'stop_result': {'stopped': stop_result['value']['stopped'],
                            'state': stop_result['value']['state']},
            'native_stop_calls': mount.stop_calls,
            'note': 'do_stop is queued while ordinary UI work holds the single '
                    'Dispatcher thread; native Stop enters only after release.',
        })

    # -- preserved baselines / closed product surface ------------------------

    def test_phase14r6c_invariants_and_closed_device_allowlist(self):
        usb_h = (ROOT / 'firmware' / 'main' / 'usb_link.h').read_text(
            encoding='utf-8')
        main_c = (ROOT / 'firmware' / 'main' / 'main.c').read_text(
            encoding='utf-8')
        self.assertTrue('#define LINK_RESP_BODY_MAX 16384' in usb_h)
        self.assertTrue('#define LINK_RESPONSE_SLOTS 17' in usb_h)
        self.assertTrue(
            'int display_pos = s_camera_page * FINDER_CAMERA_PAGE_SIZE + i;' in main_c)
        for forbidden in ('mount.stop', 'mount.sync', 'finder.stop', 'finder.sync'):
            self.assertNotIn(forbidden, usb_link.DEVICE_ALLOWED_COMMANDS)
        self.assertNotIn('mount.stop', usb_link.DEVICE_ALLOWED_COMMANDS)
        self.assertNotIn('mount.sync', usb_link.DEVICE_ALLOWED_COMMANDS)

    def test_source_facts_used_by_phase15a_report(self):
        usb_c = (ROOT / 'firmware' / 'main' / 'usb_link.c').read_text(
            encoding='utf-8')
        main_c = (ROOT / 'firmware' / 'main' / 'main.c').read_text(
            encoding='utf-8')
        # request lock taken/released (15R4B: via the H_TAKE/H_GIVE wrappers
        # that map to xSemaphoreTake/xSemaphoreGive in firmware builds)
        self.assertTrue('H_TAKE(s_req_lock, portMAX_DELAY);' in usb_c or
                        'xSemaphoreTake(s_req_lock, portMAX_DELAY);' in usb_c)
        self.assertTrue('H_GIVE(s_req_lock);' in usb_c or
                        'xSemaphoreGive(s_req_lock);' in usb_c)
        self.assertTrue('if (xQueueSend(s_cmd_queue, &cmd, 0) != pdTRUE)' in main_c)
        self.assertTrue('if (s_ui_pending) {' in main_c)
        self.assertTrue(
            'xTaskCreate(preview_task, "preview", 12288, NULL, 5, NULL)' in main_c)


if __name__ == '__main__':
    unittest.main()
