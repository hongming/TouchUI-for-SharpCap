"""Phase 15R2 — explicit, authenticated simulation capability (offline).

R0-B fix: pairing/HELLO only proves a device relationship; only the signed
host.diagnostics capability bound to the authenticated connection of an
explicitly started simulation channel enables STOP/Sync.

All evidence here is L1 in-process: the REAL firmware/main/usb_link.c (in the
host harness binary, real CRC/HMAC/COBS/cJSON) talks to the REAL
bridge.usb_link.UsbLinkRelay + GatewayForwarder + bridge.finder_stop channel,
with an in-memory serial transport (no real port, no device, no Git write).
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15a as p15a
import test_finder_ui_phase15b as p15b
import test_finder_ui_phase15r0 as r0
import bridge.finder_stop as finder_stop
import bridge.finder_sync as finder_sync
import bridge.host_diagnostics as host_diagnostics
import bridge.usb_link as usb_link

TOKEN = p15b.TOKEN
DEVICE_ID = p15b.DEVICE_ID
SECRET = p15b.SECRET
SESSION_ID = p15b.SESSION_ID
EVIDENCE_DIR = os.environ.get('PHASE15R2_EVIDENCE_DIR')


def _evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')


class UsbHarness(object):
    """Persistent host process running the real firmware usb_link.c harness."""

    _exe = None

    _dir = None

    @classmethod
    def build(cls):
        import atexit
        import shutil
        if cls._exe is not None and Path(cls._exe).is_file():
            return Path(cls._exe)
        if cls._dir is None:
            cls._dir = tempfile.mkdtemp(prefix='phase15r2-usb-')
            atexit.register(shutil.rmtree, cls._dir, True)
        keep = cls._dir
        # 15R4B-7: r0 builds the usb harness once per process into its own
        # build directory (class attribute on R0BCapabilityTests) removed at
        # interpreter exit; r2 keeps its own copy.  If the r0 build did not
        # happen (r0 tests not collected/run first, or the file was removed)
        # build it here instead of copying a missing path on Windows, where
        # the first FileNotFoundError also masks the real compile error.
        # _build_usb_harness() returns the R0BCapabilityTests._usb_exe cache
        # when present and otherwise builds it (15R4B-7: the cache is always
        # anchored on R0BCapabilityTests, also for r2/r3/r4 callers).
        dummy = object.__new__(r0.R0BCapabilityTests)
        dummy.addCleanup = lambda fn, *a, **k: None
        exe = dummy._build_usb_harness()
        target = Path(keep) / Path(exe).name
        shutil.copy(exe, target)
        cls._exe = str(target)
        return target

    def __init__(self, device_id=DEVICE_ID):
        exe = self.build()
        env = dict(r0._child_env() or os.environ)
        env['PHASE15R2_DEVICE_ID'] = device_id
        env['PHASE15R2_SECRET'] = SECRET.hex()
        # 15R4B-7: the harness prints UTF-8 labels ('Stopping\u2026'); decode
        # the pipes as UTF-8 on every host (Windows defaults to ANSI).
        self.proc = subprocess.Popen(
            [str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding='utf-8',
            errors='replace', bufsize=1, env=env)

    def send(self, command):
        self.proc.stdin.write(command + '\n')
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read()
            raise AssertionError('usb harness exited: ' + err[-2000:])
        return line.rstrip('\n')

    def status(self, tag='status'):
        line = self.send('STATUS')
        return self._kv(line)

    def cap(self):
        line = self.send('CAP')
        return self._kv(line)

    @staticmethod
    def _kv(line):
        parts = line.split()
        return dict(part.split('=', 1) for part in parts[1:] if '=' in part)

    def set_time(self, ms):
        line = self.send('TIME %d' % int(ms))
        if line.startswith('time='):
            return self._kv(line)
        # older harness: TIME prints nothing; consume the next line marker
        return self._kv(self.send('STATUS'))

    def hello(self, reply):
        json_text = json.dumps(reply, separators=(',', ':'))
        return self._kv(self.send('HELLO 1 ' + json_text))

    def negotiate(self):
        """Run one background negotiation attempt; return the challenge dict
        (or None) and the status line."""
        line = self.send('NEGOTIATE')
        challenge = None
        if line.startswith('after_negotiate'):
            raise AssertionError('expected tx line, got ' + line)
        # line: tx type=1 seq=N json=<device-id-prefixed json>
        idx = line.index('json=')
        prefix = line[idx + 5:]
        # first byte is the device-id length prefix (non-printable length byte
        # is written as raw byte; the harness prints body as %.*s from the
        # frame body, so the first byte is the binary length prefix).
        doc = self.tx_request(prefix)
        # envelope: relay-style {'body': {'params': ...}} or the bare request
        challenge = (doc['body']['params'] if 'body' in doc else doc['params']).get('finder_sim_challenge')
        status_line = self.proc.stdout.readline().rstrip('\n')
        return challenge, self._kv(status_line)

    def tx(self):
        """Return the last transmitted frame body as raw JSON text (with the
        binary device-id prefix stripped)."""
        line = self.send('TX')
        idx = line.index('json=')
        return line[idx + 5:]

    @staticmethod
    def tx_request(text):
        """Decode the JSON request from a TX body (bare JSON, or a raw
        non-printable device-id length prefix followed by JSON)."""
        raw = text.encode('utf-8', 'surrogateescape')
        if raw[:1] == b'{':
            return json.loads(raw.decode('utf-8'))
        start = raw.find(b'{"device_id"')
        if start >= 0:
            return json.loads(raw[start:].decode('utf-8'))
        id_len = raw[0]
        return json.loads(raw[1 + id_len:].decode('utf-8'))

    def resp(self, seq, resp_obj, authenticated=True):
        json_text = json.dumps(resp_obj, separators=(',', ':'))
        return self._kv(self.send('RESP %d %s' % (int(seq), json_text)))

    def press(self):
        out = []
        line = self.send('PRESS')
        out.append(line)
        out.append(self.proc.stdout.readline().rstrip('\n'))
        return out

    def close(self):
        try:
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.write('QUIT\n')
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    self.proc.kill()
        finally:
            for stream in (self.proc.stdout, self.proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass


class UsbHarnessPathTests(unittest.TestCase):
    def test_copy_preserves_windows_executable_name(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'usb_r0.exe'
            src.write_bytes(b'fixture')
            dest = Path(tmp) / 'copy'
            dest.mkdir()

            class FreshHarness(UsbHarness):
                _exe = None
                _dir = str(dest)

            with patch.object(r0.R0BCapabilityTests, '_build_usb_harness',
                              return_value=src) as build:
                copied = FreshHarness.build()
                self.assertEqual(copied, dest / src.name)
                self.assertEqual(copied.read_bytes(), src.read_bytes())
                self.assertEqual(FreshHarness.build(), copied)
                build.assert_called_once()


class R2RelayAndFirmwareTests(unittest.TestCase):
    """R0-B fix: default relay with (or without) a HELLO session, old relay,
    STOP-only channel, full channel, and revocation edge cases."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='phase15r2-')
        self.addCleanup(self.temp.cleanup)
        self.store = usb_link.DeviceStore(os.path.join(self.temp.name,
                                                       'usb_devices.json'))
        self.store.add(DEVICE_ID, 'phase15r2 relay', SECRET)

    def _relay(self, channel=None, reopen=None, blocked=(), fake_host=None):
        if fake_host is None:
            fake_host = p15a.BlockingGateway(blocked=blocked)
            self.addCleanup(fake_host.close)
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1',
                                              fake_host.port, timeout=2.0)
        transport = p15a.ScriptedSerialTransport('phase15r2-relay')
        self.addCleanup(transport.close)
        logs = []
        kwargs = {'log': lambda name, **kw: logs.append((name, dict(kw)))}
        if channel is not None:
            kwargs['finder_stop_channel'] = channel
        if reopen is not None:
            kwargs['reopen'] = reopen
        relay = usb_link.UsbLinkRelay(transport, forwarder, self.store, **kwargs)
        self.addCleanup(relay.stop)
        relay.start()
        return relay, transport, fake_host, logs

    def _channel(self, enable_sync=False, host_port=None, token=None):
        return finder_stop.FinderStopSimulationChannel(
            TOKEN if token is None else token, '127.0.0.1',
            1 if host_port is None else host_port,
            {'device_id': DEVICE_ID, 'session_id': SESSION_ID},
            enable_sync=enable_sync)

    @staticmethod
    def _feed_harness_with_tx(relay, transport, harness, seq):
        """Take the harness's last TX JSON (signed request body) and feed it
        to the relay as a real authenticated REQ frame (real CRC + HMAC +
        device prefix).  The device declares its own clock epoch; the relay
        echoes it (MAC-covered) in the signed capability."""
        # Phase 15R4A-2: the single challenge TX is written by the challenge
        # TX service as a real frame body (device-id length prefix + JSON);
        # the host TX printer strips the prefix when it can.
        request = UsbHarness.tx_request(harness.tx())
        frame = usb_link.encode_request(seq, DEVICE_ID, request, SECRET)
        transport.feed(frame)
        return request

    def _reply_for(self, transport, seq, timeout=3.0, want=None):
        """Wait for a signed command reply with this seq (optionally matching
        a predicate on the parsed body)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in self._all_command_replies(transport):
                if item['seq'] != seq:
                    continue
                if want is None or want(item):
                    return item
            time.sleep(0.01)
        return None

    @staticmethod
    def _all_command_replies(transport):
        """All signed command replies sent so far on the transport."""
        out = []
        decoder = usb_link.FrameDecoder()
        try:
            payloads = decoder.feed(bytes(transport.sent_bytes()))
        except Exception:
            return out
        for payload in payloads:
            try:
                frame_type, seq, flags, body = usb_link.parse_frame(
                    payload, secret=SECRET)
            except ValueError:
                continue
            if frame_type != usb_link.FRAME_RESP or not (flags & usb_link.FLAG_AUTH):
                continue
            parsed = json.loads(body.decode('utf-8')) if body else None
            if isinstance(parsed, dict) and 'status' in parsed and 'body' in parsed:
                out.append({'type': frame_type, 'seq': seq, 'flags': flags,
                            'body': parsed})
        return out

    def _relay_command_reply(self, transport, seq=None, timeout=3.0,
                             count=1, epoch=None):
        """Return the count-th signed command reply (or the one for epoch).

        Phase 15R2 freezes the relay's signed frame sequence to its transport
        epoch (reply seq == request transport_epoch), so replies are matched
        by that frozen sequence rather than by the request seq."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            replies = []
            decoder = usb_link.FrameDecoder()
            try:
                payloads = decoder.feed(bytes(transport.sent_bytes()))
            except Exception:
                payloads = []
            for payload in payloads:
                try:
                    frame_type, seq, flags, body = usb_link.parse_frame(
                        payload, secret=SECRET)
                except ValueError:
                    continue
                if frame_type != usb_link.FRAME_RESP:
                    continue
                if not (flags & usb_link.FLAG_AUTH):
                    continue
                parsed = json.loads(body.decode('utf-8')) if body else None
                if not (isinstance(parsed, dict) and 'status' in parsed and
                        'body' in parsed):
                    continue
                if epoch is not None:
                    # Priority-mode relay replies carry the frozen epoch seq;
                    # a default relay answers with the request seq.  Return
                    # any signed command reply, recording the frame seq.
                    replies.append({'type': frame_type, 'seq': seq,
                                    'flags': flags, 'body': parsed})
                    continue
                replies.append({'type': frame_type, 'seq': seq,
                                'flags': flags, 'body': parsed})
            if epoch is not None:
                if replies:
                    return replies[-1]
            elif len(replies) >= count:
                return replies[count - 1]
            time.sleep(0.01)
        return None

    def _relay_reply_frame(self, transport, seq, timeout=3.0, after=0,
                           command_reply=False):
        """Return a decoded RESP frame for this seq.

        HELLO replies are plain {paired,label,...} documents while request
        replies wrap the forwarded Gateway document as {status,headers,
        body}; command_reply selects which kind is awaited."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            seen = 0
            for item in p15b.decode_responses(transport):
                if item['type'] != usb_link.FRAME_RESP:
                    continue
                body = item['body'] if isinstance(item['body'], dict) else {}
                is_command = 'status' in body and 'body' in body
                if is_command != command_reply:
                    continue
                if item['seq'] == seq:
                    if seen >= after:
                        return item
                    seen += 1
            time.sleep(0.01)
        return None

    def test_stop_only_channel_binds_stop_without_sync_and_default_relay_never_writes(self):
        # --- STOP-only explicit channel --------------------------------
        # The simulation channel's own loopback forwarder is the isolated
        # fake host (token-authenticated), never a real Gateway or driver.
        fake_host = p15a.BlockingGateway()
        self.addCleanup(fake_host.close)
        channel = self._channel(enable_sync=False, host_port=fake_host.port,
                                token=p15a.TOKEN)
        relay, transport, _, logs = self._relay(channel=channel, fake_host=fake_host)
        harness = UsbHarness()
        self.addCleanup(harness.close)
        harness.set_time(1000)
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'phase15r2'}).encode()
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 1, hello_body))
        hello = self._relay_reply_frame(transport, 1)
        self.assertEqual(hello['body']['session_id'], SESSION_ID,
                         'explicit simulation relay echoes its session id')
        harness.hello(hello['body'])
        cap = harness.cap()
        self.assertEqual((cap['stop'], cap['sync']), ('0', '0'),
                         'HELLO alone never grants capability')
        # Set the harness clock to the relay's connection epoch BEFORE the
        # device builds its challenge so sha256(frame_key|epoch) equals the
        # relay's connection key (in the real system the device's time is
        # the epoch it declares; the relay answers with its own).  The relay
        # transport epoch is fixed for the connection's lifetime.
        challenge, status = harness.negotiate()
        self.assertIsNotNone(challenge)
        self.assertEqual(challenge['transport_epoch'], 1000)
        self.assertEqual(challenge['device_id'], DEVICE_ID)
        self.assertEqual(challenge['session_id'], SESSION_ID)
        # Feed the challenge request into the relay (real signed REQ).
        self._feed_harness_with_tx(relay, transport, harness,
                                   challenge['seq'])
        frame = self._reply_for(transport, challenge['seq'])
        self.assertIsNotNone(frame)
        result = frame['body']['body']['result']
        self.assertEqual(result['finder_sim']['stop'], True)
        self.assertEqual(result['finder_sim']['sync'], False)
        # the echo carries the firmware's current link generation (the
        # HELLO session bootstrap + the challenge's own generation; the relay
        # echoes it verbatim and binds its own transport generation separately)
        cap_before = harness.cap()
        self.assertEqual(result['finder_sim_echo'],
                         {'seq': challenge['seq'],
                          'link_generation': int(cap_before['gen'])})
        self.assertEqual(result['finder_sim']['transport_epoch'], 1000)
        self.assertEqual(result['finder_sim']['request_key'],
                         challenge['request_key'])
        # Deliver the signed diagnostics reply to the firmware.
        harness.resp(challenge['seq'], frame['body'])
        cap = harness.cap()
        self.assertEqual((cap['stop'], cap['sync']), ('1', '0'),
                         'STOP-only channel binds STOP but never Sync')
        # Press STOP: real firmware C registers + prints one STOP frame.
        press = harness.press()
        self.assertEqual(press[0], 'press=1')
        kv = harness._kv(press[1])
        self.assertEqual(kv['stop_frames'], '1')
        stop_line = harness.send('STOP_TX')
        self.assertIn('have=1', stop_line)
        stop_doc = stop_line.split(' json=', 1)[1]
        stop_request = json.loads(stop_doc)
        self.assertEqual(stop_request['body']['command'], 'finder.stop')
        params = stop_request['body']['params']
        self.assertIn('finder_sim_version', params)
        self.assertIn('finder_sim_request', params)
        self.assertEqual(params['finder_sim_version'], 1)
        self.assertEqual(params['finder_sim_request'], challenge['request_key'])
        self.assertEqual(channel.bound_request_key(), challenge['request_key'])
        # The relay accepts the bound STOP and forwards it to the isolated
        # loopback host (fake host returns 200; no real driver, no real port).
        # Real relay dispatch of the exact bound document:
        stop_seq = challenge['seq'] + 1
        params_for_relay = dict(params, session_id=SESSION_ID)
        transport.feed(p15b.request_frame(stop_seq, 'finder.stop',
                                          params_for_relay))
        stop_frame = self._reply_for(
            transport, stop_seq,
            want=lambda it: isinstance(it['body'].get('body'), dict) and
            isinstance(it['body']['body'].get('result'), dict) and
            it['body']['body']['result'].get('sim_command') == 'finder.stop')
        self.assertIsNotNone(stop_frame)
        self.assertEqual(stop_frame['body']['status'], 200,
                         'bound STOP accepted by relay: %r' % (stop_frame,))
        self.assertIn('finder.stop', [c['command'] for c in fake_host.calls])
        # A Sync command on this STOP-only channel is refused, zero writes.
        sync_params = {'solution_id': 'sol-r2', 'operation_id': '1' * 32,
                       'finder_sim_version': 1,
                       'finder_sim_request': challenge['request_key']}
        transport.feed(p15b.request_frame(stop_seq + 1, 'finder.sync.prepare',
                                          sync_params))
        sync_frame = self._reply_for(transport, stop_seq + 1)
        self.assertIsNotNone(sync_frame)
        self.assertEqual(sync_frame['body']['status'], 403)
        self.assertEqual(sync_frame['body']['body'],
                         {'error': 'finder sync path disabled'})
        _evidence('stop_only_channel.json', {
            'hello_session_id_equals_binding': True,
            'cap_after_hello': {'stop': 0, 'sync': 0},
            'cap_after_bound_diagnostics': {'stop': 1, 'sync': 0},
            'press': press,
            'stop_request_binding_fields': sorted(
                k for k in params if k.startswith('finder_sim')),
            'relay_stop_status': stop_frame['body']['status'],
            'relay_sync_prepare_status': sync_frame['body']['status'],
            'relay_sync_prepare_body': sync_frame['body']['body'],
        })

    def test_full_channel_enables_sync_only_after_stop_binding(self):
        channel = self._channel(enable_sync=True)
        relay, transport, fake_host, logs = self._relay(channel=channel)
        harness = UsbHarness()
        self.addCleanup(harness.close)
        harness.set_time(1000)
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'phase15r2'}).encode()
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 1, hello_body))
        hello = self._relay_reply_frame(transport, 1)
        harness.hello(hello['body'])
        self.assertEqual(harness.cap()['stop'], '0')
        challenge, _ = harness.negotiate()
        self._feed_harness_with_tx(relay, transport, harness, challenge['seq'])
        frame = self._reply_for(transport, challenge['seq'])
        self.assertIsNotNone(frame)
        result = frame['body']['body']['result']
        self.assertEqual(result['finder_sim']['request_key'],
                         challenge['request_key'])
        self.assertEqual((result['finder_sim']['stop'],
                          result['finder_sim']['sync']), (True, True))
        harness.resp(challenge['seq'], frame['body'])
        cap = harness.cap()
        self.assertEqual((cap['stop'], cap['sync']), ('1', '1'))
        _evidence('full_channel.json', {
            'cap_after_binding': {'stop': 1, 'sync': 1},
            'capability_result': {
                'version': result['finder_sim']['version'],
                'stop': result['finder_sim']['stop'],
                'sync': result['finder_sim']['sync']},
        })

    def test_old_relay_without_capability_never_authorizes(self):
        # Default relay (no simulation channel) + a legacy relay that echoes a
        # session id in HELLO: the firmware negotiates, the reply has no
        # finder_sim field -> STOP stays unavailable, zero STOP frames.
        relay, transport, fake_host, logs = self._relay()
        harness = UsbHarness()
        self.addCleanup(harness.close)
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'phase15r2'}).encode()
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 1, hello_body))
        hello = self._relay_reply_frame(transport, 1)
        self.assertNotIn('session_id', hello['body'])
        harness.hello(hello['body'])
        # The firmware has no session id from a default relay, so negotiation
        # cannot even run (no challenge); capacity stays 0.
        self.assertEqual(harness.cap()['stop'], '0')
        press = harness.press()
        self.assertEqual(press[0], 'press=0')
        self.assertIn('stop_frames=0', press[1])
        # Legacy session echo: firmware negotiates; the real default relay
        # receives the challenge but declares nothing.
        harness2 = UsbHarness()
        self.addCleanup(harness2.close)
        harness2.set_time(1000)
        legacy_hello = {'paired': True, 'label': 'legacy',
                        'session_id': 'b' * 32}
        harness2.hello(legacy_hello)
        challenge, _ = harness2.negotiate()
        self.assertIsNotNone(challenge)
        # The relay's real diagnostics answer for this challenge (no channel)
        self._feed_harness_with_tx(relay, transport, harness2,
                                   challenge['seq'])
        frame = self._reply_for(transport, challenge['seq'])
        self.assertIsNotNone(frame)
        self.assertNotIn('finder_sim', frame['body']['body']['result'])
        self.assertNotIn('finder_sim_echo', frame['body']['body']['result'])
        harness2.resp(challenge['seq'], frame['body'])
        self.assertEqual(harness2.cap()['stop'], '0')
        press2 = harness2.press()
        self.assertEqual(press2[0], 'press=0')
        self.assertIn('stop_frames=0', press2[1])
        _evidence('old_and_default_relay.json', {
            'default_relay_hello_keys': sorted(hello['body'].keys()),
            'default_relay_press': press,
            'legacy_echo_negotiate_challenge_sent': True,
            'relay_reply_has_finder_sim': 'finder_sim' in frame['body']['body']['result'],
            'legacy_echo_cap_after_reply': harness2.cap(),
            'legacy_echo_press': press2,
        })

    def test_relay_forwarder_is_never_bypassed_by_capability(self):
        # Even when a channel IS bound, the ordinary Gateway forwarder still
        # refuses finder.* (the channel's own loopback HTTP is the only path).
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1', 1)
        body = json.dumps({'command': 'finder.stop', 'params': {
            'stop_id': 'ab' * 16, 'device_id': DEVICE_ID,
            'session_id': SESSION_ID, 'link_generation': 1,
            'finder_sim_version': 1,
            'finder_sim_request': 'ef' * 16}}).encode()
        self.assertEqual(forwarder.check_request('POST', '/api/command', body),
                         'command not allowed: finder.stop')
        self.assertNotIn('finder.stop', usb_link.DEVICE_ALLOWED_COMMANDS)
        for command in finder_sync.FINDER_SYNC_COMMANDS:
            self.assertNotIn(command, usb_link.DEVICE_ALLOWED_COMMANDS)


if __name__ == '__main__':
    unittest.main()
