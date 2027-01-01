"""USB serial link relay for the ESP32-P4 touch display.

The relay is a loopback-only companion for the Control Gateway.  It speaks a
small framed binary protocol over a USB CDC-ACM serial port and forwards an
explicit subset of the existing Gateway HTTP API (the same JSON API used by
``/control``) using the long-term token held in memory.  The device never
receives that token: after an explicit launcher confirmation it only holds a
revocable per-device secret.

Standard library only.  No listening socket is created and the Gateway keeps
its default loopback binding.
"""
import hashlib
import hmac
import http.client
import json
import math
import os
import queue
import secrets
import struct
import sys
import threading
import time
import zlib

from bridge.control_api import CONTROL_ALLOWED_COMMANDS
from bridge import finder_stop
from bridge import finder_sync
from bridge import host_diagnostics

# Frame types on the wire.
FRAME_REQ = 0x01
FRAME_RESP = 0x02
FRAME_BIN = 0x03
FRAME_EVENT = 0x04
FRAME_HELLO = 0x05
FRAME_TYPES = frozenset((FRAME_REQ, FRAME_RESP, FRAME_BIN, FRAME_EVENT, FRAME_HELLO))

FLAG_AUTH = 0x01
# Untagged RESP carrying a 401 "authentication failed" notice for a request
# whose HMAC did not match.  The board records auth_error_recent (never
# executes it); the host's own trace parsers see a tagged flag bit they
# ignore.  Kept distinct so untagged protocol replies are not mistaken for
# it in evidence traces.
FLAG_AUTH_ERROR = 0x02
HEADER = struct.Struct('<BHB')          # type, seq, flags
CRC = struct.Struct('<I')
TAG_LEN = 16
MAX_BODY = 1536 * 1024
# Relay-side HTTP timeout for camera.select (slightly above the Gateway's 45 s
# request allowance and below the firmware's request wait).
CAMERA_SELECT_RELAY_TIMEOUT = 50.0
PAIRING_TTL = 300.0
PAIRING_MAX_ATTEMPTS = 5
AUTH_FAILURE_REPAIR_THRESHOLD = 3
MAX_COBS_OVERHEAD = 16

# Commands the touch display may send through the relay.  This is a strict
# subset of CONTROL_ALLOWED_COMMANDS plus the read-only sky overlay command.
DEVICE_ALLOWED_COMMANDS = frozenset((
    'camera.get',
    'camera.list',
    'camera.select',
    'camera.set',
    'scope.status',
    'mount.status',
    'live_preview.start',
    'live_preview.status',
    'live_preview.stop',
    'live_preview.frame',
    'annotation.identify.start',
    'annotation.identify.status',
    'sky.annotation.targets',
    'sky.target.resolve',
    'solve.assist.start',
    'solve.assist.status',
    'solve.assist.cancel',
    'optics.profiles',
    'optics.angular_scale',
    'optics.profile.select',
    'optics.eyepiece.select',
    'optics.fov',
    'optics.calibration.save',
    'optics.calibration.reset',
))

# Phase 12B: camera.list and camera.select are explicitly authorized for a
# paired/authenticated ESP32 so the touch display can show SharpCap's own
# camera list and ask SharpCap to select/open a camera.  No other camera,
# mount, focuser or capture permission is added; ESP32 never auto-selects.
# Phase 11 `host.diagnostics` is intentionally NOT in this forwarded allowlist:
# UsbLinkRelay answers it locally (relay lifecycle + cached host probe) before
# the Gateway forwarder; older relays therefore reject it with 403 and new
# firmware degrades to device-side evidence only.
_DEVICE_COMMANDS_REQUIRING_CONTROL = DEVICE_ALLOWED_COMMANDS - {'sky.annotation.targets'}
if not _DEVICE_COMMANDS_REQUIRING_CONTROL <= CONTROL_ALLOWED_COMMANDS:
    raise RuntimeError('DEVICE_ALLOWED_COMMANDS must stay inside CONTROL_ALLOWED_COMMANDS')


# --- framing -----------------------------------------------------------------

def cobs_encode(data):
    """Return COBS-encoded data without the trailing 0x00 delimiter."""
    out = bytearray()
    code_index = 0
    out.append(0)
    code = 1
    for value in bytes(data):
        if value == 0:
            out[code_index] = code
            code_index = len(out)
            out.append(0)
            code = 1
        else:
            out.append(value)
            code += 1
            if code == 0xFF:
                out[code_index] = code
                code_index = len(out)
                out.append(0)
                code = 1
    out[code_index] = code
    return bytes(out)


def cobs_decode(data):
    """Decode COBS data without the delimiter; raise ValueError if malformed."""
    if not data:
        raise ValueError('empty COBS frame')
    out = bytearray()
    index = 0
    length = len(data)
    while index < length:
        code = data[index]
        if code == 0:
            raise ValueError('zero byte inside COBS frame')
        index += 1
        end = index + code - 1
        if end > length:
            raise ValueError('COBS block overruns frame')
        if 0 in data[index:end]:
            raise ValueError('zero byte inside COBS block')
        out.extend(data[index:end])
        index = end
        if code < 0xFF and index < length:
            out.append(0)
    return bytes(out)


def _tag(secret, payload):
    return hmac.new(secret, payload, hashlib.sha256).digest()[:TAG_LEN]


def encode_frame(frame_type, seq, body, secret=None, flags=0):
    """Build one wire frame (COBS payload + 0x00 delimiter)."""
    if frame_type not in FRAME_TYPES:
        raise ValueError('unknown frame type')
    body = bytes(body)
    if len(body) > MAX_BODY:
        raise ValueError('frame body too large')
    if secret is not None:
        flags |= FLAG_AUTH
    payload = HEADER.pack(frame_type, seq & 0xFFFF, flags) + body
    if secret is not None:
        payload += _tag(secret, payload)
    payload += CRC.pack(zlib.crc32(payload) & 0xFFFFFFFF)
    return cobs_encode(payload) + b'\x00'


def parse_frame(payload, secret=None):
    """Validate CRC and optional tag; return (type, seq, flags, body)."""
    if len(payload) < HEADER.size + TAG_LEN + CRC.size:
        raise ValueError('frame too short')
    payload, crc_bytes = payload[:-CRC.size], payload[-CRC.size:]
    (expected_crc,) = CRC.unpack(crc_bytes)
    if zlib.crc32(payload) & 0xFFFFFFFF != expected_crc:
        raise ValueError('CRC mismatch')
    frame_type, seq, flags = HEADER.unpack_from(payload, 0)
    if frame_type not in FRAME_TYPES:
        raise ValueError('unknown frame type')
    body = payload[HEADER.size:]
    if flags & FLAG_AUTH:
        if secret is None:
            raise ValueError('unexpected authenticated frame')
        if len(body) < TAG_LEN:
            raise ValueError('missing authentication tag')
        signed, body, tag = payload[:-TAG_LEN], body[:-TAG_LEN], body[-TAG_LEN:]
        if not hmac.compare_digest(_tag(secret, signed), tag):
            raise ValueError('authentication tag mismatch')
    return frame_type, seq, flags, body



def encode_request(seq, device_id, request, secret):
    """Device-side helper: authenticated REQ with the device id prefix."""
    identifier = device_id.encode('utf-8')
    if not 1 <= len(identifier) <= 64:
        raise ValueError('invalid device id')
    body = bytes([len(identifier)]) + identifier + json.dumps(
        request, separators=(',', ':')).encode('utf-8')
    return encode_frame(FRAME_REQ, seq, body, secret=secret)


def _request_device_id(payload):
    """Return (device_id, body_offset) from an authenticated REQ payload."""
    if len(payload) < HEADER.size + TAG_LEN + CRC.size + 1:
        return None, 0
    frame_type, _seq, flags = HEADER.unpack_from(payload, 0)
    if frame_type != FRAME_REQ or not (flags & FLAG_AUTH):
        return None, 0
    length = payload[HEADER.size]
    if not 1 <= length <= 64:
        return None, 0
    start = HEADER.size + 1
    end = start + length
    if end > len(payload) - TAG_LEN - CRC.size:
        return None, 0
    try:
        device_id = payload[start:end].decode('ascii')
    except UnicodeDecodeError:
        return None, 0
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in device_id):
        return None, 0
    return device_id, 1 + length

class FrameDecoder(object):
    """Incremental COBS frame splitter with bounded size.

    Returns decoded payloads (still containing header, tag and CRC); frames
    that are too large or fail COBS validation are dropped.
    """

    def __init__(self, max_frame=MAX_BODY + 64):
        self.max_frame = max_frame
        self._buffer = bytearray()

    def feed(self, data):
        frames = []
        for value in bytes(data):
            if value == 0:
                if self._buffer:
                    try:
                        frames.append(cobs_decode(bytes(self._buffer)))
                    except ValueError:
                        pass
                    self._buffer = bytearray()
                continue
            self._buffer.append(value)
            if len(self._buffer) > self.max_frame:
                self._buffer = bytearray()
        return frames


# --- serial transports -------------------------------------------------------

class SerialTransportError(OSError):
    pass


class PosixSerialTransport(object):
    """CDC-ACM serial port on macOS/Linux using termios (stdlib only)."""

    def __init__(self, path, baud=115200):
        import termios
        import tty
        self._termios = termios
        self._tty = tty
        self._fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(self._fd)
            attrs = termios.tcgetattr(self._fd)
            speed = getattr(termios, 'B%d' % int(baud), termios.B115200)
            attrs[4] = attrs[5] = speed
            termios.tcsetattr(self._fd, termios.TCSANOW, attrs)
        except Exception:
            os.close(self._fd)
            raise

    def read(self, timeout=0.2):
        import select
        ready, _, _ = select.select([self._fd], [], [], timeout)
        if not ready:
            return b''
        try:
            return os.read(self._fd, 65536)
        except BlockingIOError:
            return b''

    def write(self, data):
        view = memoryview(bytes(data))
        while view:
            try:
                written = os.write(self._fd, view)
                view = view[written:]
            except BlockingIOError:
                import select
                select.select([], [self._fd], [], 1.0)

    def close(self):
        try:
            os.close(self._fd)
        except OSError:
            pass


# Windows COMMTIMEOUTS (Win32 API): five DWORD (32-bit) fields.  Passing a
# 16-byte buffer (four fields) makes SetCommTimeouts read past the buffer.
COMMTIMEOUTS_FIELDS = (
    'ReadIntervalTimeout', 'ReadTotalTimeoutMultiplier',
    'ReadTotalTimeoutConstant', 'WriteTotalTimeoutMultiplier',
    'WriteTotalTimeoutConstant',
)
COMMTIMEOUTS = struct.Struct('<IIIII')
COMMTIMEOUTS_SIZE = 20
MAXDWORD = 0xFFFFFFFF
WINDOWS_READ_TIMEOUT_DEFAULT_S = 0.1
WINDOWS_WRITE_TIMEOUT_S = 5.0
WINDOWS_READ_TIMEOUT_MAX_MS = 60000
WINDOWS_WRITE_TIMEOUT_MAX_MS = 60000
WINDOWS_READ_BUFFER_BYTES = 65536


def _timeout_ms(seconds, default_s, allow_zero, maximum_ms):
    """Convert a timeout in seconds to a bounded Win32 millisecond value."""
    if seconds is None:
        seconds = default_s
    if isinstance(seconds, bool):
        raise SerialTransportError('invalid serial timeout')
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        raise SerialTransportError('invalid serial timeout')
    if not math.isfinite(value):
        raise SerialTransportError('invalid serial timeout')
    if value < 0:
        raise SerialTransportError('serial timeout must not be negative')
    if value == 0:
        if not allow_zero:
            raise SerialTransportError('serial timeout must be positive')
        return 0
    ms = int(math.ceil(value * 1000.0))
    if ms < 1:
        ms = 1
    if ms > maximum_ms:
        ms = maximum_ms
    return ms


def commtimeouts_values(read_timeout_s=None, write_timeout_s=None):
    """Return the five COMMTIMEOUTS DWORD values for bounded serial I/O.

    Read: MAXDWORD interval + zero multiplier + constant returns as soon as
    bytes are available or the total read timeout expires; constant 0 means
    an immediate return of already-buffered bytes (non-blocking poll).
    Write: bounded by WriteTotalTimeoutConstant so a stalled peer cannot
    block WriteFile indefinitely.
    """
    read_ms = _timeout_ms(read_timeout_s, WINDOWS_READ_TIMEOUT_DEFAULT_S,
                          True, WINDOWS_READ_TIMEOUT_MAX_MS)
    write_ms = _timeout_ms(write_timeout_s, WINDOWS_WRITE_TIMEOUT_S,
                           False, WINDOWS_WRITE_TIMEOUT_MAX_MS)
    return {
        'ReadIntervalTimeout': MAXDWORD,
        'ReadTotalTimeoutMultiplier': 0,
        'ReadTotalTimeoutConstant': read_ms,
        'WriteTotalTimeoutMultiplier': 0,
        'WriteTotalTimeoutConstant': write_ms,
    }


def pack_commtimeouts(read_timeout_s=None, write_timeout_s=None):
    """Pack the explicit five-DWORD COMMTIMEOUTS (validated 20 bytes)."""
    values = commtimeouts_values(read_timeout_s, write_timeout_s)
    return pack_commtimeouts_values(
        values['ReadTotalTimeoutConstant'],
        values['WriteTotalTimeoutConstant'])


def pack_commtimeouts_values(read_ms, write_ms):
    """Pack validated millisecond read/write constants into 20 bytes."""
    read_ms = int(read_ms)
    write_ms = int(write_ms)
    if not (0 <= read_ms <= WINDOWS_READ_TIMEOUT_MAX_MS):
        raise SerialTransportError('invalid serial read timeout')
    if not (1 <= write_ms <= WINDOWS_WRITE_TIMEOUT_MAX_MS):
        raise SerialTransportError('invalid serial write timeout')
    data = COMMTIMEOUTS.pack(
        MAXDWORD, 0, read_ms, 0, write_ms)
    if len(data) != COMMTIMEOUTS_SIZE or COMMTIMEOUTS_SIZE != 20:
        raise SerialTransportError('invalid COMMTIMEOUTS structure size')
    return data


def unpack_commtimeouts(data):
    """Decode a 20-byte COMMTIMEOUTS buffer into a named dictionary."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != COMMTIMEOUTS_SIZE:
        raise ValueError('COMMTIMEOUTS buffer must be exactly 20 bytes')
    values = COMMTIMEOUTS.unpack(bytes(data))
    return dict(zip(COMMTIMEOUTS_FIELDS, values))


class WindowsSerialTransport(object):
    """Windows COM port via ctypes (stdlib only).

    ``read(timeout)`` applies ``timeout`` through SetCommTimeouts (bounded to
    0..60 s; 0 returns immediately with any already available bytes and never
    waits for a future byte).  Writes are bounded by WINDOWS_WRITE_TIMEOUT_S
    so a peer that stops reading cannot block WriteFile indefinitely.
    """

    def __init__(self, path, baud=115200):
        import ctypes
        from ctypes import wintypes
        self._ctypes = ctypes
        self._kernel32 = kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self._wintypes = wintypes
        # Explicit 64-bit safe prototypes: without restype/argtypes ctypes
        # truncated HANDLE results to 32-bit ints, so INVALID_HANDLE_VALUE
        # slipped past the old c_void_p comparison and a failed CreateFileW
        # (port busy/access denied) was misreported as "GetCommState failed".
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel32.GetCommState.restype = wintypes.BOOL
        kernel32.GetCommState.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        kernel32.SetCommState.restype = wintypes.BOOL
        kernel32.SetCommState.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        kernel32.SetCommTimeouts.restype = wintypes.BOOL
        kernel32.SetCommTimeouts.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.LPVOID]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.LPVOID]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        # Optional overlapped cancellation: abort an in-flight ReadFile before CloseHandle so close cannot wait forever on a hung CDC read.
        kernel32.CancelIoEx.restype = wintypes.BOOL
        kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        device = path if path.startswith('\\\\.\\') else '\\\\.\\' + path
        handle = kernel32.CreateFileW(
            device, 0x80000000 | 0x40000000, 0, None, 3, 0, None)
        if not handle or handle == wintypes.HANDLE(-1).value:
            error = ctypes.get_last_error()
            raise SerialTransportError('cannot open %s (error %d)' % (path, error))
        self._handle = handle
        # Separate read/write locks let the priority STOP path keep reading
        # inbound frames while the relay writer sends a (possibly large) BIN
        # frame, and keep writing a small STOP reply while a read is pending.
        # Close marks the port generation stale, waits for active I/O leases
        # to drain, then closes the handle; stale results never surface.
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._state_cond = threading.Condition(threading.Lock())
        self._generation = 1
        self._active_reads = 0
        self._active_writes = 0
        self._read_timeout_ms = None
        try:
            dcb = ctypes.create_string_buffer(28)
            if not kernel32.GetCommState(handle, dcb):
                error = ctypes.get_last_error()
                raise SerialTransportError('GetCommState failed (%d)' % error)
            # Win32 DCB (28 bytes): DCBlength@0, BaudRate@4, flags@8, wReserved@12,
            # XonLim@14, XoffLim@16, ByteSize@18, Parity@19, StopBits@20.
            # flags: fBinary=bit0, fDtrControl=bits4-5 (1=enable),
            # fRtsControl=bits12-13 (1=enable); no parity/handshake/abort.
            struct.pack_into('<II', dcb, 0, 28, int(baud))
            struct.pack_into('<I', dcb, 8, 0x00001011)
            dcb[18] = 8
            dcb[19] = 0
            dcb[20] = 0
            if not kernel32.SetCommState(handle, dcb):
                error = ctypes.get_last_error()
                raise SerialTransportError('SetCommState failed (%d)' % error)
            self._set_timeouts_ms(
                _timeout_ms(WINDOWS_READ_TIMEOUT_DEFAULT_S,
                            WINDOWS_READ_TIMEOUT_DEFAULT_S,
                            True, WINDOWS_READ_TIMEOUT_MAX_MS))
        except Exception:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
            with self._state_cond:
                self._handle = None
                self._generation += 1
            raise

    def _set_timeouts_ms(self, read_ms, handle=None):
        if handle is None:
            handle = self._handle
        if handle is None:
            raise SerialTransportError('serial port is closed')
        write_ms = _timeout_ms(WINDOWS_WRITE_TIMEOUT_S,
                               WINDOWS_WRITE_TIMEOUT_S, False,
                               WINDOWS_WRITE_TIMEOUT_MAX_MS)
        raw = pack_commtimeouts_values(read_ms, write_ms)
        if len(raw) != COMMTIMEOUTS_SIZE:
            raise SerialTransportError('invalid COMMTIMEOUTS structure size')
        buffer = self._ctypes.create_string_buffer(raw, COMMTIMEOUTS_SIZE)
        if len(buffer) != COMMTIMEOUTS_SIZE:
            raise SerialTransportError('COMMTIMEOUTS buffer size mismatch')
        if not self._kernel32.SetCommTimeouts(handle, buffer):
            error = self._ctypes.get_last_error()
            raise SerialTransportError('SetCommTimeouts failed (%d)' % error)
        self._read_timeout_ms = read_ms

    def _begin_operation(self, kind):
        with self._state_cond:
            if self._handle is None:
                raise SerialTransportError('serial port is closed')
            if kind == 'read':
                self._active_reads += 1
            else:
                self._active_writes += 1
            return self._handle, self._generation

    def _end_operation(self, kind):
        with self._state_cond:
            if kind == 'read':
                self._active_reads -= 1
            else:
                self._active_writes -= 1
            self._state_cond.notify_all()

    def _assert_generation(self, generation):
        with self._state_cond:
            if self._handle is None or self._generation != generation:
                raise SerialTransportError('serial port is closed')

    def read(self, timeout=0.2):
        ctypes = self._ctypes
        with self._read_lock:
            handle, generation = self._begin_operation('read')
            try:
                read_ms = _timeout_ms(timeout, timeout, True,
                                      WINDOWS_READ_TIMEOUT_MAX_MS)
                if read_ms != self._read_timeout_ms:
                    self._set_timeouts_ms(read_ms, handle=handle)
                buf = ctypes.create_string_buffer(WINDOWS_READ_BUFFER_BYTES)
                read = self._wintypes.DWORD(0)
                ok = self._kernel32.ReadFile(handle, buf,
                                             WINDOWS_READ_BUFFER_BYTES,
                                             ctypes.byref(read), None)
                error = 0 if ok else ctypes.get_last_error()
            finally:
                self._end_operation('read')
            self._assert_generation(generation)
        if not ok:
            # ERROR_SEM_TIMEOUT / ERROR_IO_PENDING mean "no data yet"; any
            # other failure (device reset, unplugged, stale handle) must
            # surface so the relay can reopen the port.
            if error in (121, 997):
                return b''
            # ERROR_OPERATION_ABORTED: a close (or overlapped cancel) aborted
            # the pending read; surface as closed so the relay reopens/reports
            # the disconnect instead of treating it as "no data".
            if error == 995:
                raise SerialTransportError('serial port is closed')
            raise SerialTransportError('serial read failed (%d)' % error)
        if not read.value:
            return b''
        return buf.raw[:read.value]

    def write(self, data):
        ctypes = self._ctypes
        data = bytes(data)
        if not data:
            return
        written = self._wintypes.DWORD(0)
        with self._write_lock:
            handle, generation = self._begin_operation('write')
            try:
                ok = self._kernel32.WriteFile(handle, data, len(data),
                                              ctypes.byref(written), None)
                error = 0 if ok else ctypes.get_last_error()
            finally:
                self._end_operation('write')
            self._assert_generation(generation)
        if not ok:
            raise SerialTransportError('serial write failed (error %d)' % error)
        if written.value != len(data):
            raise SerialTransportError(
                'serial write failed (short write %d/%d)' %
                (written.value, len(data)))

    def close(self):
        with self._state_cond:
            handle = self._handle
            if handle is None:
                return
            # Invalidate the port generation first so an in-flight read/write
            # that finishes after close cannot return stale data as success.
            self._handle = None
            self._generation += 1
        # Cancel any pending ReadFile/WriteFile first: on a hung or stuck
        # USB-CDC handle, waiting for an I/O lease before CloseHandle would
        # keep COMx claimed indefinitely (Windows returns ERROR_ACCESS_DENIED
        # to every other opener until the handle is released).
        if self._active_reads or self._active_writes:
            try:
                self._kernel32.CancelIoEx(handle, None)
            except Exception:
                pass
        with self._state_cond:
            while self._active_reads or self._active_writes:
                self._state_cond.wait()
        try:
            self._kernel32.CloseHandle(handle)
        except Exception:
            pass


def open_serial(path, baud=115200):
    if os.name == 'nt':
        return WindowsSerialTransport(path, baud)
    return PosixSerialTransport(path, baud)


# --- device store and pairing ------------------------------------------------

class DeviceStore(object):
    """Persistent paired-device records (device id, label, secret)."""

    def __init__(self, path):
        self.path = path
        # Last persistence error (None on success).  Callers can distinguish
        # an in-memory session change from a durable store change without
        # reading any secret back.
        self.last_error = None

    def _load(self):
        try:
            with open(self.path, 'r', encoding='utf-8') as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            return {}
        devices = data.get('devices') if isinstance(data, dict) else None
        if not isinstance(devices, dict):
            return {}
        clean = {}
        for device_id, record in devices.items():
            try:
                secret = bytes.fromhex(record['secret']) if (
                    isinstance(record, dict) and isinstance(record.get('secret'), str)) else b''
            except ValueError:
                continue
            if isinstance(device_id, str) and isinstance(record, dict) and len(secret) == 32:
                clean[device_id] = {
                    'label': str(record.get('label') or device_id),
                    'secret': secret,
                    'paired_at': float(record.get('paired_at') or 0),
                }
        return clean

    def _save(self, devices):
        directory = os.path.dirname(self.path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        existing = None
        try:
            with open(self.path, 'r', encoding='utf-8') as stream:
                existing = json.load(stream)
        except (OSError, ValueError):
            existing = None
        if isinstance(existing, dict) and existing.get('version') not in (None, 1):
            # Refuse to write an older process's store format over a newer one.
            raise ValueError('unsupported usb device store version')
        document = {'version': 1, 'devices': {
            device_id: {'label': record['label'],
                        'secret': record['secret'].hex(),
                        'paired_at': record['paired_at']}
            for device_id, record in devices.items()}}
        temporary = self.path + '.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(document, stream, indent=1, sort_keys=True)
        except Exception:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise
        try:
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def list(self):
        return {key: {'label': value['label'], 'paired_at': value['paired_at']}
                for key, value in self._load().items()}

    def snapshot_durability(self):
        """Return a secret-free summary of durable store state for status."""
        try:
            with open(self.path, 'r', encoding='utf-8') as stream:
                data = json.load(stream)
            version = data.get('version') if isinstance(data, dict) else None
            devices = data.get('devices') if isinstance(data, dict) else None
            return {'path_present': True, 'version': version,
                    'device_count': len(devices) if isinstance(devices, dict) else 0,
                    'last_error': self.last_error}
        except (OSError, ValueError):
            return {'path_present': os.path.exists(self.path), 'version': None,
                    'device_count': 0, 'last_error': self.last_error}

    def get(self, device_id):
        return self._load().get(device_id)

    def add(self, device_id, label, secret):
        devices = self._load()
        devices[device_id] = {'label': label or device_id, 'secret': bytes(secret),
                              'paired_at': time.time()}
        try:
            self._save(devices)
        except Exception as error:
            self.last_error = str(error)
            raise
        self.last_error = None

    def remove(self, device_id):
        devices = self._load()
        if device_id in devices:
            del devices[device_id]
            try:
                self._save(devices)
            except Exception as error:
                self.last_error = str(error)
                raise
            self.last_error = None
            return True
        return False


class PendingPairings(object):
    """Short-lived pairing codes shown on the device and confirmed in TouchUI."""

    def __init__(self, ttl=PAIRING_TTL, clock=time.time):
        self.ttl = ttl
        self.clock = clock
        self._lock = threading.Lock()
        self._pending = {}

    def _prune(self):
        now = self.clock()
        for device_id in [key for key, code in self._pending.items()
                          if code['expires'] <= now]:
            del self._pending[device_id]

    def request(self, device_id):
        with self._lock:
            self._prune()
            existing = self._pending.get(device_id)
            if existing is not None:
                return dict(existing)
            used = {code['code'] for code in self._pending.values()}
            while True:
                code = '%06d' % secrets.randbelow(1000000)
                if code not in used:
                    break
            entry = {'device_id': device_id, 'code': code,
                     'expires': self.clock() + self.ttl, 'attempts': 0}
            self._pending[device_id] = entry
            return dict(entry)

    def list(self):
        with self._lock:
            self._prune()
            return [{'device_id': entry['device_id'], 'code': entry['code'],
                     'expires': entry['expires']} for entry in self._pending.values()]

    def confirm(self, device_id):
        with self._lock:
            self._prune()
            if device_id not in self._pending:
                return None
            del self._pending[device_id]
            return secrets.token_bytes(32)

    def code(self, device_id):
        with self._lock:
            self._prune()
            entry = self._pending.get(device_id)
            return None if entry is None else entry['code']

    def restore(self, device_id, code):
        with self._lock:
            if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
                return False
            if device_id in self._pending:
                return True
            self._pending[device_id] = {
                'device_id': device_id, 'code': code,
                'expires': self.clock() + self.ttl, 'attempts': 0}
            return True

    def cancel(self, device_id):
        with self._lock:
            return self._pending.pop(device_id, None) is not None

    def note_mismatch(self, device_id):
        with self._lock:
            entry = self._pending.get(device_id)
            if entry is None:
                return
            entry['attempts'] += 1
            if entry['attempts'] >= PAIRING_MAX_ATTEMPTS:
                del self._pending[device_id]


# --- gateway forwarding ------------------------------------------------------

class GatewayForwarder(object):
    """Forward allowlisted requests to the loopback Control Gateway."""

    def __init__(self, token, host='127.0.0.1', port=8080, timeout=20.0):
        self.token = token
        self.host = host
        self.port = port
        self.timeout = timeout

    def check_request(self, method, path, body=None):
        """Return an error string, or None when the request may be forwarded."""
        if not isinstance(method, str) or not isinstance(path, str):
            return 'invalid request'
        base = path.split('?', 1)[0]
        if method == 'GET' and base == '/health':
            return None
        if method == 'GET' and base == '/api/live/frame':
            return None
        if method == 'POST' and base == '/api/command':
            try:
                document = json.loads(body.decode('utf-8')) if body else None
            except (ValueError, UnicodeDecodeError):
                return 'invalid JSON body'
            if not isinstance(document, dict):
                return 'invalid command body'
            command = document.get('command')
            if command not in DEVICE_ALLOWED_COMMANDS:
                return 'command not allowed: %s' % command
            return None
        return 'path not allowed'

    def _forward_timeout(self, command):
        if command == 'camera.select':
            # SharpCap camera selection loads/reinitializes drivers and the
            # Gateway itself allows 45 s for it.  The relay must not cut the
            # request off at the default 20 s HTTP timeout.
            return max(self.timeout, CAMERA_SELECT_RELAY_TIMEOUT)
        return self.timeout

    def forward(self, method, path, body=None, headers=None):
        """Return (status, headers dict, body bytes)."""
        error = self.check_request(method, path, body)
        if error is not None:
            return 403, {'Content-Type': 'application/json'}, json.dumps(
                {'error': error}, separators=(',', ':')).encode('utf-8')
        command = None
        timeout = self.timeout
        try:
            if method == 'POST' and path.split('?', 1)[0] == '/api/command':
                document = json.loads(body.decode('utf-8')) if body else {}
                if isinstance(document, dict):
                    command = document.get('command')
        except (ValueError, UnicodeDecodeError):
            document = None
        timeout = self._forward_timeout(command)
        connection = http.client.HTTPConnection(self.host, self.port,
                                                timeout=timeout)
        try:
            outgoing = {}
            if method == 'POST' and path.split('?', 1)[0] == '/api/command':
                # The Gateway's /api/command authenticates inside the JSON body
                # (request['token']), not via an Authorization header.
                if not isinstance(document, dict):
                    document = {}
                if 'token' not in document:
                    document['token'] = self.token
                    body = json.dumps(document, separators=(',', ':')).encode('utf-8')
                outgoing['Content-Type'] = 'application/json'
            else:
                outgoing['Authorization'] = 'Bearer ' + self.token
            session = (headers or {}).get('X-Preview-Session')
            if session:
                outgoing['X-Preview-Session'] = str(session)
            connection.request(method, path, body=body, headers=outgoing)
            response = connection.getresponse()
            data = response.read(MAX_BODY + 1)
            if len(data) > MAX_BODY:
                return 502, {'Content-Type': 'application/json'}, json.dumps(
                    {'error': 'gateway response too large'}).encode('utf-8')
            forwarded = {key: value for key, value in response.getheaders()
                         if key.lower().startswith('x-') or key.lower() == 'content-type'}
            return response.status, forwarded, data
        except (OSError, http.client.HTTPException) as error:
            return 502, {'Content-Type': 'application/json',
                         'X-Relay-Error': 'gateway_unavailable'}, json.dumps(
                {'error': 'gateway unavailable', 'detail': str(error)},
                separators=(',', ':')).encode('utf-8')
        finally:
            connection.close()


# --- relay engine ------------------------------------------------------------

RELAY_TIMING_LIMIT = 32
PRIORITY_ORDINARY_QUEUE_MAX = 4
PRIORITY_STOP_QUEUE_MAX = 2
PRIORITY_SYNC_QUEUE_MAX = 4
PRIORITY_OUTBOX_MAX = 32
PRIORITY_OUTBOX_PRIORITY_MAX = 8


class UsbLinkRelay(object):
    """Protocol state machine bridging one serial transport to the gateway."""

    def __init__(self, transport, forwarder, store, pending=None,
                 events=None, clock=time.time, log=None, reopen=None,
                 probe_timeout=None, host_provider=None,
                 finder_stop_channel=None):
        if (finder_stop_channel is not None and
                not isinstance(finder_stop_channel,
                               finder_stop.FinderStopSimulationChannel)):
            raise TypeError('finder_stop_channel is simulation-only')
        self.transport = transport
        self._reopen = reopen
        self.forwarder = forwarder
        self._finder_stop_channel = finder_stop_channel
        self._priority_mode = finder_stop_channel is not None
        # Non-secret per-relay-instance binding echoed in HELLO replies; the
        # simulation STOP channel requires the same value.  Generated once so
        # a USB reconnect on the same relay keeps the device's learned value.
        # In explicit priority/simulation mode the channel carries the
        # pre-agreed session shared with the simulation adapter binding.
        if self._priority_mode:
            self._session_id = finder_stop.validate_session_id(
                getattr(finder_stop_channel, 'session_id', ''))
        else:
            self._session_id = secrets.token_hex(16)
        self._write_event = threading.Event()
        self._ordinary_queue = None
        self._stop_queue = None
        self._sync_queue = None
        self._workers = []
        self._writer_thread = None
        self.store = store
        self._host_provider = host_provider
        self.pending = pending or PendingPairings(clock=clock)
        self.events = events
        self.clock = clock
        self.log = log or (lambda *args, **kwargs: None)
        self.probe_timeout = probe_timeout
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._outbox = []
        self._outbox_meta = []
        # Priority-mode STOP replies use a small reserved queue drained before
        # ordinary frames by the same single sequential writer thread.
        self._priority_outbox = []
        self._priority_outbox_meta = []
        self._timing_lock = threading.Lock()
        self._timing_records = {}
        self._timing_order = []
        self._stop = threading.Event()
        self._seq = 0
        self._thread = None
        if self._priority_mode:
            self._ordinary_queue = queue.Queue(maxsize=PRIORITY_ORDINARY_QUEUE_MAX)
            self._stop_queue = queue.Queue(maxsize=PRIORITY_STOP_QUEUE_MAX)
            if getattr(finder_stop_channel, 'supports_sync', False):
                self._sync_queue = queue.Queue(maxsize=PRIORITY_SYNC_QUEUE_MAX)
        # Phase 05: last full JPEG binary frame sent over this link; identical
        # consecutive frames are sent as meta-only so duplicate frames do not
        # consume USB transfer time.  Cleared on reconnect.
        self._last_bin_digest = None
        # Lifecycle/authentication state for the launcher runtime (Phase 10).
        # This is intentionally coarse: it distinguishes an open candidate
        # port, a protocol-compatible TouchUI device, a paired device and an
        # actually authenticated request; it is never used for authorization.
        self._transport_open = True
        self._protocol_seen = False
        self._paired_seen = False
        self._authenticated = False
        self._device_id = None
        self._probe_failed = False
        # Count consecutive authenticated requests from a known device whose
        # HMAC does not match the stored pairing secret.  A device that was
        # re-flashed / re-paired elsewhere keeps the same device_id but a new
        # secret; after the threshold the relay drops its stale record and
        # answers with paired:false + one-time code so the operator can
        # re-confirm pairing (never auto-pair).
        self._auth_failure_count = 0
        self._auth_failure_device = None
        self._auth_failure_epoch = None
        self._probe_deadline = (self.clock() + float(probe_timeout)
                                if probe_timeout is not None else None)
        # Phase 11 host diagnostics: transport epoch changes whenever this
        # relay opens a fresh USB transport, so the device can discard stale
        # host state from an earlier link session.
        self._transport_epoch = secrets.randbelow(0x7FFE) + 1
        # Phase 15R2: capability negotiation state.  HELLO keeps its
        # discovery/pairing meaning and never grants write capability.  The
        # explicit simulation channel (only when one was injected) declares
        # its capability in the signed host.diagnostics reply, bound to this
        # connection's transport epoch and request key.  Any disconnect,
        # revoke, auth failure, relay restart or transport epoch change
        # clears it immediately so a new declaration is needed.
        self._finder_sim_bound = None
        self._diag_lock = threading.Lock()
        self._diag = self._blank_diag_tracker()

    @staticmethod
    def _blank_diag_tracker():
        return {
            'camera_status': 'unknown',
            'camera_name': None,
            'adapter_build': None,
            'preview_status': 'unknown',
            'last_frame_ms': None,
            'last_error_category': None,
            'finder_sim': None,
        }

    # -- Phase 15R2 capability binding --------------------------------------

    def _clear_finder_sim_capability(self, reason=None):
        with self._diag_lock:
            self._finder_sim_bound = None
            self._diag['finder_sim'] = None
            self._diag['finder_sim_echo'] = None
        if reason:
            self.log('usb_link_finder_sim_capability_cleared', reason=reason)

    def _finder_sim_capability(self):
        """Capability currently bound for this connection (or None)."""
        if self._finder_stop_channel is None:
            return None
        with self._diag_lock:
            return (dict(self._finder_sim_bound)
                    if isinstance(self._finder_sim_bound, dict) else None)

    def _finder_sim_request_key(self, generation):
        """Per-connection binding key the signed capability must carry.

        It is the key the authenticated device declared in its challenge and
        the relay echoed, signed, in the capability; it is valid only while
        the bound capability belongs to this exact transport generation."""
        channel = self._finder_stop_channel
        if channel is None or generation is None:
            return None
        bound = self._finder_sim_capability()
        if bound is None or bound.get('link_generation') != generation:
            return None
        return bound.get('request_key')

    def _finder_sim_accept_challenge(self, params, record, device_id,
                                     generation):
        """Answer an explicit simulation channel's binding challenge.

        Returns the {echo, finder_sim} dict to include in the signed reply,
        or None.  Only a relay that was explicitly started with a
        FinderStopSimulationChannel can answer; the MAC is keyed with the
        device's pairing secret that authenticated this very request, so
        only the paired device can verify it, and the echo binds the reply
        to this request seq / transport epoch.  A binding is recorded only
        for the current, authenticated connection.
        """
        channel = self._finder_stop_channel
        if channel is None or not isinstance(params, dict):
            return None
        challenge = channel.parse_finder_sim_challenge(params)
        if challenge is None:
            self._clear_finder_sim_capability('challenge_invalid')
            return None
        with self._state_lock:
            if (not self._transport_open or generation != self._transport_epoch
                    or not self._authenticated or self._device_id != device_id):
                return None
        if record is None or record.get('secret') is None:
            return None
        answer = channel.finder_sim_announcement(
            device_id, challenge, record.get('secret'))
        if answer is None:
            self._clear_finder_sim_capability('binding_mismatch')
            return None
        bound = dict(answer['finder_sim'])
        bound['link_generation'] = generation
        with self._diag_lock:
            self._finder_sim_bound = bound
            self._diag['finder_sim'] = dict(answer['finder_sim'])
            self._diag['finder_sim_echo'] = dict(answer['echo'])
        return answer

    # -- Phase 14R3 (R08) secret-free per-request timing ---------------------

    def _now_us(self):
        # 15R4B-7: Windows time.monotonic_ns() is the 15.625 ms ticket clock;
        # the relay per-request timing is a microsecond duration record, so
        # use the high-resolution monotonic counter there (POSIX unchanged).
        # The caller-supplied received_us stamps come from the same source.
        if sys.platform == 'win32':
            return time.perf_counter_ns() // 1000
        return time.monotonic_ns() // 1000

    def _timing_begin(self, seq, received_us=None):
        now = self._now_us()
        if received_us is None or received_us > now:
            received_us = now
        record = {
            'seq': int(seq) & 0xFFFF,
            'kind': 'other',
            'relay_queue_us': max(0, now - received_us),
            'gateway_us': 0,
            'pack_us': 0,
            'outbox_wait_us': 0,
            'serial_write_us': 0,
            'frame_bytes': 0,
            'send_error': None,
            'status': 0,
        }
        with self._timing_lock:
            key = record['seq']
            if key not in self._timing_records:
                self._timing_order.append(key)
            self._timing_records[key] = record
            while len(self._timing_order) > RELAY_TIMING_LIMIT:
                old = self._timing_order.pop(0)
                self._timing_records.pop(old, None)
        return record

    def _timing_set(self, seq, **fields):
        key = int(seq) & 0xFFFF
        with self._timing_lock:
            record = self._timing_records.get(key)
            if record is None:
                return
            for name, value in fields.items():
                record[name] = value

    def _timing_add(self, seq, **fields):
        key = int(seq) & 0xFFFF
        with self._timing_lock:
            record = self._timing_records.get(key)
            if record is None:
                return
            for name, value in fields.items():
                current = record.get(name, 0)
                if not isinstance(current, int):
                    current = 0
                record[name] = max(0, current + int(value))

    def timing_snapshot(self, limit=8):
        """Return recent per-request timing records (secret-free, bounded).

        Durations are PC-side monotonic microseconds for the relay queue,
        Gateway forward, response packing, outbox wait and serial write.
        Overlapping intervals are kept separate and never summed here.
        """
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 8
        if count < 1:
            count = 1
        if count > RELAY_TIMING_LIMIT:
            count = RELAY_TIMING_LIMIT
        with self._timing_lock:
            keys = self._timing_order[-count:]
            return [dict(self._timing_records[key]) for key in keys
                    if key in self._timing_records]

    # -- launcher API ---------------------------------------------------------

    def start(self, name='usb-link'):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        with self._state_lock:
            self._transport_open = True
            self._probe_failed = False
            self._probe_deadline = (self.clock() + float(self.probe_timeout)
                                    if self.probe_timeout is not None else None)
        if self._priority_mode:
            if self._ordinary_queue is None:
                self._ordinary_queue = queue.Queue(maxsize=4)
                self._stop_queue = queue.Queue(maxsize=2)
            if (getattr(self, '_sync_queue', None) is None and
                    getattr(self._finder_stop_channel, 'supports_sync', False)):
                self._sync_queue = queue.Queue(maxsize=PRIORITY_SYNC_QUEUE_MAX)
            self._writer_thread = threading.Thread(
                target=self._writer_loop, name=name + '-writer', daemon=True)
            ordinary = threading.Thread(
                target=self._ordinary_worker, args=(self._ordinary_queue,),
                name=name + '-ordinary', daemon=True)
            stop = threading.Thread(
                target=self._stop_worker, args=(self._stop_queue,),
                name=name + '-stop', daemon=True)
            workers = [ordinary, stop]
            sync = None
            if getattr(self, '_sync_queue', None) is not None:
                sync = threading.Thread(
                    target=self._sync_worker, args=(self._sync_queue,),
                    name=name + '-sync', daemon=True)
                workers.append(sync)
            self._workers = workers
            self._writer_thread.start()
            ordinary.start()
            stop.start()
            if sync is not None:
                sync.start()
        self._thread = threading.Thread(target=self._read_loop, name=name, daemon=True)
        self._thread.start()

    def snapshot(self):
        """Return a coarse, secret-free lifecycle snapshot for the launcher."""
        with self._state_lock:
            snap = {
                'alive': bool(self._thread is not None and self._thread.is_alive()),
                'transport_open': self._transport_open,
                'protocol_seen': self._protocol_seen,
                'paired_seen': self._paired_seen,
                'authenticated': self._authenticated,
                'device_id': self._device_id,
                'probe_failed': self._probe_failed,
            }
        snap['store_last_error'] = getattr(self.store, 'last_error', None)
        return snap

    def stop(self):
        self._clear_finder_sim_capability('relay_stopped')
        self._stop.set()
        self._write_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._priority_mode:
            for work_queue in (self._ordinary_queue, self._stop_queue,
                               getattr(self, '_sync_queue', None)):
                if work_queue is not None:
                    try:
                        work_queue.put_nowait(None)
                    except queue.Full:
                        pass
            for worker in self._workers:
                if worker is not None and worker is not threading.current_thread():
                    worker.join(timeout=0.5)
            if (self._writer_thread is not None and
                    self._writer_thread is not threading.current_thread()):
                self._writer_thread.join(timeout=0.5)
        with self._state_lock:
            transport = self.transport
            self._transport_open = False
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
            self._device_id = None
            self._transport_epoch = ((self._transport_epoch + 1) & 0x7FFFFFFF) or 1
        self._close_transport(transport)

    def pending_devices(self):
        return self.pending.list()

    def paired_devices(self):
        return self.store.list()

    def confirm_pairing(self, device_id, label=''):
        original_code = self.pending.code(device_id)
        secret = self.pending.confirm(device_id)
        if secret is None:
            return False
        try:
            self.store.add(device_id, label or device_id, secret)
        except Exception as error:
            # A pairing is only usable when its record was persisted; never
            # send a secret the host would lose on restart.  The same pending
            # entry is restored with the already-issued code (no new code).
            self.pending.restore(device_id, original_code)
            self.log('usb_link_pair_persist_failed',
                     device=device_id, error=type(error).__name__)
            return False
        with self._state_lock:
            if self._device_id == device_id:
                self._paired_seen = True
        self._send_event({'event': 'paired', 'secret': secret.hex()})
        self.log('usb_link_paired', device=device_id)
        return True

    def revoke_device(self, device_id):
        try:
            removed = self.store.remove(device_id)
        except Exception as error:
            # The in-memory store may already have removed the record before
            # the durable write failed: drop authorization for this session
            # as well so a revoke never leaves an authorized device behind.
            self.pending.cancel(device_id)
            with self._state_lock:
                if self._device_id == device_id:
                    self._paired_seen = False
                    self._authenticated = False
            self._clear_finder_sim_capability('revoked')
            self.log('usb_link_revoke_persist_failed',
                     device=device_id, error=type(error).__name__)
            return True
        if removed:
            self.pending.cancel(device_id)
            with self._state_lock:
                if self._device_id == device_id:
                    self._paired_seen = False
                    self._authenticated = False
            self._clear_finder_sim_capability('revoked')
            self._send_event({'event': 'revoked'})
            self.log('usb_link_revoked', device=device_id)
        return removed

    def _mark_disconnected(self):
        # A read/write failure invalidates the current transport for every
        # thread: stop queued frames from writing to it and clear the open
        # flag before trying to close it.  Keeps the previous transport close
        # path from writing through a handle that is already being reopened.
        with self._state_lock:
            self._transport_open = False
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
            self._device_id = None
            self._auth_failure_count = 0
            self._auth_failure_device = None
            self._auth_failure_epoch = None
            self._transport_epoch = ((self._transport_epoch + 1) & 0x7FFFFFFF) or 1
        with self._diag_lock:
            self._diag = self._blank_diag_tracker()
            if self._finder_sim_bound is not None:
                self.log('usb_link_finder_sim_capability_cleared',
                         reason='transport_lost')
            self._finder_sim_bound = None

    def _close_transport(self, transport):
        try:
            transport.close()
        except Exception:
            pass

    def _mark_connected(self, transport):
        with self._state_lock:
            self.transport = transport
            self._transport_open = True
            self._protocol_seen = False
            self._paired_seen = False
            self._authenticated = False
            self._device_id = None
            self._auth_failure_count = 0
            self._auth_failure_device = None
            self._auth_failure_epoch = None
            self._probe_failed = False
            self._probe_deadline = (self.clock() + float(self.probe_timeout)
                                    if self.probe_timeout is not None else None)
            self._transport_epoch = ((self._transport_epoch + 1) & 0x7FFFFFFF) or 1
        with self._diag_lock:
            self._diag = self._blank_diag_tracker()
            if self._finder_sim_bound is not None:
                self.log('usb_link_finder_sim_capability_cleared',
                         reason='transport_changed')
            self._finder_sim_bound = None

    # -- wire handling --------------------------------------------------------

    def _is_generation_current(self, generation):
        with self._state_lock:
            return (self._transport_open and
                    generation == self._transport_epoch)

    def _send_frame(self, frame_type, seq, body, secret=None, generation=None,
                    priority=False, auth_error=False):
        pack_start = self._now_us()
        if self._priority_mode and generation is None:
            with self._state_lock:
                generation = self._transport_epoch
        try:
            flags = FLAG_AUTH_ERROR if auth_error else 0
            wire = encode_frame(frame_type, seq, body, secret=secret,
                                flags=flags)
        except (TypeError, ValueError) as error:
            # Never let a single un-encodable response take down the link
            # loop; log the classified failure without exposing body data.
            self.log('usb_link_frame_encode_error',
                     error=type(error).__name__, seq=int(seq))
            self._timing_set(seq, send_error='encode')
            return False
        pack_us = max(0, self._now_us() - pack_start)
        queued_us = self._now_us()
        if self._priority_mode and generation is None:
            with self._state_lock:
                generation = self._transport_epoch
        meta = {'seq': seq, 'frame_type': frame_type,
                'pack_us': pack_us, 'queued_us': queued_us,
                'auth_error': bool(auth_error)}
        if self._priority_mode:
            meta['generation'] = generation
            meta['priority'] = bool(priority)
        with self._lock:
            if self._priority_mode:
                if meta['priority']:
                    if len(self._priority_outbox) >= PRIORITY_OUTBOX_PRIORITY_MAX:
                        self.log('usb_link_outbox_full', seq=int(seq), priority=1)
                        return
                    self._priority_outbox.append(wire)
                    self._priority_outbox_meta.append(meta)
                else:
                    if len(self._outbox) >= PRIORITY_OUTBOX_MAX:
                        self.log('usb_link_outbox_full', seq=int(seq), priority=0)
                        return
                    self._outbox.append(wire)
                    self._outbox_meta.append(meta)
            else:
                self._outbox.append(wire)
                self._outbox_meta.append(meta)
        if self._priority_mode:
            self._write_event.set()
        self._timing_add(seq, pack_us=pack_us)
        self._timing_set(seq, frame_bytes=len(wire))
        return True

    def _writer_loop(self):
        """Single sequential frame writer for simulation priority mode."""
        while not self._stop.is_set():
            self._write_event.wait(0.1)
            self._write_event.clear()
            while True:
                with self._lock:
                    if self._priority_outbox:
                        chunk = self._priority_outbox.pop(0)
                        meta = (self._priority_outbox_meta.pop(0)
                                if self._priority_outbox_meta else None)
                    elif self._outbox:
                        chunk = self._outbox.pop(0)
                        meta = self._outbox_meta.pop(0) if self._outbox_meta else None
                    else:
                        break
                generation = meta.get('generation') if meta is not None else None
                with self._state_lock:
                    transport = self.transport
                    current = (self._transport_open and
                               (generation is None or
                                generation == self._transport_epoch))
                if not current or transport is None:
                    self.log('usb_link_stale_frame_dropped',
                             seq=meta.get('seq') if meta else None)
                    continue
                started = self._now_us()
                wait_us = 0
                if meta is not None:
                    wait_us = max(0, started - int(meta.get('queued_us', started)))
                try:
                    transport.write(chunk)
                except Exception as error:
                    if meta is not None:
                        self._timing_add(meta['seq'], outbox_wait_us=wait_us,
                                         serial_write_us=max(0, self._now_us() - started))
                    if meta is not None:
                        self._timing_set(meta['seq'], send_error='write')
                    self.log('usb_link_write_error', error=str(error))
                    with self._lock:
                        self._outbox = []
                        self._outbox_meta = []
                        self._priority_outbox = []
                        self._priority_outbox_meta = []
                    try:
                        transport.close()
                    except Exception:
                        pass
                    with self._state_lock:
                        if self.transport is transport:
                            self._transport_open = False
                    break
                if meta is not None:
                    self._timing_add(meta['seq'], outbox_wait_us=wait_us,
                                     serial_write_us=max(0, self._now_us() - started))

    def _ordinary_worker(self, work_queue):
        while not self._stop.is_set():
            try:
                task = work_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if task is None:
                break
            seq, request, record, device_id, generation = task
            if not self._is_generation_current(generation):
                self.log('usb_link_stale_worker_dropped', seq=int(seq))
                continue
            try:
                self._serve_request(seq, request, record,
                                    device_id=device_id, generation=generation)
            except Exception as error:
                self.log('usb_link_frame_error', error=str(error))


    def _sync_worker(self, work_queue):
        """Bounded simulation-only finder.sync.* worker (never STOP-priority)."""
        while not self._stop.is_set():
            try:
                task = work_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if task is None:
                break
            seq, record, device_id, generation, command, params = task
            if not self._is_generation_current(generation):
                self.log('usb_link_stale_worker_dropped', seq=int(seq), sync=1)
                continue
            try:
                status, response_headers, data = \
                    self._finder_stop_channel.forward_sync(command, params)
            except Exception as error:
                self.log('usb_link_sync_forward_error',
                         error=type(error).__name__)
                status, response_headers = 502, {'Content-Type': 'application/json'}
                data = json.dumps({'error': 'finder sync unavailable'}).encode('utf-8')
            if not self._is_generation_current(generation):
                self.log('usb_link_stale_response', seq=int(seq), sync=1)
                continue
            response_headers = dict(response_headers or {})
            for key in list(response_headers.keys()):
                if str(key).lower() == 'x-relay-error':
                    response_headers.pop(key)
            try:
                parsed = json.loads(data.decode('utf-8')) if data else None
            except (ValueError, UnicodeDecodeError):
                parsed = {'error': 'non-JSON gateway response'}
            reply = {'status': status, 'headers': response_headers,
                     'body': parsed}
            payload = json.dumps(reply, separators=(',', ':')).encode('utf-8')
            if len(payload) > MAX_BODY:
                self.log('usb_link_reply_too_large', seq=int(seq))
                self._send_error(seq, 502, 'gateway response too large',
                                 secret=record['secret'], generation=generation)
                return
            self._send_frame(FRAME_RESP, seq, payload,
                             secret=record['secret'], generation=generation)

    def _stop_worker(self, work_queue):
        while not self._stop.is_set():
            try:
                task = work_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if task is None:
                break
            seq, request, record, device_id, generation, params = task
            if not self._is_generation_current(generation):
                self.log('usb_link_stale_worker_dropped', seq=int(seq), stop=1)
                continue
            try:
                status, response_headers, data = self._finder_stop_channel.forward_stop(params)
            except Exception as error:
                self.log('usb_link_stop_forward_error',
                         error=type(error).__name__)
                status, response_headers = 502, {'Content-Type': 'application/json'}
                data = json.dumps({'error': 'finder stop unavailable'}).encode('utf-8')
            if not self._is_generation_current(generation):
                self.log('usb_link_stale_response', seq=int(seq), stop=1)
                continue
            response_headers = dict(response_headers or {})
            for key in list(response_headers.keys()):
                if str(key).lower() == 'x-relay-error':
                    response_headers.pop(key)
            try:
                parsed = json.loads(data.decode('utf-8')) if data else None
            except (ValueError, UnicodeDecodeError):
                parsed = {'error': 'non-JSON gateway response'}
            reply = {'status': status, 'headers': response_headers, 'body': parsed}
            self._send_frame(FRAME_RESP, seq,
                             json.dumps(reply, separators=(',', ':')).encode('utf-8'),
                             secret=record['secret'], generation=generation,
                             priority=True)

    def _send_event(self, document):
        with self._lock:
            self._seq = (self._seq + 1) & 0xFFFF
            seq = self._seq
        self._send_frame(FRAME_EVENT, seq, json.dumps(document, separators=(',', ':')).encode('utf-8'))

    def _flush(self):
        if self._priority_mode:
            self._write_event.set()
            return True
        with self._lock:
            chunks = self._outbox
            metas = self._outbox_meta
            self._outbox = []
            self._outbox_meta = []
        for index, chunk in enumerate(chunks):
            meta = metas[index] if index < len(metas) else None
            started = self._now_us()
            wait_us = 0
            if meta is not None:
                wait_us = max(0, started - int(meta.get('queued_us', started)))
            try:
                self.transport.write(chunk)
            except Exception as error:
                if meta is not None:
                    self._timing_add(meta['seq'], outbox_wait_us=wait_us,
                                     serial_write_us=max(0, self._now_us() - started))
                partial = 'short write' in str(error) or 'partial' in str(error).lower()
                if meta is not None:
                    self._timing_set(meta['seq'], send_error='partial' if partial else 'write')
                self.log('usb_link_write_error', error=str(error),
                         partial=1 if partial else 0)
                raise
            if meta is not None:
                self._timing_add(meta['seq'], outbox_wait_us=wait_us,
                                 serial_write_us=max(0, self._now_us() - started))
        return True

    def _probe_expired(self):
        if self.probe_timeout is None:
            return False
        with self._state_lock:
            if (not self._transport_open or self._protocol_seen or
                    self._probe_deadline is None):
                return False
            return self.clock() >= self._probe_deadline

    def _read_loop(self):
        decoder = FrameDecoder()
        while not self._stop.is_set():
            if self._probe_expired():
                self.log('usb_link_probe_timeout')
                self._clear_finder_sim_capability('probe_timeout')
                with self._state_lock:
                    self._probe_failed = True
                    transport = self.transport
                    self._transport_open = False
                    self._transport_epoch = ((self._transport_epoch + 1) & 0x7FFFFFFF) or 1
                self._close_transport(transport)
                break
            try:
                data = self.transport.read(timeout=0.1)
            except Exception as error:
                self.log('usb_link_read_error', error=str(error))
                transport = self.transport
                self._mark_disconnected()
                self._close_transport(transport)
                if not self._reconnect():
                    break
                decoder = FrameDecoder()
                continue
            if data:
                received_us = self._now_us()
                for payload in decoder.feed(data):
                    try:
                        self.handle_payload(payload, received_us=received_us)
                    except Exception as error:  # never let one bad frame stop the link
                        self.log('usb_link_frame_error', error=str(error))
            try:
                self._flush()
            except Exception:
                # The write failed (device reset / cable moved): drop the
                # failed frame and reopen the port below.
                transport = self.transport
                self._mark_disconnected()
                self._close_transport(transport)
                if not self._reconnect():
                    break
                decoder = FrameDecoder()

    def _reconnect(self):
        """Reopen the serial transport after a reset/disconnect; True on success."""
        self._last_bin_digest = None
        if self._reopen is None:
            return False
        attempt = 0
        while not self._stop.is_set():
            try:
                transport = self._reopen()
            except Exception as error:
                transport = None
                if attempt == 0:
                    self.log('usb_link_reopen_failed', error=str(error))
            if transport is not None:
                if self._stop.is_set():
                    # A late reopen that finishes after stop must never leak
                    # or re-hold the serial port.
                    try:
                        transport.close()
                    except Exception:
                        pass
                    return False
                self._mark_connected(transport)
                with self._lock:
                    self._outbox = []
                    self._outbox_meta = []
                    self._priority_outbox = []
                    self._priority_outbox_meta = []
                self.log('usb_link_reopened')
                return True
            attempt += 1
            delay = min(0.5 * (2 ** (attempt - 1)), 5.0)
            self._stop.wait(delay)
        return False

    def handle_payload(self, payload, received_us=None):
        """Dispatch one COBS payload; returns the wire frames produced."""
        with self._lock:
            before = len(self._outbox)
        if len(payload) < HEADER.size + CRC.size:
            return self._drain_since(before)
        frame_type, seq, flags = HEADER.unpack_from(payload, 0)
        if not (flags & FLAG_AUTH):
            try:
                checked_type, checked_seq, checked_flags, body = parse_frame(payload)
            except ValueError:
                return self._drain_since(before)
            if checked_flags & FLAG_AUTH:
                return self._drain_since(before)
            if checked_type == FRAME_HELLO:
                self._handle_hello(checked_seq, body)
            else:
                self._send_error(checked_seq, 401, 'authentication required')
            return self._drain_since(before)
        device_id, body_offset = _request_device_id(payload)
        if device_id is None:
            return self._drain_since(before)
        record = self.store.get(device_id)
        if record is None:
            with self._state_lock:
                if self._device_id == device_id:
                    self._paired_seen = False
                    self._authenticated = False
            self._clear_finder_sim_capability('device_not_paired')
            self.pending.note_mismatch(device_id)
            self._send_error(seq, 401, 'device not paired')
            return self._drain_since(before)
        try:
            checked_type, checked_seq, _checked_flags, body = parse_frame(
                payload, secret=record['secret'])
        except ValueError:
            with self._state_lock:
                if self._device_id == device_id:
                    self._authenticated = False
                if (self._auth_failure_device == device_id and
                        self._auth_failure_epoch == self._transport_epoch):
                    self._auth_failure_count += 1
                else:
                    self._auth_failure_device = device_id
                    self._auth_failure_epoch = self._transport_epoch
                    self._auth_failure_count = 1
                failures = self._auth_failure_count
            self.pending.note_mismatch(device_id)
            self._clear_finder_sim_capability('auth_failed')
            self.log('usb_link_auth_failed', device=device_id)
            # Respond 401 untagged (never echo device id/secret) so the board
            # records auth_error and shows "Authentication failed" rather than
            # waiting in "Authenticating".  Reply only to the current transport
            # epoch; stale queued requests are dropped by the writer.
            with self._state_lock:
                generation = self._transport_epoch
            self._send_error(seq, 401, 'authentication failed',
                             generation=generation, auth_error=True)
            if failures >= AUTH_FAILURE_REPAIR_THRESHOLD:
                # The board is paired in its own NVS but its secret differs
                # from ours (e.g. firmware was reflashed or paired elsewhere).
                # Drop only the stale host record so the next HELLO gets a
                # fresh one-time code for explicit operator confirmation.
                with self._state_lock:
                    self._auth_failure_count = 0
                    self._auth_failure_device = None
                    self._auth_failure_epoch = None
                    if self._device_id == device_id:
                        self._paired_seen = False
                        self._authenticated = False
                try:
                    self.store.remove(device_id)
                except Exception:
                    pass
                self.log('usb_link_auth_failed_repair', device=device_id)
            return self._drain_since(before)
        if checked_type != FRAME_REQ:
            return self._drain_since(before)
        with self._state_lock:
            self._protocol_seen = True
            self._device_id = device_id
            self._paired_seen = True
            self._authenticated = True
            self._auth_failure_count = 0
            self._auth_failure_device = None
        body = body[body_offset:]
        try:
            request = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            self._send_error(checked_seq, 400, 'invalid request')
            return self._drain_since(before)
        if not isinstance(request, dict) or request.get('device_id') != device_id:
            self._send_error(checked_seq, 400, 'invalid request')
            return self._drain_since(before)
        self._timing_begin(checked_seq, received_us)
        if self._priority_mode:
            with self._state_lock:
                generation = self._transport_epoch
            self._dispatch_priority_request(checked_seq, request, record,
                                            device_id, generation)
        else:
            self._serve_request(checked_seq, request, record)
        return self._drain_since(before)

    def _dispatch_priority_request(self, seq, request, record, device_id, generation):
        body = request.get('body')
        command = body.get('command') if isinstance(body, dict) else None
        if command in finder_sync.FINDER_SYNC_COMMANDS and (
                self._sync_queue is None or
                not getattr(self._finder_stop_channel, 'supports_sync', False)):
            self._send_error(seq, 403, 'finder sync path disabled',
                             secret=record['secret'], generation=generation)
            return
        if command in finder_sync.FINDER_SYNC_COMMANDS or (
                command == finder_stop.FINDER_STOP_COMMAND):
            # Phase 15R2: a Finder write is dispatched only while the
            # capability was declared and is still bound to this exact
            # connection (authenticated device + session + transport epoch +
            # request key).  Otherwise zero write packets leave the relay.
            bound = self._finder_sim_capability()
            request_key = self._finder_sim_request_key(generation)
            binding_error = None
            if bound is None or request_key is None:
                binding_error = 'finder simulation channel not bound'
            elif (bound.get('device_id') != device_id or
                    bound.get('link_generation') != generation or
                    bound.get('request_key') != request_key or
                    not self._is_generation_current(generation)):
                binding_error = 'finder simulation binding stale'
            elif command in finder_sync.FINDER_SYNC_COMMANDS and \
                    not bound.get('sync'):
                binding_error = 'finder sync not enabled on this channel'
            if binding_error is not None:
                self._send_error(seq, 403, binding_error,
                                 secret=record['secret'],
                                 generation=generation,
                                 priority=(command ==
                                           finder_stop.FINDER_STOP_COMMAND))
                return
        if command == finder_stop.FINDER_STOP_COMMAND:
            try:
                if (request.get('method') != 'POST' or
                        str(request.get('path')).split('?', 1)[0] != '/api/command'):
                    raise finder_stop.FinderStopProtocolError('invalid stop path')
                params = finder_stop.parse_stop_document(body)
                error = self._finder_stop_channel.check_request(
                    params, device_id, session_id=self._session_id,
                    request_key=self._finder_sim_request_key(generation))
                if error is not None:
                    raise finder_stop.FinderStopProtocolError(error)
            except finder_stop.FinderStopProtocolError as error:
                self._send_error(seq, 403, str(error), secret=record['secret'],
                                 generation=generation, priority=True)
                return
            try:
                self._stop_queue.put_nowait((seq, request, record, device_id,
                                             generation, params))
            except queue.Full:
                self._send_error(seq, 503, 'finder stop channel busy',
                                 secret=record['secret'], generation=generation,
                                 priority=True)
            return
        if command in finder_sync.FINDER_SYNC_COMMANDS:
            try:
                if (request.get('method') != 'POST' or
                        str(request.get('path')).split('?', 1)[0] != '/api/command'):
                    raise finder_sync.FinderSyncProtocolError('invalid sync path')
                parsed_command, params = finder_sync.parse_sync_document(body)
                error = self._finder_stop_channel.check_sync_request(
                    parsed_command, params, device_id,
                    session_id=self._session_id,
                    request_key=self._finder_sim_request_key(generation))
                if error is not None:
                    raise finder_sync.FinderSyncProtocolError(error)
            except (finder_sync.FinderSyncProtocolError,
                    finder_stop.FinderStopProtocolError) as error:
                self._send_error(seq, 403, str(error), secret=record['secret'],
                                 generation=generation)
                return
            try:
                self._sync_queue.put_nowait((seq, record, device_id,
                                             generation, parsed_command, params))
            except queue.Full:
                self._send_error(seq, 503, 'finder sync channel busy',
                                 secret=record['secret'], generation=generation)
            return
        try:
            self._ordinary_queue.put_nowait((seq, request, record, device_id,
                                             generation))
        except queue.Full:
            self._send_error(seq, 503, 'relay busy', secret=record['secret'],
                             generation=generation)

    def _drain_since(self, before):
        with self._lock:
            return self._outbox[before:]

    def _handle_hello(self, seq, body):
        try:
            hello = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            self._send_error(seq, 400, 'invalid hello')
            return
        device_id = hello.get('device_id') if isinstance(hello, dict) else None
        if not isinstance(device_id, str) or not 8 <= len(device_id) <= 64:
            self._send_error(seq, 400, 'invalid device id')
            return
        record = self.store.get(device_id)
        with self._state_lock:
            previous_device = self._device_id
        if previous_device is not None and previous_device != device_id:
            self._clear_finder_sim_capability('device_replaced')
        # Phase 15R2: HELLO is discovery/pairing only and never grants write
        # capability.  Only a relay that explicitly hosts a Finder simulation
        # channel echoes its simulation session id; a default relay's HELLO
        # reply carries no session id at all.
        sim_session = (self._session_id
                       if self._finder_stop_channel is not None else None)
        if record is not None:
            reply = {'paired': True, 'label': record['label']}
        else:
            entry = self.pending.request(device_id)
            reply = {'paired': False, 'code': entry['code'],
                     'expires_in': max(0, int(entry['expires'] - self.clock()))}
        if sim_session is not None:
            reply['session_id'] = sim_session
        with self._state_lock:
            self._protocol_seen = True
            self._device_id = device_id
            self._paired_seen = record is not None
        if not self._send_frame(FRAME_RESP, seq,
                                json.dumps(reply, separators=(',', ':')).encode('utf-8')):
            self.log('usb_link_hello_reply_failed', seq=int(seq))

    def _serve_request(self, seq, request, record, device_id=None, generation=None):
        method = request.get('method')
        path = request.get('path')
        body = request.get('body')
        body_bytes = None
        if method == 'POST':
            body_bytes = json.dumps(body if body is not None else {},
                                    separators=(',', ':')).encode('utf-8')
        headers = request.get('headers') if isinstance(request.get('headers'), dict) else {}
        # Device-side local render invalidation (theme switch, wake, new
        # session): request one full JPEG even if it matches the last digest.
        force_full = False
        for key in list(headers.keys()):
            if str(key).lower() == 'x-preview-force-full':
                force_full = headers.get(key) == '1'
                headers = dict(headers)
                del headers[key]
                break
        command = None
        base_path = path.split('?', 1)[0] if isinstance(path, str) else ''
        self._timing_set(seq, kind=('preview' if base_path == '/api/live/frame'
                                    else 'command' if base_path == '/api/command'
                                    else 'other'))
        if (method == 'POST' and base_path == '/api/command' and
                isinstance(body, dict)):
            command = body.get('command')
        if command == host_diagnostics.DIAGNOSTICS_COMMAND:
            # Phase 11: answered locally by the relay (relay lifecycle state
            # plus cached host probe) so diagnostics keep working while the
            # Gateway is down.  Never forwarded to the Gateway.
            params = body.get('params') if isinstance(body, dict) else None
            self._serve_diagnostics(seq, record, generation=generation,
                                    params=params, device_id=device_id)
            return
        error = self.forwarder.check_request(method, path, body_bytes)
        if error is not None:
            self._send_error(seq, 403, error)
            return
        gateway_start = self._now_us()
        status, response_headers, data = self.forwarder.forward(
            method, path, body=body_bytes, headers=headers)
        self._timing_add(seq, gateway_us=max(0, self._now_us() - gateway_start))
        if generation is not None and not self._is_generation_current(generation):
            self.log('usb_link_stale_response', seq=int(seq))
            return
        relay_error = None
        if response_headers:
            headers = dict(response_headers)
            for key in list(headers.keys()):
                if str(key).lower() == 'x-relay-error':
                    relay_error = headers.pop(key)
            response_headers = headers
        self._track_forward(command, base_path, status, relay_error, data)
        self._timing_set(seq, status=int(status) if isinstance(status, int) else 0)
        content_type = ''
        for key, value in (response_headers or {}).items():
            if key.lower() == 'content-type':
                content_type = value
        if (status == 200 and path.split('?', 1)[0] == '/api/live/frame' and
                content_type.lower().startswith('image/jpeg')):
            digest = hashlib.sha256(data).digest()
            repeat = (not force_full) and self._last_bin_digest == digest
            headers = dict(response_headers or {})
            if repeat:
                # The device already holds this exact JPEG; send only the
                # read-only metadata with X-Frame-Repeat so it can refresh
                # freshness without re-decoding or re-transferring the image.
                headers['X-Frame-Repeat'] = '1'
            meta = {'status': status, 'headers': headers}
            meta_bytes = json.dumps(meta, separators=(',', ':')).encode('utf-8')
            payload = data if not repeat else b''
            if not repeat:
                self._last_bin_digest = digest
            frame_body = struct.pack('<H', len(meta_bytes)) + meta_bytes + payload
            if generation is None:
                self._send_frame(FRAME_BIN, seq, frame_body, secret=record['secret'])
            else:
                self._send_frame(FRAME_BIN, seq, frame_body, secret=record['secret'],
                                 generation=generation)
            return
        try:
            parsed = json.loads(data.decode('utf-8')) if data else None
        except (ValueError, UnicodeDecodeError):
            parsed = {'error': 'non-JSON gateway response'}
        reply = {'status': status, 'headers': response_headers or {}, 'body': parsed}
        payload = json.dumps(reply, separators=(',', ':')).encode('utf-8')
        if len(payload) > MAX_BODY:
            self.log('usb_link_reply_too_large', seq=int(seq))
            self._send_error(seq, 502, 'gateway response too large',
                             secret=record['secret'], generation=generation)
            return
        self._send_frame(FRAME_RESP, seq, payload,
                         secret=record['secret'], generation=generation)

    # -- Phase 11 host diagnostics -------------------------------------------

    def _relay_status(self):
        """Coarse relay lifecycle status from this relay's own state."""
        snap = self.snapshot()
        if snap.get('authenticated'):
            return 'ready'
        if snap.get('paired_seen'):
            return 'paired'
        if snap.get('protocol_seen') or snap.get('transport_open'):
            return 'starting'
        return 'unavailable'

    def _serve_diagnostics(self, seq, record, generation=None, params=None,
                           device_id=None):
        host = None
        provider = self._host_provider
        if provider is not None:
            try:
                host = provider()
            except Exception as error:
                self.log('host_diagnostics_provider_error',
                         error=type(error).__name__)
                host = None
        now_ms = int(self.clock() * 1000)
        answer = None
        if params is not None:
            # Phase 15R2: a challenge from the explicit simulation channel.
            # Without a valid channel/answer the reply carries no capability.
            answer = self._finder_sim_accept_challenge(
                params, record, device_id if device_id is not None else
                (record or {}).get('device_id'), generation)
        if answer is not None:
            with self._diag_lock:
                tracker = dict(self._diag)
        else:
            with self._diag_lock:
                tracker = dict(self._diag)
                tracker['finder_sim'] = None
                tracker['finder_sim_echo'] = None
        tracker['transport_epoch'] = self._transport_epoch
        payload = host_diagnostics.build_payload(
            self._relay_status(), host, tracker, now_ms)
        reply = {'status': 200, 'headers': {},
                 'body': {'ok': True, 'result': payload}}
        self._send_frame(FRAME_RESP, seq,
                         json.dumps(reply, separators=(',', ':')).encode('utf-8'),
                         secret=record['secret'], generation=generation)

    def _track_forward(self, command, base_path, status, relay_error, data):
        """Record secret-free host/traffic facts for host diagnostics."""
        now_ms = int(self.clock() * 1000)
        parsed = None
        if not (base_path == '/api/live/frame' and status == 200) and data:
            try:
                parsed = json.loads(data.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                parsed = None
        with self._diag_lock:
            if relay_error == 'gateway_unavailable':
                self._diag['last_error_category'] = 'gateway_unavailable'
            elif status == 502:
                self._diag['last_error_category'] = 'adapter_unavailable'
            elif isinstance(status, int) and status < 500:
                self._diag['last_error_category'] = None
            if base_path == '/api/live/frame':
                if status == 200:
                    self._diag['last_frame_ms'] = now_ms
                    self._diag['preview_status'] = 'active'
                    self._diag['last_error_category'] = None
                elif status in (404, 410):
                    self._diag['preview_status'] = 'idle'
                    self._diag['last_frame_ms'] = None
                elif isinstance(status, int) and status >= 500:
                    self._diag['preview_status'] = 'unknown'
                return
            if status == 502 or relay_error:
                if command == 'camera.get':
                    self._diag['camera_status'] = 'unknown'
                self._diag['preview_status'] = 'unknown'
                return
            if not isinstance(parsed, dict):
                return
            ok = parsed.get('ok') is True
            result = parsed.get('result') if ok else None
            if command in ('camera.get', 'camera.select'):
                if ok and isinstance(result, dict):
                    camera = host_diagnostics.sanitize_camera_name(result.get('camera'))
                    if result.get('connected') is True:
                        self._diag['camera_status'] = 'ready'
                    elif result.get('device_state') == 'missing':
                        self._diag['camera_status'] = 'no_camera'
                    elif result.get('device_state') == 'not_open' or camera:
                        self._diag['camera_status'] = 'disconnected'
                    else:
                        self._diag['camera_status'] = 'no_camera'
                    self._diag['camera_name'] = camera
                    build = host_diagnostics.sanitize_token(result.get('build'))
                    if build:
                        self._diag['adapter_build'] = build
                elif command == 'camera.select':
                    # A failed/timed-out selection does not prove the old
                    # camera disappeared; the next camera.get refreshes state.
                    pass
                else:
                    self._diag['camera_status'] = 'unknown'
            elif command == 'live_preview.start':
                if ok:
                    self._diag['preview_status'] = 'active'
            elif command == 'live_preview.stop':
                if ok:
                    self._diag['preview_status'] = 'idle'
                    self._diag['last_frame_ms'] = None

    def _send_error(self, seq, status, message, secret=None, generation=None,
                    priority=False, auth_error=False):
        reply = {'status': status, 'headers': {}, 'body': {'error': message}}
        self._send_frame(FRAME_RESP, seq, json.dumps(reply, separators=(',', ':')).encode('utf-8'),
                         secret=secret, generation=generation, priority=priority,
                         auth_error=auth_error)
