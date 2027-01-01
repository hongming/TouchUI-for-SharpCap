"""USB serial relay tests (framing, auth, pairing, forwarding)."""
import ctypes
import http.server
import json
import os
import queue
import select
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import bridge.usb_link as usb_link
from bridge.control_api import CONTROL_ALLOWED_COMMANDS

try:
    import pty
    HAVE_PTY = True
except ImportError:          # Windows: no pty module; loopback class is skipped
    HAVE_PTY = False


DEVICE_ID = 'p4-test-device-0001'
TOKEN = 'usb-link-test-token-0123456789abcdef'


class FramingTests(unittest.TestCase):
    def test_cobs_known_vector_and_round_trip(self):
        self.assertEqual(usb_link.cobs_encode(b'\x11\x22\x00\x33'),
                         b'\x03\x11\x22\x02\x33')
        for data in (b'\x00', b'\x00\x00', bytes(range(256)), b'a' * 300,
                     b'\x00abc\x00', b'\xff' * 255):
            encoded = usb_link.cobs_encode(data)
            self.assertNotIn(0, encoded)
            self.assertEqual(usb_link.cobs_decode(encoded), data)

    def test_cobs_decode_rejects_malformed(self):
        for bad in (b'', b'\x00', b'\x05\x01', b'\x02\x00'):
            with self.assertRaises(ValueError):
                usb_link.cobs_decode(bad)

    def test_frame_round_trip_and_corruption(self):
        secret = b's' * 32
        wire = usb_link.encode_frame(usb_link.FRAME_REQ, 7, b'{"a":1}', secret=secret)
        self.assertTrue(wire.endswith(b'\x00'))
        payload = usb_link.cobs_decode(wire[:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=secret)
        self.assertEqual((frame_type, seq, flags & usb_link.FLAG_AUTH, body),
                         (usb_link.FRAME_REQ, 7, usb_link.FLAG_AUTH, b'{"a":1}'))
        # A flipped body byte fails the CRC.
        broken = bytearray(payload)
        broken[usb_link.HEADER.size] ^= 0xFF
        with self.assertRaises(ValueError):
            usb_link.parse_frame(bytes(broken), secret=secret)
        # A wrong secret fails the tag.
        with self.assertRaises(ValueError):
            usb_link.parse_frame(payload, secret=b't' * 32)
        # Unauthenticated parse of an authenticated frame is refused.
        with self.assertRaises(ValueError):
            usb_link.parse_frame(payload)

    def test_request_prefix_round_trip(self):
        secret = b'k' * 32
        wire = usb_link.encode_request(3, DEVICE_ID, {'method': 'GET', 'path': '/health'},
                                       secret=secret)
        payload = usb_link.cobs_decode(wire[:-1])
        device_id, offset = usb_link._request_device_id(payload)
        self.assertEqual(device_id, DEVICE_ID)
        _t, _s, _f, body = usb_link.parse_frame(payload, secret=secret)
        request = json.loads(body[offset:].decode('utf-8'))
        self.assertEqual(request['path'], '/health')

    def test_decoder_splits_and_ignores_empty(self):
        decoder = usb_link.FrameDecoder()
        first = usb_link.cobs_encode(b'one') + b'\x00'
        second = usb_link.cobs_encode(b'two') + b'\x00'
        stream = first + b'\x00\x00' + second[:-2]
        frames = decoder.feed(stream)
        self.assertEqual(frames, [b'one'])
        frames = decoder.feed(second[-2:])
        self.assertEqual(frames, [b'two'])
        self.assertEqual(decoder.feed(b'\x03\x00' + usb_link.cobs_encode(b'one') + b'\x00'), [b'one'])

    def test_device_command_subset_stays_within_control_allowlist(self):
        subset = usb_link.DEVICE_ALLOWED_COMMANDS - {'sky.annotation.targets'}
        self.assertTrue(subset <= CONTROL_ALLOWED_COMMANDS)
        # Phase 12B: only camera.list and camera.select were added to the
        # device allowlist by explicit authorization; nothing else expanded.
        for authorized in ('camera.list', 'camera.select'):
            self.assertIn(authorized, usb_link.DEVICE_ALLOWED_COMMANDS)
        for forbidden in ('mount.goto', 'mount.jog.start', 'mount.tracking.set',
                          'mount.connect', 'mount.disconnect', 'mount.sync',
                          'focuser.connect', 'focuser.disconnect', 'focuser.move',
                          'camera.capture.still', 'camera.recording.start',
                          'live_preview.recording', 'annotation.overlay'):
            self.assertNotIn(forbidden, usb_link.DEVICE_ALLOWED_COMMANDS)
        allowed = usb_link.DEVICE_ALLOWED_COMMANDS - {'sky.annotation.targets'}
        self.assertEqual(sorted(allowed - set(usb_link.DEVICE_ALLOWED_COMMANDS)), [])
        # Every device-allowed command must be a real Control allowlist command.
        self.assertTrue(usb_link.DEVICE_ALLOWED_COMMANDS <= CONTROL_ALLOWED_COMMANDS)


class StoreAndPairingTests(unittest.TestCase):
    def test_store_round_trip_and_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'usb_devices.json')
            store = usb_link.DeviceStore(path)
            store.add(DEVICE_ID, 'Scope screen', b'\x01' * 32)
            self.assertEqual(store.list(), {DEVICE_ID: {'label': 'Scope screen',
                                                        'paired_at': store.get(DEVICE_ID)['paired_at']}})
            self.assertEqual(store.get(DEVICE_ID)['secret'], b'\x01' * 32)
            self.assertNotIn('01' * 32, store.list().__repr__())
            reloaded = usb_link.DeviceStore(path)
            self.assertEqual(reloaded.get(DEVICE_ID)['secret'], b'\x01' * 32)
            if os.name != 'nt':
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertTrue(reloaded.remove(DEVICE_ID))
            self.assertFalse(reloaded.remove(DEVICE_ID))
            self.assertEqual(reloaded.list(), {})

    def test_bad_store_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'usb_devices.json')
            with open(path, 'w') as stream:
                stream.write('{"devices": {"x": {"secret": "zz"}}}')
            self.assertEqual(usb_link.DeviceStore(path).list(), {})

    def test_pending_pairing_ttl_and_confirm(self):
        now = [1000.0]
        pending = usb_link.PendingPairings(ttl=300.0, clock=lambda: now[0])
        first = pending.request(DEVICE_ID)
        self.assertRegex(first['code'], r'^\d{6}$')
        self.assertEqual(pending.request(DEVICE_ID)['code'], first['code'])
        now[0] += 301.0
        self.assertEqual(pending.list(), [])
        self.assertIsNone(pending.confirm(DEVICE_ID))
        second = pending.request(DEVICE_ID)
        secret = pending.confirm(DEVICE_ID)
        self.assertEqual(len(secret), 32)
        self.assertIsNone(pending.confirm(DEVICE_ID))
        self.assertEqual(len(second['code']), 6)

    def test_pending_attempt_limit_drops_entry(self):
        pending = usb_link.PendingPairings()
        pending.request(DEVICE_ID)
        for _ in range(usb_link.PAIRING_MAX_ATTEMPTS):
            pending.note_mismatch(DEVICE_ID)
        self.assertEqual(pending.list(), [])


class ForwarderTests(unittest.TestCase):
    def test_check_request_allowlist(self):
        forwarder = usb_link.GatewayForwarder(TOKEN)
        ok_commands = ('camera.get', 'camera.list', 'camera.select', 'camera.set',
                       'scope.status', 'mount.status',
                       'live_preview.start', 'live_preview.frame', 'live_preview.stop',
                       'annotation.identify.start', 'annotation.identify.status',
                       'sky.annotation.targets')
        for command in ok_commands:
            body = json.dumps({'command': command, 'params': {}}).encode()
            self.assertIsNone(forwarder.check_request('POST', '/api/command', body))
        self.assertIsNone(forwarder.check_request('GET', '/health'))
        self.assertIsNone(forwarder.check_request('GET', '/api/live/frame'))
        for method, path, body in (
                ('POST', '/api/command', b'{"command": "mount.goto"}'),
                ('POST', '/api/command', b'{"command": "mount.connect"}'),
                ('POST', '/api/command', b'{"command": "focuser.connect"}'),
                ('POST', '/api/command', b'{"command": "camera.capture.still"}'),
                ('POST', '/api/command', b'{"command": "annotation.overlay"}'),
                ('POST', '/api/command', b'not json'),
                ('GET', '/control', None),
                ('GET', '/api/pair/create', None),
                ('DELETE', '/api/command', None)):
            self.assertIsNotNone(forwarder.check_request(method, path, body), (method, path))


class _FakeGateway(http.server.BaseHTTPRequestHandler):
    calls = []
    jpeg = b'\xff\xd8fake-jpeg-bytes\xff\xd9'
    last_force_header = None

    def log_message(self, *args):
        pass

    def _authorized(self):
        return self.headers.get('Authorization') == 'Bearer ' + TOKEN

    def do_GET(self):
        _FakeGateway.calls.append(('GET', self.path, self.headers.get('X-Preview-Session')))
        _FakeGateway.last_force_header = self.headers.get('X-Preview-Force-Full')
        if not self._authorized():
            self.send_response(401)
            self.end_headers()
            return
        if self.path == '/api/live/frame':
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('X-Preview-Width', '1280')
            self.send_header('X-Preview-Height', '960')
            self.send_header('Content-Length', str(len(self.jpeg)))
            self.end_headers()
            self.wfile.write(self.jpeg)
            return
        body = json.dumps({'ok': True, 'build': 'test'}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length)
        document = json.loads(raw)
        # Real Gateway /api/command authenticates inside the JSON body.
        body_authorized = document.get('token') == TOKEN
        _FakeGateway.calls.append(('POST', self.path, document))
        if not body_authorized or self.headers.get('Authorization'):
            self.send_response(401)
            self.end_headers()
            return
        body = json.dumps({'ok': True, 'result': {'echo': document}}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _FakeTransport(object):
    """In-memory transport for relay reconnect tests (no OS serial port)."""

    def __init__(self, fail_read=False, fail_write=False):
        self.inbound = queue.Queue()
        self.writes = []
        self.closed = False
        self.fail_read = fail_read
        self.fail_write = fail_write

    def read(self, timeout=0.1):
        if self.fail_read:
            raise OSError('device reset')
        try:
            return self.inbound.get(timeout=timeout)
        except queue.Empty:
            return b''

    def write(self, data):
        if self.fail_write:
            raise usb_link.SerialTransportError('write failed')
        self.writes.append(bytes(data))

    def close(self):
        self.closed = True


class RelayReconnectTests(unittest.TestCase):
    def _wait(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail('condition not reached')

    def _start(self, first, second):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        logs = []
        relay = usb_link.UsbLinkRelay(
            first, None, usb_link.DeviceStore(os.path.join(directory.name, 'devices.json')),
            log=lambda name, **kw: logs.append(name), reopen=lambda: second)
        self.addCleanup(relay.stop)
        relay.start()
        return relay, logs

    def _hello_reply(self, transport):
        transport.inbound.put(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1, b'{"device_id":"p4-device-00000001","fw":"test"}'))
        self._wait(lambda: any(b'paired' in chunk for chunk in transport.writes))
        frames = usb_link.FrameDecoder().feed(transport.writes[0])
        frame_type, _seq, _flags, body = usb_link.parse_frame(frames[0])
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        return json.loads(body.decode())

    def test_relay_reopens_after_read_error(self):
        first = _FakeTransport(fail_read=True)
        second = _FakeTransport()
        _relay, logs = self._start(first, second)
        self._wait(lambda: 'usb_link_reopened' in logs)
        self.assertTrue(first.closed)
        self.assertIn('usb_link_read_error', logs)
        self.assertIn('paired', self._hello_reply(second))

    def test_relay_reopens_after_write_error(self):
        first = _FakeTransport(fail_write=True)
        second = _FakeTransport()
        _relay, logs = self._start(first, second)
        first.inbound.put(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1, b'{"device_id":"p4-device-00000001","fw":"test"}'))
        self._wait(lambda: 'usb_link_reopened' in logs)
        self.assertTrue(first.closed)
        self.assertIn('usb_link_write_error', logs)
        self.assertIn('paired', self._hello_reply(second))


@unittest.skipUnless(HAVE_PTY, 'POSIX pty required')
class RelayLoopbackTests(unittest.TestCase):
    def setUp(self):
        _FakeGateway.calls = []
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _FakeGateway)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.directory = tempfile.TemporaryDirectory()
        self.master, self.slave = pty.openpty()
        self.slave_path = os.ttyname(self.slave)
        self.store = usb_link.DeviceStore(os.path.join(self.directory.name, 'devices.json'))
        self.logs = []
        self.relay = usb_link.UsbLinkRelay(
            usb_link.PosixSerialTransport(self.slave_path, 115200),
            usb_link.GatewayForwarder(TOKEN, '127.0.0.1', self.port, timeout=5.0),
            self.store, log=lambda name, **kw: self.logs.append((name, kw)))
        self.relay.start()
        self.decoder = usb_link.FrameDecoder()

    def tearDown(self):
        self.relay.stop()
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self.server.shutdown()
        self.server.server_close()
        self.directory.cleanup()

    def send(self, wire):
        os.write(self.master, wire)

    def recv(self, secret=None, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select([self.master], [], [], 0.05)
            if ready:
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    break
                for payload in self.decoder.feed(data):
                    return usb_link.parse_frame(payload, secret=secret)
        raise AssertionError('no frame received')

    def hello(self):
        self.send(usb_link.encode_frame(usb_link.FRAME_HELLO, 1,
                                        json.dumps({'device_id': DEVICE_ID, 'fw': 'test'}).encode()))
        frame_type, seq, _flags, body = self.recv()
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        return json.loads(body.decode())

    def pair(self):
        reply = self.hello()
        self.assertFalse(reply['paired'])
        pending = self.relay.pending_devices()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['code'], reply['code'])
        self.assertTrue(self.relay.confirm_pairing(DEVICE_ID, 'Scope screen'))
        frame_type, seq, _flags, body = self.recv()
        self.assertEqual(frame_type, usb_link.FRAME_EVENT)
        event = json.loads(body.decode())
        self.assertEqual(event['event'], 'paired')
        return bytes.fromhex(event['secret'])

    def request(self, secret, seq, method, path, body=None, headers=None):
        request = {'device_id': DEVICE_ID, 'method': method, 'path': path,
                   'body': body, 'headers': headers or {}}
        self.send(usb_link.encode_request(seq, DEVICE_ID, request, secret))

    def test_pairing_and_forwarded_commands(self):
        secret = self.pair()
        self.request(secret, 2, 'POST', '/api/command',
                     {'command': 'camera.get', 'params': {}})
        frame_type, seq, flags, body = self.recv(secret=secret)
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        self.assertEqual(seq, 2)
        self.assertTrue(flags & usb_link.FLAG_AUTH)
        reply = json.loads(body.decode())
        self.assertEqual(reply['status'], 200)
        self.assertEqual(reply['body']['result']['echo']['command'], 'camera.get')
        self.assertEqual(_FakeGateway.calls[-1][0], 'POST')

    def test_disallowed_command_is_refused_without_gateway_call(self):
        secret = self.pair()
        self.request(secret, 3, 'POST', '/api/command', {'command': 'mount.goto'})
        reply = json.loads(self.recv(secret=secret)[3].decode())
        self.assertEqual(reply['status'], 403)
        self.assertIn('mount.goto', reply['body']['error'])
        self.assertEqual(_FakeGateway.calls, [])

    def test_camera_list_and_select_forwarded_only_when_authenticated(self):
        # Before pairing/authentication the relay rejects camera.select and
        # never forwards it to the Gateway.
        self.request(b'z' * 32, 20, 'POST', '/api/command',
                     {'command': 'camera.select',
                      'params': {'index': 0, 'device_name': 'Cam A'}})
        reply = json.loads(self.recv()[3].decode())
        self.assertEqual(reply['status'], 401)
        self.assertEqual(_FakeGateway.calls, [])
        secret = self.pair()
        _FakeGateway.calls = []
        self.request(secret, 21, 'POST', '/api/command',
                     {'command': 'camera.list', 'params': {}})
        reply = json.loads(self.recv(secret=secret)[3].decode())
        self.assertEqual(reply['status'], 200)
        self.assertEqual(reply['body']['result']['echo']['command'], 'camera.list')
        _FakeGateway.calls = []
        self.request(secret, 22, 'POST', '/api/command',
                     {'command': 'camera.select',
                      'params': {'index': 0, 'device_name': 'Cam A',
                                 'device_id': '0123456789abcdef'}})
        reply = json.loads(self.recv(secret=secret)[3].decode())
        self.assertEqual(reply['status'], 200)
        self.assertEqual(reply['body']['result']['echo']['command'], 'camera.select')
        self.assertEqual(_FakeGateway.calls[-1][0], 'POST')

    def test_camera_select_relay_timeout_covers_gateway_allowance(self):
        forwarder = usb_link.GatewayForwarder(TOKEN, timeout=20.0)
        self.assertEqual(forwarder._forward_timeout('camera.select'),
                         usb_link.CAMERA_SELECT_RELAY_TIMEOUT)
        self.assertGreaterEqual(usb_link.CAMERA_SELECT_RELAY_TIMEOUT, 45.0)
        self.assertEqual(forwarder._forward_timeout('camera.list'), 20.0)
        self.assertEqual(forwarder._forward_timeout('camera.get'), 20.0)
        # A short configured default is still raised for camera.select only.
        short = usb_link.GatewayForwarder(TOKEN, timeout=1.0)
        self.assertEqual(short._forward_timeout('camera.select'),
                         usb_link.CAMERA_SELECT_RELAY_TIMEOUT)
        self.assertEqual(short._forward_timeout('camera.list'), 1.0)

    def test_preview_binary_frame(self):
        secret = self.pair()
        self.request(secret, 4, 'GET', '/api/live/frame',
                     headers={'X-Preview-Session': 'session-0123456789abcdef'})
        frame_type, seq, _flags, body = self.recv(secret=secret)
        self.assertEqual(frame_type, usb_link.FRAME_BIN)
        meta_len = struct.unpack_from('<H', body, 0)[0]
        meta = json.loads(body[2:2 + meta_len].decode())
        jpeg = body[2 + meta_len:]
        self.assertEqual(jpeg, _FakeGateway.jpeg)
        self.assertEqual(meta['status'], 200)
        headers = {key.lower(): value for key, value in meta['headers'].items()}
        self.assertEqual(headers.get('x-preview-width'), '1280')
        self.assertNotIn('x-frame-repeat', headers)
        self.assertEqual(_FakeGateway.calls[-1], ('GET', '/api/live/frame', 'session-0123456789abcdef'))

    def test_duplicate_preview_frame_is_meta_only_until_frame_changes(self):
        secret = self.pair()
        original = _FakeGateway.jpeg
        try:
            self.request(secret, 7, 'GET', '/api/live/frame',
                         headers={'X-Preview-Session': 'session-0123456789abcdef'})
            first = self.recv(secret=secret)[3]
            meta_len = struct.unpack_from('<H', first, 0)[0]
            self.assertEqual(first[2 + meta_len:], original)
            # Same JPEG again: meta only (no image payload), repeat marker set.
            self.request(secret, 8, 'GET', '/api/live/frame',
                         headers={'X-Preview-Session': 'session-0123456789abcdef'})
            second = self.recv(secret=secret)[3]
            meta_len2 = struct.unpack_from('<H', second, 0)[0]
            meta = json.loads(second[2:2 + meta_len2].decode())
            self.assertEqual(second[2 + meta_len2:], b'')
            self.assertEqual(meta['headers'].get('X-Frame-Repeat'), '1')
            # Local render invalidation (theme switch/wake/new session) asks
            # for one full frame even though the JPEG digest is unchanged;
            # the control header must not be forwarded to the Gateway.
            self.request(secret, 10, 'GET', '/api/live/frame',
                         headers={'X-Preview-Session': 'session-0123456789abcdef',
                                  'X-Preview-Force-Full': '1'})
            forced = self.recv(secret=secret)[3]
            meta_len_f = struct.unpack_from('<H', forced, 0)[0]
            meta_f = json.loads(forced[2:2 + meta_len_f].decode())
            self.assertEqual(forced[2 + meta_len_f:], original)
            self.assertNotIn('X-Frame-Repeat', meta_f['headers'])
            self.assertIsNone(_FakeGateway.last_force_header)
            # A changed frame is sent in full again.
            _FakeGateway.jpeg = original + b'x'
            self.request(secret, 9, 'GET', '/api/live/frame',
                         headers={'X-Preview-Session': 'session-0123456789abcdef'})
            third = self.recv(secret=secret)[3]
            meta_len3 = struct.unpack_from('<H', third, 0)[0]
            meta3 = json.loads(third[2:2 + meta_len3].decode())
            self.assertEqual(third[2 + meta_len3:], _FakeGateway.jpeg)
            self.assertNotIn('X-Frame-Repeat', meta3['headers'])
        finally:
            _FakeGateway.jpeg = original

    def test_unpaired_and_tampered_requests_rejected(self):
        self.request(b'z' * 32, 5, 'GET', '/health')
        frame_type, _seq, _flags, body = self.recv()
        self.assertEqual(json.loads(body.decode())['status'], 401)
        secret = self.pair()
        bad = bytearray(usb_link.encode_request(6, DEVICE_ID, {
            'device_id': DEVICE_ID, 'method': 'GET', 'path': '/health'}, secret))
        payload = bytearray(usb_link.cobs_decode(bytes(bad[:-1])))
        payload[usb_link.HEADER.size + 1 + len(DEVICE_ID) + 1] ^= 0x01
        # Fix the CRC so only the tag is wrong.
        payload[-4:] = struct.pack('<I', usb_link.zlib.crc32(bytes(payload[:-4])) & 0xFFFFFFFF)
        self.send(usb_link.cobs_encode(bytes(payload)) + b'\x00')
        # A tampered request is rejected with an untagged 401 and never
        # reaches the Gateway; the device id/secret are not echoed.
        frame_type, seq, flags, body = self.recv(timeout=1.0)
        self.assertEqual(frame_type, usb_link.FRAME_RESP)
        self.assertEqual(seq, 6)
        self.assertFalse(flags & usb_link.FLAG_AUTH)
        self.assertTrue(flags & usb_link.FLAG_AUTH_ERROR)
        self.assertEqual(json.loads(body.decode())['status'], 401)
        self.assertNotIn(DEVICE_ID.encode(), body)
        self.assertEqual(_FakeGateway.calls, [])

    def test_revocation_blocks_further_requests(self):
        secret = self.pair()
        self.assertTrue(self.relay.revoke_device(DEVICE_ID))
        event_frame = self.recv()
        self.assertEqual(json.loads(event_frame[3].decode())['event'], 'revoked')
        self.request(secret, 7, 'GET', '/health')
        reply = json.loads(self.recv()[3].decode())
        self.assertEqual(reply['status'], 401)
        self.assertEqual(_FakeGateway.calls, [])

    def test_hello_after_pairing_reports_paired(self):
        self.pair()
        reply = self.hello()
        self.assertTrue(reply['paired'])
        self.assertEqual(reply['label'], 'Scope screen')


@unittest.skipUnless(os.name == 'nt', 'Windows serial transport only')
class WindowsSerialOpenTests(unittest.TestCase):
    def test_missing_port_reports_cannot_open_with_win32_error(self):
        with self.assertRaises(usb_link.SerialTransportError) as context:
            usb_link.WindowsSerialTransport('COM_DOES_NOT_EXIST_999')
        self.assertIn('cannot open', str(context.exception))
        self.assertNotIn('GetCommState', str(context.exception))


class _FakeFunc(object):
    """Callable with writable restype/argtypes like a ctypes function."""

    def __init__(self, fn):
        self._fn = fn
        self.restype = None
        self.argtypes = None

    def __call__(self, *args):
        return self._fn(*args)


class _FakeWin32(object):
    """Minimal ctypes-compatible kernel32 stand-in for transport tests."""

    def __init__(self):
        self.calls = []
        self.create_result = 0x1234
        self.last_error = 0
        self.get_state_result = 1
        self.set_state_result = 1
        self.set_timeouts_results = []
        self.read_results = []
        self.write_results = []
        self.closed = []
        self.dcb_bytes = None
        self.state_bytes = None
        self.last_written = b''
        self.CreateFileW = _FakeFunc(self._create_file)
        self.GetCommState = _FakeFunc(self._get_comm_state)
        self.SetCommState = _FakeFunc(self._set_comm_state)
        self.SetCommTimeouts = _FakeFunc(self._set_comm_timeouts)
        self.ReadFile = _FakeFunc(self._read_file)
        self.WriteFile = _FakeFunc(self._write_file)
        self.CancelIoEx = _FakeFunc(self._cancel_io_ex)
        self.CloseHandle = _FakeFunc(self._close_handle)

    def _create_file(self, device, access, share, security, disposition,
                     flags, template):
        self.calls.append(('CreateFileW', device, access, share,
                           disposition, flags, template))
        return self.create_result

    def _get_comm_state(self, handle, dcb):
        self.calls.append(('GetCommState', handle))
        self.state_bytes = dcb.raw
        return self.get_state_result

    def _set_comm_state(self, handle, dcb):
        self.dcb_bytes = dcb.raw
        self.calls.append(('SetCommState', handle, dcb.raw))
        return self.set_state_result

    def _set_comm_timeouts(self, handle, buffer):
        self.calls.append(('SetCommTimeouts', handle, len(buffer), buffer.raw))
        if self.set_timeouts_results:
            return self.set_timeouts_results.pop(0)
        return 1

    def _read_file(self, handle, buf, size, read_ptr, overlapped):
        self.calls.append(('ReadFile', handle, size))
        if self.read_results:
            ok, data = self.read_results.pop(0)
        else:
            ok, data = 1, b''
        if data:
            buf[:len(data)] = data
        read_ptr._obj.value = len(data) if ok else 0
        return ok

    def _write_file(self, handle, data, size, written_ptr, overlapped):
        payload = bytes(data)
        self.last_written = payload
        self.calls.append(('WriteFile', handle, payload))
        if self.write_results:
            result = self.write_results.pop(0)
        else:
            result = (1, len(payload))
        ok, count = result
        written_ptr._obj.value = count
        return ok

    def _cancel_io_ex(self, handle, overlapped):
        self.calls.append(('CancelIoEx', handle))
        return 1

    def _close_handle(self, handle):
        self.calls.append(('CloseHandle', handle))
        self.closed.append(handle)
        return 1


class AuthMismatchRepairTests(unittest.TestCase):
    """Stale host secret vs board secret fails visibly and allows re-pair."""

    def test_repeated_bad_tag_returns_401_and_drops_stale_record_for_repair(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        store_secret = b'aa' * 16
        board_secret = b'bb' * 16
        store.add(DEVICE_ID, 'Finder', store_secret)
        transport = _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, _NoopForwarder(), store,
            log=lambda name, **kw: logs.append((name, kw)))
        request = {'device_id': DEVICE_ID, 'method': 'GET', 'path': '/health',
                   'body': None, 'headers': {}}
        bad_wire = usb_link.encode_request(7, DEVICE_ID, request, board_secret)
        bad_payload = usb_link.cobs_decode(bad_wire[:-1])
        for attempt in range(usb_link.AUTH_FAILURE_REPAIR_THRESHOLD):
            relay.handle_payload(bad_payload)
            relay._flush()
            payload = usb_link.cobs_decode(transport.writes[-1][:-1])
            frame_type, seq, flags, body = usb_link.parse_frame(payload)
            self.assertEqual((frame_type, seq), (usb_link.FRAME_RESP, 7))
            self.assertFalse(flags & usb_link.FLAG_AUTH)
            self.assertTrue(flags & usb_link.FLAG_AUTH_ERROR)
            self.assertEqual(json.loads(body.decode())['status'], 401)
            self.assertNotIn(DEVICE_ID.encode(), body)
            if attempt < usb_link.AUTH_FAILURE_REPAIR_THRESHOLD - 1:
                self.assertIsNotNone(store.get(DEVICE_ID))
        self.assertIsNone(store.get(DEVICE_ID))
        self.assertIn('usb_link_auth_failed_repair', [name for name, _ in logs])
        # Next HELLO now offers a fresh one-time code for explicit pairing.
        relay.handle_payload(usb_link.cobs_decode(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 9,
            json.dumps({'device_id': DEVICE_ID, 'fw': 'touchui-p4-0.2'}).encode())[:-1]))
        relay._flush()
        payload = usb_link.cobs_decode(transport.writes[-1][:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(payload)
        self.assertEqual((frame_type, seq), (usb_link.FRAME_RESP, 9))
        reply = json.loads(body.decode())
        self.assertFalse(reply['paired'])
        self.assertEqual(len(reply['code']), 6)
        self.assertNotIn('secret', reply)
        # The authenticated path with the newly confirmed secret recovers.
        relay.handle_payload(usb_link.cobs_decode(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 10,
            json.dumps({'device_id': DEVICE_ID, 'fw': 'touchui-p4-0.2'}).encode())[:-1]))
        relay._flush()
        self.assertTrue(relay.confirm_pairing(DEVICE_ID, 'Finder'))
        relay._flush()
        relay.handle_payload(usb_link.cobs_decode(usb_link.encode_request(
            11, DEVICE_ID, request, relay.store.get(DEVICE_ID)['secret'])[:-1]))
        relay._flush()
        payload = usb_link.cobs_decode(transport.writes[-1][:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(
            payload, secret=relay.store.get(DEVICE_ID)['secret'])
        self.assertEqual((frame_type, seq), (usb_link.FRAME_RESP, 11))
        self.assertTrue(flags & usb_link.FLAG_AUTH)
        self.assertEqual(json.loads(body.decode())['status'], 200)


class RelayTimingTests(unittest.TestCase):
    """R08: PC-side per-request timing keyed by non-secret sequence."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        self.secret = b'ab' * 16
        self.store.add(DEVICE_ID, 'Finder', self.secret)
        self.clock = [1000]
        self.transport = self
        self.writes = []
        self.write_advance = 400
        self.gateway_advance = 2000
        self.gateway_kind = 'preview'
        self.relay = usb_link.UsbLinkRelay(self, self, self.store)
        self.relay._now_us = lambda: self.clock[0]

    def check_request(self, method, path, body=None):
        return None

    def forward(self, method, path, body=None, headers=None):
        self.clock[0] += self.gateway_advance
        if path.startswith('/api/live/frame'):
            return 200, {'Content-Type': 'image/jpeg'}, b'\xff\xd8jpegdata'
        return 200, {'Content-Type': 'application/json'}, b'{"ok":true,"result":{}}'

    def write(self, data):
        self.clock[0] += self.write_advance
        self.writes.append(bytes(data))

    def close(self):
        pass

    def _request(self, seq, received_us, command=None):
        if command is None:
            method, path = 'GET', '/api/live/frame'
            body = None
        else:
            method, path = 'POST', '/api/command'
            body = {'command': command, 'params': {}}
        document = {'device_id': DEVICE_ID, 'method': method, 'path': path,
                    'body': body, 'headers': {}}
        wire = usb_link.encode_request(seq, DEVICE_ID, document, self.secret)
        payload = usb_link.cobs_decode(wire[:-1])
        frames = self.relay.handle_payload(payload, received_us=received_us)
        self.relay._flush()
        return frames

    def test_per_request_stages_are_attributed_by_sequence(self):
        self.clock = [1000]
        self.relay._now_us = lambda: self.clock[0]
        self._request(7, 500)
        record = self.relay.timing_snapshot(1)[0]
        self.assertEqual(record['seq'], 7)
        self.assertEqual(record['kind'], 'preview')
        self.assertEqual(record['relay_queue_us'], 500)
        self.assertEqual(record['gateway_us'], 2000)
        self.assertEqual(record['serial_write_us'], 400)
        self.assertEqual(record['outbox_wait_us'], 0)
        self.assertGreaterEqual(record['pack_us'], 0)
        self.assertGreater(record['frame_bytes'], 0)
        self.assertEqual(set(record), {
            'seq', 'kind', 'relay_queue_us', 'gateway_us', 'pack_us',
            'outbox_wait_us', 'serial_write_us', 'frame_bytes', 'send_error',
            'status'})
        self.assertIsNone(record['send_error'])
        self.assertEqual(record['status'], 200)

    def test_two_requests_do_not_cross_talk_and_history_is_bounded(self):
        self.clock = [1000]
        self.relay._now_us = lambda: self.clock[0]
        self._request(1, 900, command='camera.get')
        self.clock[0] += 1000
        self.gateway_advance = 50
        self.write_advance = 25
        self._request(2, self.clock[0] - 300)
        self.gateway_advance = 2000
        self.write_advance = 400
        records = self.relay.timing_snapshot(8)
        self.assertEqual([r['seq'] for r in records], [1, 2])
        self.assertEqual(records[0]['kind'], 'command')
        self.assertEqual(records[0]['relay_queue_us'], 100)
        self.assertEqual(records[0]['gateway_us'], 2000)
        self.assertEqual(records[0]['serial_write_us'], 400)
        self.assertEqual(records[1]['kind'], 'preview')
        self.assertEqual(records[1]['relay_queue_us'], 300)
        self.assertEqual(records[1]['gateway_us'], 50)
        self.assertEqual(records[1]['serial_write_us'], 25)
        for seq in range(3, 45):
            self._request(seq, self.clock[0] - 1)
        bounded = self.relay.timing_snapshot(1000)
        self.assertEqual(len(bounded), usb_link.RELAY_TIMING_LIMIT)
        self.assertEqual(bounded[-1]['seq'], 44)
        self.assertEqual(bounded[0]['seq'], 44 - usb_link.RELAY_TIMING_LIMIT + 1)

    def test_timing_records_never_include_secret_or_request_body(self):
        self.clock = [1000]
        self.relay._now_us = lambda: self.clock[0]
        self._request(9, 950, command='camera.get')
        blob = json.dumps(self.relay.timing_snapshot(10))
        for forbidden in (self.secret.hex(), TOKEN, DEVICE_ID,
                          'camera.get', '/api/command'):
            self.assertNotIn(forbidden, blob)


class RelaySendFailureTests(unittest.TestCase):
    """R09: send failures are classified and never block later requests."""

    def _relay(self, transport=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        secret = b'ab' * 16
        store.add(DEVICE_ID, 'Finder', secret)
        transport = transport or _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, _NoopForwarder(), store,
            log=lambda name, **kw: logs.append((name, kw)))
        return relay, transport, secret, logs

    def test_write_failure_records_partial_error_and_drops_queued_frames(self):
        class ShortWriter(_FakeTransport):
            def write(self, data):
                if self.fail_write:
                    raise usb_link.SerialTransportError('short write 4/10')
                super().write(data)
        relay, transport, secret, logs = self._relay(ShortWriter())
        transport.fail_write = True
        relay._timing_begin(9)
        relay._send_frame(usb_link.FRAME_RESP, 9, b'{"ok":true}', secret=secret)
        with self.assertRaises(usb_link.SerialTransportError):
            relay._flush()
        self.assertIn('usb_link_write_error', [name for name, _ in logs])
        record = [r for r in relay.timing_snapshot(8) if r['seq'] == 9]
        self.assertEqual(len(record), 1)
        self.assertEqual(record[0]['send_error'], 'partial')
        transport.fail_write = False
        self.assertTrue(relay._flush())
        # A successful next send is not contaminated by the earlier error.
        relay._timing_begin(10)
        self.assertTrue(relay._send_frame(usb_link.FRAME_RESP, 10, b'{"ok":true}',
                                          secret=secret))
        self.assertTrue(relay._flush())
        records = {r['seq']: r for r in relay.timing_snapshot(8)}
        self.assertEqual(records[9]['send_error'], 'partial')
        self.assertIsNone(records[10]['send_error'])

    def test_unencodable_response_is_classified_without_raising(self):
        relay, transport, secret, logs = self._relay()
        relay._timing_begin(12)
        ok = relay._send_frame(usb_link.FRAME_RESP, 12, b'x' * (usb_link.MAX_BODY + 1),
                               secret=secret)
        self.assertFalse(ok)
        self.assertIn('usb_link_frame_encode_error', [name for name, _ in logs])
        records = {r['seq']: r for r in relay.timing_snapshot(8)}
        self.assertEqual(records[12]['send_error'], 'encode')
        # The oversized frame is never queued; the next valid frame works.
        relay._timing_begin(13)
        self.assertTrue(relay._send_frame(usb_link.FRAME_RESP, 13, b'{"ok":true}',
                                          secret=secret))
        self.assertTrue(relay._flush())
        records = {r['seq']: r for r in relay.timing_snapshot(8)}
        self.assertEqual(records[12]['send_error'], 'encode')
        self.assertIsNone(records[13]['send_error'])
        self.assertEqual(len(transport.writes), 1)


class RelayRecoveryAfterFailureTests(unittest.TestCase):
    """R09: a failed send never blocks the next request/reply."""

    def test_failed_response_then_next_request_is_served(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        secret = b'cd' * 16
        store.add(DEVICE_ID, 'Finder', secret)
        transport = _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, _NoopForwarder(), store,
            log=lambda name, **kw: logs.append((name, kw)))
        request_json = json.dumps({
            'device_id': DEVICE_ID, 'method': 'GET', 'path': '/api/live/frame',
            'body': None, 'headers': {}}).encode('utf-8')
        request_body = (bytes([len(DEVICE_ID)]) + DEVICE_ID.encode('ascii') +
                        request_json)
        req = usb_link.encode_frame(usb_link.FRAME_REQ, 21, request_body, secret=secret)

        # First request: oversized JSON reply (> MAX_BODY) is rejected with
        # a classified 502 error reply rather than a silent timeout.
        class HugeForwarder(_NoopForwarder):
            def forward(self, method, path, body=None, headers=None):
                huge = json.dumps({'blob': 'x' * (usb_link.MAX_BODY + 1024)}).encode('utf-8')
                return 200, {'Content-Type': 'application/json'}, huge
        relay.forwarder = HugeForwarder()
        relay.handle_payload(usb_link.cobs_decode(req[:-1]))
        relay._flush()
        self.assertIn('usb_link_reply_too_large', [n for n, _ in logs])
        self.assertEqual(len(transport.writes), 1)
        payload = usb_link.cobs_decode(transport.writes[0][:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=secret)
        self.assertEqual((frame_type, seq), (usb_link.FRAME_RESP, 21))
        reply = json.loads(body.decode('utf-8'))
        self.assertEqual(reply['status'], 502)
        self.assertIn('too large', json.dumps(reply))
        # Non-JSON oversized bytes are also bounded: invalid reply is
        # converted to a non-JSON marker without echoing the body.
        class BadForwarder(_NoopForwarder):
            def forward(self, method, path, body=None, headers=None):
                return 200, {'Content-Type': 'application/json'}, b'x' * (usb_link.MAX_BODY + 1)
        relay.forwarder = BadForwarder()
        relay.handle_payload(usb_link.cobs_decode(req[:-1]))
        relay._flush()
        self.assertEqual(len(transport.writes), 2)
        # Next request with a normal reply is served normally.
        relay.forwarder = _NoopForwarder()
        relay.handle_payload(usb_link.cobs_decode(req[:-1]))
        relay._flush()
        self.assertEqual(len(transport.writes), 3)
        payload = usb_link.cobs_decode(transport.writes[2][:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=secret)
        self.assertEqual((frame_type, seq), (usb_link.FRAME_RESP, 21))
        reply = json.loads(body.decode('utf-8'))
        self.assertEqual(reply['status'], 200)
        self.assertEqual(reply['body']['ok'], True)


class _NoopForwarder(object):
    def check_request(self, method, path, body=None):
        return None

    def forward(self, method, path, body=None, headers=None):
        return 200, {'Content-Type': 'application/json'}, b'{"ok":true,"result":{}}'


class PairingPersistenceTests(unittest.TestCase):
    """Persistence failures are surfaced and never leave an unauthorized device."""

    def test_confirm_pairing_does_not_send_secret_when_store_write_fails(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        transport = _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, None, store, log=lambda name, **kw: logs.append(name))
        transport.inbound.put(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1, b'{"device_id":"p4-test-device-0001","fw":"t"}'))
        relay.handle_payload(usb_link.cobs_decode(
            usb_link.encode_frame(usb_link.FRAME_HELLO, 1,
                                  b'{"device_id":"p4-test-device-0001","fw":"t"}')[:-1]))
        pending_code = relay.pending_devices()[0]['code']

        def broken_save(devices):
            raise OSError('disk full')
        store._save = broken_save
        self.assertFalse(relay.confirm_pairing(DEVICE_ID, 'Finder'))
        self.assertNotIn('usb_link_paired', logs)
        self.assertIn('usb_link_pair_persist_failed', logs)
        self.assertIsNone(store.get(DEVICE_ID))
        self.assertEqual(relay.pending.code(DEVICE_ID), pending_code)
        self.assertEqual(relay.pending_devices()[0]['code'], pending_code)


class StoreVersionAndDurabilityTests(unittest.TestCase):
    """Store version refusal and secret-free durability diagnosis."""

    def test_unknown_store_version_is_not_overwritten_and_error_is_reported(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'devices.json')
        with open(path, 'w', encoding='utf-8') as stream:
            json.dump({'version': 99, 'devices': {'future-device': {'label': 'x',
                                                                     'secret': '00' * 32}}}, stream)
        before = Path(path).read_bytes()
        store = usb_link.DeviceStore(path)
        with self.assertRaises(ValueError):
            store.add(DEVICE_ID, 'Finder', b'ab' * 16)
        self.assertEqual(Path(path).read_bytes(), before)
        summary = store.snapshot_durability()
        self.assertTrue(summary['path_present'])
        self.assertEqual(summary['version'], 99)
        self.assertIn('unsupported usb device store version', summary['last_error'])
        self.assertNotIn('ab' * 16, json.dumps(summary))

    def test_successful_add_clears_last_error_and_reports_counts_without_secret(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'devices.json')
        store = usb_link.DeviceStore(path)
        store.add('pair-test-device-0001', 'Finder', b'\xcd' * 32)
        summary = store.snapshot_durability()
        self.assertTrue(summary['path_present'])
        self.assertEqual(summary['version'], 1)
        self.assertEqual(summary['device_count'], 1)
        self.assertIsNone(summary['last_error'])
        self.assertNotIn('cd' * 16, json.dumps(summary))
        self.assertTrue(store.remove('pair-test-device-0001'))
        self.assertEqual(store.snapshot_durability()['device_count'], 0)


class HelloReplyAndEchoFailureTests(unittest.TestCase):
    def test_hello_reply_failure_is_logged_and_not_queued(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        transport = _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, _NoopForwarder(), store,
            log=lambda name, **kw: logs.append((name, kw)))
        hello = usb_link.cobs_decode(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 3,
            b'{"device_id":"p4-test-device-0001","fw":"t"}')[:-1])
        # Force the encode/send failure (oversized reply is impossible for a
        # small hello; simulate the send returning False).
        relay._send_frame = lambda *a, **k: False
        relay.handle_payload(hello)
        self.assertIn('usb_link_hello_reply_failed', [n for n, _ in logs])
        self.assertEqual(relay.pending_devices()[0]['device_id'], DEVICE_ID)

    def test_rejected_auth_does_not_echo_device_id_or_secret(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        transport = _FakeTransport()
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, _NoopForwarder(), store,
            log=lambda name, **kw: logs.append((name, kw)))
        body = json.dumps({'device_id': DEVICE_ID, 'method': 'GET',
                           'path': '/api/live/command', 'body': None,
                           'headers': {}}).encode('utf-8')
        request_body = bytes([len(DEVICE_ID)]) + DEVICE_ID.encode('ascii') + body
        wire = usb_link.encode_frame(usb_link.FRAME_REQ, 31, request_body,
                                     secret=b'k' * 32)
        relay.handle_payload(usb_link.cobs_decode(wire[:-1]))
        relay._flush()
        self.assertEqual(len(transport.writes), 1)
        blob = transport.writes[0]
        self.assertNotIn(DEVICE_ID.encode(), blob)
        self.assertNotIn(b'k' * 32, blob)


class PairingRevokePersistenceTests(unittest.TestCase):
    def test_revoke_persist_failure_drops_session_authorization(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = usb_link.DeviceStore(os.path.join(directory.name, 'devices.json'))
        store.add(DEVICE_ID, 'Finder', b'ab' * 16)
        relay = usb_link.UsbLinkRelay(_FakeTransport(), None, store)
        relay._device_id = DEVICE_ID
        relay._authenticated = True

        def broken_save(devices):
            raise OSError('disk full')
        store._save = broken_save
        self.assertTrue(relay.revoke_device(DEVICE_ID))
        self.assertFalse(relay._authenticated)
        # The durable record survives only because the inject failed; the
        # current session authorization is already dropped.
        self.assertIsNotNone(store.get(DEVICE_ID))


class WindowsSerialTransportTests(unittest.TestCase):
    """R05: COMMTIMEOUTS layout/bounds and mocked Win32 serial behavior."""

    def _make_transport(self, fake=None, path='COM7', baud=115200):
        fake = fake or _FakeWin32()
        dll_patch = mock.patch.object(
            ctypes, 'WinDLL', lambda *a, **k: fake, create=True)
        error_patch = mock.patch.object(
            ctypes, 'get_last_error',
            lambda: getattr(fake, 'last_error', 0), create=True)
        dll_patch.start()
        error_patch.start()
        self.addCleanup(dll_patch.stop)
        self.addCleanup(error_patch.stop)
        transport = usb_link.WindowsSerialTransport(path, baud=baud)
        return transport, fake

    def test_commtimeouts_is_explicit_five_dword_20_byte_structure(self):
        raw = usb_link.pack_commtimeouts(0.1, 5.0)
        self.assertEqual(len(raw), 20)
        self.assertEqual(usb_link.COMMTIMEOUTS_SIZE, 20)
        values = usb_link.unpack_commtimeouts(raw)
        self.assertEqual(values['ReadIntervalTimeout'], 0xFFFFFFFF)
        self.assertEqual(values['ReadTotalTimeoutMultiplier'], 0)
        self.assertEqual(values['ReadTotalTimeoutConstant'], 100)
        self.assertEqual(values['WriteTotalTimeoutMultiplier'], 0)
        self.assertEqual(values['WriteTotalTimeoutConstant'], 5000)
        with self.assertRaises(ValueError):
            usb_link.unpack_commtimeouts(raw[:16])
        with self.assertRaises(ValueError):
            usb_link.unpack_commtimeouts(raw + b'\x00')

    def test_commtimeouts_zero_and_clamped_bounds(self):
        self.assertEqual(
            usb_link.unpack_commtimeouts(usb_link.pack_commtimeouts(0))[
                'ReadTotalTimeoutConstant'], 0)
        self.assertEqual(
            usb_link.unpack_commtimeouts(usb_link.pack_commtimeouts(0.0001))[
                'ReadTotalTimeoutConstant'], 1)
        self.assertEqual(
            usb_link.unpack_commtimeouts(usb_link.pack_commtimeouts(100.0))[
                'ReadTotalTimeoutConstant'], 60000)
        self.assertEqual(
            usb_link.unpack_commtimeouts(usb_link.pack_commtimeouts(0.1, 100.0))[
                'WriteTotalTimeoutConstant'], 60000)
        for bad in (-0.1, float('nan'), float('inf'), True, 'x'):
            with self.assertRaises(usb_link.SerialTransportError):
                usb_link.pack_commtimeouts(bad)
        for bad in (0, -1.0, float('nan'), float('inf'), True, 'x'):
            with self.assertRaises(usb_link.SerialTransportError):
                usb_link.pack_commtimeouts(0.1, bad)

    def test_open_sets_20_byte_timeouts_dcb_and_clears_handle_on_close(self):
        transport, fake = self._make_transport()
        self.assertEqual(fake.calls[0][0], 'CreateFileW')
        self.assertEqual(fake.calls[0][1], '\\\\.\\COM7')
        self.assertEqual(fake.calls[0][2], 0x80000000 | 0x40000000)
        self.assertEqual(fake.calls[0][4], 3)
        set_calls = [c for c in fake.calls if c[0] == 'SetCommTimeouts']
        self.assertEqual(len(set_calls), 1)
        self.assertEqual(set_calls[0][2], 20)
        self.assertEqual(len(set_calls[0][3]), 20)
        values = usb_link.unpack_commtimeouts(set_calls[0][3])
        self.assertEqual(values['ReadIntervalTimeout'], 0xFFFFFFFF)
        self.assertEqual(values['ReadTotalTimeoutConstant'], 100)
        self.assertEqual(values['WriteTotalTimeoutConstant'], 5000)
        self.assertEqual(fake.dcb_bytes[:4], struct.pack('<I', 28))
        self.assertEqual(fake.dcb_bytes[4:8], struct.pack('<I', 115200))
        self.assertEqual(fake.dcb_bytes[8:12], struct.pack('<I', 0x00001011))
        self.assertEqual(fake.dcb_bytes[18:21], b'\x08\x00\x00')
        transport.close()
        transport.close()
        self.assertEqual(fake.closed, [0x1234])
        with self.assertRaises(usb_link.SerialTransportError):
            transport.read(0.1)
        with self.assertRaises(usb_link.SerialTransportError):
            transport.write(b'x')

    def test_open_invalid_handle_and_state_failure(self):
        fake = _FakeWin32()
        fake.create_result = ctypes.c_void_p(-1).value
        fake.last_error = 5
        with self.assertRaises(usb_link.SerialTransportError) as context:
            self._make_transport(fake)
        self.assertIn('cannot open COM7 (error 5)', str(context.exception))
        self.assertEqual(fake.closed, [])

        fake = _FakeWin32()
        fake.get_state_result = 0
        fake.last_error = 87
        with self.assertRaises(usb_link.SerialTransportError) as context:
            self._make_transport(fake)
        self.assertIn('GetCommState failed (87)', str(context.exception))
        self.assertEqual(fake.closed, [0x1234])

        fake = _FakeWin32()
        fake.set_state_result = 0
        fake.last_error = 87
        with self.assertRaises(usb_link.SerialTransportError) as context:
            self._make_transport(fake)
        self.assertIn('SetCommState failed (87)', str(context.exception))
        self.assertEqual(fake.closed, [0x1234])

        fake = _FakeWin32()
        fake.set_timeouts_results = [0]
        fake.last_error = 6
        with self.assertRaises(usb_link.SerialTransportError) as context:
            self._make_transport(fake)
        self.assertIn('SetCommTimeouts failed (6)', str(context.exception))
        self.assertEqual(fake.closed, [0x1234])

    def test_read_applies_timeout_only_when_changed(self):
        transport, fake = self._make_transport()
        fake.read_results = [(1, b'abc'), (1, b'')]
        self.assertEqual(transport.read(0.25), b'abc')
        self.assertEqual(transport.read(0.25), b'')
        timeouts = [c for c in fake.calls if c[0] == 'SetCommTimeouts']
        self.assertEqual(len(timeouts), 2)  # open default + first 0.25 read
        self.assertEqual(usb_link.unpack_commtimeouts(timeouts[-1][3])[
            'ReadTotalTimeoutConstant'], 250)
        self.assertEqual(usb_link.unpack_commtimeouts(timeouts[-1][3])[
            'WriteTotalTimeoutConstant'], 5000)
        fake.read_results = [(1, b'')]
        transport.read(0)
        timeouts = [c for c in fake.calls if c[0] == 'SetCommTimeouts']
        self.assertEqual(usb_link.unpack_commtimeouts(timeouts[-1][3])[
            'ReadTotalTimeoutConstant'], 0)
        fake.read_results = [(1, b'')]
        transport.read(100.0)
        timeouts = [c for c in fake.calls if c[0] == 'SetCommTimeouts']
        self.assertEqual(usb_link.unpack_commtimeouts(timeouts[-1][3])[
            'ReadTotalTimeoutConstant'], 60000)
        with self.assertRaises(usb_link.SerialTransportError):
            transport.read(-0.1)
        with self.assertRaises(usb_link.SerialTransportError):
            transport.read(float('nan'))
        with self.assertRaises(usb_link.SerialTransportError):
            transport.read(True)

    def test_read_errors_and_write_short_or_failed(self):
        transport, fake = self._make_transport()
        fake.read_results = [(0, b'')]
        fake.last_error = 121
        self.assertEqual(transport.read(0.05), b'')
        fake.read_results = [(0, b'')]
        fake.last_error = 997
        self.assertEqual(transport.read(0.05), b'')
        # Aborted pending read (e.g. a concurrent close) surfaces as closed.
        fake.read_results = [(0, b'')]
        fake.last_error = 995
        with self.assertRaises(usb_link.SerialTransportError) as context:
            transport.read(0.05)
        self.assertIn('serial port is closed', str(context.exception))
        fake.read_results = [(0, b'')]
        fake.last_error = 22
        with self.assertRaises(usb_link.SerialTransportError) as context:
            transport.read(0.05)
        self.assertIn('serial read failed (22)', str(context.exception))

        transport.write(b'')
        self.assertFalse([c for c in fake.calls if c[0] == 'WriteFile'])
        transport.write(b'hello')
        self.assertEqual(fake.last_written, b'hello')

        fake.write_results = [(1, 2)]
        with self.assertRaises(usb_link.SerialTransportError) as context:
            transport.write(b'hello')
        self.assertIn('short write 2/5', str(context.exception))

        fake.write_results = [(0, 0)]
        fake.last_error = 121
        with self.assertRaises(usb_link.SerialTransportError) as context:
            transport.write(b'hello')
        self.assertIn('serial write failed (error 121)', str(context.exception))

    def test_close_aborts_inflight_read_and_reopen_gets_fresh_handle(self):
        transport, fake = self._make_transport()
        entered = threading.Event()
        release = threading.Event()
        orig_read = fake.ReadFile

        def blocking_read(*args, **kwargs):
            entered.set()
            release.wait(5)
            return orig_read(*args, **kwargs)

        fake.ReadFile = blocking_read
        result = []
        fake.read_results = [(0, b'')]
        fake.last_error = 995

        def do_read():
            try:
                result.append(transport.read(0.2))
            except Exception as error:  # pragma: no cover - asserted below
                result.append(error)

        thread = threading.Thread(target=do_read)
        thread.start()
        self.assertTrue(entered.wait(5))
        closer = threading.Thread(target=transport.close)
        closer.start()
        time.sleep(0.05)
        # close() waits for the in-flight I/O lease before calling CloseHandle.
        self.assertEqual(fake.closed, [])
        release.set()
        closer.join(5)
        thread.join(5)
        self.assertEqual(fake.closed, [0x1234])
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], usb_link.SerialTransportError)
        self.assertIn('serial port is closed', str(result[0]))
        # Closed handle never returns stale bytes as success.
        with self.assertRaises(usb_link.SerialTransportError):
            transport.write(b'x')

        # Reopen creates a new handle and writes the 20-byte timeout block again.
        transport2, fake2 = self._make_transport()
        self.assertIsNot(transport2._handle, transport._handle)
        timeouts = [c for c in fake2.calls if c[0] == 'SetCommTimeouts']
        self.assertEqual(len(timeouts), 1)
        self.assertEqual(len(timeouts[0][3]), 20)
        transport2.close()
        self.assertEqual(fake2.closed, [0x1234])


if __name__ == '__main__':
    unittest.main()
