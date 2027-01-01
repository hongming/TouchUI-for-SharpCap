"""Phase 10 USB relay lifecycle tests (no real hardware or serial port)."""
import http.server
import json
import os
import queue
import tempfile
import threading
import time
import unittest

import bridge.usb_link as usb_link
from bridge.usb_session import (UsbRelayManager, load_usb_relay_enabled,
                                save_usb_relay_enabled)

TOKEN = 'usb-lifecycle-test-token-0123456789abcdef'
DEVICE_ID = 'p4-device-00000001'
SECRET = b'k' * 32


def wait_for(predicate, timeout=3.0, message='condition not reached'):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(message)


class FakeTransport(object):
    """In-memory serial transport with disconnect/write fault injection."""

    def __init__(self, name='COM4'):
        self.name = name
        self.inbound = queue.Queue()
        self.writes = []
        self.closed = False
        self.held = False
        self.fail_read = False
        self.fail_write = False
        self.close_count = 0
        self._lock = threading.Lock()

    def read(self, timeout=0.1):
        if self.fail_read:
            raise OSError('device disconnected')
        if self.closed:
            raise OSError('port closed')
        try:
            return self.inbound.get(timeout=timeout)
        except queue.Empty:
            return b''

    def write(self, data):
        if self.fail_write:
            raise OSError('write failed')
        if self.closed:
            raise OSError('port closed')
        with self._lock:
            self.writes.append(bytes(data))

    def close(self):
        with self._lock:
            if not self.closed:
                self.close_count += 1
            self.closed = True
            self.held = False


class FakeUsbBus(object):
    """Discovery + exclusive-open model for one or more fake USB CDC ports."""

    def __init__(self):
        self.ports = {}
        self.busy = set()
        self.open_calls = []
        self._lock = threading.Lock()

    def add(self, port, transport):
        with self._lock:
            self.ports[port] = transport

    def remove(self, port):
        with self._lock:
            self.ports.pop(port, None)

    def discover(self):
        with self._lock:
            return sorted(self.ports.keys())

    def open(self, port):
        with self._lock:
            self.open_calls.append((port, time.time()))
            if port in self.busy:
                raise OSError('Serial port busy: %s' % port)
            transport = self.ports.get(port)
            if transport is None:
                raise OSError('cannot open %s' % port)
            if getattr(transport, 'held', False):
                raise OSError('Serial port busy: %s' % port)
            transport.held = True
            transport.closed = False
            return transport


class DeviceEndpoint(object):
    """Device-side helper: send HELLO/requests and decode relay replies."""

    def __init__(self, transport, device_id=DEVICE_ID):
        self.transport = transport
        self.device_id = device_id
        self.decoder = usb_link.FrameDecoder()
        self.index = 0
        self.frames = []

    def pump(self):
        while self.index < len(self.transport.writes):
            chunk = self.transport.writes[self.index]
            self.index += 1
            self.frames.extend(self.decoder.feed(chunk))

    def next_frame(self, secret=None, timeout=6.0):
        # Windows retries a refused loopback connect for ~2 s before failing,
        # so a relay reply that reports Gateway-unavailable can take just over
        # 2 s; budget generous headroom without changing any assertion.
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.pump()
            if self.frames:
                return usb_link.parse_frame(self.frames.pop(0), secret=secret)
            time.sleep(0.01)
        raise AssertionError('no frame received')

    def send_hello(self, seq=1):
        self.transport.inbound.put(usb_link.encode_frame(
            usb_link.FRAME_HELLO, seq,
            json.dumps({'device_id': self.device_id, 'fw': 'test'}).encode()))

    def hello(self, seq=1):
        self.send_hello(seq)
        frame_type, _seq, _flags, body = self.next_frame()
        assert frame_type == usb_link.FRAME_RESP, frame_type
        return json.loads(body.decode('utf-8'))

    def send_request(self, secret, seq, method, path, body=None, headers=None):
        request = {'device_id': self.device_id, 'method': method,
                   'path': path, 'body': body, 'headers': headers or {}}
        self.transport.inbound.put(
            usb_link.encode_request(seq, self.device_id, request, secret))


class EventRecorder(object):
    def __init__(self):
        self.entries = []

    def log(self, name, **meta):
        self.entries.append((name, meta))


class FakeGateway(object):
    def __init__(self, port=0):
        self.calls = []
        calls = self.calls

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                calls.append(('GET', self.path))
                if self.headers.get('Authorization') != 'Bearer ' + TOKEN:
                    self.send_response(401)
                    self.end_headers()
                    return
                body = json.dumps({'ok': True}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length)
                try:
                    document = json.loads(raw.decode('utf-8'))
                except Exception:
                    document = {}
                calls.append(('POST', self.path, document.get('command')))
                if document.get('token') != TOKEN:
                    self.send_response(401)
                    self.end_headers()
                    return
                body = json.dumps({'ok': True, 'result': {}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class Server(http.server.ThreadingHTTPServer):
            allow_reuse_address = True

        self.server = Server(('127.0.0.1', port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)


class LifecycleBase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store_path = os.path.join(self.directory.name, 'usb_devices.json')
        self.settings_path = os.path.join(self.directory.name, 'settings.json')
        self.bus = FakeUsbBus()
        self.events = EventRecorder()
        self.managers = []

    def tearDown(self):
        for manager in reversed(self.managers):
            try:
                manager.shutdown()
            except Exception:
                pass

    def make_manager(self, store_path=None, settings_path=None, **kwargs):
        options = dict(
            store_path=store_path or self.store_path,
            settings_path=settings_path or self.settings_path,
            transport_factory=self.bus.open,
            discover_ports_fn=self.bus.discover,
            token_loader=lambda: TOKEN,
            events=self.events,
            probe_timeout=0.4,
            retry_min=0.02,
            retry_max=0.08,
            incompatible_cooldown=0.25)
        options.update(kwargs)
        manager = UsbRelayManager(**options)
        self.managers.append(manager)
        return manager

    def pair_device(self, manager, transport, label='Scope screen'):
        endpoint = DeviceEndpoint(transport)
        wait_for(lambda: any(port == 'COM4' for port, _ in self.bus.open_calls),
                 message='port not opened')
        endpoint.hello()
        wait_for(lambda: len(manager.pending()) == 1,
                 message='pending pairing not shown')
        code = manager.pending()[0]['code']
        self.assertTrue(manager.confirm(DEVICE_ID, label))
        frame_type, _seq, _flags, body = endpoint.next_frame()
        self.assertEqual(frame_type, usb_link.FRAME_EVENT)
        event = json.loads(body.decode('utf-8'))
        self.assertEqual(event['event'], 'paired')
        secret = bytes.fromhex(event['secret'])
        wait_for(lambda: DEVICE_ID in manager.paired(),
                 message='paired record missing')
        return endpoint, secret, code

    def authenticate(self, manager, endpoint, secret):
        endpoint.send_request(secret, 1, 'GET', '/health')
        frame_type, _seq, _flags, body = endpoint.next_frame(secret=secret)
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        reply = json.loads(body.decode('utf-8'))
        wait_for(lambda: manager.snapshot()['state'] == 'connected',
                 message='authenticated state not reached')
        return reply


class StartupAndPairingTests(LifecycleBase):
    def test_first_startup_without_opt_in_or_paired_device_does_not_scan(self):
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        status = manager.start_auto()
        self.assertFalse(status['enabled'])
        self.assertEqual(status['state'], 'disabled')
        time.sleep(0.12)
        self.assertEqual(self.bus.open_calls, [])
        self.assertFalse(transport.held)
        self.assertFalse(transport.closed)

    def test_paired_device_auto_restores_and_authenticates(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls, message='paired port not opened')
        wait_for(lambda: manager.snapshot()['state'] == 'connecting')
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired',
                 message='paired handshake state not reached')
        reply = self.authenticate(manager, endpoint, SECRET)
        self.assertEqual(reply['status'], 502)  # no Gateway in this test
        snapshot = manager.snapshot()
        self.assertTrue(snapshot['enabled'])
        self.assertTrue(snapshot['authenticated'])
        self.assertEqual(snapshot['paired_count'], 1)
        self.assertFalse(transport.closed)

    def test_unpaired_device_requires_manual_confirmation_and_persists_opt_in(self):
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        self.assertEqual(manager.snapshot()['state'], 'disabled')
        self.assertEqual(self.bus.open_calls, [])
        manager.open_pairing()
        wait_for(lambda: self.bus.open_calls, message='pairing port not opened')
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'unpaired',
                 message='unpaired state not reached')
        pending = manager.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['device_id'], DEVICE_ID)
        time.sleep(0.08)
        self.assertEqual(manager.paired(), {})
        self.assertFalse(usb_link.DeviceStore(self.store_path).list())
        self.assertIsNone(load_usb_relay_enabled(self.settings_path))
        self.assertTrue(manager.confirm(DEVICE_ID, 'Scope screen'))
        self.assertIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())
        self.assertTrue(load_usb_relay_enabled(self.settings_path))
        frame_type, _seq, _flags, body = endpoint.next_frame()
        self.assertEqual(frame_type, usb_link.FRAME_EVENT)
        secret = bytes.fromhex(json.loads(body.decode())['secret'])
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, secret)

    def test_pairing_window_close_does_not_stop_relay_and_reopen_does_not_duplicate(self):
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        manager.open_pairing()
        wait_for(lambda: self.bus.open_calls)
        endpoint, secret, _code = self.pair_device(manager, transport)
        self.authenticate(manager, endpoint, secret)
        # The pairing window is only a UI; closing it is represented by
        # leaving the manager running.  Reopening must not open a second port.
        manager.open_pairing()
        manager.open_pairing()
        self.assertEqual(len(self.bus.open_calls), 1)
        self.assertFalse(transport.closed)
        self.assertEqual(manager.snapshot()['state'], 'connected')
        endpoint.send_request(secret, 2, 'GET', '/health')
        reply = json.loads(endpoint.next_frame(secret=secret)[3].decode('utf-8'))
        self.assertEqual(reply['status'], 502)

    def test_explicit_disable_stops_relay_releases_port_and_preserves_record(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)
        manager.set_enabled(False)
        wait_for(lambda: transport.closed, message='port was not released')
        self.assertFalse(load_usb_relay_enabled(self.settings_path))
        self.assertEqual(manager.snapshot()['state'], 'disabled')
        self.assertFalse(manager.snapshot()['enabled'])
        self.assertIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())
        # Opening the pairing UI while explicitly disabled must not silently
        # re-enable or open the port.
        before = len(self.bus.open_calls)
        manager.open_pairing()
        time.sleep(0.1)
        self.assertEqual(len(self.bus.open_calls), before)
        self.assertEqual(manager.snapshot()['state'], 'disabled')
        # Explicit re-enable restores the authorized device.
        manager.set_enabled(True)
        self.assertTrue(load_usb_relay_enabled(self.settings_path))
        wait_for(lambda: len(self.bus.open_calls) > before,
                 message='re-enabled port not opened')
        endpoint2 = DeviceEndpoint(transport)
        endpoint2.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint2, SECRET)

    def test_disabled_preference_wins_over_existing_paired_record(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        save_usb_relay_enabled(False, self.settings_path)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        time.sleep(0.12)
        self.assertEqual(self.bus.open_calls, [])
        self.assertEqual(manager.snapshot()['state'], 'disabled')
        self.assertIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())


class PreferenceTests(unittest.TestCase):
    def test_usb_preference_round_trip_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'settings.json')
            with open(path, 'w', encoding='utf-8') as stream:
                json.dump({'ui_language': 'zh-TW', 'other': 7}, stream)
            self.assertIsNone(load_usb_relay_enabled(path))
            self.assertTrue(save_usb_relay_enabled(False, path))
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            self.assertEqual(data['ui_language'], 'zh-TW')
            self.assertEqual(data['other'], 7)
            self.assertFalse(data['usb_relay_enabled'])
            self.assertIs(load_usb_relay_enabled(path), False)
            self.assertTrue(save_usb_relay_enabled(True, path))
            self.assertIs(load_usb_relay_enabled(path), True)


class RecoveryTests(LifecycleBase):
    def test_unplug_and_replug_with_changed_com_port_recovers(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)
        transport.fail_read = True
        self.bus.remove('COM4')
        wait_for(lambda: manager.snapshot()['state'] == 'waiting_device',
                 message='unplug not reflected as waiting')
        replacement = FakeTransport('COM5')
        self.bus.add('COM5', replacement)
        wait_for(lambda: any(port == 'COM5' for port, _ in self.bus.open_calls),
                 message='re-enumerated COM port not discovered')
        wait_for(lambda: manager.snapshot()['port'] == 'COM5')
        endpoint2 = DeviceEndpoint(replacement)
        endpoint2.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired',
                 message='replugged device not paired')
        self.authenticate(manager, endpoint2, SECRET)

    def test_esp32_reboot_on_same_port_reconnects_and_keeps_pairing(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)
        # Device resets: old transport fails and is replaced on the same port.
        transport.fail_read = True
        replacement = FakeTransport('COM4')
        self.bus.add('COM4', replacement)
        wait_for(lambda: sum(1 for p, _ in self.bus.open_calls
                             if p == 'COM4') >= 2,
                 message='same port not reopened after reboot')
        wait_for(lambda: manager.snapshot()['state'] in ('connecting', 'waiting_device'))
        endpoint2 = DeviceEndpoint(replacement)
        endpoint2.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint2, SECRET)
        self.assertFalse(replacement.closed)

    def test_external_busy_port_backs_off_without_touching_external_owner(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        external = FakeTransport('COM4')
        external.held = True
        self.bus.add('COM4', external)
        self.bus.busy.add('COM4')
        manager = self.make_manager(retry_min=0.04, retry_max=0.12)
        manager.start_auto()
        wait_for(lambda: manager.snapshot()['state'] == 'port_busy',
                 message='busy state not shown')
        first_count = len(self.bus.open_calls)
        time.sleep(0.35)
        second_count = len(self.bus.open_calls)
        self.assertGreater(second_count, first_count)
        self.assertLess(second_count - first_count, 8)
        self.assertFalse(external.closed)
        self.assertTrue(external.held)
        self.assertEqual(external.close_count, 0)
        # External owner releases the port; manager recovers automatically.
        external.held = False
        self.bus.busy.discard('COM4')
        wait_for(lambda: len(self.bus.open_calls) > second_count)
        endpoint = DeviceEndpoint(external)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)

    def test_unrelated_esp32_candidate_is_released_after_probe_timeout(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        unrelated = FakeTransport('COM4')  # never sends TouchUI HELLO
        self.bus.add('COM4', unrelated)
        manager = self.make_manager(probe_timeout=0.15,
                                    incompatible_cooldown=0.5)
        manager.start_auto()
        wait_for(lambda: unrelated.closed,
                 message='unrelated serial port was not released')
        wait_for(lambda: manager.snapshot()['last_error'] == 'incompatible_device')
        self.assertEqual(manager.snapshot()['state'], 'waiting_device')
        first = len(self.bus.open_calls)
        time.sleep(0.12)
        self.assertEqual(len(self.bus.open_calls), first)

    def test_gateway_unavailable_keeps_relay_and_recovers_when_gateway_returns(self):
        import socket
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
        probe.close()  # no listener: Gateway unavailable
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager(gateway_port=port)
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        endpoint.send_request(SECRET, 1, 'GET', '/health')
        reply = json.loads(endpoint.next_frame(secret=SECRET)[3].decode('utf-8'))
        self.assertEqual(reply['status'], 502)
        self.assertFalse(transport.closed)
        wait_for(lambda: manager.snapshot()['state'] == 'connected')
        self.assertTrue(manager.snapshot()['authenticated'])
        recovered = FakeGateway(port)
        recovered.start()
        try:
            endpoint.send_request(SECRET, 2, 'GET', '/health')
            reply2 = json.loads(endpoint.next_frame(secret=SECRET)[3].decode('utf-8'))
            self.assertEqual(reply2['status'], 200)
            self.assertEqual(len(recovered.calls), 1)
            endpoint.send_request(SECRET, 3, 'POST', '/api/command',
                                  {'command': 'camera.get', 'params': {}})
            reply3 = json.loads(endpoint.next_frame(secret=SECRET)[3].decode('utf-8'))
            self.assertEqual(reply3['status'], 200)
        finally:
            recovered.stop()


class ExclusivityAndSecurityTests(LifecycleBase):
    def test_revocation_blocks_old_requests_and_sends_event(self):
        gateway = FakeGateway(0)
        gateway.start()
        self.addCleanup(gateway.stop)
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager(gateway_port=gateway.port)
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)
        calls_before = len(gateway.calls)
        self.assertTrue(manager.revoke(DEVICE_ID))
        self.assertNotIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())
        frame_type, _seq, _flags, body = endpoint.next_frame()
        self.assertEqual(frame_type, usb_link.FRAME_EVENT)
        self.assertEqual(json.loads(body.decode())['event'], 'revoked')
        wait_for(lambda: not manager.snapshot()['authenticated'])
        endpoint.send_request(SECRET, 2, 'GET', '/health')
        reply = json.loads(endpoint.next_frame()[3].decode('utf-8'))
        self.assertEqual(reply['status'], 401)
        self.assertEqual(len(gateway.calls), calls_before)
        # Revocation also works after the relay/session is stopped.
        manager.shutdown()
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        self.assertTrue(manager.revoke(DEVICE_ID))
        self.assertNotIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())

    def test_duplicate_launcher_instance_does_not_preempt_serial_owner(self):
        gateway = FakeGateway(0)
        gateway.start()
        self.addCleanup(gateway.stop)
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        first = self.make_manager(gateway_port=gateway.port)
        first.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: first.snapshot()['state'] == 'paired')
        self.authenticate(first, endpoint, SECRET)
        second = self.make_manager(gateway_port=gateway.port,
                                   settings_path=os.path.join(
                                       self.directory.name, 'settings2.json'))
        second.start_auto()
        wait_for(lambda: second.snapshot()['state'] == 'port_busy',
                 message='second instance did not report busy port')
        self.assertEqual(first.snapshot()['state'], 'connected')
        self.assertFalse(transport.closed)
        self.assertTrue(transport.held)
        second.shutdown()
        self.assertFalse(transport.closed)
        self.assertEqual(first.snapshot()['state'], 'connected')
        first.shutdown()
        wait_for(lambda: transport.closed)

    def test_late_open_result_after_disable_is_discarded_and_closed(self):
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        entered = threading.Event()
        release = threading.Event()
        created = []

        def slow_open(port):
            entered.set()
            release.wait(3.0)
            transport = FakeTransport(port)
            created.append(transport)
            transport.held = True
            return transport

        manager = self.make_manager(transport_factory=slow_open,
                                    discover_ports_fn=lambda: ['COM4'])
        manager.start_auto()
        self.assertTrue(entered.wait(2.0), 'slow serial open did not start')
        manager.set_enabled(False)
        release.set()
        wait_for(lambda: created and created[0].closed,
                 message='stale transport was not closed')
        self.assertEqual(manager.snapshot()['state'], 'disabled')
        self.assertFalse(manager.running)
        self.assertFalse(load_usb_relay_enabled(self.settings_path))

    def test_late_relay_reopen_after_stop_releases_transport(self):
        entered = threading.Event()
        release = threading.Event()
        created = []

        def late_reopen():
            entered.set()
            release.wait(3.0)
            transport = FakeTransport('late')
            created.append(transport)
            return transport

        first = FakeTransport('first')
        first.fail_read = True
        relay = usb_link.UsbLinkRelay(
            first, None, usb_link.DeviceStore(self.store_path),
            reopen=late_reopen)
        relay.start()
        self.assertTrue(entered.wait(2.0), 'reopen was not attempted')
        stop_thread = threading.Thread(target=relay.stop)
        stop_thread.start()
        time.sleep(0.05)
        release.set()
        stop_thread.join(timeout=3.0)
        self.assertFalse(stop_thread.is_alive())
        wait_for(lambda: created and created[0].closed,
                 message='late reopened transport leaked')
        self.assertTrue(first.closed)

    def test_secrets_and_tokens_never_enter_logs_or_snapshots(self):
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager()
        manager.start_auto()
        manager.open_pairing()
        endpoint, secret, code = self.pair_device(manager, transport)
        self.authenticate(manager, endpoint, secret)
        manager.revoke(DEVICE_ID)
        blob = json.dumps({'events': self.events.entries,
                           'snapshot': manager.snapshot()},
                          ensure_ascii=False, default=str)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn(secret.hex(), blob)
        self.assertNotIn(code, blob)
        self.assertNotIn('secret', json.dumps(manager.snapshot()).lower())

    def test_lifecycle_code_never_cancels_solve_assist(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for relative in ('bridge/usb_session.py',
                         'scripts/usb_pairing_dialog.py',
                         'scripts/windows_launcher.py'):
            with open(os.path.join(root, relative), encoding='utf-8') as stream:
                text = stream.read()
            self.assertNotIn('solve.assist', text, relative)
        # The relay may forward an explicit device user cancel command from
        # its existing allowlist, but no lifecycle path emits one.
        with open(os.path.join(root, 'bridge/usb_link.py'),
                  encoding='utf-8') as stream:
            relay_text = stream.read()
        self.assertEqual(relay_text.count("'solve.assist.cancel'"), 1)

    def test_shutdown_does_not_send_commands_or_touch_paired_records(self):
        gateway = FakeGateway(0)
        gateway.start()
        self.addCleanup(gateway.stop)
        usb_link.DeviceStore(self.store_path).add(DEVICE_ID, 'Scope', SECRET)
        transport = FakeTransport('COM4')
        self.bus.add('COM4', transport)
        manager = self.make_manager(gateway_port=gateway.port)
        manager.start_auto()
        wait_for(lambda: self.bus.open_calls)
        endpoint = DeviceEndpoint(transport)
        endpoint.hello()
        wait_for(lambda: manager.snapshot()['state'] == 'paired')
        self.authenticate(manager, endpoint, SECRET)
        calls_before = list(gateway.calls)
        manager.shutdown()
        wait_for(lambda: transport.closed)
        self.assertEqual(gateway.calls, calls_before)
        self.assertNotIn('solve.assist.cancel',
                         [call[2] for call in gateway.calls if call[0] == 'POST'])
        self.assertIn(DEVICE_ID, usb_link.DeviceStore(self.store_path).list())


if __name__ == '__main__':
    unittest.main()
