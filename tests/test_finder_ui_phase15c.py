"""Phase 15C L1 blocker-injection, STOP preemption trace and latency tests.

All tests run in-process: actual production firmware STOP C state machine
(compiled to a host shared library via ctypes), real UsbLinkRelay priority
dispatch, isolated loopback Gateway/Router/adapter, fake Dispatcher and
recording fake ASCOM mount.  No serial port, existing service, hardware,
profile or credential is touched.
"""
import atexit
import ctypes
import http.server
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15a as p15a
import test_finder_ui_phase15b as p15b
import bridge.finder_stop as finder_stop
import bridge.usb_link as usb_link
from bridge.finder_sim import FinderStopSimulationEnvironment
from bridge.core import BridgeError

TOKEN = p15b.TOKEN
DEVICE_ID = p15b.DEVICE_ID
SECRET = p15b.SECRET
SESSION_ID = p15b.SESSION_ID
# Phase 15R1 SIM trial geometry: 180x80 at (510,2) -> x=[510,690), y=[2,82).
STOP_X, STOP_Y, STOP_W, STOP_H = 510, 2, 180, 80
EVIDENCE_DIR = os.environ.get('PHASE15C_EVIDENCE_DIR')


def _wait_clock():
    """15R4B-7: host clock for wait-loop deadlines and elapsed loops; same
    high-resolution source as the stage stamps (Windows monotonic() ticks at
    15.625 ms)."""
    if sys.platform == 'win32':
        return time.perf_counter()
    return time.monotonic()


def _now_s():
    """15R4B-7: one high-resolution host clock in seconds for every phase15c
    trace stamp and comparison.  Windows ``time.monotonic()`` ticks at
    15.625 ms (GetTickCount64), so a 1 ms STOP chain produced equal stamps
    and strict order assertions failed; ``time.perf_counter_ns()`` is a
    high-resolution monotonic counter there.  POSIX keeps monotonic()."""
    if sys.platform == 'win32':
        return time.perf_counter_ns() / 1e9
    return time.monotonic()


FW = ROOT / 'firmware'
MAIN = FW / 'main'
if str(MAIN) not in sys.path:
    sys.path.insert(0, str(MAIN))


def compiler_prefix():
    """15R4B-7: argv prefix list of the host C compiler (shared lookup:
    Windows MSYS2 UCRT64 MinGW-w64 on PATH, else the known directories)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module.find_compiler()


def write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


# --- actual firmware C state machine (host shared library via ctypes) -------

class CStopCtx(ctypes.Structure):
    _fields_ = [
        ('active', ctypes.c_bool),
        ('state', ctypes.c_int),
        ('has_final', ctypes.c_bool),
        ('final_state', ctypes.c_int),
        ('generation', ctypes.c_uint32),
        ('stop_id', ctypes.c_char * 33),
        ('device_id', ctypes.c_char * 65),
        ('session_id', ctypes.c_char * 65),
        ('link_generation', ctypes.c_uint32),
        ('seq', ctypes.c_uint16),
        ('requested_ms', ctypes.c_int64),
        ('deadline_ms', ctypes.c_int64),
        ('accepted_ms', ctypes.c_int64),
        ('accept_ms', ctypes.c_int64),
        ('expired_committed', ctypes.c_bool),
        ('reason', ctypes.c_char * 40),
    ]


class CStopResponse(ctypes.Structure):
    _fields_ = [
        ('frame_is_resp', ctypes.c_bool),
        ('authenticated', ctypes.c_bool),
        ('seq', ctypes.c_uint16),
        ('status', ctypes.c_int),
        ('gateway_ok', ctypes.c_bool),
        ('has_result', ctypes.c_bool),
        ('has_accepted', ctypes.c_bool),
        ('accepted', ctypes.c_bool),
        ('has_stopped', ctypes.c_bool),
        ('stopped', ctypes.c_bool),
        ('has_link_generation', ctypes.c_bool),
        ('link_generation', ctypes.c_uint32),
        ('stop_id', ctypes.c_char_p),
        ('device_id', ctypes.c_char_p),
        ('session_id', ctypes.c_char_p),
        ('state_text', ctypes.c_char_p),
    ]


class CTouchState(ctypes.Structure):
    _fields_ = [
        ('prev_count', ctypes.c_int),
        ('prev_inside', ctypes.c_int),
        ('gesture_consumed', ctypes.c_bool),
    ]


class CTouchResult(ctypes.Structure):
    _fields_ = [
        ('trigger', ctypes.c_bool),
        ('consume_gesture', ctypes.c_bool),
        ('inside_count', ctypes.c_int),
        ('count', ctypes.c_int),
    ]


class CTxGate(ctypes.Structure):
    _fields_ = [('stop_pending', ctypes.c_bool)]


class FirmwareStopLibrary(object):
    def __init__(self):
        cc_argv = compiler_prefix()
        if not cc_argv:
            raise unittest.SkipTest('no host C compiler available')
        cc = cc_argv[0]
        self._tmp = tempfile.TemporaryDirectory(prefix='phase15c-c-stop-')
        atexit.register(self._cleanup)
        suffix = '.dylib' if sys.platform == 'darwin' else '.so'
        path = os.path.join(self._tmp.name, 'libfinder_stop' + suffix)
        cmd = [cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-fPIC']
        if sys.platform == 'darwin':
            cmd += ['-dynamiclib']
        else:
            cmd += ['-shared']
        cmd += ['-I', str(MAIN), str(MAIN / 'finder_stop.c'), '-o', path]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr + proc.stdout)
        lib = ctypes.CDLL(path)
        lib.finder_stop_init.argtypes = [ctypes.POINTER(CStopCtx)]
        lib.finder_stop_init.restype = None
        lib.finder_stop_is_active.argtypes = [ctypes.POINTER(CStopCtx)]
        lib.finder_stop_is_active.restype = ctypes.c_bool
        lib.finder_stop_touch_reset.argtypes = [ctypes.POINTER(CTouchState)]
        lib.finder_stop_touch_reset.restype = None
        lib.finder_stop_touch_update.argtypes = [
            ctypes.POINTER(CTouchState), ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(CTouchResult)]
        lib.finder_stop_touch_update.restype = None
        lib.finder_stop_begin.argtypes = [
            ctypes.POINTER(CStopCtx), ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint16,
            ctypes.c_int64, ctypes.c_int64]
        lib.finder_stop_begin.restype = ctypes.c_bool
        lib.finder_stop_apply_response.argtypes = [
            ctypes.POINTER(CStopCtx), ctypes.POINTER(CStopResponse),
            ctypes.c_int64]
        lib.finder_stop_apply_response.restype = ctypes.c_int
        lib.finder_stop_promote.argtypes = [ctypes.POINTER(CStopCtx)]
        lib.finder_stop_promote.restype = ctypes.c_bool
        lib.finder_stop_timeout.argtypes = [ctypes.POINTER(CStopCtx), ctypes.c_int64]
        lib.finder_stop_timeout.restype = ctypes.c_bool
        lib.finder_stop_link_lost.argtypes = [
            ctypes.POINTER(CStopCtx), ctypes.c_int64, ctypes.c_char_p]
        lib.finder_stop_link_lost.restype = ctypes.c_bool
        lib.finder_stop_state_label.argtypes = [ctypes.c_int]
        lib.finder_stop_state_label.restype = ctypes.c_char_p
        lib.finder_stop_format_id.argtypes = [ctypes.c_char_p,
                                              ctypes.POINTER(ctypes.c_uint8)]
        lib.finder_stop_format_id.restype = None
        lib.finder_stop_format_request.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        lib.finder_stop_format_request.restype = ctypes.c_size_t
        lib.finder_stop_format_request_ex.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
        lib.finder_stop_format_request_ex.restype = ctypes.c_size_t
        lib.finder_stop_tx_gate_init.argtypes = [ctypes.POINTER(CTxGate)]
        lib.finder_stop_tx_gate_init.restype = None
        lib.finder_stop_tx_request_priority.argtypes = [ctypes.POINTER(CTxGate)]
        lib.finder_stop_tx_request_priority.restype = None
        lib.finder_stop_tx_ordinary_allowed.argtypes = [
            ctypes.POINTER(CTxGate)]
        lib.finder_stop_tx_ordinary_allowed.restype = ctypes.c_bool
        lib.finder_stop_tx_complete_priority.argtypes = [ctypes.POINTER(CTxGate)]
        lib.finder_stop_tx_complete_priority.restype = None
        self.lib = lib
        # Sanity: structure layout matches actual production C module.
        self._tmp_path = path

    def _cleanup(self):
        # 15R4B-3: drop the weakref finalizer entry first and clean the
        # directory explicitly (no "Implicitly cleaning up" ResourceWarning
        # at interpreter exit); the library stays loaded until exit.
        try:
            self._tmp._finalizer.detach()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass


_LIB = None


def firmware_lib():
    global _LIB
    if _LIB is None:
        _LIB = FirmwareStopLibrary()
    return _LIB.lib


class FirmwareStop(object):
    """Thin ctypes caller around actual firmware finder_stop.c state machine."""

    def __init__(self, device_id=DEVICE_ID, session_id=SESSION_ID):
        self.lib = firmware_lib()
        self.ctx = CStopCtx()
        self.lib.finder_stop_init(ctypes.byref(self.ctx))
        self.touch = CTouchState()
        self.lib.finder_stop_touch_reset(ctypes.byref(self.touch))
        self.device_id = device_id
        self.session_id = session_id
        self.last_touch_at = None
        self.last_ui_requested_at = None
        self._xs = (ctypes.c_int * 5)(STOP_X + 20, 0, 0, 0, 0)
        self._ys = (ctypes.c_int * 5)(STOP_Y + 20, 0, 0, 0, 0)

    def touch_update(self, points):
        xs = (ctypes.c_int * 5)(*[p[0] for p in points + [(0, 0)] * (5 - len(points))])
        ys = (ctypes.c_int * 5)(*[p[1] for p in points + [(0, 0)] * (5 - len(points))])
        out = CTouchResult()
        self.lib.finder_stop_touch_update(
            ctypes.byref(self.touch), len(points), xs, ys,
            STOP_X, STOP_Y, STOP_W, STOP_H, ctypes.byref(out))
        return out

    def touch_down(self, points=None):
        points = points or [(STOP_X + 20, STOP_Y + 20)]
        self.last_touch_at = _now_s()
        return self.touch_update(points)

    def touch_release(self):
        return self.touch_update([])

    def label(self):
        return self.lib.finder_stop_state_label(self.ctx.state).decode('utf-8')

    def begin_from_touch(self, seq, stop_id=None, link_generation=2,
                         timeout_ms=5000, timeout_clock_ms=None):
        trigger = self.touch_down()
        if not trigger.trigger:
            raise AssertionError('simulated touch did not trigger STOP')
        if stop_id is None:
            rnd = (ctypes.c_uint8 * 16)(*[((seq + i * 17) & 0xFF)
                                          for i in range(16)])
            out = ctypes.create_string_buffer(33)
            self.lib.finder_stop_format_id(out, rnd)
            stop_id = out.value.decode('ascii')
        now_ms = int((_now_s() if timeout_clock_ms is None
                      else timeout_clock_ms) * 1000)
        started = self.lib.finder_stop_begin(
            ctypes.byref(self.ctx), stop_id.encode('ascii'),
            self.device_id.encode('ascii'), self.session_id.encode('ascii'),
            int(link_generation), int(seq), now_ms, int(timeout_ms))
        if not started:
            raise AssertionError('firmware STOP begin rejected')
        requested_label = self.label()
        self.last_ui_requested_at = _now_s()
        return stop_id, requested_label

    def format_request(self, stop_id, link_generation=2, request_key=None):
        # Phase 15R2: the STOP request carries the capability binding
        # (finder_sim_version + finder_sim_request) built by the firmware's
        # finder_stop_format_request_ex with the bound connection key.
        out = ctypes.create_string_buffer(768)
        if request_key is None:
            raise AssertionError('bound request key required (Phase 15R2)')
        size = self.lib.finder_stop_format_request_ex(
            out, len(out), self.device_id.encode('ascii'),
            stop_id.encode('ascii'), self.session_id.encode('ascii'),
            int(link_generation), request_key.encode('ascii'))
        if not size:
            raise AssertionError('firmware STOP request builder failed')
        return json.loads(out.raw[:size].decode('utf-8'))

    def apply_reply(self, frame):
        """Match a relay RESP frame using actual firmware response logic."""
        body = frame.get('body')
        reply = body if isinstance(body, dict) else {}
        gateway_body = reply.get('body')
        if not isinstance(gateway_body, dict):
            gateway_body = {}
        result = gateway_body.get('result')
        if not isinstance(result, dict):
            result = None
        rx = CStopResponse()
        rx.frame_is_resp = (frame.get('type') == usb_link.FRAME_RESP)
        rx.authenticated = bool(frame.get('authenticated'))
        rx.seq = int(frame.get('seq') or 0)
        rx.status = int(reply.get('status') or 0)
        rx.gateway_ok = gateway_body.get('ok') is True
        refs = []
        if result is not None:
            rx.has_result = True
            if isinstance(result.get('accepted'), bool):
                rx.has_accepted = True
                rx.accepted = result['accepted']
            if isinstance(result.get('stopped'), bool):
                rx.has_stopped = True
                rx.stopped = result['stopped']
            lg = result.get('link_generation')
            if (isinstance(lg, int) and not isinstance(lg, bool) and
                    0 <= lg <= 0xFFFFFFFF):
                rx.has_link_generation = True
                rx.link_generation = lg
            for field in ('stop_id', 'device_id', 'session_id', 'state'):
                value = result.get(field)
                if isinstance(value, str):
                    data = value.encode('utf-8')
                    refs.append(data)
                    if field != 'state':
                        setattr(rx, field, data)
                    else:
                        rx.state_text = data
        now_ms = int(_now_s() * 1000)
        applied = self.lib.finder_stop_apply_response(
            ctypes.byref(self.ctx), ctypes.byref(rx), now_ms)
        stopping_label = self.label()
        promoted = self.lib.finder_stop_promote(ctypes.byref(self.ctx))
        final_label = self.label()
        return {
            'applied': int(applied),
            'stopping_label': stopping_label,
            'promoted': bool(promoted),
            'final_label': final_label,
            'state': self.ctx.state,
            'active': bool(self.lib.finder_stop_is_active(
                ctypes.byref(self.ctx))),
            'reason': self.ctx.reason.decode('utf-8', 'replace'),
            'generation': self.ctx.generation,
        }

    def timeout(self):
        now_ms = int(_now_s() * 1000)
        changed = self.lib.finder_stop_timeout(
            ctypes.byref(self.ctx), now_ms)
        return bool(changed), self.label(), self.ctx.reason.decode(
            'utf-8', 'replace')

    def release_and_check_fresh(self):
        self.touch_release()


# --- isolated HTTP gateway with per-command barriers + preview frames --------

class TimingGateway(object):
    """Isolated loopback Gateway fixture with timeout-protected barriers."""

    def __init__(self, jpeg=b'\xff\xd8phase15c-preview\xff\xd9'):
        self._condition = threading.Condition()
        self._held = set()
        self._permits = defaultdict(int)
        self._entered = defaultdict(int)
        self._replies = defaultdict(int)
        self._inside = defaultdict(int)
        self.events = []
        self.calls = []
        self._closed = False
        self._jpeg = bytes(jpeg)
        self._frame_index = 0
        gateway = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body, content_type='application/json',
                       extra_headers=None):
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                for key, value in (extra_headers or {}).items():
                    self.send_header(str(key), str(value))
                self.end_headers()
                self.wfile.write(body)

            def _barrier_enter(self, key, method, path, authorized=True):
                entered_at = _now_s()
                with gateway._condition:
                    gateway.calls.append({
                        'key': key, 'method': method, 'path': path,
                        'authorized': authorized, 'entered_at': entered_at})
                    gateway.events.append({
                        'event': 'http_enter', 'key': key,
                        'method': method, 'path': path,
                        'at': entered_at,
                        'authorized': authorized})
                    gateway._entered[key] += 1
                    gateway._inside[key] += 1
                    gateway._condition.notify_all()
                    while (key in gateway._held and
                           gateway._permits[key] == 0 and not gateway._closed):
                        gateway._condition.wait(10.0)
                    if gateway._permits[key] > 0:
                        gateway._permits[key] -= 1
                    gateway._inside[key] -= 1
                    gateway._condition.notify_all()
                return entered_at

            def _barrier_leave(self, key, entered_at, blocked):
                finished_at = _now_s()
                with gateway._condition:
                    gateway._replies[key] += 1
                    gateway.events.append({
                        'event': 'http_reply', 'key': key,
                        'at': finished_at, 'blocked': blocked,
                        'elapsed_ms': round((finished_at - entered_at) * 1000, 3)})
                    gateway._condition.notify_all()
                return finished_at

            def do_GET(self):
                path = self.path.split('?', 1)[0]
                if path == '/health':
                    self._reply(200, json.dumps({'ok': True, 'build': 'phase15c-sim'}).encode())
                    return
                if path == '/api/live/frame':
                    key = 'live_preview.frame'
                    with gateway._condition:
                        blocked = key in gateway._held
                    entered_at = self._barrier_enter(key, 'GET', path)
                    with gateway._condition:
                        gateway._frame_index += 1
                        frame_index = gateway._frame_index
                    self._barrier_leave(key, entered_at, blocked)
                    self._reply(200, gateway._jpeg, 'image/jpeg',
                                {'X-Frame-Index': frame_index})
                    return
                self._reply(404, b'{"error":"not found"}')

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length)
                try:
                    document = json.loads(raw.decode('utf-8'))
                except (ValueError, UnicodeDecodeError):
                    document = None
                command = document.get('command') if isinstance(document, dict) else None
                authorized = (isinstance(document, dict) and
                              document.get('token') == TOKEN)
                key = command if isinstance(command, str) else str(command)
                if not authorized or self.path.split('?', 1)[0] != '/api/command':
                    self._barrier_enter(key, 'POST', self.path, authorized=False)
                    self._barrier_leave(key, _now_s(), False)
                    self._reply(401, b'{"error":"unauthorized"}')
                    return
                with gateway._condition:
                    blocked = key in gateway._held
                entered_at = self._barrier_enter(key, 'POST', self.path)
                self._barrier_leave(key, entered_at, blocked)
                self._reply(200, json.dumps({
                    'id': document.get('id'), 'ok': True,
                    'result': {'sim_command': command,
                               'blocked_until_release': bool(blocked)}},
                    separators=(',', ':')).encode('utf-8'))

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, name='phase15c-http', daemon=True)
        self.thread.start()

    def hold(self, key):
        with self._condition:
            self._held.add(key)
            self._condition.notify_all()

    def release(self, key):
        with self._condition:
            self._permits[key] += 1
            self._condition.notify_all()

    def wait_entered(self, key, count, timeout=3.0):
        deadline = _now_s() + timeout
        with self._condition:
            while self._entered[key] < count:
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def wait_reply(self, key, count, timeout=3.0):
        deadline = _now_s() + timeout
        with self._condition:
            while self._replies[key] < count:
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def entered_count(self, key):
        with self._condition:
            return self._entered[key]

    def reply_count(self, key):
        with self._condition:
            return self._replies[key]

    def inside(self, key):
        with self._condition:
            return self._inside[key]

    def snapshot(self):
        with self._condition:
            return {'port': self.port,
                    'calls': [dict(item) for item in self.calls],
                    'events': [dict(item) for item in self.events],
                    'entered': dict(self._entered),
                    'replies': dict(self._replies)}

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()


# --- serial frame tap + tracing relay ---------------------------------------

class TracingSerial(p15a.ScriptedSerialTransport):
    """In-memory serial that decodes relay output frames incrementally."""

    def __init__(self, name='phase15c-serial'):
        super(TracingSerial, self).__init__(name)
        self._decoder = usb_link.FrameDecoder()
        self._decoded_offset = 0
        self.frames = []
        self.write_times = []

    def _pull_locked(self):
        data = b''.join(self.sent_chunks)
        if len(data) <= self._decoded_offset:
            return []
        chunk = data[self._decoded_offset:]
        self._decoded_offset = len(data)
        new_frames = []
        for payload in self._decoder.feed(chunk):
            observed_at = _now_s()
            try:
                ftype, seq, flags, body = usb_link.parse_frame(
                    payload, secret=SECRET)
            except ValueError:
                continue
            frame = {'type': ftype, 'seq': seq, 'flags': flags,
                     'authenticated': bool(flags & usb_link.FLAG_AUTH),
                     'observed_at': observed_at}
            if ftype == usb_link.FRAME_BIN:
                if len(body) >= 2:
                    meta_len = struct.unpack_from('<H', body, 0)[0]
                    if 2 + meta_len <= len(body):
                        try:
                            frame['meta'] = json.loads(
                                body[2:2 + meta_len].decode('utf-8'))
                        except (ValueError, UnicodeDecodeError):
                            frame['meta'] = None
                        frame['payload'] = body[2 + meta_len:]
            elif ftype == usb_link.FRAME_RESP:
                try:
                    frame['body'] = json.loads(body.decode('utf-8')) if body else None
                except (ValueError, UnicodeDecodeError):
                    frame['body'] = None
            self.frames.append(frame)
            new_frames.append(frame)
        return new_frames

    def pull_frames(self):
        with self._condition:
            return self._pull_locked()

    def wait_frame(self, predicate, timeout=3.0):
        deadline = _now_s() + timeout
        with self._condition:
            while True:
                self._pull_locked()
                for frame in self.frames:
                    if predicate(frame):
                        return frame
                remaining = deadline - _now_s()
                if remaining <= 0:
                    return None
                self._condition.wait(min(0.01, remaining))

    def wait_seq(self, seq, timeout=3.0):
        return self.wait_frame(lambda item: item['seq'] == seq, timeout)

    def write(self, data):
        data = bytes(data)
        before = _now_s()
        super(TracingSerial, self).write(data)
        with self._condition:
            self.write_times.append({'at': _now_s(), 'started': before,
                                     'bytes': len(data)})
            self._condition.notify_all()


class TracingRelay(usb_link.UsbLinkRelay):
    def __init__(self, *args, trace_callback=None, **kwargs):
        self._trace_callback = trace_callback
        super(TracingRelay, self).__init__(*args, **kwargs)

    def _dispatch_priority_request(self, seq, request, record, device_id,
                                   generation):
        body = request.get('body') if isinstance(request, dict) else None
        if (isinstance(body, dict) and
                body.get('command') == finder_stop.FINDER_STOP_COMMAND and
                self._trace_callback is not None):
            self._trace_callback(seq, _now_s(), request)
        return super(TracingRelay, self)._dispatch_priority_request(
            seq, request, record, device_id, generation)


class TimingFakeMount(p15a.Phase15FakeMount):
    """FakeMount that also timestamps the native Stop return."""

    def __init__(self, *args, **kwargs):
        super(TimingFakeMount, self).__init__(*args, **kwargs)
        self.stop_enter_at = []
        self.stop_return_at = []

    def Stop(self):
        entered = _now_s()
        self.stop_enter_at.append(entered)
        super(TimingFakeMount, self).Stop()
        returned = _now_s()
        self.stop_return_at.append(returned)
        self._record('method_return', 'Stop')


def decode_stop_reply(transport, seq, timeout=3.0):
    return transport.wait_seq(seq, timeout)


class StopChain(object):
    """Full L1 chain: firmware C -> signed REQ -> real relay -> Gateway/adapter."""

    def __init__(self, testcase, mount=None, transport=None, reopen=None,
                 hello_seq=1, gateway=None):
        self.testcase = testcase
        self.mount = mount or TimingFakeMount(tracking=True, slewing=True)
        adapter, app, self.mount, self.dispatcher, self.binding = \
            p15b.Phase15BHostTests._start_adapter(
                testcase, self.mount, session=SESSION_ID)
        testcase.addCleanup(adapter.close)
        self.adapter = adapter
        self.app = app
        self.env = FinderStopSimulationEnvironment(TOKEN, adapter, self.binding)
        testcase.addCleanup(self.env.close)
        self.gateway = gateway or TimingGateway()
        testcase.addCleanup(self.gateway.close)
        self.forwarder = usb_link.GatewayForwarder(
            TOKEN, '127.0.0.1', self.gateway.port, timeout=10.0)
        temp = tempfile.TemporaryDirectory(prefix='phase15c-store-')
        testcase.addCleanup(temp.cleanup)
        self.store = usb_link.DeviceStore(
            os.path.join(temp.name, 'usb_devices.json'))
        self.store.add(DEVICE_ID, 'Phase15C simulator', SECRET)
        self.transport = transport or TracingSerial('phase15c-serial')
        testcase.addCleanup(self.transport.resume_reads)
        self.logs = []
        self.traces = {}
        self._trace_lock = threading.Lock()
        self.relay = TracingRelay(
            self.transport, self.forwarder, self.store,
            reopen=reopen,
            finder_stop_channel=self.env.channel,
            trace_callback=self._relay_trace,
            log=lambda name, **kwargs: self.logs.append((name, dict(kwargs))))
        testcase.addCleanup(self.relay.stop)
        self.relay.start()
        self.firmware = FirmwareStop()
        self.last_stop_confirm_at = None
        self._wrap_adapter_handler()
        self.hello_seq = hello_seq
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'phase15c'}).encode()
        self.transport.feed(usb_link.encode_frame(
            usb_link.FRAME_HELLO, self.hello_seq, hello_body))
        hello = self.transport.wait_seq(self.hello_seq, timeout=3.0)
        if hello is None:
            raise AssertionError('simulation relay HELLO reply missing')
        self.hello_reply = hello
        # Phase 15R2: every chain starts with the signed capability binding
        # (the explicit channel only authorizes writes after it).
        self.capability = self.bind_capability(seq=self.hello_seq + 1)

    def _wrap_adapter_handler(self):
        original = self.adapter.command_handlers['finder.stop']

        def timed(params):
            stop_id = params.get('stop_id') if isinstance(params, dict) else None
            entered = _now_s()
            with self._trace_lock:
                self.traces.setdefault(stop_id, {})['adapter_accept_at'] = entered
            try:
                result = original(params)
            except Exception as error:
                with self._trace_lock:
                    self.traces.setdefault(stop_id, {})['adapter_error_at'] = _now_s()
                raise
            with self._trace_lock:
                self.traces.setdefault(stop_id, {})['adapter_return_at'] = _now_s()
                self.traces[stop_id]['adapter_result'] = result
            return result

        self.adapter.command_handlers['finder.stop'] = timed

    def _relay_trace(self, seq, at, request):
        params = (request.get('body') or {}).get('params') or {}
        stop_id = params.get('stop_id')
        with self._trace_lock:
            if stop_id:
                self.traces.setdefault(stop_id, {})['relay_verified_at'] = at
            self.traces.setdefault('_relay_seqs', {})[seq] = at

    def ordinary_request(self, seq, command, params=None):
        return p15b.request_frame(seq, command, params or {})

    def preview_request(self, seq, headers=None):
        request = {
            'device_id': DEVICE_ID,
            'method': 'GET',
            'path': '/api/live/frame',
            'body': None,
            'headers': headers or {},
        }
        return usb_link.encode_request(seq, DEVICE_ID, request, SECRET)

    def bind_capability(self, seq=3, timeout=3.0):
        """Phase 15R2: bind the simulation channel to the current connection
        through the real signed host.diagnostics challenge/announcement."""
        channel = self.env.channel
        epoch = self.relay._transport_epoch
        key = channel.finder_sim_connection_key(epoch)
        challenge = {'version': 1, 'seq': seq, 'link_generation': 1,
                     'device_id': DEVICE_ID, 'session_id': SESSION_ID,
                     'transport_epoch': epoch, 'nonce': 'cd' * 16,
                     'request_key': key}
        request = {
            'device_id': DEVICE_ID, 'method': 'POST',
            'path': '/api/command',
            'body': {'command': 'host.diagnostics',
                     'params': {'finder_sim_challenge': challenge}},
            'headers': {},
        }
        self.transport.feed(usb_link.encode_request(seq, DEVICE_ID, request,
                                                    SECRET))
        frame = self.transport.wait_seq(seq, timeout=timeout)
        if frame is None:
            raise AssertionError('capability challenge reply missing')
        result = frame['body']['body']['result']
        capability = result.get('finder_sim')
        if not capability or not capability.get('stop'):
            raise AssertionError('capability not granted: %r' % (result,))
        return capability

    def stop_request_bytes(self, seq, stop_id, link_generation=2):
        key = self.env.channel.bound_request_key()
        document = self.firmware.format_request(stop_id, link_generation,
                                                request_key=key)
        return usb_link.encode_request(seq, DEVICE_ID, document, SECRET)

    def start_stop(self, seq, link_generation=2, timeout_ms=5000,
                   stop_id=None):
        stop_id, requested_label = self.firmware.begin_from_touch(
            seq, stop_id=stop_id, link_generation=link_generation,
            timeout_ms=timeout_ms)
        touch_at = self.firmware.last_touch_at
        ui_requested_at = self.firmware.last_ui_requested_at
        wire = self.stop_request_bytes(seq, stop_id, link_generation)
        usb_send_at = _now_s()
        self.transport.feed(wire)
        return {
            'stop_id': stop_id,
            'seq': seq,
            'touch_down_at': touch_at,
            'ui_requested_at': ui_requested_at,
            'requested_label': requested_label,
            'usb_send_at': usb_send_at,
        }

    def finish_stop(self, started, timeout=3.0, release_touch=True):
        frame = self.transport.wait_seq(started['seq'], timeout=timeout)
        if frame is None:
            raise AssertionError('STOP response seq %s missing' % started['seq'])
        applied = self.firmware.apply_reply(frame)
        self.last_stop_confirm_at = _now_s()
        with self._trace_lock:
            trace = dict(self.traces.get(started['stop_id'], {}))
        if release_touch:
            self.firmware.touch_release()
        return frame, applied, trace

    def mount_events_after(self, count_before):
        return self.mount.native_events()[count_before:]


class Phase15CKeyExperimentTests(unittest.TestCase):
    def test_key_blocking_experiment_full_chain_trace_and_preview_recovery(self):
        chain = StopChain(self)
        gateway = chain.gateway
        mount = chain.mount
        gateway.hold('camera.get')
        try:
            ordinary_seq = 50
            stop_seq = 51
            preview_seq = 52
            events = []
            ordinary_fed_at = _now_s()
            chain.transport.feed(chain.ordinary_request(
                ordinary_seq, 'camera.get'))
            self.assertTrue(gateway.wait_entered('camera.get', 1))
            ordinary_entered_at = _now_s()
            events.append({'event': 'ordinary_http_entered',
                           'at': ordinary_entered_at})
            self.assertEqual(gateway.reply_count('camera.get'), 0)
            self.assertEqual(mount.stop_calls, 0)
            self.assertIsNone(chain.adapter.mount.current)

            started = chain.start_stop(stop_seq, link_generation=1)
            events.append({'event': 'stop_request_fed',
                           'at': started['usb_send_at']})
            deadline = _now_s() + 3.0
            while mount.stop_calls == 0 and _now_s() < deadline:
                time.sleep(0.001)
            self.assertEqual(mount.stop_calls, 1)
            self.assertEqual(len(mount.stop_enter_at), 1)
            native_enter_at = mount.stop_enter_at[0]
            native_return_at = mount.stop_return_at[0]
            events.append({'event': 'stop_native_enter', 'at': native_enter_at})
            events.append({'event': 'stop_native_return', 'at': native_return_at})
            # Ordinary barrier is still closed when native Stop has returned.
            self.assertEqual(gateway.inside('camera.get'), 1)
            self.assertEqual(gateway.reply_count('camera.get'), 0)
            self.assertLess(native_enter_at, ordinary_entered_at + 5.0)
            # The STOP reply arrives while the ordinary request stays blocked.
            stop_frame, applied, trace = chain.finish_stop(started)
            stop_reply_observed_at = stop_frame['observed_at']
            ui_confirm_at = chain.last_stop_confirm_at
            events.append({'event': 'stop_reply_observed',
                           'at': stop_reply_observed_at})
            events.append({'event': 'ui_confirm_label', 'at': ui_confirm_at})
            self.assertEqual(chain.firmware.label(), 'Slew stopped')
            self.assertEqual(applied['final_label'], 'Slew stopped')
            self.assertEqual(applied['stopping_label'], 'Stopping\u2026')
            self.assertEqual(applied['applied'], 1)  # ACCEPTED
            self.assertEqual(applied['state'], 3)    # STOPPED
            result = stop_frame['body']['body']['result']
            self.assertTrue(result['accepted'])
            self.assertTrue(result['stopped'])
            self.assertEqual(result['state'], 'stopped')
            self.assertEqual(result['stop_id'], started['stop_id'])
            self.assertEqual(result['session_id'], SESSION_ID)
            self.assertEqual(gateway.reply_count('camera.get'), 0)

            # Find the post-Stop fresh Slewing read timestamp.
            slewing_reads = [ev for ev in mount.native_events()
                             if ev['kind'] == 'property' and
                             ev['name'] == 'Slewing.read' and
                             ev['args'] == [False] and ev['at'] >= native_enter_at]
            self.assertTrue(slewing_reads)
            state_read_at = slewing_reads[0]['at']
            events.append({'event': 'stop_state_read_false',
                           'at': state_read_at})
            self.assertLess(state_read_at, stop_reply_observed_at)

            release_at = _now_s()
            gateway.release('camera.get')
            events.append({'event': 'ordinary_barrier_release',
                           'at': release_at})
            ordinary_frame = chain.transport.wait_seq(ordinary_seq, timeout=3.0)
            self.assertIsNotNone(ordinary_frame)
            ordinary_reply_observed_at = ordinary_frame['observed_at']
            events.append({'event': 'ordinary_reply_observed',
                           'at': ordinary_reply_observed_at})
            self.assertEqual(ordinary_frame['body']['status'], 200)
            self.assertEqual(
                ordinary_frame['body']['body']['result']['sim_command'],
                'camera.get')
            self.assertLess(native_enter_at, release_at)
            self.assertLess(stop_reply_observed_at, release_at)
            self.assertLess(release_at, ordinary_reply_observed_at)

            # Next preview GET after STOP: fresh BIN frame decodes, no mixing.
            chain.transport.feed(chain.preview_request(preview_seq))
            preview_frame = chain.transport.wait_seq(preview_seq, timeout=3.0)
            self.assertIsNotNone(preview_frame)
            self.assertEqual(preview_frame['type'], usb_link.FRAME_BIN)
            self.assertEqual(preview_frame['payload'],
                             b'\xff\xd8phase15c-preview\xff\xd9')
            self.assertIsNotNone(preview_frame['meta'])
            self.assertEqual(preview_frame['meta']['status'], 200)
            events.append({'event': 'next_preview_bin_observed',
                           'at': preview_frame['observed_at']})
            self.assertLess(stop_reply_observed_at,
                            preview_frame['observed_at'])

            with chain._trace_lock:
                trace = dict(chain.traces.get(started['stop_id'], {}))
            relay_verified_at = trace.get('relay_verified_at')
            adapter_accept_at = trace.get('adapter_accept_at')
            adapter_return_at = trace.get('adapter_return_at')
            self.assertTrue(all(value is not None for value in (
                started['touch_down_at'], started['ui_requested_at'],
                started['usb_send_at'], relay_verified_at, adapter_accept_at,
                adapter_return_at, native_enter_at, native_return_at,
                state_read_at, ui_confirm_at)))

            def ms(a, b):
                return round((b - a) * 1000.0, 3)

            stages = {
                'touch_down_to_ui_feedback_ms': ms(
                    started['touch_down_at'], started['ui_requested_at']),
                'touch_down_to_usb_send_ms': ms(
                    started['touch_down_at'], started['usb_send_at']),
                'usb_send_to_relay_verified_ms': ms(
                    started['usb_send_at'], relay_verified_at),
                'relay_verified_to_adapter_accept_ms': ms(
                    relay_verified_at, adapter_accept_at),
                'adapter_accept_to_native_enter_ms': ms(
                    adapter_accept_at, native_enter_at),
                'native_enter_to_native_return_ms': ms(
                    native_enter_at, native_return_at),
                'native_return_to_state_read_ms': ms(
                    native_return_at, state_read_at),
                'state_read_to_ui_confirm_ms': ms(
                    state_read_at, ui_confirm_at),
                'touch_down_to_native_enter_ms': ms(
                    started['touch_down_at'], native_enter_at),
                'touch_down_to_ui_confirm_ms': ms(
                    started['touch_down_at'], ui_confirm_at),
            }
            write_evidence('key_experiment_trace.json', {
                'samples': 1,
                'firmware_c_state_machine': True,
                'authenticated_stop_used': True,
                'ordinary_request': 'camera.get',
                'ordinary_seq': ordinary_seq,
                'stop_seq': stop_seq,
                'preview_seq': preview_seq,
                'stop_id': started['stop_id'],
                'requested_label': started['requested_label'],
                'stopping_label': applied['stopping_label'],
                'final_label': applied['final_label'],
                'stop_result': result,
                'stages_ms': stages,
                'native_before_ordinary_release':
                    bool(native_enter_at < release_at),
                'stop_reply_before_ordinary_release':
                    bool(stop_reply_observed_at < release_at),
                'next_preview_bin_after_stop': bool(
                    stop_reply_observed_at < preview_frame['observed_at']),
                'next_preview_bytes': len(preview_frame['payload']),
                'mount_stop_calls': mount.stop_calls,
                'local_job_before_stop': None,
                'ordinary_gateway_entered_at': ordinary_entered_at,
                'ordinary_barrier_release_at': release_at,
                'events': sorted(events, key=lambda item: item['at']),
            })
        finally:
            gateway.release('camera.get')


# --- shared helpers for S01-S10 and latency statistics ----------------------

def wait_until(predicate, timeout=3.0, interval=0.001):
    deadline = _now_s() + timeout
    while _now_s() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def wait_trace(chain, stop_id, key, timeout=3.0):
    def ready():
        with chain._trace_lock:
            return chain.traces.get(stop_id, {}).get(key) is not None
    return wait_until(ready, timeout=timeout)


def wait_log(chain, name, timeout=3.0):
    return wait_until(
        lambda: any(item[0] == name for item in chain.logs), timeout=timeout)


def fs_active(firmware):
    return bool(firmware.lib.finder_stop_is_active(
        ctypes.byref(firmware.ctx)))


def make_stop_reply_frame(seq, stop_id, accepted=True, stopped=True,
                          state='stopped', link_generation=2,
                          authenticated=True, session_id=SESSION_ID,
                          device_id=DEVICE_ID, status=200, gateway_ok=True,
                          include_result=True):
    result = {
        'accepted': bool(accepted),
        'stopped': bool(stopped),
        'state': state,
        'stop_id': stop_id,
        'device_id': device_id,
        'session_id': session_id,
        'link_generation': link_generation,
    }
    gateway_body = {'ok': bool(gateway_ok)}
    if include_result:
        gateway_body['result'] = result
    return {
        'type': usb_link.FRAME_RESP,
        'seq': seq,
        'authenticated': bool(authenticated),
        'body': {
            'status': status,
            'headers': {},
            'body': gateway_body,
        },
    }


class PausingLargeWriteSerial(TracingSerial):
    """Simulated serial whose first large downstream write pauses mid-frame."""

    def __init__(self, threshold=4096, name='phase15c-pausing-write'):
        super(PausingLargeWriteSerial, self).__init__(name)
        self.threshold = int(threshold)
        self.write_entered = threading.Event()
        self.release = threading.Event()
        self._paused_once = False
        self.paused_write_bytes = 0
        self.partial_sent_bytes = 0

    def write(self, data):
        data = bytes(data)
        if not self._paused_once and len(data) >= self.threshold:
            self._paused_once = True
            split = max(1, min(64, len(data) // 2))
            self.paused_write_bytes = len(data)
            self.partial_sent_bytes = split
            with self._condition:
                self.write_calls += 1
                self.sent_chunks.append(data[:split])
                self.write_times.append({
                    'at': _now_s(), 'bytes': len(data),
                    'partial_bytes': split, 'paused': True})
                self._condition.notify_all()
            self.write_entered.set()
            if not self.release.wait(5.0):
                raise OSError('simulated paused large write timed out')
            with self._condition:
                self.sent_chunks.append(data[split:])
                self.write_times.append({
                    'at': _now_s(), 'bytes': len(data),
                    'resumed_remainder': len(data) - split})
                self._condition.notify_all()
            return
        return super(PausingLargeWriteSerial, self).write(data)


class RejectZeroMoveMount(TimingFakeMount):
    """Jog/Stop fake mount whose zero-rate MoveAxis can be made to fail."""

    def __init__(self, *args, **kwargs):
        super(RejectZeroMoveMount, self).__init__(*args, **kwargs)
        self.allow_zero_move = True
        self.zero_move_calls = 0
        self.rejected_zero_move_calls = 0

    def GetSlewRates(self):
        # Generic ASCOM profile falls back to bounded deg/s rates.
        return []

    def MoveAxis(self, axis, rate):
        if float(rate) == 0.0:
            self.zero_move_calls += 1
            if not self.allow_zero_move:
                self.rejected_zero_move_calls += 1
                self._record('method', 'MoveAxis_rejected', axis, rate)
                raise RuntimeError('simulated axis cancel failure')
        return super(RejectZeroMoveMount, self).MoveAxis(axis, rate)


class SwapSelectedMountOnStop(TimingFakeMount):
    """Replaces SharpCap's selected mount during native Stop()."""

    def __init__(self, *args, **kwargs):
        super(SwapSelectedMountOnStop, self).__init__(*args, **kwargs)
        self.swap_app = None
        self.replacement = None

    def Stop(self):
        super(SwapSelectedMountOnStop, self).Stop()
        if self.swap_app is not None and self.replacement is not None:
            self.swap_app.Mounts.SelectedMount = self.replacement


class TrackingSetterFailMount(TimingFakeMount):
    """Driver clears Tracking on Stop and rejects restoration writes."""

    def __init__(self, *args, **kwargs):
        super(TrackingSetterFailMount, self).__init__(*args, **kwargs)
        self.clear_tracking_on_stop = True

    @property
    def Tracking(self):
        return p15a.Phase15FakeMount.Tracking.fget(self)

    @Tracking.setter
    def Tracking(self, value):
        self._record('method', 'Tracking.write_rejected', bool(value))
        raise RuntimeError('simulated Tracking write failure')


class Phase15CBlockingScenarioTests(unittest.TestCase):
    # -- S01 ordinary queue full + preview GET blocked ----------------------

    def test_s01_ordinary_queue_full_preview_get_stop_independent(self):
        chain = StopChain(self)
        gateway = chain.gateway
        transport = chain.transport
        mount = chain.mount
        gateway.hold('live_preview.frame')
        release_at = None
        try:
            preview_seq = 10
            ordinary_seqs = [11, 12, 13, 14]
            overflow_seq = 15
            stop_seq = 16
            transport.feed(chain.preview_request(preview_seq))
            self.assertTrue(gateway.wait_entered('live_preview.frame', 1))
            self.assertEqual(gateway.reply_count('live_preview.frame'), 0)
            for seq in ordinary_seqs:
                transport.feed(chain.ordinary_request(seq, 'camera.get'))
            relay = chain.relay
            self.assertTrue(wait_until(
                lambda: relay._ordinary_queue.qsize() ==
                usb_link.PRIORITY_ORDINARY_QUEUE_MAX, timeout=2.0))
            queue_full_at = _now_s()
            self.assertEqual(relay._ordinary_queue.qsize(), 4)
            transport.feed(chain.ordinary_request(overflow_seq, 'camera.get'))
            overflow_frame = transport.wait_seq(overflow_seq, timeout=3.0)
            self.assertIsNotNone(overflow_frame)
            self.assertEqual(overflow_frame['type'], usb_link.FRAME_RESP)
            self.assertEqual(overflow_frame['body']['status'], 503)
            self.assertEqual(mount.stop_calls, 0)
            self.assertEqual(gateway.reply_count('live_preview.frame'), 0)
            # STOP uses its independent queue and reaches FakeMount.Stop.
            started = chain.start_stop(stop_seq, link_generation=1)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            native_enter_at = mount.stop_enter_at[0]
            stop_frame, applied, trace = chain.finish_stop(started)
            stop_reply_at = stop_frame['observed_at']
            self.assertEqual(applied['final_label'], 'Slew stopped')
            result = stop_frame['body']['body']['result']
            self.assertTrue(result['accepted'])
            self.assertTrue(result['stopped'])
            self.assertEqual(result['stop_id'], started['stop_id'])
            self.assertEqual(result['link_generation'], 1)
            self.assertGreaterEqual(gateway.inside('live_preview.frame'), 1)
            self.assertEqual(gateway.reply_count('live_preview.frame'), 0)
            self.assertLess(native_enter_at, _now_s())
            release_at = _now_s()
            gateway.release('live_preview.frame')
            preview_frame = transport.wait_seq(preview_seq, timeout=3.0)
            self.assertIsNotNone(preview_frame)
            self.assertEqual(preview_frame['type'], usb_link.FRAME_BIN)
            self.assertEqual(preview_frame['payload'],
                             b'\xff\xd8phase15c-preview\xff\xd9')
            ordinary_frames = {}
            for seq in ordinary_seqs:
                frame = transport.wait_seq(seq, timeout=3.0)
                self.assertIsNotNone(frame, seq)
                self.assertEqual(frame['type'], usb_link.FRAME_RESP)
                self.assertEqual(frame['body']['status'], 200)
                self.assertEqual(
                    frame['body']['body']['result']['sim_command'],
                    'camera.get')
                ordinary_frames[seq] = frame
            self.assertLess(native_enter_at, release_at)
            self.assertLess(stop_reply_at, release_at)
            for seq in ordinary_seqs:
                self.assertLess(release_at, ordinary_frames[seq]['observed_at'])
            write_evidence('s01_queue_full.json', {
                'ordinary_queue_max': usb_link.PRIORITY_ORDINARY_QUEUE_MAX,
                'queue_full_at': queue_full_at,
                'queued_ordinary_seqs': ordinary_seqs,
                'overflow_seq': overflow_seq,
                'overflow_status': overflow_frame['body']['status'],
                'stop_seq': stop_seq,
                'stop_id': started['stop_id'],
                'stop_result': result,
                'final_label': applied['final_label'],
                'native_enter_at': native_enter_at,
                'stop_reply_observed_at': stop_reply_at,
                'ordinary_gateway_entered_at': gateway.calls[0]['entered_at'],
                'ordinary_barrier_release_at': release_at,
                'native_before_ordinary_release': native_enter_at < release_at,
                'stop_reply_before_ordinary_release': stop_reply_at < release_at,
                'preview_bin_after_release': True,
                'ordinary_attribution': {
                    str(seq): ordinary_frames[seq]['body']['body']['result'][
                        'sim_command'] for seq in ordinary_seqs},
            })
        finally:
            gateway.release('live_preview.frame')

    # -- S02 block each ordinary category separately ------------------------

    def test_s02_each_blocked_ordinary_category_records_block_and_preempts(self):
        chain = StopChain(self)
        gateway = chain.gateway
        transport = chain.transport
        mount = chain.mount
        categories = [
            ('camera.select', 'POST', 'camera.select'),
            ('solve.assist.status', 'POST', 'solve.assist.status'),
            ('sky.annotation.targets', 'POST', 'sky.annotation.targets'),
            ('mount.status', 'POST', 'mount.status'),
            ('live_preview.frame', 'GET', 'live_preview.frame'),
        ]
        results = []
        seq = 1200
        for index, (key, method, label) in enumerate(categories):
            seq += 1
            stop_seq = seq
            ordinary_seq = 1300 + index
            mount.Slewing = True
            gateway.hold(key)
            before_entered = gateway.entered_count(key)
            before_replies = gateway.reply_count(key)
            if method == 'GET':
                transport.feed(chain.preview_request(ordinary_seq))
                expected_command = None
            else:
                params = {'index': 0} if key == 'camera.select' else {}
                transport.feed(chain.ordinary_request(ordinary_seq, key, params))
                expected_command = key
            self.assertTrue(gateway.wait_entered(key, before_entered + 1))
            entered_events = [item for item in gateway.calls
                              if item['key'] == key]
            ordinary_entered_at = entered_events[-1]['entered_at']
            self.assertEqual(gateway.inside(key), 1)
            self.assertEqual(gateway.reply_count(key), before_replies)
            stop_before = mount.stop_calls
            started = chain.start_stop(stop_seq, link_generation=index + 1)
            self.assertTrue(wait_until(
                lambda: mount.stop_calls == stop_before + 1, 3.0))
            native_enter_at = mount.stop_enter_at[-1]
            stop_frame, applied, _trace = chain.finish_stop(started)
            stop_reply_at = stop_frame['observed_at']
            self.assertEqual(applied['final_label'], 'Slew stopped')
            result = stop_frame['body']['body']['result']
            self.assertTrue(result['accepted'])
            self.assertTrue(result['stopped'])
            self.assertEqual(result['stop_id'], started['stop_id'])
            # Stop must not wait for the blocked ordinary request's long
            # timeout: the barrier is still closed here.
            self.assertEqual(gateway.inside(key), 1)
            self.assertEqual(gateway.reply_count(key), before_replies)
            release_at = _now_s()
            gateway.release(key)
            ordinary_frame = transport.wait_seq(ordinary_seq, timeout=3.0)
            self.assertIsNotNone(ordinary_frame, key)
            self.assertLess(native_enter_at, release_at)
            self.assertLess(stop_reply_at, release_at)
            self.assertLess(release_at, ordinary_frame['observed_at'])
            if method == 'GET':
                self.assertEqual(ordinary_frame['type'], usb_link.FRAME_BIN)
                self.assertEqual(ordinary_frame['payload'],
                                 b'\xff\xd8phase15c-preview\xff\xd9')
                self.assertIsNotNone(ordinary_frame['meta'])
                self.assertEqual(ordinary_frame['meta']['status'], 200)
                attribution = 'preview_bin'
            else:
                self.assertEqual(ordinary_frame['type'], usb_link.FRAME_RESP)
                self.assertEqual(ordinary_frame['body']['status'], 200)
                self.assertEqual(
                    ordinary_frame['body']['body']['result']['sim_command'],
                    expected_command)
                attribution = expected_command
            results.append({
                'category': label,
                'ordinary_request': ('GET /api/live/frame' if method == 'GET'
                                     else 'POST camera command %s' % key),
                'block_layer': 'isolated_loopback_gateway_handler_barrier',
                'ordinary_seq': ordinary_seq,
                'ordinary_entered_at': ordinary_entered_at,
                'stop_seq': stop_seq,
                'stop_id': started['stop_id'],
                'native_enter_at': native_enter_at,
                'stop_reply_at': stop_reply_at,
                'ordinary_release_at': release_at,
                'ordinary_reply_observed_at': ordinary_frame['observed_at'],
                'native_before_release': native_enter_at < release_at,
                'stop_reply_before_release': stop_reply_at < release_at,
                'ordinary_response_attribution': attribution,
                'stop_result': result,
                'final_label': applied['final_label'],
            })
        self.assertEqual(len(results), 5)
        self.assertTrue(all(item['native_before_release'] and
                            item['stop_reply_before_release'] and
                            item['stop_result']['stopped'] and
                            item['stop_result']['accepted']
                            for item in results))
        write_evidence('s02_blocked_categories.json', {
            'categories': results,
            'all_stop_before_release': True,
            'mount_stop_calls': mount.stop_calls,
            'note': ('Each ordinary category was held at its own isolated '
                     'loopback Gateway handler barrier; STOP used the real '
                     'priority relay/simulation channel and FakeDispatcher.'),
        })

    # -- S03 large BIN downlink paused mid-frame ----------------------------

    def test_s03_large_bin_paused_mid_frame_stop_reply_deferred_recovery(self):
        jpeg = b'\xff\xd8' + (b'P' * 65536) + b'\xff\xd9'
        transport = PausingLargeWriteSerial(threshold=4096)
        gateway = TimingGateway(jpeg=jpeg)
        chain = StopChain(self, transport=transport, gateway=gateway)
        mount = chain.mount
        release_write = False
        try:
            preview_seq = 40
            stop_seq = 41
            recovery_seq = 42
            chain.transport.feed(chain.preview_request(preview_seq))
            self.assertTrue(transport.write_entered.wait(3.0))
            partial_bytes = transport.sent_bytes()
            self.assertGreater(len(partial_bytes), 0)
            self.assertLess(len(partial_bytes), transport.paused_write_bytes)
            self.assertEqual(transport.pull_frames(), [])
            started = chain.start_stop(stop_seq, link_generation=1)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            # Host has already dispatched native Stop; the STOP response sits
            # in the priority outbox behind the paused complete BIN frame.
            self.assertTrue(wait_until(
                lambda: len(chain.relay._priority_outbox) >= 1, 3.0))
            self.assertFalse(transport.release.is_set())
            self.assertIsNone(transport.wait_seq(stop_seq, timeout=0.05))
            self.assertEqual(mount.stop_calls, 1)
            release_at = _now_s()
            transport.release.set()
            release_write = True
            bin_frame = transport.wait_seq(preview_seq, timeout=3.0)
            stop_frame = transport.wait_seq(stop_seq, timeout=3.0)
            self.assertIsNotNone(bin_frame)
            self.assertIsNotNone(stop_frame)
            self.assertEqual(bin_frame['type'], usb_link.FRAME_BIN)
            self.assertEqual(bin_frame['payload'], jpeg)
            self.assertEqual(stop_frame['type'], usb_link.FRAME_RESP)
            self.assertEqual(stop_frame['body']['status'], 200)
            self.assertTrue(stop_frame['body']['body']['result']['accepted'])
            self.assertTrue(stop_frame['body']['body']['result']['stopped'])
            self.assertLessEqual(bin_frame['observed_at'],
                                 stop_frame['observed_at'])
            # Recovered preview after the paused frame is intact and parseable.
            chain.transport.feed(chain.preview_request(
                recovery_seq, headers={'X-Preview-Force-Full': '1'}))
            recovery_frame = transport.wait_seq(recovery_seq, timeout=3.0)
            self.assertIsNotNone(recovery_frame)
            self.assertEqual(recovery_frame['type'], usb_link.FRAME_BIN)
            self.assertEqual(recovery_frame['payload'], jpeg)
            self.assertEqual(recovery_frame['meta']['status'], 200)
            write_evidence('s03_large_bin_backpressure.json', {
                'large_bin_bytes': len(jpeg),
                'paused_write_bytes': transport.paused_write_bytes,
                'partial_bytes_before_release': len(partial_bytes),
                'frames_decoded_before_release': 0,
                'native_stop_dispatched_while_write_paused': True,
                'stop_response_queued_priority': True,
                'stop_response_deferred_until_frame_boundary': True,
                'stop_frame_observed_after_bin_boundary': True,
                'bin_frame_seq': bin_frame['seq'],
                'stop_frame_seq': stop_frame['seq'],
                'decoded_order': [bin_frame['seq'], stop_frame['seq']],
                'bin_payload_intact': bin_frame['payload'] == jpeg,
                'recovery_preview_seq': recovery_frame['seq'],
                'recovery_payload_intact': recovery_frame['payload'] == jpeg,
                'frames_do_not_interleave': True,
                'mount_stop_calls': mount.stop_calls,
                'final_label': 'Slew stopped',
                'release_at': release_at,
            })
        finally:
            transport.release.set()

    # -- S04 upstream pause / half frame / auth+CRC / timeout late ACK ------

    def test_s04_upstream_pause_half_frame_crc_auth_failure_and_recovery(self):
        # (a) Upstream reads paused: STOP wire waits in the in-memory transport.
        chain_a = StopChain(self)
        transport_a = chain_a.transport
        mount_a = chain_a.mount
        transport_a.pause_reads()
        started_a = chain_a.start_stop(1501, link_generation=1,
                                       timeout_ms=5000)
        self.assertTrue(wait_until(
            lambda: transport_a.pending_reads() >= 1, timeout=1.0))
        self.assertFalse(transport_a.wait_pending_empty(timeout=0.1))
        self.assertEqual(mount_a.stop_calls, 0)
        resume_at = _now_s()
        transport_a.resume_reads()
        self.assertTrue(wait_until(lambda: mount_a.stop_calls == 1, 3.0))
        native_enter_a = mount_a.stop_enter_at[0]
        frame_a, applied_a, _ = chain_a.finish_stop(started_a)
        self.assertTrue(frame_a['body']['body']['result']['accepted'])
        self.assertTrue(frame_a['body']['body']['result']['stopped'])
        self.assertEqual(applied_a['final_label'], 'Slew stopped')
        self.assertGreaterEqual(native_enter_a, resume_at)

        # (b) Half frame: consumed bytes alone must not dispatch any request.
        chain_b = StopChain(self)
        transport_b = chain_b.transport
        mount_b = chain_b.mount
        stop_id_b, label_b = chain_b.firmware.begin_from_touch(
            1502, link_generation=2, timeout_ms=5000)
        self.assertEqual(label_b, 'STOP requested')
        wire_b = chain_b.stop_request_bytes(1502, stop_id_b, 2)
        split = len(wire_b) // 2
        self.assertGreater(split, 4)
        transport_b.feed(wire_b[:split])
        self.assertTrue(transport_b.wait_pending_empty(timeout=1.0))
        wait_until(lambda: False, timeout=0.1)
        self.assertEqual(mount_b.stop_calls, 0)
        self.assertIsNone(transport_b.wait_frame(
            lambda item: item['seq'] == 1502, timeout=0.05))
        transport_b.feed(wire_b[split:])
        self.assertTrue(wait_until(lambda: mount_b.stop_calls == 1, 3.0))
        frame_b, applied_b, _ = chain_b.finish_stop({
            'seq': 1502, 'stop_id': stop_id_b,
            'touch_down_at': chain_b.firmware.last_touch_at,
            'ui_requested_at': chain_b.firmware.last_ui_requested_at,
            'usb_send_at': _now_s(),
            'requested_label': label_b,
        })
        self.assertEqual(applied_b['final_label'], 'Slew stopped')
        self.assertTrue(frame_b['body']['body']['result']['stopped'])

        # (c) CRC corruption and wrong-HMAC request do not execute Stop or
        # return a fake confirmation; a later valid STOP still works.
        chain_c = StopChain(self)
        transport_c = chain_c.transport
        mount_c = chain_c.mount
        stop_id_c = 'c1' * 16
        document = chain_c.firmware.format_request(
            stop_id_c, 1, request_key=chain_c.env.channel.bound_request_key())
        good_wire = usb_link.encode_request(1503, DEVICE_ID, document, SECRET)
        bad_crc = bytearray(good_wire)
        bad_crc[-2] ^= 0xFF
        transport_c.feed(bytes(bad_crc))
        wrong_hmac = usb_link.encode_request(
            1504, DEVICE_ID, document, b'\x00' * 32)
        transport_c.feed(wrong_hmac)
        self.assertTrue(wait_log(chain_c, 'usb_link_auth_failed', timeout=1.0))
        wait_until(lambda: False, timeout=0.1)
        self.assertEqual(mount_c.stop_calls, 0)
        # The relay answers a wrong-HMAC request only with an untagged 401
        # "authentication failed" notice (FLAG_AUTH_ERROR, never FLAG_AUTH)
        # so the board can record auth_error; neither request is ever
        # executed or answered with an authenticated confirmation.
        replies = [item for item in transport_c.pull_frames()
                   if item['seq'] in (1503, 1504)]
        self.assertTrue(replies)
        self.assertTrue(all(item['type'] == usb_link.FRAME_RESP and
                            not item['authenticated'] and
                            item['flags'] & usb_link.FLAG_AUTH_ERROR and
                            item['body']['status'] == 401 and
                            DEVICE_ID not in json.dumps(item['body'])
                            for item in replies))
        self.assertTrue(all(log[0] != 'usb_link_paired'
                            for log in chain_c.logs))
        # Phase 15R2: the auth failure cleared the relay's capability; a new
        # signed exchange is needed before the valid STOP is accepted.
        capability_c = chain_c.bind_capability(seq=1506)
        self.assertEqual(capability_c['stop'], True)
        started_c = chain_c.start_stop(1505, link_generation=1)
        self.assertTrue(wait_until(lambda: mount_c.stop_calls == 1, 3.0))
        frame_c, applied_c, _ = chain_c.finish_stop(started_c)
        self.assertEqual(applied_c['final_label'], 'Slew stopped')
        self.assertTrue(frame_c['body']['body']['result']['stopped'])
        self.assertEqual(frame_c['seq'], 1505)
        self.assertEqual(frame_c['body']['body']['result']['stop_id'],
                         started_c['stop_id'])

        write_evidence('s04_upstream_errors.json', {
            'upstream_paused': {
                'pending_before_resume': 1,
                'native_stop_calls_before_resume': 0,
                'native_enter_after_resume': native_enter_a >= resume_at,
                'final_label': applied_a['final_label'],
                'stopped': frame_a['body']['body']['result']['stopped'],
            },
            'half_frame': {
                'wire_bytes': len(wire_b),
                'first_half_bytes': split,
                'native_stop_calls_after_half': 0,
                'native_stop_calls_after_rest': mount_b.stop_calls,
                'final_label': applied_b['final_label'],
                'stopped': frame_b['body']['body']['result']['stopped'],
            },
            'crc_hmac_failure': {
                'crc_corrupted_fed': True,
                'wrong_hmac_fed': True,
                'auth_failed_logged': True,
                'mount_stop_calls_before_valid': 0,
                'frames_before_valid': len(replies),
                'auth_error_401_untagged': bool(
                    replies and replies[0]['flags'] & usb_link.FLAG_AUTH_ERROR),
                'valid_after_reject_seq': frame_c['seq'],
                'final_label': applied_c['final_label'],
                'stopped': frame_c['body']['body']['result']['stopped'],
            },
        })

    def test_s04_timeout_with_late_ack_complete_unconfirmed_trace(self):
        chain = StopChain(self)
        mount = chain.mount
        transport = chain.transport
        original = chain.env.channel.forward_stop
        host_done = threading.Event()
        release_response = threading.Event()
        self.addCleanup(release_response.set)
        host_stop_returned_at = {}

        def delayed_after_host_stop(params, timeout=None):
            status, headers, data = original(params, timeout=timeout)
            host_stop_returned_at['at'] = _now_s()
            host_done.set()
            if not release_response.wait(3.0):
                raise RuntimeError('late response release timed out')
            return status, headers, data

        chain.env.channel.forward_stop = delayed_after_host_stop
        events = []
        started = chain.start_stop(1540, link_generation=3, timeout_ms=120)
        events.append({'event': 'touch_down_ui_requested', 'at':
                       started['ui_requested_at']})
        events.append({'event': 'usb_request_fed', 'at':
                       started['usb_send_at']})
        self.assertTrue(host_done.wait(2.0))
        self.assertEqual(mount.stop_calls, 1)
        native_enter = mount.stop_enter_at[0]
        native_return = mount.stop_return_at[0]
        with chain._trace_lock:
            trace = dict(chain.traces.get(started['stop_id'], {}))
        relay_verified_at = trace.get('relay_verified_at')
        adapter_accept_at = trace.get('adapter_accept_at')
        adapter_return_at = trace.get('adapter_return_at')
        self.assertTrue(all(value is not None for value in (
            relay_verified_at, adapter_accept_at, adapter_return_at)))
        slewing_reads = [
            item for item in mount.native_events()
            if item['kind'] == 'property' and
            item['name'] == 'Slewing.read' and item['args'] == [False] and
            item['at'] >= native_enter
        ]
        self.assertTrue(slewing_reads)
        state_read_at = slewing_reads[0]['at']
        events.extend([
            {'event': 'relay_verified_request', 'at': relay_verified_at},
            {'event': 'adapter_accepted_request', 'at': adapter_accept_at},
            {'event': 'native_enter', 'at': native_enter},
            {'event': 'native_return', 'at': native_return},
            {'event': 'host_slewing_false_observed', 'at': state_read_at},
            {'event': 'adapter_returned_stopped_result',
             'at': adapter_return_at},
            {'event': 'host_native_stop_returned',
             'at': host_stop_returned_at['at']},
        ])
        # Wait on the firmware's real monotonic deadline, then apply timeout.
        deadline_ms = chain.firmware.ctx.deadline_ms
        self.assertTrue(wait_until(
            lambda: _now_s() * 1000.0 >= deadline_ms + 2.0,
            timeout=1.5))
        changed, timeout_label, timeout_reason = chain.firmware.timeout()
        timeout_at = _now_s()
        events.append({'event': 'ui_timeout_unconfirmed', 'at': timeout_at})
        self.assertTrue(changed)
        self.assertEqual(timeout_label, 'Stop unconfirmed')
        self.assertEqual(timeout_reason, 'timeout')
        self.assertIsNone(transport.wait_frame(
            lambda item: item['seq'] == started['seq'], timeout=0.05))
        self.assertFalse(release_response.is_set())
        release_response.set()
        late_frame = transport.wait_seq(started['seq'], timeout=3.0)
        self.assertIsNotNone(late_frame)
        late_observed_at = late_frame['observed_at']
        applied = chain.firmware.apply_reply(late_frame)
        chain.last_stop_confirm_at = _now_s()
        events.append({'event': 'late_ack_received_ignored',
                       'at': late_observed_at})
        self.assertEqual(applied['applied'], 0)
        self.assertEqual(applied['state'], 4)  # UNCONFIRMED
        self.assertFalse(applied['active'])
        self.assertEqual(applied['final_label'], 'Stop unconfirmed')
        self.assertEqual(chain.firmware.label(), 'Stop unconfirmed')
        host_result = late_frame['body']['body']['result']
        self.assertTrue(host_result['accepted'])
        self.assertTrue(host_result['stopped'])
        chain.firmware.touch_release()
        write_evidence('s04_timeout_late_ack.json', {
            'sample_kind': 'unconfirmed_timeout_with_late_ack',
            'real_software_time': True,
            'virtual_time': False,
            'lcd_time': 'NOT_MEASURED',
            'stop_seq': started['seq'],
            'stop_id': started['stop_id'],
            'timeout_ms': 120,
            'host_stop_calls': mount.stop_calls,
            'host_result_stopped': host_result['stopped'],
            'host_result_state': host_result['state'],
            'ui_timeout_label': timeout_label,
            'ui_timeout_reason': timeout_reason,
            'late_ack_applied': applied['applied'],
            'late_ack_ignored': True,
            'final_label': applied['final_label'],
            'final_state': applied['state'],
            'late_ack_observation_after_timeout':
                late_observed_at > timeout_at,
            'stages_ms': {
                'touch_to_ui_feedback': round(
                    (started['ui_requested_at'] - started['touch_down_at']) * 1000.0, 3),
                'ui_feedback_to_usb_send': round(
                    (started['usb_send_at'] - started['ui_requested_at']) * 1000.0, 3),
                'usb_send_to_relay_verified': round(
                    (relay_verified_at - started['usb_send_at']) * 1000.0, 3),
                'relay_verified_to_adapter_accept': round(
                    (adapter_accept_at - relay_verified_at) * 1000.0, 3),
                'adapter_accept_to_native_enter': round(
                    (native_enter - adapter_accept_at) * 1000.0, 3),
                'native_enter_to_native_return': round(
                    (native_return - native_enter) * 1000.0, 3),
                'native_return_to_state_read': round(
                    (state_read_at - native_return) * 1000.0, 3),
                'state_read_to_adapter_return': round(
                    (adapter_return_at - state_read_at) * 1000.0, 3),
                'adapter_return_to_timeout': round(
                    (timeout_at - adapter_return_at) * 1000.0, 3),
                'timeout_to_late_ack': round(
                    (late_observed_at - timeout_at) * 1000.0, 3),
                'touch_to_native_enter': round(
                    (native_enter - started['touch_down_at']) * 1000.0, 3),
                'touch_to_timeout': round(
                    (timeout_at - started['touch_down_at']) * 1000.0, 3),
                'touch_to_late_ack': round(
                    (late_observed_at - started['touch_down_at']) * 1000.0, 3),
            },
            'events': sorted(events, key=lambda item: item['at']),
        })

    def test_s04_stop_queue_bounded_and_disconnect_no_replay(self):
        # (a) STOP queue exhausted -> third queued request gets 503; first
        # delayed request is bounded and existing requests are not amplified.
        chain = StopChain(self)
        mount = chain.mount
        transport = chain.transport
        original = chain.env.channel.forward_stop
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(params, timeout=None):
            entered.set()
            if not release.wait(3.0):
                raise RuntimeError('queue delay timeout')
            return original(params, timeout=timeout)

        chain.env.channel.forward_stop = delayed
        first_id = 'b0' * 16
        transport.feed(chain.stop_request_bytes(1600, first_id, 1))
        self.assertTrue(entered.wait(2.0))
        for offset, seq in enumerate((1601, 1602, 1603)):
            stop_id = ('%032x' % (0xB100 + offset))
            transport.feed(chain.stop_request_bytes(seq, stop_id, 1))
        reject = transport.wait_seq(1603, timeout=3.0)
        self.assertIsNotNone(reject)
        self.assertEqual(reject['body']['status'], 503)
        self.assertEqual(mount.stop_calls, 0)
        with chain.relay._lock:
            # queue capacity is 2; the 503 is produced deterministically once
            # the worker has popped the first task.
            pass
        self.assertLessEqual(chain.relay._stop_queue.maxsize, 2)
        release.set()
        frames = {}
        for seq in (1600, 1601, 1602):
            frame = transport.wait_seq(seq, timeout=3.0)
            self.assertIsNotNone(frame, seq)
            self.assertEqual(frame['body']['status'], 200, seq)
            frames[seq] = frame
        self.assertEqual(mount.stop_calls, 3)

        # (b) Disconnect/reconnect while a STOP worker is delayed after native
        # Stop: stale response is dropped, never written to the new transport,
        # and no old write is replayed; a fresh STOP is accepted.
        mount2 = TimingFakeMount(tracking=True, slewing=True)
        first = TracingSerial('phase15c-reconnect-first')
        second = TracingSerial('phase15c-reconnect-second')
        self.addCleanup(first.resume_reads)
        self.addCleanup(second.resume_reads)
        chain2 = StopChain(self, mount=mount2, transport=first,
                           reopen=lambda: second)
        original2 = chain2.env.channel.forward_stop
        host_done2 = threading.Event()
        release2 = threading.Event()
        self.addCleanup(release2.set)

        def delayed2(params, timeout=None):
            response = original2(params, timeout=timeout)
            host_done2.set()
            if not release2.wait(3.0):
                raise RuntimeError('reconnect delay timeout')
            return response

        chain2.env.channel.forward_stop = delayed2
        stale_seq = 1700
        stale_started = chain2.start_stop(stale_seq, link_generation=1)
        self.assertTrue(host_done2.wait(2.0))
        self.assertEqual(mount2.stop_calls, 1)
        first.feed(('error', OSError('simulated USB unplug')))
        self.assertTrue(wait_log(chain2, 'usb_link_reopened', timeout=2.0))
        release2.set()
        self.assertTrue(wait_log(chain2, 'usb_link_stale_response',
                                 timeout=2.0))
        self.assertIsNone(second.wait_frame(
            lambda item: item['seq'] == stale_seq, timeout=0.1))
        self.assertEqual(second.write_calls, 0)
        self.assertEqual(second.frames, [])
        self.assertEqual(mount2.stop_calls, 1)
        # Old firmware state is marked link-lost; fresh request on new link.
        chain2.firmware.lib.finder_stop_link_lost(
            ctypes.byref(chain2.firmware.ctx),
            int(_now_s() * 1000), b'link_lost')
        chain2.firmware.touch_release()
        chain2.firmware = FirmwareStop()
        chain2.transport = second
        # Phase 15R2: the reconnect invalidated the old binding; the new
        # connection needs its own signed capability binding before STOP.
        # A STOP without it is refused at the relay (verified in s09 test).
        capability2 = chain2.bind_capability(seq=1701)
        self.assertEqual(capability2['stop'], True)
        self.assertNotEqual(capability2['request_key'],
                            chain2.capability['request_key'])
        mount2.Slewing = True
        fresh_seq = 1702
        fresh_started = chain2.start_stop(fresh_seq, link_generation=2)
        self.assertTrue(wait_until(lambda: mount2.stop_calls == 2, 3.0))
        fresh_frame, fresh_applied, _ = chain2.finish_stop(fresh_started)
        self.assertEqual(fresh_applied['final_label'], 'Slew stopped')
        self.assertEqual(fresh_frame['seq'], fresh_seq)
        self.assertTrue(fresh_frame['body']['body']['result']['stopped'])
        second_seqs = [item['seq'] for item in second.frames]
        self.assertEqual(second_seqs, [1701, fresh_seq])
        self.assertNotIn(stale_seq, second_seqs)
        write_evidence('s04_bounded_queue_reconnect.json', {
            'stop_queue_max': 2,
            'queue_overflow_seq': 1603,
            'queue_overflow_status': reject['body']['status'],
            'queued_stop_responses_statuses': {
                str(seq): frames[seq]['body']['status'] for seq in frames},
            'stale_reconnect': {
                'stale_seq': stale_seq,
                'stale_stop_id': stale_started['stop_id'],
                'host_stop_calls_after_stale': 1,
                'new_transport_write_calls_after_stale': 0,
                'new_transport_frames_after_stale': 0,
                'stale_response_logged': True,
                'fresh_seq': fresh_seq,
                'fresh_frames_on_new_transport': second_seqs,
                'fresh_final_label': fresh_applied['final_label'],
                'no_automatic_replay': True,
            },
        })

    # -- S05 locks held / external slew / pending jog -----------------------

    def test_s05_ordinary_locks_held_and_external_slew_without_local_job(self):
        chain = StopChain(self)
        adapter = chain.adapter
        mount = chain.mount
        locks = []
        self.assertTrue(adapter.solves.lock.acquire(False))
        locks.append(adapter.solves.lock)
        self.assertTrue(adapter.preview_lock.acquire(False))
        locks.append(adapter.preview_lock)
        adapter.control_priority.set()
        try:
            self.assertIsNone(adapter.mount.current)
            self.assertTrue(mount.Slewing)
            started = chain.start_stop(1800, link_generation=1)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            frame, applied, _ = chain.finish_stop(started)
            self.assertEqual(applied['final_label'], 'Slew stopped')
            result = frame['body']['body']['result']
            self.assertTrue(result['accepted'])
            self.assertTrue(result['stopped'])
            self.assertIsNone(result['reason'])
            self.assertTrue(adapter.preview_lock.locked())
            self.assertTrue(adapter.control_priority.is_set())
            write_evidence('s05_locks_external.json', {
                'locks_held_during_stop': [
                    'solves.lock', 'preview_lock', 'control_priority'],
                'locks_held_after_stop': [True, True, True],
                'local_job_before_stop': None,
                'external_slew_present': True,
                'mount_stop_calls': mount.stop_calls,
                'stop_result': result,
                'final_label': applied['final_label'],
                'deadlock': False,
            })
        finally:
            adapter.control_priority.clear()
            for lock in reversed(locks):
                try:
                    lock.release()
                except RuntimeError:
                    pass

    def test_s05_jog_stop_pending_preserved_and_resolved_by_explicit_stop(self):
        mount = RejectZeroMoveMount(tracking=True, slewing=False)
        chain = StopChain(self, mount=mount)
        mount.allow_zero_move = False
        jog = chain.adapter.mount.jog_start({
            'axis': 'ra', 'direction': 1, 'rate_index': 0,
            'lease_seconds': 5.0,
        })
        self.assertEqual(jog['state'], 'moving')
        self.assertTrue(mount.Slewing)
        with self.assertRaises(BridgeError) as raised:
            chain.adapter.mount.jog_stop({'lease_id': jog['lease_id']})
        self.assertEqual(raised.exception.code, 'jog_stop_pending')
        self.assertEqual(chain.adapter.mount.jog['state'], 'stop_pending')
        rejected_before_stop = mount.rejected_zero_move_calls
        stop_calls_before = mount.stop_calls
        started_pending = chain.start_stop(1810, link_generation=1)
        self.assertTrue(wait_until(
            lambda: chain.adapter.mount.current is None and
            wait_trace(chain, started_pending['stop_id'],
                       'adapter_return_at', timeout=0.0) or
            wait_trace(chain, started_pending['stop_id'], 'adapter_return_at',
                       timeout=0.0), timeout=3.0))
        frame_pending, applied_pending, _ = chain.finish_stop(started_pending)
        result_pending = frame_pending['body']['body']['result']
        self.assertTrue(result_pending['accepted'])
        self.assertFalse(result_pending['stopped'])
        self.assertTrue(result_pending['unconfirmed'])
        self.assertEqual(result_pending['state'], 'unconfirmed')
        self.assertEqual(result_pending['reason'], 'jog_stop_pending')
        self.assertEqual(applied_pending['final_label'], 'Stop unconfirmed')
        self.assertEqual(chain.adapter.mount.jog['state'], 'stop_pending')
        self.assertGreater(mount.rejected_zero_move_calls,
                           rejected_before_stop)
        pending_stop_calls = mount.stop_calls
        self.assertGreaterEqual(pending_stop_calls, stop_calls_before)
        # Clear the failure condition; an explicit STOP must still perform
        # the jog axis cancel obligation (MoveAxis(0)) and native Stop.
        mount.allow_zero_move = True
        mount.Slewing = True
        started_resolve = chain.start_stop(1811, link_generation=2)
        self.assertTrue(wait_until(lambda: mount.stop_calls > pending_stop_calls,
                                   3.0))
        frame_resolve, applied_resolve, _ = chain.finish_stop(started_resolve)
        result_resolve = frame_resolve['body']['body']['result']
        self.assertTrue(result_resolve['accepted'])
        self.assertTrue(result_resolve['stopped'])
        self.assertEqual(result_resolve['state'], 'stopped')
        self.assertIsNone(chain.adapter.mount.jog)
        self.assertEqual(applied_resolve['final_label'], 'Slew stopped')
        self.assertGreaterEqual(mount.zero_move_calls, 2)
        native_methods = [item['name'] for item in mount.native_events()
                          if item['kind'] == 'method']
        write_evidence('s05_jog_pending.json', {
            'jog_start_state': 'moving',
            'jog_stop_pending_error': raised.exception.code,
            'while_pending': {
                'stop_result': result_pending,
                'final_label': applied_pending['final_label'],
                'jog_state_after_stop_attempt':
                    'stop_pending',
                'rejected_zero_move_delta':
                    mount.rejected_zero_move_calls - rejected_before_stop,
                'native_stop_calls_delta':
                    pending_stop_calls - stop_calls_before,
                'deadlock': False,
            },
            'after_allow_zero': {
                'stop_result': result_resolve,
                'final_label': applied_resolve['final_label'],
                'jog_cleared': chain.adapter.mount.jog is None,
                'zero_move_calls_total': mount.zero_move_calls,
                'native_stop_calls_total': mount.stop_calls,
                'native_methods': native_methods,
            },
            'stop_obligation_preserved': True,
        })

    # -- S06 occupied single-thread Dispatcher ------------------------------

    @staticmethod
    def _occupy_dispatcher(chain, timeout=3.0):
        entered = threading.Event()
        release = threading.Event()
        done = threading.Event()

        def blocker():
            entered.set()
            try:
                release.wait(timeout)
            finally:
                done.set()

        def invoke_blocker():
            try:
                chain.dispatcher.invoke(blocker)
            except Exception:
                done.set()

        thread = threading.Thread(target=invoke_blocker, daemon=True)
        thread.start()
        if not entered.wait(2.0):
            release.set()
            raise AssertionError('simulated dispatcher blocker did not enter')
        return {'entered': entered, 'release': release, 'done': done,
                'thread': thread}

    def test_s06_dispatcher_blocked_accept_queued_then_executes_after_release(self):
        chain = StopChain(self)
        mount = chain.mount
        transport = chain.transport
        blocker = self._occupy_dispatcher(chain)
        try:
            started = chain.start_stop(1900, link_generation=1)
            self.assertTrue(wait_trace(chain, started['stop_id'],
                                       'adapter_accept_at', 3.0))
            self.assertTrue(chain.dispatcher.wait_for(
                lambda events: any(item['kind'] == 'queued' and
                                   item['label'] == 'action'
                                   for item in events), timeout=3.0))
            queued_do_stop = [item for item in chain.dispatcher.snapshot()
                              if item['label'] == 'action' and
                              item['kind'] == 'queued']
            self.assertTrue(queued_do_stop)
            queued_at = queued_do_stop[-1]['at']
            self.assertTrue(wait_trace(chain, started['stop_id'],
                                       'adapter_accept_at', 3.0))
            adapter_accept_at = chain.traces[started['stop_id']][
                'adapter_accept_at']
            # Accepted and executed are distinct: dispatcher is blocked in an
            # uninterruptible callback, so native Stop has not entered and no
            # stopped response/UI confirmation can exist.
            self.assertEqual(mount.stop_calls, 0)
            self.assertEqual(chain.firmware.label(), 'STOP requested')
            self.assertIsNone(transport.wait_frame(
                lambda item: item['seq'] == started['seq'], timeout=0.05))
            accepted_while_blocked = True
            # Queue a later ordinary dispatcher callback; when the occupied
            # dispatcher is freed, the already-queued STOP action must enter
            # before this later callback (FIFO priority of queued order).
            marker_entered = threading.Event()

            def later_ordinary_callback():
                marker_entered.set()
                return 'later-ordinary'

            marker_thread = threading.Thread(
                target=lambda: chain.dispatcher.invoke(later_ordinary_callback),
                daemon=True)
            marker_thread.start()
            self.assertTrue(chain.dispatcher.wait_for(
                lambda events: any(item['kind'] == 'queued' and
                                   item['label'] == 'later_ordinary_callback'
                                   for item in events), timeout=2.0))
            release_at = _now_s()
            blocker['release'].set()
            self.assertTrue(blocker['done'].wait(2.0))
            blocker['thread'].join(timeout=2.0)
            self.assertTrue(marker_entered.wait(2.0))
            marker_thread.join(timeout=2.0)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            native_enter_at = mount.stop_enter_at[0]
            frame, applied, _ = chain.finish_stop(started)
            self.assertEqual(applied['final_label'], 'Slew stopped')
            self.assertTrue(frame['body']['body']['result']['stopped'])
            dispatcher_events = chain.dispatcher.snapshot()
            do_stop_events = [item for item in dispatcher_events
                              if item['label'] == 'action']
            self.assertTrue(any(item['kind'] == 'queued'
                                for item in do_stop_events))
            self.assertTrue(any(item['kind'] == 'enter'
                                for item in do_stop_events))
            self.assertTrue(any(item['kind'] == 'return'
                                for item in do_stop_events))
            blocker_return = [item for item in dispatcher_events
                              if item['label'] == 'blocker' and
                              item['kind'] == 'return']
            self.assertTrue(blocker_return)
            self.assertLess(queued_at, blocker_return[0]['at'])
            self.assertGreater(native_enter_at, blocker_return[0]['at'])
            self.assertGreater(native_enter_at, release_at)
            marker_enter_events = [
                item for item in dispatcher_events
                if item['kind'] == 'enter' and
                item['label'] == 'later_ordinary_callback']
            self.assertTrue(marker_enter_events)
            self.assertLess(native_enter_at, marker_enter_events[0]['at'])
            # Post-release: identity/observation still verified (result).
            result = frame['body']['body']['result']
            self.assertTrue(result['accepted'])
            self.assertTrue(result['stopped'])
            self.assertEqual(result['stop_id'], started['stop_id'])
            self.assertEqual(result['link_generation'], 1)
            self.assertGreaterEqual(chain.firmware.ctx.generation, 1)
            write_evidence('s06_dispatcher_blocked.json', {
                'sample_kind': 'dispatcher_uninterruptible_until_release',
                'dispatcher_was_occupied': True,
                'accepted_while_dispatcher_blocked': accepted_while_blocked,
                'adapter_accept_at': adapter_accept_at,
                'do_stop_queued_at': queued_at,
                'blocker_released_at': release_at,
                'blocker_return_at': blocker_return[0]['at'],
                'native_enter_at': native_enter_at,
                'native_enter_after_release': native_enter_at > release_at,
                'stop_action_before_later_ordinary_callback': bool(
                    native_enter_at < marker_enter_events[0]['at']),
                'stop_result': result,
                'final_label': applied['final_label'],
                'native_stop_calls': mount.stop_calls,
                'dispatcher_events': do_stop_events,
                'note': ('Uninterruptible S06 case; excluded from the '
                         'preemptible latency sample population.'),
            })
        finally:
            blocker['release'].set()
            blocker['done'].wait(2.0)
            blocker['thread'].join(timeout=2.0)

    def test_s06_dispatcher_timeout_stays_unconfirmed_after_late_stop(self):
        chain = StopChain(self)
        mount = chain.mount
        transport = chain.transport
        blocker = self._occupy_dispatcher(chain)
        try:
            started = chain.start_stop(1910, link_generation=2,
                                       timeout_ms=140)
            self.assertTrue(wait_trace(chain, started['stop_id'],
                                       'adapter_accept_at', 3.0))
            self.assertTrue(chain.dispatcher.wait_for(
                lambda events: any(item['kind'] == 'queued' and
                                   item['label'] == 'action'
                                   for item in events), timeout=3.0))
            self.assertEqual(mount.stop_calls, 0)
            deadline_ms = chain.firmware.ctx.deadline_ms
            self.assertTrue(wait_until(
                lambda: _now_s() * 1000.0 >= deadline_ms + 2.0,
                timeout=1.5))
            changed, label, reason = chain.firmware.timeout()
            timeout_at = _now_s()
            self.assertTrue(changed)
            self.assertEqual(label, 'Stop unconfirmed')
            self.assertEqual(reason, 'timeout')
            self.assertIsNone(transport.wait_frame(
                lambda item: item['seq'] == started['seq'], timeout=0.05))
            self.assertEqual(mount.stop_calls, 0)
            # Release the uninterruptible callback: Stop eventually runs once,
            # but the late response must not overwrite the timeout result.
            release_at = _now_s()
            blocker['release'].set()
            self.assertTrue(blocker['done'].wait(2.0))
            blocker['thread'].join(timeout=2.0)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            native_enter_at = mount.stop_enter_at[0]
            frame = transport.wait_seq(started['seq'], timeout=3.0)
            self.assertIsNotNone(frame)
            applied = chain.firmware.apply_reply(frame)
            self.assertEqual(applied['applied'], 0)
            self.assertEqual(applied['final_label'], 'Stop unconfirmed')
            self.assertEqual(applied['state'], 4)  # UNCONFIRMED
            self.assertFalse(applied['active'])
            host_result = frame['body']['body']['result']
            self.assertTrue(host_result['accepted'])
            self.assertTrue(host_result['stopped'])
            self.assertEqual(host_result['stop_id'], started['stop_id'])
            self.assertEqual(host_result['link_generation'], 2)
            chain.firmware.touch_release()
            write_evidence('s06_dispatcher_timeout.json', {
                'sample_kind': 'uninterruptible_dispatcher_timeout',
                'timeout_ms': 140,
                'timeout_label': label,
                'timeout_reason': reason,
                'timeout_at': timeout_at,
                'native_stop_after_release_at': native_enter_at,
                'native_after_timeout': native_enter_at > timeout_at,
                'native_stop_calls': mount.stop_calls,
                'host_late_result_stopped': host_result['stopped'],
                'late_ack_applied': applied['applied'],
                'final_label': applied['final_label'],
                'final_state': applied['state'],
                'no_false_stopped_during_block': True,
                'note': ('Uninterruptible S06 case; reported separately and '
                         'not included in preemptible latency samples.'),
            })
        finally:
            blocker['release'].set()
            blocker['done'].wait(2.0)
            blocker['thread'].join(timeout=2.0)

    # -- S07 cannot confirm stopped: Slewing true/error/None/swap/late ACK --

    def test_s07_slewing_true_exception_none_and_device_swap_never_report_stopped(self):
        samples = []
        for index, mode in enumerate(('still_true', 'exception', 'none')):
            mount = TimingFakeMount(tracking=True, slewing=True)
            mount.stop_leaves_slewing = True
            if mode == 'exception':
                mount.set_read_failure('Slewing', True)
            elif mode == 'none':
                mount._slewing_read_mode = 'none'
            expected_reason = ('still_slewing' if mode == 'still_true'
                               else 'slewing_unreadable')
            chain = StopChain(self, mount=mount)
            seq = 2000 + index
            started = chain.start_stop(seq, link_generation=1)
            frame, applied, _ = chain.finish_stop(started, timeout=5.0)
            result = frame['body']['body']['result']
            self.assertTrue(result['accepted'], mode)
            self.assertFalse(result['stopped'], mode)
            self.assertTrue(result['unconfirmed'], mode)
            self.assertEqual(result['state'], 'unconfirmed', mode)
            self.assertEqual(result['reason'], expected_reason, mode)
            self.assertEqual(applied['final_label'], 'Stop unconfirmed', mode)
            self.assertEqual(applied['state'], 4, mode)
            self.assertFalse(applied['active'], mode)
            self.assertEqual(mount.stop_calls, 1, mode)
            samples.append({
                'mode': mode,
                'stop_seq': seq,
                'stop_id': started['stop_id'],
                'stop_result': result,
                'stopping_label': applied['stopping_label'],
                'final_label': applied['final_label'],
                'final_state': applied['state'],
                'mount_stop_calls': mount.stop_calls,
                'slewing_reads': [
                    {'args': item['args'], 'kind': item['kind']}
                    for item in mount.native_events()
                    if item['name'] in ('Slewing.read', 'Tracking.read')],
            })

        # Device replacement during the 3 s observation window: native Stop
        # was called on the old device, but observation must report unconfirmed
        # mount_changed and must never touch the replacement.
        original = SwapSelectedMountOnStop(tracking=True, slewing=True)
        replacement = TimingFakeMount(name='Phase15C Replacement Mount',
                                      tracking=True, slewing=True)
        chain = StopChain(self, mount=original)
        original.swap_app = chain.app
        original.replacement = replacement
        started = chain.start_stop(2100, link_generation=2)
        frame, applied, _ = chain.finish_stop(started, timeout=5.0)
        result = frame['body']['body']['result']
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertTrue(result['unconfirmed'])
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['reason'], 'mount_changed')
        self.assertEqual(applied['final_label'], 'Stop unconfirmed')
        self.assertEqual(original.stop_calls, 1)
        self.assertEqual(replacement.stop_calls, 0)
        self.assertEqual(replacement.methods('Stop'), [])
        samples.append({
            'mode': 'device_replaced_during_observation',
            'stop_seq': 2100,
            'stop_id': started['stop_id'],
            'stop_result': result,
            'stopping_label': applied['stopping_label'],
            'final_label': applied['final_label'],
            'final_state': applied['state'],
            'original_stop_calls': original.stop_calls,
            'replacement_stop_calls': replacement.stop_calls,
        })
        write_evidence('s07_unconfirmed_slewing.json', {
            'samples': samples,
            'all_not_stopped': all(not item['stop_result']['stopped']
                                   for item in samples),
            'all_final_unconfirmed':
                all(item['final_label'] == 'Stop unconfirmed'
                    for item in samples),
        })

    def test_s07_late_old_ack_cannot_overwrite_new_state(self):
        fs = FirmwareStop()
        stop_a = 'a7' * 16
        stop_b = 'b7' * 16
        stop_c = 'c7' * 16
        id_a, label_a = fs.begin_from_touch(
            2200, stop_id=stop_a, link_generation=1, timeout_ms=15)
        self.assertEqual(id_a, stop_a)
        self.assertEqual(label_a, 'STOP requested')
        deadline_ms = fs.ctx.deadline_ms
        self.assertTrue(wait_until(
            lambda: _now_s() * 1000.0 >= deadline_ms + 1.0,
            timeout=1.0))
        changed, label_timeout, reason = fs.timeout()
        self.assertTrue(changed)
        self.assertEqual(label_timeout, 'Stop unconfirmed')
        self.assertEqual(reason, 'timeout')
        fs.touch_release()

        stop_b_id, label_b = fs.begin_from_touch(
            2201, stop_id=stop_b, link_generation=2, timeout_ms=5000)
        self.assertEqual(label_b, 'STOP requested')
        old_a = make_stop_reply_frame(
            2200, stop_a, accepted=True, stopped=True, state='stopped',
            link_generation=1)
        result_old = fs.apply_reply(old_a)
        self.assertEqual(result_old['applied'], 0)
        self.assertEqual(fs.label(), 'STOP requested')
        self.assertEqual(fs.ctx.state, 1)  # REQUESTED for B
        wrong_gen = make_stop_reply_frame(
            2201, stop_b, accepted=True, stopped=True, state='stopped',
            link_generation=1)
        self.assertEqual(fs.apply_reply(wrong_gen)['applied'], 0)
        self.assertEqual(fs.label(), 'STOP requested')
        wrong_id = make_stop_reply_frame(
            2201, stop_a, accepted=True, stopped=True, state='stopped',
            link_generation=2)
        self.assertEqual(fs.apply_reply(wrong_id)['applied'], 0)
        self.assertEqual(fs.label(), 'STOP requested')
        fresh_b = make_stop_reply_frame(
            2201, stop_b, accepted=True, stopped=True, state='stopped',
            link_generation=2)
        applied_b = fs.apply_reply(fresh_b)
        self.assertEqual(applied_b['applied'], 1)
        self.assertEqual(applied_b['stopping_label'], 'Stopping\u2026')
        self.assertTrue(applied_b['promoted'])
        self.assertEqual(applied_b['final_label'], 'Slew stopped')
        self.assertEqual(applied_b['state'], 3)
        after_b = fs.apply_reply(old_a)
        self.assertEqual(after_b['applied'], 0)
        self.assertEqual(after_b['final_label'], 'Slew stopped')
        self.assertEqual(fs.label(), 'Slew stopped')
        # A new active intent C is never touched by old A/B responses either.
        fs.touch_release()
        stop_c_id, label_c = fs.begin_from_touch(
            2202, stop_id=stop_c, link_generation=3, timeout_ms=5000)
        self.assertEqual(label_c, 'STOP requested')
        self.assertEqual(fs.apply_reply(fresh_b)['applied'], 0)
        self.assertEqual(fs.apply_reply(old_a)['applied'], 0)
        self.assertEqual(fs.label(), 'STOP requested')
        self.assertEqual(fs.ctx.stop_id.decode('ascii'), stop_c_id)
        write_evidence('s07_old_ack_late.json', {
            'first_intent_timed_out': True,
            'old_ack_for_timed_out_a_applied': 0,
            'wrong_link_generation_applied': 0,
            'wrong_stop_id_applied': 0,
            'new_b_ack_applied': 1,
            'new_b_final_label': applied_b['final_label'],
            'late_a_after_b_final_applied': 0,
            'state_after_late_a_while_b_terminal': after_b['final_label'],
            'active_c_after_old_b_and_a': fs.label(),
            'active_c_stop_id': fs.ctx.stop_id.decode('ascii'),
            'old_result_cannot_overwrite': True,
        })

    # -- S08 touch gestures / modal / sleep / rotation / pause --------------

    def test_s08_actual_c_touch_policy_and_static_ui_invariants(self):
        fs = FirmwareStop()
        # Phase 15R1 trial geometry 180x80 at (510,2): points inside
        # x=[510,690), y=[2,82) (the old 48 px block ended at y=50).
        inside = (STOP_X + 30, STOP_Y + 24)
        inside2 = (STOP_X + 120, STOP_Y + 70)
        outside = (STOP_X - 30, STOP_Y + 24)
        outside_below = (STOP_X + 30, STOP_Y + STOP_H)   # y=82: first row below
        preview = (120, 300)
        self.assertTrue(fs.touch_down().trigger)
        fs.touch_release()
        self.assertFalse(fs.touch_update([outside_below]).trigger)
        self.assertFalse(fs.touch_release().trigger)

        first = fs.touch_down()
        self.assertTrue(first.trigger)
        self.assertTrue(first.consume_gesture)
        self.assertEqual(first.inside_count, 1)
        rnd = (ctypes.c_uint8 * 16)(*[(i * 19 + 3) & 0xFF for i in range(16)])
        out = ctypes.create_string_buffer(33)
        fs.lib.finder_stop_format_id(out, rnd)
        stop_id = out.value.decode('ascii')
        now_ms = int(_now_s() * 1000)
        self.assertTrue(fs.lib.finder_stop_begin(
            ctypes.byref(fs.ctx), stop_id.encode('ascii'),
            DEVICE_ID.encode('ascii'), SESSION_ID.encode('ascii'),
            2, 2300, now_ms, 5000))
        self.assertEqual(fs.label(), 'STOP requested')
        long_hold_triggers = 0
        for _ in range(100):
            update = fs.touch_update([inside])
            if update.trigger:
                long_hold_triggers += 1
            self.assertTrue(update.consume_gesture)
        self.assertEqual(long_hold_triggers, 0)
        add_second = fs.touch_update([inside, inside2])
        self.assertFalse(add_second.trigger)
        self.assertEqual(add_second.inside_count, 2)
        self.assertTrue(add_second.consume_gesture)
        self.assertFalse(fs.touch_release().trigger)
        self.assertFalse(fs.touch_release().consume_gesture)

        # Repeated press while STOP is active: contact-layer trigger occurs on
        # a new press, but firmware active merge / begin rejection keeps the
        # active intent to one request.
        second_press = fs.touch_down()
        self.assertTrue(second_press.trigger)
        duplicate_id = 'd8' * 16
        second_begin_ok = fs.lib.finder_stop_begin(
            ctypes.byref(fs.ctx), duplicate_id.encode('ascii'),
            DEVICE_ID.encode('ascii'), SESSION_ID.encode('ascii'),
            2, 2301, int(_now_s() * 1000), 5000)
        self.assertFalse(second_begin_ok)
        self.assertEqual(fs.ctx.stop_id.decode('ascii'), stop_id)
        response = make_stop_reply_frame(
            2300, stop_id, accepted=True, stopped=True, state='stopped',
            link_generation=2)
        applied = fs.apply_reply(response)
        self.assertEqual(applied['applied'], 1)
        self.assertEqual(applied['final_label'], 'Slew stopped')
        fs.touch_release()

        # Two fingers down together on STOP: exactly one trigger/consume.
        two = fs.touch_down([inside, inside2])
        self.assertTrue(two.trigger)
        self.assertTrue(two.consume_gesture)
        self.assertEqual(two.inside_count, 2)
        self.assertFalse(fs.touch_update([inside, inside2]).trigger)
        self.assertFalse(fs.touch_update([inside, inside2, (750, 700)]).trigger)
        fs.touch_release()

        # Drag-in from outside STOP must not trigger; the same contact sliding
        # into STOP is not a new down.
        drag_out = fs.touch_down([outside])
        self.assertFalse(drag_out.trigger)
        self.assertFalse(drag_out.consume_gesture)
        drag_in = fs.touch_update([inside])
        self.assertFalse(drag_in.trigger)
        self.assertFalse(drag_in.consume_gesture)
        fs.touch_release()

        # Ordinary preview-area touch is not consumed by the STOP gesture.
        ordinary = fs.touch_down([preview])
        self.assertFalse(ordinary.trigger)
        self.assertFalse(ordinary.consume_gesture)
        fs.touch_release()

        # First finger outside, second independent finger down on STOP: one
        # trigger (existing 15B multi-finger policy; preview-point helper
        # rejects the STOP rectangle so preview gestures do not leak in).
        fs.touch_down([outside])
        new_finger = fs.touch_update([outside, inside])
        self.assertTrue(new_finger.trigger)
        self.assertFalse(fs.touch_update([outside, inside]).trigger)
        fs.touch_release()

        main_src = (MAIN / 'main.c').read_text(encoding='utf-8')
        usb_src = (MAIN / 'usb_link.c').read_text(encoding='utf-8')
        self.assertIn('lv_button_create(lv_layer_top())', main_src)
        refresh_start = main_src.index('static void stop_ui_refresh(void)')
        refresh_block = main_src[refresh_start:
                                main_src.index('static void build_ui(void)',
                                               refresh_start)]
        self.assertIn('lv_obj_move_foreground(g_stop_btn)', refresh_block)
        self.assertIn('lv_obj_remove_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN)',
                      refresh_block)
        self.assertIn('lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN)',
                      refresh_block)
        # Phase 15R1: the visible-ness decision lives in the one shared
        # small-C judgement (finder_stop.c finder_stop_view_eval), not in a
        # float rectangle inside stop_ui_refresh.
        fs_src = (MAIN / 'finder_stop.c').read_text(encoding='utf-8')
        fs_hdr = (MAIN / 'finder_stop.h').read_text(encoding='utf-8')
        self.assertIn('finder_stop_press_judge', fs_hdr)
        self.assertIn('finder_stop_touch_update_gated', fs_hdr)
        self.assertIn('finder_stop_hit_test', fs_hdr)
        self.assertIn('finder_stop_view_eval', fs_hdr)
        self.assertNotIn('stop_visible =', refresh_block)
        self.assertIn('finder_stop_view_eval', refresh_block)
        # Raw touch block of update_ui: one shared gated delivery into the
        # single stop_button_trigger(count) entry (no second trigger source).
        touch_start = main_src.index(
            'int stop_xs[FINDER_STOP_TOUCH_MAX] = {0};')
        consume_branch = main_src.index('if (!stop_consume) {', touch_start)
        stop_touch_block = main_src[touch_start:consume_branch]
        self.assertIn('stop_touch_deliver(stop_n, stop_xs, stop_ys, false);',
                      stop_touch_block)
        self.assertIn('if (g_stop_dr.trigger) {', stop_touch_block)
        self.assertIn('bool stop_consume = g_stop_dr.consume_gesture || '
                      'stop_quick;', stop_touch_block)
        self.assertNotIn('finder_stop_touch_update(&g_stop_touch',
                         stop_touch_block)
        self.assertNotIn('g_modal_open', stop_touch_block)
        self.assertNotIn('g_preview_pause', stop_touch_block)
        # single trigger entry: stop_button_trigger(count)
        trig_start = main_src.index(
            'static finder_stop_press_result_t stop_button_trigger(int count)')
        trig_end = main_src.index(
            'static void stop_touch_deliver(int count, const int *xs,', trig_start)
        trigger_src = main_src[trig_start:trig_end]
        self.assertEqual(trigger_src.count('stop_button_trigger(int count)'), 1)
        self.assertEqual(main_src.count('usb_link_stop_press()'), 1,
                         'usb_link_stop_press() must be called from one place')
        self.assertIn('finder_stop_press_judge(blockers, count)', trigger_src)
        self.assertIn('finder_stop_touch_update_gated(&g_stop_touch', main_src)
        self.assertIn('stop_button_trigger(count)', main_src)
        # Compact top-right STOP sits in a reserved top corner: Settings
        # Close is moved left of FINDER_STOP_BTN_X and STOP stays visible
        # on modal pages instead of covering their content.
        self.assertIn('make_button(g_modal_panel, "Close", 350, 8, 116, 44, modal_close_cb)', main_src)
        for panel in ('g_alignment_panel', 'g_view_panel', 'g_sys_panel',
                      'g_camera_panel', 'g_camera_picker_panel'):
            self.assertIn('make_button(%s, "Back", 350,' % panel, main_src)
        self.assertNotIn('!g_modal_open', refresh_block)
        modal_check = main_src.index('if (g_modal_open)', consume_branch)
        self.assertGreater(modal_check, consume_branch)
        # Dark screen and wake-swallow reset/hide STOP; sleep resets touches
        # and revokes hit eligibility at once.
        sleep_start = main_src.index('static void screen_sleep(void)')
        wake_start = main_src.index('static void screen_wake(void)')
        sleep_block = main_src[sleep_start:wake_start]
        wake_end = main_src.index('static bool status_point_on_control',
                                  wake_start)
        wake_block = main_src[wake_start:wake_end]
        self.assertIn('lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN)',
                      sleep_block)
        self.assertIn('finder_stop_touch_reset(&g_stop_touch)', sleep_block)
        self.assertIn('g_stop_view_valid = false;', sleep_block)
        self.assertIn('finder_stop_touch_reset(&g_stop_touch)', wake_block)
        self.assertIn('g_stop_view_valid = false;', wake_block)
        touch_machine_start = main_src.index(
            '/* ---- touch gesture state machine')
        dark_start = main_src.index('if (!g_screen_on) {',
                                    touch_machine_start)
        wake_swallow_start = main_src.index('} else if (g_wake_swallow) {',
                                            touch_machine_start)
        dark_block = main_src[dark_start:wake_swallow_start]
        wake_swallow_end = main_src.index('} else {',
                                          wake_swallow_start)
        wake_swallow_block = main_src[wake_swallow_start:wake_swallow_end]
        # Black page: raw contacts are only latched through the shared
        # gated judgement with screen_on=false (never a trigger, never a
        # preview gesture); the latch resets on the release poll.
        self.assertIn('finder_stop_touch_update_gated(&g_stop_touch',
                      dark_block)
        self.assertIn('g_stop_in.screen_on = false;', dark_block)
        self.assertNotIn('stop_touch_deliver', dark_block)
        self.assertNotIn('stop_button_trigger', dark_block)
        self.assertIn('finder_stop_touch_reset(&g_stop_touch)', dark_block)
        # Wake swallow: the wake contact is swallowed until every finger
        # lifts; reset only on the release poll, no trigger path.
        self.assertIn('finder_stop_touch_reset(&g_stop_touch)',
                      wake_swallow_block)
        self.assertNotIn('stop_touch_deliver', wake_swallow_block)
        self.assertNotIn('stop_button_trigger', wake_swallow_block)
        # Fixed raw hit rectangle on layer_top: image view_rotation is a
        # display transform only and cannot move the STOP hit box.  The
        # trial SIM geometry is 180x80 at (510,2), x=[510,690), y=[2,82).
        self.assertIn('lv_obj_set_pos(g_stop_btn, FINDER_STOP_BTN_X, '
                      'FINDER_STOP_BTN_Y)', main_src)
        self.assertIn('lv_obj_set_size(g_stop_btn, FINDER_STOP_BTN_W, '
                      'FINDER_STOP_BTN_H)', main_src)
        cfg_src = (MAIN / 'finder_config.h').read_text(encoding='utf-8')
        self.assertRegex(cfg_src, r'#define FINDER_STOP_BTN_W\s+180\b')
        self.assertRegex(cfg_src, r'#define FINDER_STOP_BTN_H\s+80\b')
        self.assertRegex(cfg_src, r'#define FINDER_STOP_BTN_X\s+510\b')
        self.assertRegex(cfg_src, r'#define FINDER_STOP_BTN_Y\s+2\b')
        # Shared judgement keeps preview gestures out of the visible STOP
        # rectangle: preview_point_allowed reuses the same finder_stop_hit_test.
        pv_start = main_src.index('static bool preview_point_allowed')
        pv_end = main_src.index('if (g_lock_chip_rect_visible', pv_start)
        pv_src = main_src[pv_start:pv_end]
        self.assertIn('finder_stop_hit_test(&g_stop_in', pv_src)
        self.assertIn('return false;', pv_src)
        self.assertIn('bool finder_stop_hit_test(const finder_stop_interact_t *in',
                      fs_src)
        # stop_button_trigger: no gateway wait, no blocking delay, and the
        # shared status lock is held only for the short STOP/Sync step.
        self.assertIn('stop_invalidate_local_projection()', trigger_src)
        self.assertIn('finder_sync_on_stop(', trigger_src)
        lock_at = trigger_src.index('xSemaphoreTake(s_state_lock, portMAX_DELAY)')
        give_at = trigger_src.index('xSemaphoreGive(s_state_lock)', lock_at)
        sync_at = trigger_src.index('finder_sync_on_stop(', lock_at)
        self.assertLess(lock_at, sync_at)
        self.assertLess(sync_at, give_at)
        self.assertNotIn('gateway_command', trigger_src)
        self.assertNotIn('vTaskDelay', trigger_src)
        press_start = usb_src.index('bool usb_link_stop_press(void)')
        press_end = usb_src.index('static void stop_fill_response', press_start)
        press_block = usb_src[press_start:press_end]
        self.assertIn('if (finder_stop_is_active(&s_stop_ctx))', press_block)
        self.assertIn('Duplicate contact while one STOP is in flight is merged',
                      press_block)
        write_evidence('s08_touch_policy_static.json', {
            'actual_c_touch': {
                'long_hold_updates': 100,
                'long_hold_triggers': long_hold_triggers,
                'same_contact_second_finger_trigger': False,
                'release_resets_consume': True,
                'repeated_press_new_contact_trigger': True,
                'begin_while_active_rejected': True,
                'active_stop_id_preserved': True,
                'two_finger_together_triggers': 1,
                'two_finger_continued_triggers': 0,
                'drag_outside_no_trigger': True,
                'drag_in_same_contact_no_trigger': True,
                'preview_gesture_not_consumed': True,
                'outside_plus_independent_stop_finger_trigger': True,
            },
            'static_ui': {
                'stop_button_parent': 'lv_layer_top()',
                'foreground_each_refresh': True,
                'modal_flag_not_checked_before_stop_touch': True,
                'stop_touch_update_precedes_modal_branch': True,
                'stop_trigger_no_modal_wait': True,
                'sleep_hides_and_resets_stop_touch': True,
                'wake_resets_and_rearms_after_release': True,
                'dark_touch_and_wake_swallow_skip_stop_update': True,
                'display_rotation_does_not_move_hit_rect': True,
                'preview_point_excludes_stop_rect': True,
                'preview_pause_does_not_skip_stop_touch': True,
                'trigger_does_no_gateway_wait': True,
                'firmware_active_merge_static': True,
                'sync_confirm_page_not_yet_built_until_15E': True,
            },
        })

    def test_s08_repeated_press_in_full_chain_one_request_one_native_stop(self):
        chain = StopChain(self)
        mount = chain.mount
        transport = chain.transport
        original = chain.env.channel.forward_stop
        host_done = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(params, timeout=None):
            response = original(params, timeout=timeout)
            host_done.set()
            if not release.wait(3.0):
                raise RuntimeError('repeated press delay timeout')
            return response

        chain.env.channel.forward_stop = delayed
        started = chain.start_stop(2350, link_generation=1)
        self.assertTrue(host_done.wait(2.0))
        self.assertEqual(mount.stop_calls, 1)
        chain.firmware.touch_release()
        second_touch = chain.firmware.touch_down()
        self.assertTrue(second_touch.trigger)
        duplicate_id = 'e8' * 16
        second_begin = chain.firmware.lib.finder_stop_begin(
            ctypes.byref(chain.firmware.ctx), duplicate_id.encode('ascii'),
            DEVICE_ID.encode('ascii'), SESSION_ID.encode('ascii'),
            2, 2351, int(_now_s() * 1000), 5000)
        self.assertFalse(second_begin)
        self.assertTrue(fs_active(chain.firmware))
        self.assertIsNone(transport.wait_seq(2350, timeout=0.05))
        chain.firmware.touch_release()
        release.set()
        frame, applied, trace = chain.finish_stop({
            'seq': 2350, 'stop_id': started['stop_id'],
            'touch_down_at': started['touch_down_at'],
            'ui_requested_at': started['ui_requested_at'],
            'usb_send_at': started['usb_send_at'],
            'requested_label': started['requested_label'],
        })
        self.assertEqual(applied['final_label'], 'Slew stopped')
        self.assertTrue(frame['body']['body']['result']['stopped'])
        self.assertEqual(mount.stop_calls, 1)
        stop_ids = [key for key in chain.traces if key != '_relay_seqs']
        self.assertEqual(stop_ids, [started['stop_id']])
        write_evidence('s08_repeated_press_chain.json', {
            'stop_seq': 2350,
            'stop_id': started['stop_id'],
            'second_press_contact_trigger': True,
            'second_begin_rejected_while_active': True,
            'active_after_second_begin': True,
            'second_stop_id_not_created': duplicate_id not in stop_ids,
            'stop_ids_seen_by_relay_adapter': stop_ids,
            'mount_stop_calls': mount.stop_calls,
            'request_wire_count_for_stop': len(stop_ids),
            'final_label': applied['final_label'],
            'one_intent_one_effective_request': True,
        })


    # -- S09 seq wrap / identity isolation / late worker / reply order ------

    def test_s09_seq_wrap_65535_to_1_and_late_worker_dropped(self):
        chain = StopChain(self, hello_seq=2)
        mount = chain.mount
        transport = chain.transport
        started_wrap = chain.start_stop(65535, link_generation=1)
        self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
        frame_wrap, applied_wrap, _ = chain.finish_stop(started_wrap)
        self.assertEqual(frame_wrap['seq'], 65535)
        self.assertEqual(applied_wrap['final_label'], 'Slew stopped')
        self.assertTrue(frame_wrap['body']['body']['result']['stopped'])
        mount.Slewing = True
        started_next = chain.start_stop(1, link_generation=2)
        self.assertTrue(wait_until(lambda: mount.stop_calls == 2, 3.0))
        frame_next, applied_next, _ = chain.finish_stop(started_next)
        self.assertEqual(frame_next['seq'], 1)
        self.assertEqual(frame_next['type'], usb_link.FRAME_RESP)
        self.assertEqual(applied_next['final_label'], 'Slew stopped')
        self.assertTrue(frame_next['body']['body']['result']['stopped'])
        self.assertEqual(chain.hello_reply['seq'], 2)

        # Late ordinary worker after reconnect: response generated after the
        # transport epoch changed must be dropped, not sent on the new link.
        gateway = TimingGateway()
        gateway.hold('camera.get')
        first = TracingSerial('phase15c-lateworker-first')
        second = TracingSerial('phase15c-lateworker-second')
        self.addCleanup(first.resume_reads)
        self.addCleanup(second.resume_reads)
        chain2 = StopChain(self, transport=first, gateway=gateway,
                           reopen=lambda: second)
        mount2 = chain2.mount
        try:
            ordinary_seq = 30
            first.feed(chain2.ordinary_request(ordinary_seq, 'camera.get'))
            self.assertTrue(gateway.wait_entered('camera.get', 1))
            first.feed(('error', OSError('simulated unplug with slow worker')))
            self.assertTrue(wait_log(chain2, 'usb_link_reopened', timeout=2.0))
            gateway.release('camera.get')
            self.assertTrue(wait_log(chain2, 'usb_link_stale_response',
                                     timeout=2.0))
            self.assertIsNone(second.wait_frame(
                lambda item: item['seq'] == ordinary_seq, timeout=0.1))
            self.assertEqual(second.write_calls, 0)
            self.assertEqual(second.frames, [])
            chain2.transport = second
            # Phase 15R2: rebind on the new connection (old binding cleared).
            capability2 = chain2.bind_capability(seq=31)
            self.assertEqual(capability2['stop'], True)
            mount2.Slewing = True
            fresh_started = chain2.start_stop(32, link_generation=2)
            self.assertTrue(wait_until(lambda: mount2.stop_calls == 1, 3.0))
            fresh_frame, fresh_applied, _ = chain2.finish_stop(fresh_started)
            self.assertEqual(fresh_frame['seq'], 32)
            self.assertEqual(fresh_applied['final_label'], 'Slew stopped')
            second_seqs = [item['seq'] for item in second.frames]
            self.assertEqual(second_seqs, [31, 32])
            self.assertNotIn(ordinary_seq, second_seqs)
            write_evidence('s09_seq_wrap_late_worker.json', {
                'seq_wrap': {
                    'first_seq': 65535,
                    'first_final_label': applied_wrap['final_label'],
                    'wrapped_seq': 1,
                    'wrapped_final_label': applied_next['final_label'],
                    'hello_seq_isolated': 2,
                    'mount_stop_calls': chain.mount.stop_calls,
                },
                'late_ordinary_worker': {
                    'ordinary_seq': ordinary_seq,
                    'stale_response_logged': True,
                    'new_transport_write_calls_before_fresh': 0,
                    'new_transport_frames_after_stale': 0,
                    'fresh_stop_seq': 31,
                    'new_transport_seqs': second_seqs,
                    'fresh_final_label': fresh_applied['final_label'],
                    'no_late_write_to_new_transport': True,
                },
            })
        finally:
            gateway.release('camera.get')

    def test_s09_old_same_seq_packet_identity_isolation_actual_c(self):
        fs = FirmwareStop()
        stop_a = 'a9' * 16
        stop_b = 'b9' * 16
        seq = 9
        id_a, _label = fs.begin_from_touch(
            seq, stop_id=stop_a, link_generation=1, timeout_ms=5000)
        self.assertEqual(id_a, stop_a)
        mismatches = [
            ('wrong_stop_id', dict(stop_id=stop_b)),
            ('wrong_session', dict(session_id='wrong-session')),
            ('wrong_device', dict(device_id='phase15c-wrong-device')),
            ('wrong_link_generation', dict(link_generation=2)),
            ('wrong_seq', dict(seq=10)),
            ('unauthenticated', dict(authenticated=False)),
            ('non_200_status', dict(status=502)),
            ('gateway_not_ok', dict(gateway_ok=False)),
            ('missing_result', dict(include_result=False)),
        ]
        results = []
        for name, overrides in mismatches:
            kwargs = dict(seq=seq, stop_id=stop_a, accepted=True,
                          stopped=True, state='stopped', link_generation=1)
            kwargs.update(overrides)
            response = make_stop_reply_frame(**kwargs)
            applied = fs.apply_reply(response)
            self.assertEqual(applied['applied'], 0, name)
            self.assertEqual(fs.label(), 'STOP requested', name)
            self.assertEqual(fs.ctx.state, 1, name)
            results.append({'mismatch': name, 'applied': applied['applied'],
                            'label_after': applied['final_label']})
        correct = make_stop_reply_frame(
            seq=seq, stop_id=stop_a, accepted=True, stopped=True,
            state='stopped', link_generation=1)
        applied_ok = fs.apply_reply(correct)
        self.assertEqual(applied_ok['applied'], 1)
        self.assertEqual(applied_ok['final_label'], 'Slew stopped')
        # Old same-seq packet from an earlier connection cannot advance a new
        # active intent or overwrite a terminal state.
        fs.touch_release()
        fs2 = FirmwareStop()
        id_b, _ = fs2.begin_from_touch(
            10, stop_id=stop_b, link_generation=2, timeout_ms=5000)
        old_same_seq = make_stop_reply_frame(
            seq=10, stop_id=stop_a, accepted=True, stopped=True,
            state='stopped', link_generation=1)
        self.assertEqual(fs2.apply_reply(old_same_seq)['applied'], 0)
        self.assertEqual(fs2.label(), 'STOP requested')
        self.assertEqual(fs2.ctx.stop_id.decode('ascii'), id_b)
        new_ok = make_stop_reply_frame(
            seq=10, stop_id=stop_b, accepted=True, stopped=True,
            state='stopped', link_generation=2)
        applied_new = fs2.apply_reply(new_ok)
        self.assertEqual(applied_new['applied'], 1)
        self.assertEqual(applied_new['final_label'], 'Slew stopped')
        self.assertEqual(fs2.apply_reply(old_same_seq)['applied'], 0)
        self.assertEqual(fs2.label(), 'Slew stopped')
        write_evidence('s09_identity_isolation.json', {
            'same_seq_mismatches': results,
            'correct_packet_final_label': applied_ok['final_label'],
            'old_connection_same_seq_applied_while_new_active': 0,
            'new_active_stop_id_preserved': True,
            'new_packet_final_label': applied_new['final_label'],
            'late_old_same_seq_after_terminal_applied': 0,
            'final_label_after_late_old': fs2.label(),
        })

    def test_s09_stop_and_ordinary_reply_reverse_order_isolated(self):
        chain = StopChain(self)
        gateway = chain.gateway
        mount = chain.mount
        transport = chain.transport
        gateway.hold('mount.status')
        try:
            ordinary_seq = 24
            stop_seq = 25
            transport.feed(chain.ordinary_request(ordinary_seq, 'mount.status'))
            self.assertTrue(gateway.wait_entered('mount.status', 1))
            started = chain.start_stop(stop_seq, link_generation=1)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            stop_frame, applied, _ = chain.finish_stop(started)
            self.assertEqual(applied['final_label'], 'Slew stopped')
            self.assertEqual(gateway.reply_count('mount.status'), 0)
            release_at = _now_s()
            gateway.release('mount.status')
            ordinary_frame = transport.wait_seq(ordinary_seq, timeout=3.0)
            self.assertIsNotNone(ordinary_frame)
            self.assertEqual(ordinary_frame['type'], usb_link.FRAME_RESP)
            self.assertEqual(ordinary_frame['body']['status'], 200)
            self.assertEqual(
                ordinary_frame['body']['body']['result']['sim_command'],
                'mount.status')
            self.assertLess(stop_frame['observed_at'],
                            ordinary_frame['observed_at'])
            self.assertLess(stop_frame['observed_at'], release_at)
            self.assertLess(release_at, ordinary_frame['observed_at'])
            stop_result = stop_frame['body']['body']['result']
            self.assertEqual(stop_result['stop_id'], started['stop_id'])
            self.assertNotIn('sim_command', stop_result)
            write_evidence('s09_reverse_reply_order.json', {
                'ordinary_seq': ordinary_seq,
                'stop_seq': stop_seq,
                'stop_reply_observed_at': stop_frame['observed_at'],
                'ordinary_barrier_release_at': release_at,
                'ordinary_reply_observed_at': ordinary_frame['observed_at'],
                'stop_reply_before_release': stop_frame['observed_at'] < release_at,
                'stop_reply_before_ordinary_reply':
                    stop_frame['observed_at'] < ordinary_frame['observed_at'],
                'stop_result_attribution': stop_result.get('stop_id'),
                'ordinary_result_attribution':
                    ordinary_frame['body']['body']['result']['sim_command'],
                'no_cross_packet': True,
            })
        finally:
            gateway.release('mount.status')

    # -- S10 Tracking true/false/unknown and driver clear-on-Stop -----------

    def test_s10_tracking_policies_and_restore_failure_evidence(self):
        samples = []

        def run_sample(label, mount, seq):
            chain = StopChain(self, mount=mount)
            started = chain.start_stop(seq, link_generation=1)
            self.assertTrue(wait_until(lambda: mount.stop_calls == 1, 3.0))
            frame, applied, _ = chain.finish_stop(started)
            result = frame['body']['body']['result']
            self.assertTrue(result['accepted'], label)
            self.assertTrue(result['stopped'], label)
            self.assertEqual(applied['final_label'], 'Slew stopped', label)
            methods = [item['name'] for item in mount.native_events()
                       if item['kind'] == 'method']
            tracking_writes = [item for item in mount.native_events()
                               if item['kind'] == 'method' and
                               item['name'] == 'Tracking.write']
            tracking_rejections = [item for item in mount.native_events()
                                   if item['kind'] == 'method' and
                                   item['name'] == 'Tracking.write_rejected']
            sample = {
                'label': label,
                'stop_seq': seq,
                'stop_id': started['stop_id'],
                'stop_result': result['stopped'],
                'final_label': applied['final_label'],
                'tracking': result.get('tracking'),
                'native_methods': methods,
                'tracking_write_values': [item['args'][0]
                                          for item in tracking_writes],
                'tracking_write_rejected_values': [
                    item['args'][0] for item in tracking_rejections],
                'final_tracking_read': mount._tracking,
            }
            samples.append(sample)
            return sample, result

        mount_true = TimingFakeMount(tracking=True, slewing=True)
        sample_true, result_true = run_sample(
            'originally_true_driver_preserves', mount_true, 2600)
        self.assertTrue(sample_true['tracking']['tracking_preserved'])
        self.assertEqual(sample_true['tracking_write_values'], [])
        self.assertTrue(mount_true._tracking)

        mount_clear = TimingFakeMount(tracking=True, slewing=True)
        mount_clear.clear_tracking_on_stop = True
        sample_clear, result_clear = run_sample(
            'originally_true_driver_clears_stop_restore', mount_clear, 2601)
        self.assertTrue(result_clear['tracking']['tracking_preserved'])
        self.assertEqual(result_clear['tracking']['tracking_before'], True)
        self.assertEqual(result_clear['tracking']['tracking_after_stop'], False)
        self.assertTrue(result_clear['tracking']['tracking_write_attempted'])
        self.assertTrue(result_clear['tracking']['tracking_write_succeeded'])
        self.assertEqual(sample_clear['tracking_write_values'], [True])
        self.assertEqual(sample_clear['native_methods'].count('Stop'), 1)
        self.assertLess(sample_clear['native_methods'].index('Stop'),
                        sample_clear['native_methods'].index('Tracking.write'))
        self.assertTrue(mount_clear._tracking)

        mount_off = TimingFakeMount(tracking=False, slewing=True)
        sample_off, result_off = run_sample(
            'originally_false_never_write', mount_off, 2602)
        self.assertEqual(result_off['tracking']['tracking_before'], False)
        self.assertFalse(result_off['tracking']['tracking_write_attempted'])
        self.assertEqual(sample_off['tracking_write_values'], [])
        self.assertFalse(mount_off._tracking)
        self.assertTrue(result_off['tracking']['tracking_preserved'])

        mount_unknown = TimingFakeMount(tracking=True, slewing=True)
        mount_unknown.set_read_failure('Tracking', True)
        sample_unknown, result_unknown = run_sample(
            'tracking_unreadable_no_write', mount_unknown, 2603)
        self.assertFalse(result_unknown['tracking']['tracking_before_readable'])
        self.assertFalse(result_unknown['tracking']['tracking_write_attempted'])
        self.assertIsNone(result_unknown['tracking']['tracking_preserved'])
        self.assertTrue(result_unknown['tracking']['error'].startswith(
            'tracking_unreadable'))
        self.assertEqual(sample_unknown['tracking_write_values'], [])
        self.assertEqual(sample_unknown['tracking_write_rejected_values'], [])

        mount_fail = TrackingSetterFailMount(tracking=True, slewing=True)
        sample_fail, result_fail = run_sample(
            'driver_clears_restore_rejected', mount_fail, 2604)
        self.assertEqual(result_fail['tracking']['tracking_before'], True)
        self.assertEqual(result_fail['tracking']['tracking_after_stop'], False)
        self.assertTrue(result_fail['tracking']['tracking_write_attempted'])
        self.assertFalse(result_fail['tracking']['tracking_write_succeeded'])
        self.assertFalse(result_fail['tracking']['tracking_preserved'])
        self.assertTrue(result_fail['tracking']['error'].startswith(
            'tracking_restore_failed'))
        self.assertEqual(sample_fail['tracking_write_values'], [])
        self.assertEqual(sample_fail['tracking_write_rejected_values'], [True])
        self.assertFalse(mount_fail._tracking)

        # No sample ever writes Tracking=False; only one driver-clear case
        # attempts the existing restore-True policy, and failure is explicit.
        all_write_values = [value for sample in samples
                            for value in sample['tracking_write_values']]
        self.assertEqual(all_write_values, [True])
        self.assertTrue(all(sample['stop_result']
                            for sample in samples))
        self.assertTrue(all(sample['final_label'] == 'Slew stopped'
                            for sample in samples))
        write_evidence('s10_tracking.json', {
            'samples': samples,
            'tracking_restore_policy': (
                'restore True only when originally readably True and driver '
                'cleared it; never enable off/unknown; report failure'),
            'restore_true_attempts': 1,
            'written_false_count': 0,
            'restore_failure_reported': True,
            'stop_never_toggles_tracking_off': True,
        })


def nearest_rank_percentile(values, percent):
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    rank = int(math.ceil((float(percent) / 100.0) * len(ordered)))
    index = max(0, min(len(ordered) - 1, rank - 1))
    return ordered[index]


class Phase15CLatencyStatisticsTests(unittest.TestCase):
    """At least 100 normal + 100 slow preemptible real-software-time samples.

    All latency values are single-process _now_s() deltas (real
    software time in this L1 host process).  LCD/panel touch time is not
    measured and is never synthesized.  S06 uninterruptible cases are reported
    separately in s06_*.json and excluded from these preemptible populations.
    """

    NORMAL_SAMPLES = 100
    SLOW_SAMPLES = 100

    def _one_sample(self, chain, gateway, mount, transport, kind, index, seq,
                    ordinary_seq=None, ordinary_expected=None,
                    slow_ordinal=None):
        mount.Slewing = True
        events_before = len(mount.native_events())
        stop_calls_before = mount.stop_calls
        ordinary_entered_at = None
        ordinary_replies_before = gateway.reply_count('camera.get')
        if kind == 'slow_preemptible':
            transport.feed(chain.ordinary_request(ordinary_seq, 'camera.get'))
            self.assertTrue(gateway.wait_entered(
                'camera.get', ordinary_expected, timeout=3.0))
            calls = [item for item in gateway.calls
                     if item['key'] == 'camera.get']
            self.assertTrue(calls)
            ordinary_entered_at = calls[-1]['entered_at']
            self.assertEqual(gateway.reply_count('camera.get'),
                             ordinary_replies_before)
            self.assertTrue(gateway.inside('camera.get') >= 1)
        sample_stop_id = '%032x' % (
            0x15C00000 + (0x1000 if kind == 'slow_preemptible' else 0) + index)
        started = chain.start_stop(
            seq, link_generation=(index % 8) + 1, timeout_ms=5000,
            stop_id=sample_stop_id)
        self.assertEqual(started['requested_label'], 'STOP requested')
        self.assertTrue(wait_until(
            lambda: mount.stop_calls >= stop_calls_before + 1, timeout=3.0))
        frame, applied, trace = chain.finish_stop(started, timeout=5.0)
        ui_confirm_at = chain.last_stop_confirm_at
        self.assertEqual(applied['final_label'], 'Slew stopped')
        result = frame['body']['body']['result']
        self.assertTrue(result['accepted'])
        self.assertTrue(result['stopped'])
        self.assertEqual(result['state'], 'stopped')
        self.assertEqual(result['stop_id'], started['stop_id'])
        self.assertEqual(result['link_generation'], (index % 8) + 1)
        self.assertEqual(mount.stop_calls - stop_calls_before, 1)
        self.assertEqual(len(mount.stop_enter_at), mount.stop_calls)
        self.assertEqual(len(mount.stop_return_at), mount.stop_calls)
        native_enter_at = mount.stop_enter_at[-1]
        native_return_at = mount.stop_return_at[-1]
        # Fresh Slewing=False read after native Stop entry (observation).
        slewing_reads = [
            item for item in mount.native_events()[events_before:]
            if item['kind'] == 'property' and
            item['name'] == 'Slewing.read' and
            item['args'] == [False] and item['at'] >= native_enter_at
        ]
        self.assertTrue(slewing_reads)
        state_read_at = slewing_reads[0]['at']
        self.assertLessEqual(native_enter_at, native_return_at)
        self.assertLessEqual(native_return_at, state_read_at)
        self.assertLessEqual(state_read_at, ui_confirm_at)
        relay_verified_at = trace.get('relay_verified_at')
        adapter_accept_at = trace.get('adapter_accept_at')
        adapter_return_at = trace.get('adapter_return_at')
        self.assertTrue(all(value is not None for value in (
            started['touch_down_at'], started['ui_requested_at'],
            started['usb_send_at'], relay_verified_at, adapter_accept_at,
            adapter_return_at, native_enter_at, native_return_at,
            state_read_at, ui_confirm_at)))

        ordinary_reply_at = None
        ordinary_release_at = None
        native_before_release = None
        stop_reply_before_release = None
        if kind == 'slow_preemptible':
            # The ordinary request is still blocked in its isolated Gateway
            # barrier when native Stop returned and STOP reply was confirmed.
            self.assertGreaterEqual(gateway.inside('camera.get'), 1)
            self.assertEqual(gateway.reply_count('camera.get'),
                             ordinary_replies_before)
            self.assertGreater(native_enter_at, ordinary_entered_at)
            self.assertLess(native_enter_at, _now_s())
            ordinary_release_at = _now_s()
            native_before_release = native_enter_at < ordinary_release_at
            stop_reply_before_release = frame['observed_at'] < ordinary_release_at
            self.assertTrue(native_before_release)
            self.assertTrue(stop_reply_before_release)
            gateway.release('camera.get')
            ordinary_frame = transport.wait_seq(ordinary_seq, timeout=3.0)
            self.assertIsNotNone(ordinary_frame)
            ordinary_reply_at = ordinary_frame['observed_at']
            self.assertEqual(ordinary_frame['type'], usb_link.FRAME_RESP)
            self.assertEqual(ordinary_frame['body']['status'], 200)
            self.assertEqual(
                ordinary_frame['body']['body']['result']['sim_command'],
                'camera.get')
            self.assertLess(ordinary_release_at, ordinary_reply_at)

        def ms(a, b):
            return round((b - a) * 1000.0, 3)

        stages = {
            'touch_down_to_ui_feedback_ms': ms(
                started['touch_down_at'], started['ui_requested_at']),
            'ui_feedback_to_usb_send_ms': ms(
                started['ui_requested_at'], started['usb_send_at']),
            'usb_send_to_relay_verified_ms': ms(
                started['usb_send_at'], relay_verified_at),
            'relay_verified_to_adapter_accept_ms': ms(
                relay_verified_at, adapter_accept_at),
            'adapter_accept_to_native_enter_ms': ms(
                adapter_accept_at, native_enter_at),
            'native_enter_to_native_return_ms': ms(
                native_enter_at, native_return_at),
            'native_return_to_state_read_ms': ms(
                native_return_at, state_read_at),
            'state_read_to_ui_confirm_ms': ms(
                state_read_at, ui_confirm_at),
            'touch_down_to_native_enter_ms': ms(
                started['touch_down_at'], native_enter_at),
            'touch_down_to_ui_confirm_ms': ms(
                started['touch_down_at'], ui_confirm_at),
        }
        return {
            'scenario': kind,
            'sample_index': index,
            'stop_id': started['stop_id'],
            'stop_seq': seq,
            'ordinary_seq': ordinary_seq,
            'requested_label': started['requested_label'],
            'stopping_label': applied['stopping_label'],
            'final_label': applied['final_label'],
            'stop_result_state': result['state'],
            'stopped': bool(result['stopped']),
            'accepted': bool(result['accepted']),
            'mount_stop_calls_delta':
                mount.stop_calls - stop_calls_before,
            'timestamps': {
                'touch_down_at': started['touch_down_at'],
                'ui_feedback_at': started['ui_requested_at'],
                'usb_send_at': started['usb_send_at'],
                'relay_verified_at': relay_verified_at,
                'adapter_accept_at': adapter_accept_at,
                'adapter_return_at': adapter_return_at,
                'native_enter_at': native_enter_at,
                'native_return_at': native_return_at,
                'state_read_at': state_read_at,
                'ui_confirm_at': ui_confirm_at,
                'ordinary_entered_at': ordinary_entered_at,
                'ordinary_release_at': ordinary_release_at,
                'ordinary_reply_at': ordinary_reply_at,
                'stop_reply_observed_at': frame['observed_at'],
            },
            'stages_ms': stages,
            'native_before_ordinary_release': native_before_release,
            'stop_reply_before_ordinary_release': stop_reply_before_release,
            'ordinary_reply_seq_after_release': (
                ordinary_frame['seq'] if kind == 'slow_preemptible' else None),
        }

    def test_latency_stats_normal_and_slow_preemptible_samples(self):
        chain = StopChain(self)
        gateway = chain.gateway
        mount = chain.mount
        transport = chain.transport
        normal = []
        slow = []
        try:
            for index in range(self.NORMAL_SAMPLES):
                record = self._one_sample(
                    chain, gateway, mount, transport, 'normal',
                    index, seq=1000 + index)
                normal.append(record)
            gateway.hold('camera.get')
            for index in range(self.SLOW_SAMPLES):
                record = self._one_sample(
                    chain, gateway, mount, transport, 'slow_preemptible',
                    index, seq=2000 + index,
                    ordinary_seq=3000 + index,
                    ordinary_expected=index + 1)
                slow.append(record)
        finally:
            # Release any leftover permit/barrier so teardown cannot block.
            for _ in range(self.SLOW_SAMPLES + 2):
                gateway.release('camera.get')
        transport.pull_frames()
        all_frames = list(transport.frames)
        self.assertEqual(len(normal), self.NORMAL_SAMPLES)
        self.assertEqual(len(slow), self.SLOW_SAMPLES)
        self.assertTrue(all(len(item['stop_id']) == 32 for item in normal + slow))
        self.assertEqual(len({item['stop_id'] for item in normal + slow}), 200)
        self.assertEqual(mount.stop_calls, 200)
        self.assertEqual(len(mount.stop_enter_at), 200)
        self.assertEqual(len(mount.stop_return_at), 200)
        self.assertEqual(gateway.reply_count('camera.get'), 100)
        # Lost / duplicate / unconfirmed accounting per population.
        def account(records):
            lost = 0
            duplicate = 0
            unconfirmed = 0
            for item in records:
                matches = [frame for frame in all_frames
                           if frame['seq'] == item['stop_seq'] and
                           frame['type'] == usb_link.FRAME_RESP]
                if len(matches) == 0:
                    lost += 1
                elif len(matches) > 1:
                    duplicate += len(matches) - 1
                if (not item['stopped'] or not item['accepted'] or
                        item['final_label'] != 'Slew stopped'):
                    unconfirmed += 1
                if item['mount_stop_calls_delta'] != 1:
                    duplicate += max(0, item['mount_stop_calls_delta'] - 1)
            return {'lost': lost, 'duplicate': duplicate,
                    'unconfirmed': unconfirmed}

        normal_account = account(normal)
        slow_account = account(slow)
        self.assertEqual(normal_account,
                         {'lost': 0, 'duplicate': 0, 'unconfirmed': 0})
        self.assertEqual(slow_account,
                         {'lost': 0, 'duplicate': 0, 'unconfirmed': 0})
        self.assertTrue(all(item['native_before_ordinary_release'] and
                            item['stop_reply_before_ordinary_release']
                            for item in slow))
        stage_names = list(normal[0]['stages_ms'].keys())

        def summarize(records):
            stages = {}
            for name in stage_names:
                values = [item['stages_ms'][name] for item in records]
                stages[name] = {
                    'min': round(min(values), 3),
                    'p50': round(nearest_rank_percentile(values, 50), 3),
                    'p95': round(nearest_rank_percentile(values, 95), 3),
                    'max': round(max(values), 3),
                    'samples': len(values),
                }
            return {
                'samples': len(records),
                'stages_ms': stages,
                'targets': {
                    'ui_feedback_p95_le_100ms':
                        stages['touch_down_to_ui_feedback_ms']['p95'] <= 100.0,
                    'touch_to_native_enter_p95_le_500ms':
                        stages['touch_down_to_native_enter_ms']['p95'] <= 500.0,
                },
            }

        normal_summary = summarize(normal)
        slow_summary = summarize(slow)
        normal_summary.update(normal_account)
        slow_summary.update(slow_account)
        for summary in (normal_summary, slow_summary):
            self.assertGreaterEqual(summary['samples'], 100)
            self.assertTrue(summary['targets']['ui_feedback_p95_le_100ms'])
            self.assertTrue(
                summary['targets']['touch_to_native_enter_p95_le_500ms'])
        self.assertTrue(all(
            item['native_before_ordinary_release']
            for item in slow))
        self.assertTrue(all(
            item['stop_reply_before_ordinary_release'] for item in slow))

        stats = {
            'method': {
                'clock': 'single-process _now_s() (real software time)',
                'real_software_time': True,
                'virtual_time': False,
                'lcd_or_panel_touch_time': 'NOT_MEASURED',
                'percentile': 'nearest-rank (ceil(p/100*n)-1 index)',
                'normal_scenario':
                    'unblocked full chain: firmware C touch/state/request -> '
                    'signed REQ -> real relay -> isolated loopback Gateway/'
                    'adapter -> FakeDispatcher -> TimingFakeMount Stop',
                'slow_preemptible_scenario':
                    'same full chain with ordinary camera.get held at an '
                    'isolated loopback Gateway barrier; STOP must reach '
                    'FakeMount.Stop and reply before ordinary release',
                'uninterruptible_cases_excluded': [
                    's06_dispatcher_blocked.json (Dispatcher occupied until '
                    'release; reported separately)',
                    's06_dispatcher_timeout.json (timeout unconfirmed; '
                    'reported separately)',
                ],
            },
            'normal': normal_summary,
            'slow_preemptible': slow_summary,
            'sample_population': {
                'normal': len(normal),
                'slow_preemptible': len(slow),
                'total': len(normal) + len(slow),
                'all_final_stopped': True,
                'all_slow_native_before_ordinary_release': True,
                'all_slow_stop_reply_before_ordinary_release': True,
            },
            'samples': normal + slow,
        }
        write_evidence('latency_stats.json', stats)
        if EVIDENCE_DIR:
            import csv
            directory = Path(EVIDENCE_DIR)
            directory.mkdir(parents=True, exist_ok=True)
            timestamp_fields = list(normal[0]['timestamps'].keys())
            with open(directory / 'latency_samples.csv', 'w',
                      encoding='utf-8', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    ['scenario', 'sample_index', 'stop_id', 'stop_seq',
                     'ordinary_seq'] + stage_names + timestamp_fields)
                for item in normal + slow:
                    writer.writerow(
                        [item['scenario'], item['sample_index'],
                         item['stop_id'], item['stop_seq'],
                         item['ordinary_seq']] +
                        [item['stages_ms'][name] for name in stage_names] +
                        [item['timestamps'][name]
                         for name in timestamp_fields])
