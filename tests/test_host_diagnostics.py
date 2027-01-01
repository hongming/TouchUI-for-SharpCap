"""V0.4 Phase 11 — host diagnostics / relay diagnostics tests (no hardware)."""
import json
import os
import tempfile
import threading
import time
import unittest

from bridge import host_diagnostics as hd
from bridge import usb_link
from bridge.control_api import CONTROL_ALLOWED_COMMANDS
from bridge.usb_session import UsbRelayManager

TOKEN = 'host-diag-test-token-0123456789abcdef'
DEVICE_ID = 'p4-device-phase11'
SECRET = b'z' * 32


class FakeForwarder(object):
    """Scriptable Gateway stand-in: returns queued (status, headers, body)."""

    def __init__(self, default=None):
        self.default = default or (200, {'Content-Type': 'application/json'},
                                   b'{"ok":true,"result":{}}')
        self.calls = []

    def check_request(self, method, path, body=None):
        return None

    def forward(self, method, path, body=None, headers=None):
        self.calls.append((method, path, body, headers))
        return self.default


def decode_reply(relay, payload, secret=SECRET):
    frames = relay.handle_payload(payload)
    assert frames, 'no reply frame produced'
    decoder = usb_link.FrameDecoder()
    out = decoder.feed(frames[0])
    frame_type, seq, flags, body = usb_link.parse_frame(out[0], secret=secret)
    assert frame_type == usb_link.FRAME_RESP
    return json.loads(body.decode('utf-8'))


def diag_request(relay, seq=2, device_id=DEVICE_ID, secret=SECRET):
    wire = usb_link.encode_request(seq, device_id, {
        'device_id': device_id, 'method': 'POST', 'path': '/api/command',
        'body': {'command': 'host.diagnostics', 'params': {}}, 'headers': {}},
        secret)
    return decode_reply(relay, usb_link.cobs_decode(wire[:-1]))


def make_relay(forwarder=None, host_provider=None):
    directory = tempfile.TemporaryDirectory()
    store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
    store.add(DEVICE_ID, 'Finder', SECRET)
    transport = type('T', (), {'close': lambda self: None})()
    relay = usb_link.UsbLinkRelay(transport, forwarder or FakeForwarder(),
                                  store, host_provider=host_provider)
    return directory, relay


class HostNormalizationTests(unittest.TestCase):
    def test_adapter_ready_implies_sharpcap_running(self):
        host = hd.normalize_host({
            'gateway': {'status': 'ready', 'build': 'touchui-control-x'},
            'sharpcap': {'status': 'unknown'},
            'adapter': {'status': 'ready', 'backend': 'pockethc'}})
        self.assertEqual(host['gateway_status'], 'ready')
        self.assertEqual(host['sharpcap_status'], 'running')
        self.assertEqual(host['sharpcap_process'], 'unknown')
        self.assertEqual(host['adapter_status'], 'ready')

    def test_unknown_sharpcap_process_is_not_reported_offline(self):
        host = hd.normalize_host({
            'gateway': {'status': 'ready'},
            'sharpcap': {'status': 'unknown'},
            'adapter': {'status': 'unavailable'}})
        self.assertEqual(host['sharpcap_status'], 'unknown')
        self.assertEqual(host['gateway_build'], None)

    def test_process_offline_is_reported_only_when_reliable(self):
        host = hd.normalize_host({
            'gateway': {'status': 'unavailable'},
            'sharpcap': {'status': 'offline'},
            'adapter': {'status': 'unavailable'}})
        self.assertEqual(host['sharpcap_status'], 'offline')

    def test_invalid_values_and_paths_are_sanitized(self):
        host = hd.normalize_host({
            'gateway': {'status': 'bogus', 'build': 'C:\\data\\build\\x'},
            'sharpcap': {'status': 'running; rm -rf'},
            'adapter': {'status': 'nope', 'backend': 'D:\\private path'}})
        self.assertEqual(host['gateway_status'], 'unknown')
        self.assertIsNone(host['gateway_build'])
        self.assertEqual(host['adapter_status'], 'unknown')
        self.assertIsNone(host['adapter_backend'])
        self.assertEqual(host['sharpcap_status'], 'unknown')
        self.assertIsNone(hd.sanitize_token('a' * 80))
        self.assertIsNone(hd.sanitize_token('bad token'))
        self.assertEqual(hd.sanitize_camera_name('ZWO ASI585MC'), 'ZWO ASI585MC')
        self.assertEqual(hd.sanitize_camera_name('ZWO ASI585MC\x00\x01'), 'ZWO ASI585MC')
        self.assertNotIn('/', hd.sanitize_camera_name('dev/box/ASI585') or '')

    def test_build_payload_is_fixed_and_secret_free(self):
        tracker = {
            'transport_epoch': 12,
            'camera_status': 'ready',
            'camera_name': 'ZWO ASI585MC',
            'adapter_build': 'touchui-adapter-20261225d',
            'preview_status': 'active',
            'last_frame_ms': 1000.0,
            'last_error_category': 'gateway_unavailable',
            # Extra keys (hypothetical accidental additions) must never leak.
            'token': TOKEN, 'secret': SECRET.hex(), 'pair_code': '123456',
            'path': 'C:/private/operator',
        }
        payload = hd.build_payload('connected', {
            'gateway_status': 'ready', 'gateway_build': 'touchui-control-20261220g',
            'sharpcap_status': 'running', 'adapter_status': 'ready'},
            tracker, 1750.0)
        text = json.dumps(payload)
        for forbidden in (TOKEN, SECRET.hex(), '123456', 'operator', 'token', 'secret',
                          'pair_code'):
            self.assertNotIn(forbidden, text)
        self.assertEqual(payload['protocol_version'], 1)
        self.assertEqual(payload['relay_status'], 'ready')
        self.assertEqual(payload['last_frame_age'], 750)
        self.assertEqual(payload['camera_status'], 'ready')
        self.assertEqual(payload['last_error_category'], 'gateway_unavailable')

    def test_payload_uses_unknown_for_absent_values(self):
        payload = hd.build_payload('disabled', None, {}, 0)
        self.assertEqual(payload['relay_status'], 'unavailable')
        self.assertEqual(payload['gateway_status'], 'unknown')
        self.assertEqual(payload['sharpcap_status'], 'unknown')
        self.assertEqual(payload['adapter_status'], 'unknown')
        self.assertEqual(payload['camera_status'], 'unknown')
        self.assertIsNone(payload['camera_name'])
        self.assertIsNone(payload['adapter_build'])
        self.assertIsNone(payload['last_frame_age'])
        self.assertIsNone(payload['last_error_category'])

    def test_relay_status_mapping(self):
        self.assertEqual(hd.normalize_relay_status('connected'), 'ready')
        self.assertEqual(hd.normalize_relay_status('port_busy'), 'unavailable')
        self.assertEqual(hd.normalize_relay_status('connecting'), 'starting')
        self.assertEqual(hd.normalize_relay_status('weird'), 'unknown')


class SamplerTests(unittest.TestCase):
    def _probe(self, gateway='ready', adapter='ready', sharpcap='unknown'):
        return {'gateway': {'status': gateway, 'build': 'gw-build'},
                'sharpcap': {'status': sharpcap},
                'adapter': {'status': adapter, 'backend': 'pockethc'}}

    def test_debounce_and_recovery(self):
        now = [100.0]
        state = {'value': self._probe()}
        sampler = hd.HostDiagnosticsSampler(
            probe_fn=lambda: state['value'], clock=lambda: now[0],
            failure_debounce=2)
        snap = sampler.sample_once()
        self.assertEqual(snap['gateway_status'], 'ready')
        self.assertEqual(snap['sharpcap_status'], 'running')
        # One missed Gateway probe: still reported ready (debounced).
        state['value'] = self._probe(gateway='unavailable', adapter='unavailable',
                                     sharpcap='running')
        now[0] += 1
        snap = sampler.sample_once()
        self.assertEqual(snap['gateway_status'], 'ready')
        self.assertEqual(snap['adapter_status'], 'ready')
        # Second consecutive failure is published.
        now[0] += 1
        snap = sampler.sample_once()
        self.assertEqual(snap['gateway_status'], 'unavailable')
        self.assertEqual(snap['adapter_status'], 'unavailable')
        # Recovery is immediate.
        state['value'] = self._probe(sharpcap='running')
        now[0] += 1
        snap = sampler.sample_once()
        self.assertEqual(snap['gateway_status'], 'ready')
        self.assertEqual(snap['sharpcap_status'], 'running')
        # Snapshot ages out instead of pretending old state is current.
        now[0] += 100
        stale = sampler.snapshot()
        self.assertFalse(stale['fresh'])
        self.assertEqual(stale['gateway_status'], 'unknown')

    def test_probe_exception_reports_unknown(self):
        sampler = hd.HostDiagnosticsSampler(
            probe_fn=lambda: (_ for _ in ()).throw(OSError('down')),
            clock=lambda: 5.0)
        snap = sampler.sample_once()
        self.assertEqual(snap['gateway_status'], 'unknown')
        self.assertEqual(snap['adapter_status'], 'unknown')
        self.assertEqual(snap['sharpcap_status'], 'unknown')

    def test_no_probe_returns_unknown_without_thread(self):
        sampler = hd.HostDiagnosticsSampler(probe_fn=None)
        self.assertFalse(sampler.start())
        self.assertEqual(sampler.snapshot()['gateway_status'], 'unknown')

    def test_background_thread_samples_and_stops(self):
        calls = []
        event = threading.Event()

        def probe():
            calls.append(1)
            event.set()
            return self._probe(sharpcap='running')

        sampler = hd.HostDiagnosticsSampler(
            probe_fn=probe, interval_ready=0.05, interval_degraded=0.05)
        self.assertTrue(sampler.start())
        self.assertTrue(event.wait(2.0))
        sampler.stop()
        count = len(calls)
        self.assertGreaterEqual(count, 1)
        time.sleep(0.1)
        self.assertLessEqual(len(calls), count + 1)


class RelayDiagnosticsTests(unittest.TestCase):
    def test_diagnostics_answered_locally_without_gateway(self):
        forwarder = FakeForwarder()
        directory, relay = make_relay(forwarder)
        self.addCleanup(directory.cleanup)
        reply = diag_request(relay)
        self.assertEqual(reply['status'], 200)
        result = reply['body']['result']
        self.assertEqual(result['protocol_version'], 1)
        self.assertEqual(result['relay_status'], 'ready')
        self.assertEqual(result['gateway_status'], 'unknown')
        self.assertEqual(forwarder.calls, [])   # no Gateway call at all
        # Old relay allowlist never forwards this command; the Gateway
        # command allowlist does not contain it either.
        self.assertNotIn('host.diagnostics', usb_link.DEVICE_ALLOWED_COMMANDS)
        self.assertNotIn('host.diagnostics', CONTROL_ALLOWED_COMMANDS)
        check = usb_link.GatewayForwarder.check_request(
            usb_link.GatewayForwarder(TOKEN), 'POST', '/api/command',
            b'{"command":"host.diagnostics","params":{}}')
        self.assertIsNotNone(check)

    def test_diagnostics_requires_authentication(self):
        forwarder = FakeForwarder()
        directory, relay = make_relay(forwarder)
        self.addCleanup(directory.cleanup)
        # Unknown device: 401, never diagnostics payload.
        bad = usb_link.encode_request(3, 'unknown-device-0001', {
            'device_id': 'unknown-device-0001', 'method': 'POST',
            'path': '/api/command', 'body': {'command': 'host.diagnostics'},
            'headers': {}}, b'q' * 32)
        reply = decode_reply(relay, usb_link.cobs_decode(bad[:-1]), secret=None)
        self.assertEqual(reply['status'], 401)
        # Wrong secret / tampered tag is dropped.
        tampered = bytearray(usb_link.cobs_decode(
            usb_link.encode_request(4, DEVICE_ID, {
                'device_id': DEVICE_ID, 'method': 'POST', 'path': '/api/command',
                'body': {'command': 'host.diagnostics'}, 'headers': {}},
                SECRET)[:-1]))
        tampered[6] ^= 0xFF
        self.assertEqual(relay.handle_payload(bytes(tampered)), [])
        self.assertEqual(forwarder.calls, [])

    def test_host_snapshot_fields_and_gateway_down_independence(self):
        host = {
            'gateway_status': 'unavailable', 'gateway_build': None,
            'sharpcap_status': 'running', 'sharpcap_process': 'running',
            'adapter_status': 'unavailable', 'adapter_backend': None,
            'fresh': True, 'age_s': 1.0,
        }
        directory, relay = make_relay(FakeForwarder(),
                                      host_provider=lambda: host)
        self.addCleanup(directory.cleanup)
        result = diag_request(relay)['body']['result']
        self.assertEqual(result['relay_status'], 'ready')
        self.assertEqual(result['gateway_status'], 'unavailable')
        self.assertEqual(result['sharpcap_status'], 'running')
        self.assertEqual(result['adapter_status'], 'unavailable')
        self.assertEqual(result['camera_status'], 'unknown')
        self.assertIn('transport_epoch', result)

    def test_forward_errors_camera_and_preview_tracking(self):
        forwarder = FakeForwarder()
        directory, relay = make_relay(forwarder, host_provider=lambda: None)
        self.addCleanup(directory.cleanup)

        def command(name, seq):
            wire = usb_link.encode_request(seq, DEVICE_ID, {
                'device_id': DEVICE_ID, 'method': 'POST', 'path': '/api/command',
                'body': {'command': name, 'params': {}}, 'headers': {}}, SECRET)
            return decode_reply(relay, usb_link.cobs_decode(wire[:-1]))

        # Adapter reports a camera -> tracked; diagnostics no longer calls it unknown.
        forwarder.default = (200, {'Content-Type': 'application/json'}, json.dumps({
            'ok': True, 'result': {'connected': True, 'camera': 'ZWO ASI585MC',
                                   'build': 'touchui-adapter-20261225d',
                                   'device_state': 'open'}}).encode())
        reply = command('camera.get', 2)
        self.assertEqual(reply['status'], 200)
        result = diag_request(relay, seq=3)['body']['result']
        self.assertEqual(result['camera_status'], 'ready')
        self.assertEqual(result['camera_name'], 'ZWO ASI585MC')
        self.assertEqual(result['adapter_build'], 'touchui-adapter-20261225d')
        self.assertEqual(result['preview_status'], 'unknown')

        # Preview frame 200 -> active + last_frame_age; 404 -> idle, no age.
        forwarder.default = (200, {'Content-Type': 'image/jpeg'}, b'\xff\xd8x\xff\xd9')
        frame_req = usb_link.encode_request(4, DEVICE_ID, {
            'device_id': DEVICE_ID, 'method': 'GET', 'path': '/api/live/frame',
            'body': None, 'headers': {'X-Preview-Session': 'session-0123456789'}}, SECRET)
        frames = relay.handle_payload(usb_link.cobs_decode(frame_req[:-1]))
        decoder = usb_link.FrameDecoder()
        parsed = decoder.feed(frames[0])
        frame_type, _seq, _flags, body = usb_link.parse_frame(parsed[0], secret=SECRET)
        self.assertEqual(frame_type, usb_link.FRAME_BIN)
        result = diag_request(relay, seq=5)['body']['result']
        self.assertEqual(result['preview_status'], 'active')
        self.assertIsInstance(result['last_frame_age'], int)
        forwarder.default = (410, {'Content-Type': 'application/json'}, b'{"error":"ended"}')
        relay.handle_payload(usb_link.cobs_decode(frame_req[:-1]))
        result = diag_request(relay, seq=6)['body']['result']
        self.assertEqual(result['preview_status'], 'idle')
        self.assertIsNone(result['last_frame_age'])

        # Gateway unreachable -> relay still answers diagnostics and reports
        # gateway_unavailable; camera/preview become unknown (not current).
        forwarder.default = (502, {'Content-Type': 'application/json',
                                   'X-Relay-Error': 'gateway_unavailable'},
                             b'{"error":"gateway unavailable"}')
        reply = command('camera.get', 7)
        self.assertEqual(reply['status'], 502)
        lowered = {key.lower() for key in reply['headers']}
        self.assertNotIn('x-relay-error', lowered)   # internal marker never forwarded
        result = diag_request(relay, seq=8)['body']['result']
        self.assertEqual(result['gateway_status'], 'unknown')
        self.assertEqual(result['last_error_category'], 'gateway_unavailable')
        self.assertEqual(result['camera_status'], 'unknown')
        self.assertEqual(result['preview_status'], 'unknown')

        # Gateway up but adapter bridge down -> adapter_unavailable.
        forwarder.default = (502, {'Content-Type': 'application/json'},
                             b'{"error":"Bridge unavailable or invalid response"}')
        command('camera.get', 9)
        result = diag_request(relay, seq=10)['body']['result']
        self.assertEqual(result['last_error_category'], 'adapter_unavailable')
        # A normal reply clears the last error category.
        forwarder.default = (200, {'Content-Type': 'application/json'},
                             b'{"ok":true,"result":{"connected":false,"device_state":"not_open","camera":"ASI"}}')
        command('camera.get', 11)
        result = diag_request(relay, seq=12)['body']['result']
        self.assertIsNone(result['last_error_category'])
        self.assertEqual(result['camera_status'], 'disconnected')

    def test_reconnect_clears_old_state_and_changes_epoch(self):
        forwarder = FakeForwarder((200, {'Content-Type': 'application/json'},
                                   json.dumps({'ok': True, 'result': {
                                       'connected': True, 'camera': 'ZWO ASI585MC',
                                       'build': 'touchui-adapter-20261225d',
                                       'device_state': 'open'}}).encode()))
        directory, relay = make_relay(forwarder)
        self.addCleanup(directory.cleanup)
        wire = usb_link.encode_request(2, DEVICE_ID, {
            'device_id': DEVICE_ID, 'method': 'POST', 'path': '/api/command',
            'body': {'command': 'camera.get', 'params': {}}, 'headers': {}}, SECRET)
        relay.handle_payload(usb_link.cobs_decode(wire[:-1]))
        first = diag_request(relay, seq=3)['body']['result']
        self.assertEqual(first['camera_status'], 'ready')
        epoch = first['transport_epoch']
        # Transport reopen (USB reconnect) -> new epoch and cleared tracker.
        relay._mark_connected(type('T2', (), {'close': lambda self: None})())
        second = diag_request(relay, seq=4)['body']['result']
        self.assertNotEqual(second['transport_epoch'], epoch)
        self.assertEqual(second['camera_status'], 'unknown')
        self.assertIsNone(second['camera_name'])
        self.assertIsNone(second['last_frame_age'])

    def test_gateway_forwarder_marks_unreachable_gateway(self):
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1', 1, timeout=0.5)
        status, headers, body = forwarder.forward(
            'POST', '/api/command', b'{"command":"camera.get","params":{}}')
        self.assertEqual(status, 502)
        lowered = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(lowered.get('x-relay-error'), 'gateway_unavailable')
        self.assertIn(b'gateway unavailable', body)


class FakeTransport(object):
    def __init__(self):
        import queue
        self.inbound = queue.Queue()
        self.writes = []
        self.closed = False
        self._lock = threading.Lock()

    def read(self, timeout=0.1):
        if self.closed:
            raise OSError('port closed')
        import queue
        try:
            return self.inbound.get(timeout=timeout)
        except queue.Empty:
            return b''

    def write(self, data):
        if self.closed:
            raise OSError('port closed')
        with self._lock:
            self.writes.append(bytes(data))

    def close(self):
        self.closed = True


class ManagerAndLauncherIntegrationTests(unittest.TestCase):
    def _wait(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail('condition not reached')

    def _frames(self, transport, decoder):
        frames = []
        for chunk in transport.writes:
            frames.extend(decoder.feed(chunk))
        return frames

    def test_manager_passes_probe_snapshot_to_relay_diagnostics(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store_path = os.path.join(directory.name, 'usb_devices.json')
        usb_link.DeviceStore(store_path).add(DEVICE_ID, 'Finder', SECRET)
        transport = FakeTransport()
        probe_state = {'value': {
            'gateway': {'status': 'unavailable', 'build': None},
            'sharpcap': {'status': 'running'},
            'adapter': {'status': 'unavailable', 'backend': None}}}
        manager = UsbRelayManager(
            gateway_port=1, store_path=store_path,
            settings_path=os.path.join(directory.name, 'settings.json'),
            transport_factory=lambda port: transport,
            discover_ports_fn=lambda: ['COM4'],
            token_loader=lambda: TOKEN,
            host_probe=lambda: probe_state['value'],
            diagnostics_interval_ready=0.05, diagnostics_interval_degraded=0.05)
        self.addCleanup(manager.shutdown)
        manager.set_enabled(True)
        self._wait(lambda: manager.snapshot()['state'] in ('connecting', 'paired', 'connected'))

        # Device sends HELLO and an authenticated diagnostics request.
        transport.inbound.put(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1,
            json.dumps({'device_id': DEVICE_ID, 'fw': 'test'}).encode()))
        self._wait(lambda: bool(transport.writes))
        decoder = usb_link.FrameDecoder()
        # Authenticated REQ (device already holds its secret from pairing).
        transport.inbound.put(usb_link.encode_request(2, DEVICE_ID, {
            'device_id': DEVICE_ID, 'method': 'POST', 'path': '/api/command',
            'body': {'command': 'host.diagnostics', 'params': {}}, 'headers': {}},
            SECRET))
        reply = {}

        def got_reply():
            frames = self._frames(transport, decoder)
            for payload in frames:
                try:
                    frame_type, _seq, _flags, body = usb_link.parse_frame(payload, secret=SECRET)
                except ValueError:
                    continue
                if frame_type == usb_link.FRAME_RESP:
                    document = json.loads(body.decode('utf-8'))
                    if document.get('status') == 200 and 'result' in document.get('body', {}):
                        reply.update(document['body']['result'])
                        return True
            return False

        self._wait(got_reply, timeout=5.0)
        self.assertEqual(reply['protocol_version'], 1)
        self.assertEqual(reply['relay_status'], 'ready')
        self.assertEqual(reply['gateway_status'], 'unavailable')
        self.assertEqual(reply['sharpcap_status'], 'running')
        self.assertEqual(reply['adapter_status'], 'unavailable')
        text = json.dumps(reply)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(SECRET.hex(), text)
        self.assertNotIn(DEVICE_ID, text)

    def test_launcher_backend_diagnostics_probe_reuses_existing_checks(self):
        from scripts.windows_launcher import LauncherBackend
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        backend = LauncherBackend(
            root=directory.name, token=None,
            health_getter=lambda host, port, timeout: {
                'connected': True, 'status': 200,
                'json': {'gateway': 'up', 'build': 'touchui-control-x'}},
            process_finder=lambda names: [{'pid': 1, 'name': 'sharpcap.exe'}],
            usb_token_loader=lambda: 'synthetic-token-0123456789abcdef',
            bridge_probe_fn=lambda token, host, port, ui_probe=True: {
                'reachable': True, 'ping_ok': True, 'backend': 'pockethc',
                'ui_ok': False, 'error': None},
            usb_store_path=os.path.join(directory.name, 'usb_devices.json'),
            usb_settings_path=os.path.join(directory.name, 'settings.json'))
        probe = backend.diagnostics_probe()
        self.assertEqual(probe['gateway'], {'status': 'ready',
                                            'build': 'touchui-control-x'})
        self.assertEqual(probe['sharpcap'], {'status': 'running'})
        self.assertEqual(probe['adapter'], {'status': 'ready', 'backend': 'pockethc'})
        self.assertTrue(backend.process_probe_reliable)
        normalized = hd.normalize_host(probe, expected_build='touchui-control-x')
        self.assertEqual(normalized['sharpcap_status'], 'running')
        self.assertTrue(normalized['gateway_build_matches'])
        manager = backend._ensure_usb_manager()
        self.assertIsNotNone(manager._diagnostics)
        self.assertEqual(manager._diagnostics.probe_fn, backend.diagnostics_probe)

    def test_launcher_probe_unknown_without_token_and_unreliable_process_probe(self):
        from scripts.windows_launcher import LauncherBackend
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        backend = LauncherBackend(
            root=directory.name, token=None,
            token_error='token_unavailable',
            health_getter=lambda host, port, timeout: {
                'connected': False, 'status': None, 'json': None,
                'error': 'ConnectionRefusedError'},
            process_finder=lambda names: [],
            process_probe_reliable=False,
            usb_token_loader=lambda: (_ for _ in ()).throw(OSError('no token')),
            bridge_probe_fn=lambda *args, **kwargs: {
                'reachable': False, 'ping_ok': False, 'error': 'token_unavailable'},
            usb_store_path=os.path.join(directory.name, 'usb_devices.json'),
            usb_settings_path=os.path.join(directory.name, 'settings.json'))
        probe = backend.diagnostics_probe()
        self.assertEqual(probe['gateway']['status'], 'unavailable')
        self.assertEqual(probe['sharpcap']['status'], 'unknown')
        self.assertEqual(probe['adapter']['status'], 'unknown')


if __name__ == '__main__':
    unittest.main()
