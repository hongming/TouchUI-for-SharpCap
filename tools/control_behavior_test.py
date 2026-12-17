#!/usr/bin/env python3
"""Simulated browser regression tests for the Phase 1 control-page fixes.

This script never connects to a real Gateway, SharpCap, camera, or mount.
It serves the real bridge/control_panel.html from a local fake HTTP server,
blocks every other network request with Chrome DevTools Fetch interception,
and drives the page through a local headless Chrome instance.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PAGE_PATH = ROOT / 'bridge' / 'control_panel.html'
FAKE_TOKEN = 'test-token-fake-not-a-real-credential'
FAKE_LOGIN_CODE = '123456'


class FakeCommandError(Exception):
    def __init__(self, code, message=None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def fake_identity(prefix='Fake', allowed=True):
    return {
        'mount_name': prefix + 'Mount',
        'driver_name': prefix + 'Driver',
        'driver_key': 'fake:' + prefix.lower(),
        'ascom_type': 'telescope',
        'mount_type': 'equatorial',
        'allowed': allowed,
    }


def fake_camera(device='FakeCam', exposure=100.0, gain=10.0):
    return {
        'camera': device,
        'connected': True,
        'device_open': True,
        'capturing': False,
        'capture_area': {
            'available': True,
            'value': '1936x1096',
            'full': '1936x1096',
        },
        'controls': {
            'Exposure': {
                'available': True, 'value': exposure,
                'min': 0.1, 'max': 10000.0, 'resolution': 0.1,
            },
            'Gain': {
                'available': True, 'value': gain,
                'min': 0.0, 'max': 600.0, 'step': 1.0,
            },
            'Binning': {
                'available': True, 'value': 1,
                'numeric_values': [1, 2, 3],
            },
        },
    }


def fake_mount(tracking=False, slewing=False, allowed=True, prefix='Fake'):
    identity = fake_identity(prefix, allowed)
    return {
        'selected': True,
        'identity': identity,
        'state': {
            'tracking': tracking,
            'slewing': slewing,
            'can_set_tracking': True,
            'ra_hours': 10.0,
            'dec_deg': 20.0,
            'epoch': 'J2000',
            'at_park': False,
        },
        'site': {
            'selected': True,
            'available': True,
            'latitude_deg': 31.215,
            'longitude_deg': 121.39,
            'site_source': 'ascom-mount',
        },
    }


def fake_idle_jog():
    return {'state': 'idle', 'stop_pending': False}


def fake_reticule():
    return {
        'available': True,
        'active': False,
        'selected': 'Circle',
        'visible': True,
        'crosshair_available': True,
        'no_reticule_available': True,
    }


class FakeBackend:
    def __init__(self):
        self.lock = threading.RLock()
        self.log = []
        self.hooks = {}
        self.camera = fake_camera()
        self.mount = fake_mount()
        self.jog = fake_idle_jog()
        self.reticule = fake_reticule()
        self.goto_status = {'job_id': 'fake-job-1', 'state': 'running'}
        self.catalog_targets = [
            {'id': 'M42', 'name': 'M42', 'type': 'nebula', 'kind': 'messier',
             'ra_deg': 83.8221, 'dec_deg': -5.3911},
            {'id': 'M43', 'name': 'M43', 'type': 'nebula', 'kind': 'messier',
             'ra_deg': 83.8, 'dec_deg': -5.3},
            {'id': 'NGC7000', 'name': 'NGC 7000 / North America Nebula',
             'designation': 'NGC7000', 'type': 'HII region', 'kind': 'deep-sky',
             'ra_deg': 314.75, 'dec_deg': 44.33},
            {'id': 'Vega', 'name': 'Vega', 'designation': 'HR 7001',
             'type': 'Star', 'kind': 'star', 'ra_deg': 279.2346, 'dec_deg': 38.7836},
        ]
        self.solar_targets = [
            {'id': 'Mars', 'name': 'Mars', 'type': 'Planet', 'kind': 'solar-system',
             'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
             'source': 'SharpCap Solar System', 'dynamic': True,
             'position_time_utc': '2026-12-15T12:00:00Z'},
        ]
        self._lease = 0
        self._job = 0
        self.pair_codes = set()
        self.pair_sessions = set()
        self.pair_redemptions = 0

    def reset(self):
        with self.lock:
            self.log = []
            self.hooks = {}
            self.pair_codes = set()
            self.pair_sessions = set()
            self.pair_redemptions = 0
            self.camera = fake_camera()
            self.mount = fake_mount()
            self.jog = fake_idle_jog()
            self.reticule = fake_reticule()
            self.goto_status = {'job_id': 'fake-job-1', 'state': 'running'}
            self.catalog_targets = [
                {'id': 'M42', 'name': 'M42', 'type': 'nebula', 'kind': 'messier',
                 'ra_deg': 83.8221, 'dec_deg': -5.3911},
                {'id': 'M43', 'name': 'M43', 'type': 'nebula', 'kind': 'messier',
                 'ra_deg': 83.8, 'dec_deg': -5.3},
                {'id': 'NGC7000', 'name': 'NGC 7000 / North America Nebula',
                 'designation': 'NGC7000', 'type': 'HII region', 'kind': 'deep-sky',
                 'ra_deg': 314.75, 'dec_deg': 44.33},
                {'id': 'Vega', 'name': 'Vega', 'designation': 'HR 7001',
                 'type': 'Star', 'kind': 'star', 'ra_deg': 279.2346, 'dec_deg': 38.7836},
            ]
            self.solar_targets = [
                {'id': 'Mars', 'name': 'Mars', 'type': 'Planet', 'kind': 'solar-system',
                 'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
                 'source': 'SharpCap Solar System', 'dynamic': True,
                 'position_time_utc': '2026-12-15T12:00:00Z'},
            ]
            self._lease = 0
            self._job = 0
            self.preview = None
            self.preview_frames = 0

    def commands(self, name=None):
        with self.lock:
            if name is None:
                return [copy.deepcopy(entry) for entry in self.log]
            return [copy.deepcopy(entry) for entry in self.log if entry['command'] == name]

    def count(self, name):
        with self.lock:
            return sum(1 for entry in self.log if entry['command'] == name)

    def wait_command(self, name, predicate=None, after=0, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                snapshot = [copy.deepcopy(entry) for entry in self.log[after:]]
            for index, entry in enumerate(snapshot):
                if entry['command'] == name and (predicate is None or predicate(entry['params'])):
                    return entry, after + index + 1
            time.sleep(0.03)
        raise AssertionError('Timed out waiting for command %s; log=%s' % (
            name, [(e['command'], e['params']) for e in self.commands()][-20:]))

    def execute(self, command, params):
        with self.lock:
            entry = {'seq': len(self.log), 'command': command,
                     'params': copy.deepcopy(params or {})}
            self.log.append(entry)
            hook = self.hooks.get(command)
        if hook is not None:
            try:
                return hook(command, params or {}, self)
            except FakeCommandError as error:
                return {'__fake_error__': {'code': error.code, 'message': error.message}}
        return self.default_command(command, params or {})

    def default_command(self, command, params):
        if command == 'camera.get':
            with self.lock:
                return copy.deepcopy(self.camera)
        if command == 'camera.set':
            with self.lock:
                name = params.get('name')
                value = params.get('value')
                control = self.camera['controls'].get(name)
                if not control:
                    raise FakeCommandError('not_available', 'fake control missing')
                control['value'] = value
                return copy.deepcopy(self.camera)
        if command == 'display.get':
            return {'available': True, 'black': 0.0, 'mid': 0.5,
                    'white': 1.0, 'enabled': True}
        if command == 'display.set':
            return {'available': True, 'black': 0.0, 'mid': 0.5,
                    'white': 1.0, 'enabled': True}
        if command == 'mount.status':
            if params.get('job_id'):
                with self.lock:
                    status = copy.deepcopy(self.goto_status)
                status['job_id'] = params['job_id']
                return status
            with self.lock:
                return {
                    'state': 'idle',
                    'mount': copy.deepcopy(self.mount),
                    'jog': copy.deepcopy(self.jog),
                }
        if command == 'mount.stop':
            with self.lock:
                self.mount['state']['slewing'] = False
                self.jog = fake_idle_jog()
                return {
                    'state': 'cancelled',
                    'stopped': True,
                    'mount': copy.deepcopy(self.mount),
                    'identity': copy.deepcopy(self.mount['identity']),
                }
        if command == 'mount.jog.rates':
            return {'available': True, 'rates': [
                {'index': 0, 'label': 'Fake 1x', 'rate_deg_s': 1.0},
                {'index': 1, 'label': 'Fake 2x', 'rate_deg_s': 2.0},
            ]}
        if command == 'mount.jog.start':
            with self.lock:
                self._lease += 1
                lease_id = 'fake-lease-%d' % self._lease
                self.jog = {
                    'state': 'moving',
                    'stop_pending': False,
                    'lease_id': lease_id,
                    'axis': params.get('axis'),
                    'direction': params.get('direction'),
                    'rate_deg_s': 1.0,
                    'remaining_seconds': 5.0,
                }
                result = copy.deepcopy(self.jog)
                result['mount'] = copy.deepcopy(self.mount)
                return result
        if command == 'mount.jog.heartbeat':
            with self.lock:
                result = copy.deepcopy(self.jog)
                result['remaining_seconds'] = 5.0
                return result
        if command == 'mount.jog.status':
            with self.lock:
                result = copy.deepcopy(self.jog)
                result['mount'] = copy.deepcopy(self.mount)
                return result
        if command == 'mount.jog.stop':
            with self.lock:
                self.jog = fake_idle_jog()
                return {
                    'state': 'idle',
                    'stopped': True,
                    'identity': copy.deepcopy(self.mount['identity']),
                }
        if command == 'mount.goto':
            with self.lock:
                self._job += 1
                return {'job_id': 'fake-job-%d' % self._job, 'state': 'running'}
        if command == 'mount.tracking.set':
            with self.lock:
                self.mount['state']['tracking'] = bool(params.get('tracking'))
                return {'mount': copy.deepcopy(self.mount)}
        if command == 'catalog.query':
            with self.lock:
                ident = params.get('id')
                q = str(params.get('q') or '').lower()
                kinds = params.get('kinds') or []
                limit = int(params.get('limit') or 40)
                checked = params.get('with_altitude') is True
                only_solar = kinds == ['solar-system']
                include_solar = only_solar or not kinds
                include_static = not only_solar
                targets = []
                if include_static:
                    for target in self.catalog_targets:
                        kind_value = target.get('kind', target.get('type'))
                        if kinds and kind_value not in kinds:
                            continue
                        if q and q not in str(target.get('name', '')).lower() and \
                                q not in str(target.get('id', '')).lower():
                            continue
                        targets.append(copy.deepcopy(target))
                if include_solar:
                    for target in self.solar_targets:
                        if ident is not None:
                            if target.get('id') != ident:
                                continue
                        elif q and q not in str(target.get('name', '')).lower() and \
                                q not in str(target.get('id', '')).lower():
                            continue
                        targets.append(copy.deepcopy(target))
                selected = targets[:limit]
                if checked:
                    for target in selected:
                        altitude = target.get('altitude_deg', 45.0)
                        target['minimum_altitude_deg'] = 30.0
                        if altitude is None:
                            target['altitude_deg'] = None
                            target['above_min_altitude'] = False
                        else:
                            altitude = float(altitude)
                            target['altitude_deg'] = altitude
                            target['above_min_altitude'] = altitude >= 30.0
                    return {'targets': selected,
                            'visibility': {'available': True, 'minimum_altitude_deg': 30.0}}
                return {'targets': selected}
        if command == 'sharpcap.annotation.status':
            return {'available': False, 'has_plate_solve_info': False}
        if command == 'sharpcap.reticule.status':
            with self.lock:
                return copy.deepcopy(self.reticule)
        if command == 'sharpcap.reticule.set':
            enabled = params.get('enabled')
            if not isinstance(enabled, bool):
                raise FakeCommandError('invalid_params', 'enabled must be true or false')
            with self.lock:
                self.reticule.update({
                    'active': enabled,
                    'selected': 'Alternative Crosshair' if enabled else 'No Reticule',
                    'visible': enabled,
                })
                return copy.deepcopy(self.reticule)
        if command == 'mount.sync':
            return {'ok': True}
        if command == 'camera.save_viewed':
            return {'saved': True}
        if command == 'live_preview.start':
            with self.lock:
                frames = int(params.get('max_frames', 240))
                seconds = float(params.get('max_seconds', 60))
                self.preview_frames = 0
                self.preview = {
                    'state': 'active',
                    'session_id': 'fake-preview-session-1234',
                    'camera': 'FakeCam',
                    'max_frames': frames,
                    'frames_remaining': frames,
                    'max_seconds': seconds,
                    'remaining_seconds': seconds,
                    'max_edge': int(params.get('max_edge', 960)),
                    'jpeg_quality': int(params.get('jpeg_quality', 72)),
                    'started_utc': '2026-12-15T00:00:00Z',
                    'expires_utc': '2026-12-15T00:01:00Z',
                }
                return copy.deepcopy(self.preview)
        if command == 'live_preview.stop':
            with self.lock:
                session_id = params.get('session_id')
                if self.preview is None:
                    return {'state': 'idle', 'stopped': True}
                if session_id is not None and session_id != self.preview['session_id']:
                    raise FakeCommandError('session_not_found', 'Live preview session was not found')
                self.preview['state'] = 'stopped'
                result = {'state': 'stopped', 'stopped': True,
                          'session_id': self.preview['session_id'],
                          'frames_remaining': self.preview['frames_remaining']}
                return result
        if command == 'live_preview.status':
            with self.lock:
                if self.preview is None:
                    return {'state': 'idle'}
                return copy.deepcopy(self.preview)
        return {}


class FakeHandler(BaseHTTPRequestHandler):
    server_version = 'FakeControlTest/1.0'

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload, content_type='application/json'):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload).encode('utf-8')
        elif isinstance(payload, str):
            body = payload.encode('utf-8')
        else:
            body = payload
        self.send_response(status)
        self.send_header('Content-Type', content_type + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ('/control', '/control/'):
            self._send(200, PAGE_PATH.read_bytes(), 'text/html')
            return
        if path == '/api/ui-language':
            self._send(200, {'language': 'zh-CN'})
            return
        if path == '/api/live/frame':
            self._handle_live_frame()
            return
        if path == '/favicon.ico':
            self._send(404, {'error': 'not found'})
            return
        self._send(404, {'error': 'not found'})

    LIVE_PREVIEW_JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQAASABIAAD/4QBMRXhpZgAATU0AKgAAAAgAAYdpAAQAAAABAAAAGgAAAAAAA6ABAAMAAAABAAEAAKACAAQAAAABAAAAAqADAAQAAAABAAAAAgAAAAD/7QA4UGhvdG9zaG9wIDMuMAA4QklNBAQAAAAAAAA4QklNBCUAAAAAABDUHYzZjwCyBOmACZjs+EJ+/8AAEQgAAgACAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/bAEMAAgICAgICAwICAwUDAwMFBgUFBQUGCAYGBgYGCAoICAgICAgKCgoKCgoKCgwMDAwMDA4ODg4ODw8PDw8PDw8PD//bAEMBAgICBAQEBwQEBxALCQsQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEP/dAAQAAf/aAAwDAQACEQMRAD8A/Qf4A+FfC9/8CPhxfX2j2dxc3HhvR5JZZLeN3kd7OIszMVJLEnJJ5Jr1v/hCvBv/AEAbD/wFi/8Aia4P9nb/AJN++GX/AGLGi/8ApFFXsVfz+eof/9k=')

    def _handle_live_frame(self):
        auth = self.headers.get('Authorization', '')
        session = self.headers.get('X-Preview-Session', '')
        if auth != 'Bearer ' + FAKE_TOKEN:
            self._send(401, {'error': 'Unauthorized'})
            return
        if not session or len(session) < 8:
            self._send(400, {'error': 'Invalid preview session', 'code': 'invalid_params'})
            return
        backend = self.server.backend
        with backend.lock:
            preview = backend.preview
            if preview is None or preview['state'] != 'active' or preview['session_id'] != session:
                self._send(410, {'error': 'No live preview session is active',
                                   'code': 'preview_not_active'})
                return
            if preview['frames_remaining'] <= 0:
                self._send(410, {'error': 'Frame limit reached',
                                   'code': 'preview_session_exhausted'})
                return
            preview['frames_remaining'] -= 1
            remaining = preview['frames_remaining']
            backend.preview_frames += 1
        jpeg = self.LIVE_PREVIEW_JPEG
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(jpeg)))
        self.send_header('X-Live-State', 'live')
        self.send_header('X-Frame-Age-Ms', '12')
        self.send_header('X-Exposure-Ms', '100')
        self.send_header('X-Frames-Remaining', str(remaining))
        self.send_header('X-Live-Reused', '0')
        self.send_header('X-Preview-Width', '2')
        self.send_header('X-Preview-Height', '2')
        self.end_headers()
        try:
            self.wfile.write(jpeg)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        path = urlsplit(self.path).path
        length = int(self.headers.get('Content-Length', '0') or '0')
        raw = self.rfile.read(length) if length else b''
        if path == '/api/ui-language':
            self._send(200, {'ok': True, 'language': 'zh-CN'})
            return
        if path == '/api/pair/redeem':
            try:
                request = json.loads(raw.decode('utf-8'))
            except Exception:
                self._send(400, {'ok': False, 'error': 'bad_json'})
                return
            code = request.get('pairing_token') if isinstance(request, dict) else None
            backend = self.server.backend
            with backend.lock:
                valid = isinstance(code, str) and code in backend.pair_codes
                if valid:
                    backend.pair_codes.discard(code)
                    backend.pair_redemptions += 1
                    session = 'fake-session-%032d' % backend.pair_redemptions
                    backend.pair_sessions.add(session)
                else:
                    session = None
            if not valid:
                self._send(401, {'ok': False, 'error': {'code': 'pairing_invalid',
                                                        'message': 'Pairing code is invalid or expired'}})
                return
            self._send(200, {'ok': True, 'session_token': session, 'expires_in': 7200})
            return
        if path != '/api/command':
            self._send(404, {'error': 'not found'})
            return
        try:
            request = json.loads(raw.decode('utf-8'))
        except Exception:
            self._send(400, {'ok': False, 'error': {'code': 'bad_json', 'message': 'bad json'}})
            return
        backend = self.server.backend
        with backend.lock:
            valid_session = request.get('token') in backend.pair_sessions
        if (request.get('token') != FAKE_TOKEN and
                request.get('token') != FAKE_LOGIN_CODE and not valid_session):
            self._send(401, {'ok': False, 'error': {'code': 'unauthorized', 'message': 'Unauthorized'}})
            return
        result = self.server.backend.execute(
            str(request.get('command') or ''), request.get('params') or {})
        if isinstance(result, dict) and '__fake_error__' in result:
            error = result['__fake_error__']
            self._send(200, {'ok': False, 'error': error})
            return
        self._send(200, {'ok': True, 'result': result})


class FakeServer:
    def __init__(self, backend):
        self.backend = backend
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), FakeHandler)
        self.httpd.daemon_threads = True
        self.httpd.backend = backend
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        return 'http://127.0.0.1:%d' % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class WebSocket:
    def __init__(self, host, port, path):
        self.sock = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        request = (
            'GET %s HTTP/1.1\r\n'
            'Host: %s:%d\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            'Sec-WebSocket-Key: %s\r\n'
            'Sec-WebSocket-Version: 13\r\n\r\n'
        ) % (path, host, port, key)
        self.sock.sendall(request.encode('ascii'))
        buffer = b''
        while b'\r\n\r\n' not in buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError('WebSocket handshake closed')
            buffer += chunk
        head, self._buffer = buffer.split(b'\r\n\r\n', 1)
        if b' 101 ' not in head.split(b'\r\n', 1)[0]:
            raise RuntimeError('WebSocket handshake failed: %r' % head[:120])
        self._send_lock = threading.Lock()
        self._closed = False
        self.sock.settimeout(None)

    def _read_exact(self, count):
        while len(self._buffer) < count:
            chunk = self.sock.recv(max(4096, count - len(self._buffer)))
            if not chunk:
                raise EOFError('WebSocket closed')
            self._buffer += chunk
        data, self._buffer = self._buffer[:count], self._buffer[count:]
        return data

    def _send_frame(self, opcode, payload):
        if isinstance(payload, str):
            payload = payload.encode('utf-8')
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack('!H', length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack('!Q', length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(bytes(header) + masked)

    def send_text(self, text):
        self._send_frame(0x1, text)

    def recv_text(self):
        fragments = []
        while True:
            first, second = self._read_exact(2)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack('!H', self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack('!Q', self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(length) if length else b''
            if mask:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x8:
                raise EOFError('WebSocket close frame')
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            fragments.append(payload)
            if fin:
                return b''.join(fragments).decode('utf-8')

    def close(self):
        try:
            if not self._closed:
                self._closed = True
                self._send_frame(0x8, b'')
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class CDP:
    def __init__(self, ws, allowed_prefix):
        self.ws = ws
        self.allowed_prefix = allowed_prefix
        self._id = 0
        self._pending = {}
        self._lock = threading.Lock()
        self.requests = []
        self.blocked_requests = []
        self._closed = False
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _send_message(self, payload):
        with self._lock:
            self._id += 1
            ident = self._id
            payload['id'] = ident
            self.ws.send_text(json.dumps(payload))
        return ident

    def _send_nowait(self, method, params=None):
        self._send_message({'method': method, 'params': params or {}})

    def _allowed(self, url):
        if url.startswith(self.allowed_prefix + '/'):
            return True
        return url == self.allowed_prefix

    def _handle_event(self, message):
        if message.get('method') != 'Fetch.requestPaused':
            return
        params = message.get('params') or {}
        request_id = params.get('requestId')
        url = (params.get('request') or {}).get('url', '')
        self.requests.append(url)
        if self._allowed(url):
            self._send_nowait('Fetch.continueRequest', {'requestId': request_id})
            return
        self.blocked_requests.append(url)
        self._send_nowait('Fetch.failRequest', {
            'requestId': request_id, 'errorReason': 'Aborted'})

    def _read_loop(self):
        try:
            while not self._closed:
                text = self.ws.recv_text()
                message = json.loads(text)
                if 'id' in message:
                    with self._lock:
                        slot = self._pending.pop(message['id'], None)
                    if slot is not None:
                        slot['result'] = message.get('result', {})
                        slot['error'] = message.get('error')
                        slot['event'].set()
                else:
                    self._handle_event(message)
        except Exception:
            if not self._closed:
                with self._lock:
                    pending = list(self._pending.values())
                    self._pending.clear()
                for slot in pending:
                    slot['error'] = {'message': 'CDP connection closed'}
                    slot['event'].set()

    def call(self, method, params=None, timeout=20):
        event = threading.Event()
        slot = {'event': event, 'result': None, 'error': None}
        with self._lock:
            self._id += 1
            ident = self._id
            self._pending[ident] = slot
            payload = {'id': ident, 'method': method, 'params': params or {}}
            self.ws.send_text(json.dumps(payload))
        if not event.wait(timeout):
            with self._lock:
                self._pending.pop(ident, None)
            raise TimeoutError('CDP timeout for %s' % method)
        if slot['error']:
            raise RuntimeError('CDP error for %s: %s' % (method, slot['error']))
        return slot['result']

    def close(self):
        self._closed = True
        self.ws.close()


class Browser:
    def __init__(self, base_url):
        self.chrome = find_chrome()
        self.profile = tempfile.mkdtemp(prefix='bridge-control-test-')
        self.port = free_port()
        args = [
            self.chrome,
            '--headless=new',
            '--remote-debugging-port=%d' % self.port,
            '--remote-debugging-address=127.0.0.1',
            '--user-data-dir=' + self.profile,
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-gpu',
            '--disable-extensions',
            '--disable-component-update',
            '--disable-background-networking',
            '--disable-sync',
            '--disable-domain-reliability',
            '--metrics-recording-only',
            '--disable-features=Translate,OptimizationHints,MediaRouter,InterestFeedContentSuggestions,AutofillServerCommunication',
            '--window-size=1280,900',
            'about:blank',
        ]
        popen_kwargs = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
        if os.name == 'nt':
            popen_kwargs['creationflags'] = getattr(
                subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        else:
            popen_kwargs['start_new_session'] = True
        self.proc = subprocess.Popen(args, **popen_kwargs)
        page = None
        deadline = time.time() + 15
        last_error = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        'http://127.0.0.1:%d/json/list' % self.port, timeout=1) as response:
                    targets = json.loads(response.read().decode('utf-8'))
                for target in targets:
                    if target.get('type') == 'page' and target.get('webSocketDebuggerUrl'):
                        page = target
                        break
                if page:
                    break
            except Exception as error:
                last_error = error
                time.sleep(0.1)
        if not page:
            self.close()
            raise RuntimeError('Chrome DevTools target unavailable: %s' % last_error)
        ws_url = urlsplit(page['webSocketDebuggerUrl'])
        ws_path = ws_url.path + (('?' + ws_url.query) if ws_url.query else '')
        self.ws = WebSocket(ws_url.hostname, ws_url.port, ws_path)
        self.cdp = CDP(self.ws, base_url)
        self.cdp.call('Page.enable')
        self.cdp.call('Runtime.enable')
        self.cdp.call('Network.enable')
        self.cdp.call('Fetch.enable', {'patterns': [{'urlPattern': '*'}]})

    def evaluate(self, expression, await_promise=False):
        result = self.cdp.call('Runtime.evaluate', {
            'expression': expression,
            'returnByValue': True,
            'awaitPromise': await_promise,
        })
        if result.get('exceptionDetails'):
            details = result['exceptionDetails']
            description = ((details.get('exception') or {}).get('description')
                           or details.get('text') or 'JavaScript exception')
            raise AssertionError(description)
        return (result.get('result') or {}).get('value')

    def close(self):
        try:
            if getattr(self, 'cdp', None):
                self.cdp.close()
        except Exception:
            pass
        try:
            if getattr(self, 'proc', None) and self.proc.poll() is None:
                if os.name == 'nt':
                    subprocess.run(
                        ['taskkill', '/PID', str(self.proc.pid), '/T', '/F'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=8)
                    try:
                        self.proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                elif hasattr(os, 'killpg'):
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                    try:
                        self.proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                        self.proc.wait(timeout=2)
                else:
                    self.proc.terminate()
                    self.proc.wait(timeout=4)
        except Exception:
            pass
        try:
            shutil.rmtree(getattr(self, 'profile', ''), ignore_errors=True)
        except Exception:
            pass


def find_chrome():
    env = os.environ.get('CHROME_BINARY')
    candidates = [
        env,
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Chromium.app/Contents/MacOS/Chromium',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        shutil.which('google-chrome'),
        shutil.which('google-chrome-stable'),
        shutil.which('chromium'),
        shutil.which('chromium-browser'),
        shutil.which('chrome'),
        shutil.which('msedge'),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError('Chrome/Chromium not found for simulated control page tests')


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class PageHarness:
    def __init__(self, browser, backend, server):
        self.browser = browser
        self.cdp = browser.cdp
        self.backend = backend
        self.server = server
        self.run_number = 0

    def evaluate(self, expression, await_promise=False):
        return self.browser.evaluate(expression, await_promise)

    def wait_js(self, expression, timeout=5.0, timeout_message=None):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = self.evaluate(expression)
                if last:
                    return last
            except AssertionError as error:
                last = str(error)
            time.sleep(0.04)
        raise AssertionError(timeout_message or
                             'Timed out waiting for JS: %s (last=%r)' % (expression, last))

    def open_fresh(self):
        self.run_number += 1
        search = '?run=%d' % self.run_number
        self.cdp.call('Page.navigate', {'url': self.server.base_url + '/control' + search})
        self.wait_js(
            "(location.search === %s) && document.readyState === 'complete' && "
            "!!document.getElementById('connectBtn')" % json.dumps(search),
            timeout=8, timeout_message='Page did not load')

    def login(self):
        self.evaluate(
            "document.getElementById('tokenInput').value = %s;"
            "document.getElementById('connectBtn').click();" % json.dumps(FAKE_TOKEN))
        self.wait_js(
            "!document.getElementById('app').hidden && "
            "document.getElementById('login').hidden === true",
            timeout=6, timeout_message='Login did not complete')

    def fresh_login(self, configure=None):
        self.open_fresh()
        self.backend.reset()
        if configure:
            configure(self.backend)
        self.login()

    def text(self, element_id):
        return self.evaluate(
            "document.getElementById(%s).textContent" % json.dumps(element_id))

    def notice_text(self):
        return self.evaluate(
            "(function(){var e=document.getElementById('stopNotice');"
            "return {hidden:e.hidden, text:e.textContent, cls:e.className};})()")

    def toast_text(self):
        return self.evaluate(
            "(function(){var e=document.getElementById('toast');"
            "return {hidden:e.hidden, text:e.textContent, cls:e.className};})()")

    def click(self, selector):
        self.evaluate(
            "(function(){var e=document.querySelector(%s);"
            "if(!e) throw new Error('missing '+%s); e.click();})()" %
            (json.dumps(selector), json.dumps(selector)))

    def key_event(self, kind, key, code, vk, auto_repeat=False):
        params = {
            'type': kind,
            'key': key,
            'code': code,
            'windowsVirtualKeyCode': vk,
            'nativeVirtualKeyCode': vk,
        }
        if auto_repeat:
            params['autoRepeat'] = True
        self.cdp.call('Input.dispatchKeyEvent', params)

    def assert_true(self, condition, message):
        if not condition:
            raise AssertionError(message)


class Scenarios:
    def __init__(self, harness, browser):
        self.h = harness
        self.browser = browser
        self.backend = harness.backend
        self.tests = []

    def test(self, name):
        def decorator(function):
            self.tests.append((name, function))
            return function
        return decorator

    def run(self, selected=None):
        failures = []
        for name, function in self.tests:
            if selected and selected not in name:
                continue
            try:
                function()
                print('ok   %s' % name)
            except Exception:
                failures.append(name)
                print('FAIL %s' % name)
                traceback.print_exc()
                try:
                    print('  stopNotice=%r toast=%r' % (
                        self.h.notice_text(), self.h.toast_text()))
                except Exception:
                    pass
        print('\n%d/%d scenarios passed' % (
            len([1 for n, _ in self.tests if not selected or selected in n]) - len(failures),
            len([1 for n, _ in self.tests if not selected or selected in n])))
        return 0 if not failures else 1


def make_scenarios(harness, browser, backend, server):
    scenarios = Scenarios(harness, browser)
    scenarios.backend = backend
    scenarios.server = server
    attach_scenarios(scenarios)
    attach_touch_layout_scenarios(scenarios)
    attach_stop_scenarios(scenarios)
    attach_keyboard_scenarios(scenarios)
    attach_catalog_scenarios(scenarios)
    attach_camera_scenarios(scenarios)
    attach_preview_scenarios(scenarios)
    attach_pairing_scenarios(scenarios)
    attach_plain_login_scenarios(scenarios)
    attach_night_scenarios(scenarios)
    attach_reticule_scenarios(scenarios)
    return scenarios


def attach_scenarios(scenarios):
    @scenarios.test('site: read-only coordinates display and unavailable state')
    def site_display():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('mountSite').textContent.includes('31.2150')")
        text = h.text('mountSite')
        assert 'N' in text and 'E' in text and 'ASCOM' in text, text
        assert h.evaluate("document.getElementById('mountSite').tagName") == 'STRONG'
        assert h.evaluate("document.querySelectorAll('#mountSite input, #mountSite button').length") == 0
        assert not any('site' in entry['command'].lower() for entry in b.commands()), b.commands()
        h.fresh_login(configure=lambda bk: bk.mount.update(site={
            'selected': True, 'available': False,
            'error': 'site_unavailable', 'reason': 'Mount site latitude/longitude is unavailable',
        }))
        h.wait_js("document.getElementById('mountSite').textContent.includes('站点位置不可用')")
        assert not any('site' in entry['command'].lower() for entry in b.commands()), b.commands()

    @scenarios.test('smoke: page boots with fake backend')
    def smoke():
        h = scenarios.h
        h.fresh_login()
        h.wait_js("document.getElementById('cameraName').textContent.includes('FakeCam')")
        assert h.text('exposureRead').strip().startswith('100')
        assert h.backend.count('camera.get') >= 1
        assert h.backend.count('mount.status') >= 1
        assert all(url.startswith(h.server.base_url + '/')
                   for url in h.cdp.requests), h.cdp.requests
        assert h.cdp.blocked_requests == [], h.cdp.blocked_requests
        assert any(url.endswith('/control?run=1') for url in h.cdp.requests), h.cdp.requests
        assert any(url.endswith('/api/command') for url in h.cdp.requests), h.cdp.requests




def attach_touch_layout_scenarios(scenarios):
    h = scenarios.h

    @scenarios.test('1C: long-press menus and selection are suppressed outside inputs')
    def touch_guard():
        h.open_fresh()
        results = h.evaluate("""(function(){
          var heading = document.querySelector('.login-card h1');
          var input = document.getElementById('tokenInput');
          function fire(el, type){
            var ev = type === 'contextmenu'
              ? new MouseEvent(type, {bubbles:true, cancelable:true, button:2})
              : new Event(type, {bubbles:true, cancelable:true});
            return el.dispatchEvent(ev);
          }
          return {
            headingContext: fire(heading, 'contextmenu'),
            inputContext: fire(input, 'contextmenu'),
            headingSelect: fire(heading, 'selectstart'),
            inputSelect: fire(input, 'selectstart'),
            headingDrag: fire(heading, 'dragstart'),
            inputDrag: fire(input, 'dragstart'),
            bodySelect: getComputedStyle(document.body).userSelect,
            inputSelectStyle: getComputedStyle(input).userSelect
          };
        })()""")
        assert results['headingContext'] is False, results
        assert results['headingSelect'] is False, results
        assert results['headingDrag'] is False, results
        assert results['bodySelect'] == 'none', results
        assert results['inputContext'] is True, results
        assert results['inputSelect'] is True, results
        assert results['inputDrag'] is True, results
        assert results['inputSelectStyle'] == 'text', results

        h.fresh_login()
        results = h.evaluate("""(function(){
          var card = document.querySelector('.area-camera h2');
          var search = document.getElementById('catalogSearch');
          var diag = document.getElementById('diagText');
          var logo = document.querySelector('.header-logo');
          function fire(el, type){
            var ev = type === 'contextmenu'
              ? new MouseEvent(type, {bubbles:true, cancelable:true, button:2})
              : new Event(type, {bubbles:true, cancelable:true});
            return el.dispatchEvent(ev);
          }
          return {
            cardContext: fire(card, 'contextmenu'),
            cardSelect: fire(card, 'selectstart'),
            logoDrag: fire(logo, 'dragstart'),
            searchContext: fire(search, 'contextmenu'),
            searchSelect: fire(search, 'selectstart'),
            diagContext: fire(diag, 'contextmenu'),
            diagSelect: fire(diag, 'selectstart'),
            cardSelectStyle: getComputedStyle(card).userSelect,
            searchSelectStyle: getComputedStyle(search).userSelect,
            diagSelectStyle: getComputedStyle(diag).userSelect
          };
        })()""")
        assert results['cardContext'] is False, results
        assert results['cardSelect'] is False, results
        assert results['logoDrag'] is False, results
        assert results['cardSelectStyle'] == 'none', results
        assert results['searchContext'] is True, results
        assert results['searchSelect'] is True, results
        assert results['searchSelectStyle'] == 'text', results
        assert results['diagContext'] is True, results
        assert results['diagSelect'] is True, results
        assert results['diagSelectStyle'] == 'text', results

    @scenarios.test('1C: SharpCap card sits directly below camera card')
    def sharpcap_below_camera():
        h.fresh_login()
        geometry_js = """(function(){
          function box(sel){
            var r = document.querySelector(sel).getBoundingClientRect();
            return {left:r.left, right:r.right, top:r.top, bottom:r.bottom};
          }
          var root = document.documentElement;
          return {
            camera: box('.area-camera'),
            features: box('.area-features'),
            binning: box('.area-binning'),
            catalog: box('.area-catalog'),
            parent: document.querySelector('.area-camera').parentElement.className,
            featureParent: document.querySelector('.area-features').parentElement.className,
            scrollWidth: root.scrollWidth,
            clientWidth: root.clientWidth
          };
        })()"""
        try:
            for width, height, mobile in ((1280, 900, False), (640, 900, True), (390, 844, True)):
                h.cdp.call('Emulation.setDeviceMetricsOverride', {
                    'width': width, 'height': height,
                    'deviceScaleFactor': 1, 'mobile': mobile})
                time.sleep(0.15)
                g = h.evaluate(geometry_js)
                label = 'w%d' % width
                assert g['parent'] == 'column col-camera', (label, g)
                assert g['featureParent'] == 'column col-camera', (label, g)
                gap = g['features']['top'] - g['camera']['bottom']
                assert gap >= -1, (label, gap, g)
                assert g['binning']['top'] >= g['features']['bottom'] - 1, (label, g)
                assert g['scrollWidth'] <= g['clientWidth'] + 1, (label, g)
                if width >= 1000 or width <= 599:
                    assert gap <= 20, (label, gap, g)
                if width >= 1000:
                    assert abs(g['features']['left'] - g['camera']['left']) <= 1, (label, g)
                    assert abs(g['features']['right'] - g['camera']['right']) <= 1, (label, g)
                else:
                    catalog_gap = g['catalog']['top'] - g['features']['bottom']
                    assert 0 <= catalog_gap <= 20, (label, catalog_gap, g)
                    assert g['catalog']['left'] <= g['features']['left'] + 1, (label, g)
                    assert g['catalog']['right'] >= g['features']['right'] - 1, (label, g)
        finally:
            h.cdp.call('Emulation.clearDeviceMetricsOverride')

    @scenarios.test('1C: scrollbar uses wider themed WebKit rules')
    def scrollbar_rules():
        h.fresh_login()
        result = h.evaluate("""(function(){
          var rootStyle = getComputedStyle(document.documentElement);
          var hasRule = false;
          for (var i = 0; i < document.styleSheets.length; i++) {
            var rules = [];
            try { rules = document.styleSheets[i].cssRules || []; } catch (e) {}
            for (var j = 0; j < rules.length; j++) {
              if (rules[j].selectorText &&
                  rules[j].selectorText.indexOf('::-webkit-scrollbar-thumb') >= 0) {
                hasRule = true;
              }
            }
          }
          return {
            size: rootStyle.getPropertyValue('--scrollbar-size').trim(),
            track: rootStyle.getPropertyValue('--scrollbar-track').trim(),
            thumb: rootStyle.getPropertyValue('--scrollbar-thumb').trim(),
            hasRule: hasRule
          };
        })()""")
        assert result['size'] == '22px', result
        assert result['hasRule'] is True, result
        assert result['track'] and result['thumb'], result
        h.evaluate("document.documentElement.setAttribute('data-compact','true')")
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-size').trim()") == '18px'
        h.evaluate("document.documentElement.removeAttribute('data-compact')")
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-size').trim()") == '22px'
        h.evaluate("document.documentElement.setAttribute('data-theme','red')")
        red_track = h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-track').trim()")
        assert red_track != result['track'], red_track
        h.evaluate("document.documentElement.removeAttribute('data-theme')")

def attach_stop_scenarios(scenarios):
    h = scenarios.h
    b = scenarios.backend

    @scenarios.test('1A: stopped=false never claims motion stopped')
    def stop_false():
        h.fresh_login()
        b.hooks['mount.stop'] = lambda c, p, bk: {
            'state': 'stopping', 'stopped': False,
            'identity': copy.deepcopy(bk.mount['identity']),
        }
        def status_moving(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            snap = copy.deepcopy(bk.mount)
            snap['state']['slewing'] = True
            return {'state': 'idle', 'mount': snap, 'jog': fake_idle_jog()}
        b.hooks['mount.status'] = status_moving
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('停止未确认')",
                  timeout=6)
        notice = h.notice_text()
        assert '停止未确认' in notice['text'], notice
        assert '已停止移动' not in notice['text'], notice
        assert '已停止移动' not in h.toast_text()['text'], h.toast_text()
        assert h.evaluate("document.getElementById('jogStop').disabled") is False
        assert b.count('mount.tracking.set') == 0

    @scenarios.test('1A: bounded follow-up status confirms and clears notice')
    def stop_follow_up():
        h.fresh_login()
        calls = {'n': 0}
        b.hooks['mount.stop'] = lambda c, p, bk: {
            'state': 'stopping', 'stopped': False,
            'identity': copy.deepcopy(bk.mount['identity']),
        }
        def status_seq(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            calls['n'] += 1
            snap = copy.deepcopy(bk.mount)
            snap['state']['slewing'] = calls['n'] <= 2
            return {'state': 'idle', 'mount': snap, 'jog': fake_idle_jog()}
        b.hooks['mount.status'] = status_seq
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('等待底座确认停止')",
                  timeout=1)
        h.wait_js("document.getElementById('stopNotice').hidden && "
                  "document.getElementById('toast').textContent.includes('已停止移动')",
                  timeout=5)
        assert 3 <= calls['n'] <= 6, calls

    @scenarios.test('1A: changed mount identity cannot confirm stop')
    def stop_identity_changed():
        h.fresh_login()
        changed = fake_identity('Other')
        snap = fake_mount(prefix='Other')
        b.hooks['mount.stop'] = lambda c, p, bk: {
            'state': 'cancelled', 'stopped': True,
            'identity': copy.deepcopy(changed), 'mount': copy.deepcopy(snap),
        }
        def status_changed(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            return {'state': 'idle', 'mount': copy.deepcopy(snap),
                    'jog': fake_idle_jog()}
        b.hooks['mount.status'] = status_changed
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('底座设备已变化或无法匹配')",
                  timeout=6)
        assert '已停止移动' not in h.toast_text()['text']
        assert '已停止移动' not in h.notice_text()['text']

    @scenarios.test('1A: missing identity cannot confirm stop')
    def stop_identity_missing():
        h.fresh_login()
        snap = fake_mount()
        snap['identity'] = {}
        b.hooks['mount.stop'] = lambda c, p, bk: {
            'state': 'cancelled', 'stopped': True,
        }
        def status_missing(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            return {'state': 'idle', 'mount': copy.deepcopy(snap),
                    'jog': fake_idle_jog()}
        b.hooks['mount.status'] = status_missing
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('缺少设备身份信息，无法确认已停止')",
                  timeout=6)
        assert '已停止移动' not in h.toast_text()['text']

    @scenarios.test('1A: missing stop result cannot confirm stop')
    def stop_missing_result():
        h.fresh_login()
        b.hooks['mount.stop'] = lambda c, p, bk: {}
        def status_error(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            raise FakeCommandError('busy', 'fake busy')
        b.hooks['mount.status'] = status_error
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('停止未确认')",
                  timeout=6)
        assert '已停止移动' not in h.toast_text()['text']
        assert '已停止移动' not in h.notice_text()['text']

    @scenarios.test('1A: stop timeout shows timeout detail and no success')
    def stop_timeout():
        h.fresh_login()
        def stop_timeout_hook(c, p, bk):
            raise FakeCommandError('timeout', 'fake timeout')
        b.hooks['mount.stop'] = stop_timeout_hook
        def status_moving(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            snap = copy.deepcopy(bk.mount)
            snap['state']['slewing'] = True
            return {'state': 'idle', 'mount': snap, 'jog': fake_idle_jog()}
        b.hooks['mount.status'] = status_moving
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('停止请求超时')",
                  timeout=6)
        assert '已停止移动' not in h.toast_text()['text']

    @scenarios.test('1A: stop_pending keeps stop retryable and retry confirms')
    def stop_pending_retry():
        h.fresh_login()
        h.evaluate(
            "(function(){var b=document.querySelector('.jog[data-axis=\"ra\"][data-direction=\"1\"]');" 
            "b.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:81," 
            "pointerType:'touch',isPrimary:true,button:0,clientX:10,clientY:10}));})()")
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        lease = b.jog['lease_id']
        stop_calls = {'n': 0}
        def jog_stop_hook(c, p, bk):
            stop_calls['n'] += 1
            if stop_calls['n'] == 1:
                raise FakeCommandError('jog_stop_pending', 'pending')
            return {'state': 'idle', 'stopped': True,
                    'identity': copy.deepcopy(bk.mount['identity'])}
        def status_pending(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            with bk.lock:
                bk.jog = {'state': 'stop_pending', 'stop_pending': True,
                          'lease_id': lease, 'last_stop_error': {'code': 'fake'}}
                snap = copy.deepcopy(bk.mount)
                jog = copy.deepcopy(bk.jog)
            return {'state': 'idle', 'mount': snap, 'jog': jog}
        b.hooks['mount.jog.stop'] = jog_stop_hook
        b.hooks['mount.status'] = status_pending
        h.click('#jogStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('停止未确认')",
                  timeout=6)
        assert h.evaluate("document.getElementById('jogStop').disabled") is False
        assert '已停止移动' not in h.toast_text()['text']
        # Retry with explicit evidence.
        b.hooks.pop('mount.jog.stop', None)
        b.hooks.pop('mount.status', None)
        h.click('#jogStop')
        h.wait_js("document.getElementById('stopNotice').hidden && "
                  "document.getElementById('toast').textContent.includes('已停止移动')",
                  timeout=4)
        assert stop_calls['n'] >= 1
        assert b.count('mount.jog.stop') >= 2

    @scenarios.test('1A: offline stop is unconfirmed and online does not clear notice')
    def stop_offline():
        h.fresh_login()
        h.evaluate(
            "document.querySelector('.jog[data-axis=\"dec\"][data-direction=\"1\"]').focus()")
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/DEC|租约/)", timeout=3)
        h.evaluate(
            "Object.defineProperty(navigator,'onLine',{get:function(){return false;},configurable:true});"
            "window.dispatchEvent(new Event('offline'));")
        h.key_event('keyUp', 'Enter', 'Enter', 13)
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('网络已断开，请检查底座')",
                  timeout=4)
        assert '已停止移动' not in h.notice_text()['text']
        assert '已停止移动' not in h.toast_text()['text']
        heartbeats = b.count('mount.jog.heartbeat')
        time.sleep(0.9)
        assert b.count('mount.jog.heartbeat') == heartbeats
        # Coming back online must not synthesize a confirmed-stop state.
        h.evaluate(
            "Object.defineProperty(navigator,'onLine',{get:function(){return true;},configurable:true});"
            "window.dispatchEvent(new Event('online'));")
        time.sleep(0.3)
        assert h.notice_text()['hidden'] is False
        assert '停止未确认' in h.notice_text()['text']

    @scenarios.test('1A: late result from superseded stop does not clear notice')
    def stop_late_superseded():
        h.fresh_login()
        release_first = threading.Event()
        first_entered = threading.Event()
        calls = {'n': 0}
        def stop_hook(c, p, bk):
            calls['n'] += 1
            if calls['n'] == 1:
                first_entered.set()
                release_first.wait(6)
                snap = copy.deepcopy(bk.mount)
                snap['state']['slewing'] = False
                return {'state': 'cancelled', 'stopped': True,
                        'identity': copy.deepcopy(snap['identity']),
                        'mount': snap}
            return {'state': 'stopping', 'stopped': False,
                    'identity': copy.deepcopy(bk.mount['identity'])}
        def status_moving(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            snap = copy.deepcopy(bk.mount)
            snap['state']['slewing'] = True
            return {'state': 'idle', 'mount': snap, 'jog': fake_idle_jog()}
        b.hooks['mount.stop'] = stop_hook
        b.hooks['mount.status'] = status_moving
        h.click('#headerStop')
        assert first_entered.wait(2), 'first stop did not reach fake backend'
        h.click('#headerStop')
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('停止未确认')",
                  timeout=5)
        release_first.set()
        time.sleep(0.5)
        assert h.notice_text()['hidden'] is False
        assert '停止未确认' in h.notice_text()['text']
        assert '已停止移动' not in h.toast_text()['text']

    @scenarios.test('1A: stale poll status is rejected after direct stop confirmation')
    def stop_stale_poll():
        poll_entered = threading.Event()
        poll_release = threading.Event()
        calls = {'n': 0}
        def status_hook(c, p, bk):
            if p.get('job_id'):
                return bk.default_command(c, p)
            calls['n'] += 1
            if calls['n'] == 1:
                return bk.default_command(c, p)
            if calls['n'] == 2:
                poll_entered.set()
                poll_release.wait(6)
                snap = copy.deepcopy(bk.mount)
                snap['state']['slewing'] = True
                snap['state']['ra_hours'] = 1.234
                return {'state': 'idle', 'mount': snap, 'jog': fake_idle_jog()}
            return bk.default_command(c, p)
        h.fresh_login(configure=lambda bk: bk.hooks.__setitem__('mount.status', status_hook))
        assert poll_entered.wait(4), 'poll mount.status did not start'
        # Direct stop evidence: matching identity, stopped=true, not slewing.
        h.click('#headerStop')
        h.wait_js("document.getElementById('stopNotice').hidden && "
                  "document.getElementById('toast').textContent.includes('已停止移动')",
                  timeout=3)
        poll_release.set()
        time.sleep(0.5)
        state_text = h.text('mountState')
        assert '静止' in state_text, state_text
        assert '移动中' not in state_text, state_text
        assert '1.234' not in state_text, state_text
        assert '1.234' not in h.text('mountNote'), h.text('mountNote')



def attach_keyboard_scenarios(scenarios):
    h = scenarios.h
    b = scenarios.backend

    def jog_focus():
        h.evaluate(
            "document.querySelector('.jog[data-axis=\"ra\"][data-direction=\"1\"]').focus()")

    @scenarios.test('1B: keyboard hold stops on Tab and ignores key repeat')
    def keyboard_tab_repeat():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        lease = b.jog['lease_id']
        h.evaluate(
            "document.activeElement.dispatchEvent(new KeyboardEvent('keydown',"
            "{key:'Enter',bubbles:true,cancelable:true,repeat:true}))")
        time.sleep(0.2)
        assert b.count('mount.jog.start') == 1
        h.key_event('rawKeyDown', 'Tab', 'Tab', 9)
        h.key_event('keyUp', 'Tab', 'Tab', 9)
        h.wait_js(
            "document.activeElement !== document.querySelector('.jog[data-axis=\"ra\"][data-direction=\"1\"]')",
            timeout=1, timeout_message='Tab did not move focus')
        stop_entry, _ = b.wait_command('mount.jog.stop', timeout=3)
        assert stop_entry['params'].get('lease_id') == lease, stop_entry
        h.key_event('keyUp', 'Enter', 'Enter', 13)
        heartbeats = b.count('mount.jog.heartbeat')
        time.sleep(0.9)
        assert b.count('mount.jog.heartbeat') == heartbeats
        assert h.text('jogState').strip() == '未移动', h.text('jogState')

    @scenarios.test('1B: captured global keyup releases only matching held key')
    def keyboard_global_keyup():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        h.evaluate(
            "document.body.dispatchEvent(new KeyboardEvent('keyup',{key:'a',bubbles:true}))")
        time.sleep(0.2)
        assert b.count('mount.jog.stop') == 0
        h.evaluate(
            "document.body.dispatchEvent(new KeyboardEvent('keyup',{key:'Enter',bubbles:true}))")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)

    @scenarios.test('1B: button blur/focusout releases held keyboard jog')
    def keyboard_blur():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        h.evaluate("document.activeElement.blur()")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)

    @scenarios.test('1B: window blur and hidden page release held keyboard jog')
    def window_blur_and_hidden():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        h.evaluate("window.dispatchEvent(new Event('blur'))")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)
        h.wait_js("document.getElementById('stopNotice').hidden", timeout=2)
        # Fresh hold, then page hidden.
        before = b.count('mount.jog.stop')
        h.open_fresh()
        h.login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        h.evaluate(
            "Object.defineProperty(document,'hidden',{get:function(){return true;},configurable:true});"
            "document.dispatchEvent(new Event('visibilitychange'));")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)

    @scenarios.test('1B: disabling jog button while held stops the lease')
    def disabled_release():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        with b.lock:
            b.mount['identity']['allowed'] = False
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)
        h.wait_js("document.querySelector('.jog[data-axis=\"ra\"][data-direction=\"1\"]').disabled", timeout=3)

    @scenarios.test('1B: late start lease after release is stopped without heartbeat')
    def late_lease():
        h.fresh_login()
        entered = threading.Event()
        release = threading.Event()
        def start_hook(c, p, bk):
            entered.set()
            release.wait(6)
            result = {
                'state': 'moving', 'lease_id': 'late-lease-1', 'axis': p.get('axis'),
                'direction': p.get('direction'), 'rate_deg_s': 1.0,
                'remaining_seconds': 5.0, 'stop_pending': False,
                'mount': copy.deepcopy(bk.mount),
            }
            return result
        b.hooks['mount.jog.start'] = start_hook
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        assert entered.wait(2), 'start request did not reach fake backend'
        h.evaluate(
            "document.body.dispatchEvent(new KeyboardEvent('keyup',{key:'Enter',bubbles:true}))")
        time.sleep(0.15)
        release.set()
        entry, _ = b.wait_command(
            'mount.jog.stop',
            predicate=lambda params: params.get('lease_id') == 'late-lease-1',
            timeout=4)
        assert entry['params']['lease_id'] == 'late-lease-1'
        time.sleep(1.0)
        assert b.count('mount.jog.heartbeat') == 0, b.commands('mount.jog.heartbeat')
        assert b.count('mount.jog.start') == 1
        h.key_event('keyUp', 'Enter', 'Enter', 13)

    @scenarios.test('1B: pointer slip-out, touch release, and second finger preserved')
    def pointer_behaviour():
        h.fresh_login()
        def rect(selector):
            return h.evaluate(
                "(function(){var r=document.querySelector(%s).getBoundingClientRect();"
                "return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,"
                "x:r.left+r.width/2,y:r.top+r.height/2};})()" % json.dumps(selector))
        selector = '.jog[data-axis="ra"][data-direction="1"]'
        r = rect(selector)
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:51,"
            "pointerType:'touch',isPrimary:true,button:0,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector), r['x'], r['y']))
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        # Touch-first mode allows 20px of finger drift; 15px outside must not stop.
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:51,"
            "pointerType:'touch',isPrimary:true,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector), r['right'] + 15, r['y']))
        time.sleep(0.15)
        assert b.count('mount.jog.stop') == 0, b.commands()
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:51,"
            "pointerType:'touch',isPrimary:true,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector), r['right'] + 30, r['y']))
        b.wait_command('mount.jog.stop', timeout=3)
        time.sleep(0.2)
        assert b.count('mount.jog.stop') == 1
        # Second touch: moving slightly inside the button must not stop it;
        # a non-primary second finger must not start a second jog.
        selector2 = '.jog[data-axis="dec"][data-direction="-1"]'
        r2 = rect(selector2)
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:52,"
            "pointerType:'touch',isPrimary:true,button:0,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector2), r2['x'], r2['y']))
        b.wait_command('mount.jog.start', after=1, timeout=3)
        h.wait_js("document.getElementById('jogState').textContent.match(/DEC|租约/)", timeout=3)
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:52,"
            "pointerType:'touch',isPrimary:true,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector2), r2['x'] + 2, r2['y'] + 2))
        time.sleep(0.15)
        assert b.count('mount.jog.stop') == 1
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:53,"
            "pointerType:'touch',isPrimary:false,button:0,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector2), r2['x'], r2['y']))
        time.sleep(0.15)
        assert b.count('mount.jog.start') == 2
        # A global keyboard keyup must not release a pointer-owned jog.
        h.evaluate(
            "document.body.dispatchEvent(new KeyboardEvent('keyup',{key:'Enter',bubbles:true}))")
        time.sleep(0.15)
        assert b.count('mount.jog.stop') == 1
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:52,"
            "pointerType:'touch',isPrimary:true,button:0,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector2), r2['x'], r2['y']))
        b.wait_command('mount.jog.stop', after=1, timeout=3)
        heartbeats = b.count('mount.jog.heartbeat')
        time.sleep(0.9)
        assert b.count('mount.jog.heartbeat') == heartbeats



    @scenarios.test('1B: compact mode keeps stricter slip-out boundary')
    def compact_pointer():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.evaluate("document.documentElement.setAttribute('data-compact','true')")
        selector = '.jog[data-axis="ra"][data-direction="1"]'
        r = h.evaluate(
            "(function(){var r=document.querySelector(%s).getBoundingClientRect();"
            "return {right:r.right,x:r.left+r.width/2,y:r.top+r.height/2};})()" %
            json.dumps(selector))
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:61,"
            "pointerType:'touch',isPrimary:true,button:0,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector), r['x'], r['y']))
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/RA|租约/)", timeout=3)
        h.evaluate(
            "(function(){var b=document.querySelector(%s);"
            "b.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:61,"
            "pointerType:'touch',isPrimary:true,clientX:%f,clientY:%f}));})()" %
            (json.dumps(selector), r['right'] + 12, r['y']))
        b.wait_command('mount.jog.stop', timeout=3)
        h.evaluate("document.documentElement.removeAttribute('data-compact')")


def attach_catalog_scenarios(scenarios):
    h = scenarios.h
    b = scenarios.backend

    @scenarios.test('1C: search input/kind change clears stale DOM, selection, and late query')
    def catalog_stale():
        h.fresh_login()
        first_entered = threading.Event()
        first_release = threading.Event()
        third_entered = threading.Event()
        third_release = threading.Event()
        calls = {'n': 0}
        def query_hook(c, p, bk):
            calls['n'] += 1
            n = calls['n']
            if n == 1:
                first_entered.set()
                first_release.wait(6)
                return {'targets': [copy.deepcopy(bk.catalog_targets[0])]}
            if n == 2:
                return {'targets': [copy.deepcopy(bk.catalog_targets[1])]}
            third_entered.set()
            third_release.wait(6)
            return {'targets': [copy.deepcopy(bk.catalog_targets[0])]}
        b.hooks['catalog.query'] = query_hook

        def set_search(value):
            h.evaluate(
                "(function(){var e=document.getElementById('catalogSearch');"
                "e.value=%s; e.dispatchEvent(new Event('input',{bubbles:true}));})()" %
                json.dumps(value))
        def row_count():
            return h.evaluate("document.querySelectorAll('#catalogResults .result').length")

        set_search('M42')
        h.click('#catalogSearchBtn')
        assert first_entered.wait(3), 'first catalog query did not start'
        set_search('M43')
        assert row_count() == 0
        first_release.set()
        time.sleep(0.35)
        assert row_count() == 0
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert h.text('targetInfo').strip() == ''

        h.click('#catalogSearchBtn')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1",
                  timeout=3)
        assert 'M43' in h.text('catalogResults')
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        assert 'M43' in h.text('targetInfo')

        h.evaluate(
            "(function(){var k=document.getElementById('catalogKind');"
            "k.value='star'; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
        assert row_count() == 0
        assert h.text('targetInfo').strip() == ''
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert third_entered.wait(3), 'direct star query did not start'
        assert calls['n'] == 3, calls
        h.evaluate(
            "(function(){var k=document.getElementById('catalogKind');"
            "k.value=''; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
        third_release.set()
        time.sleep(0.35)
        assert row_count() == 0
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True

    @scenarios.test('solar: dynamic target refreshes coordinates immediately before GoTo')
    def solar_dynamic_refresh():
        def configure(bk):
            bk.mount = fake_mount(tracking=True)
        h.fresh_login(configure=configure)
        h.evaluate(
            "(function(){var k=document.getElementById('catalogKind');"
            "k.value='solar-system'; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        assert h.evaluate("document.getElementById('catalogSearch').disabled") is True
        assert '刷新列表' in h.text('catalogSearchBtn'), h.text('catalogSearchBtn')
        assert any(call['params'].get('with_altitude') is True and
                   call['params'].get('kinds') == ['solar-system']
                   for call in b.commands('catalog.query')), b.commands('catalog.query')
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        with b.lock:
            b.solar_targets[0]['ra_deg'] = 190.0
            b.solar_targets[0]['dec_deg'] = 12.5
            b.solar_targets[0]['position_time_utc'] = '2026-12-15T12:05:00Z'
        h.click('#gotoSelected')
        entry, _ = b.wait_command('mount.goto', timeout=4)
        params = entry['params']
        assert abs(params['ra_hours'] - (190.0 / 15.0)) < 1e-6, params
        assert abs(params['dec_deg'] - 12.5) < 1e-6, params
        solar_calls = b.commands('catalog.query')
        assert any(call['params'].get('id') == 'Mars' and
                   call['params'].get('kinds') == ['solar-system'] for call in solar_calls), solar_calls
        goto_time = [i for i, call in enumerate(b.commands()) if call['command'] == 'mount.goto'][0]
        refresh_time = max(i for i, call in enumerate(b.commands())
                           if call['command'] == 'catalog.query' and
                           call['params'].get('id') == 'Mars' and
                           call['params'].get('kinds') == ['solar-system'])
        assert refresh_time < goto_time
        assert 'GoTo Mars' in h.text('targetInfo'), h.text('targetInfo')
        assert '12.6667' in h.text('targetInfo') and '12.500' in h.text('targetInfo'), h.text('targetInfo')

    @scenarios.test('catalog: all four direct lists load without input and disable low targets')
    def catalog_direct_altitude_lists():
        def configure(bk):
            bk.catalog_targets[0]['altitude_deg'] = 60.0
            bk.catalog_targets[1]['altitude_deg'] = 10.0
            bk.catalog_targets[2]['altitude_deg'] = 42.0
            bk.catalog_targets[3]['altitude_deg'] = 11.0
            bk.solar_targets = [
                {'id': 'Mars', 'name': 'Mars', 'type': 'Planet', 'kind': 'solar-system',
                 'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
                 'source': 'SharpCap Solar System', 'dynamic': True,
                 'position_time_utc': '2026-12-15T12:00:00Z', 'altitude_deg': 55.0},
                {'id': 'Pluto', 'name': 'Pluto', 'type': 'Planet', 'kind': 'solar-system',
                 'ra_deg': 200.0, 'dec_deg': -20.0, 'epoch': 'J2000',
                 'source': 'SharpCap Solar System', 'dynamic': True,
                 'position_time_utc': '2026-12-15T12:00:00Z', 'altitude_deg': 12.0},
            ]
        h.fresh_login(configure=configure)

        def set_kind(kind):
            h.evaluate(
                "(function(){var k=document.getElementById('catalogKind');"
                "k.value=%s; k.dispatchEvent(new Event('change',{bubbles:true}));})()" %
                json.dumps(kind))

        def rows():
            return h.evaluate(
                "Array.from(document.querySelectorAll('#catalogResults .result')).map(function(b){"
                "return {name:(b.querySelector('.name')||{}).textContent||'',"
                "meta:(b.querySelector('.meta')||{}).textContent||'',disabled:b.disabled};})")

        # Solar System: kind change auto-loads the list; input is disabled.
        set_kind('solar-system')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 2", timeout=3)
        assert h.evaluate("document.getElementById('catalogSearch').disabled") is True
        assert '刷新列表' in h.text('catalogSearchBtn'), h.text('catalogSearchBtn')
        solar_rows = rows()
        assert solar_rows[0]['name'] == 'Mars' and solar_rows[0]['disabled'] is False, solar_rows
        assert '高度 55.0°' in solar_rows[0]['meta'], solar_rows[0]
        assert solar_rows[1]['name'] == 'Pluto' and solar_rows[1]['disabled'] is True, solar_rows
        assert '高度 12.0° · 低于 30°' in solar_rows[1]['meta'], solar_rows[1]
        assert '低于 30° 的目标不可选' in h.text('catalogVisibility'), h.text('catalogVisibility')
        h.evaluate("document.querySelectorAll('#catalogResults .result')[1].click()")
        time.sleep(0.2)
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert h.text('targetInfo').strip() == '', h.text('targetInfo')
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        assert 'Mars' in h.text('targetInfo'), h.text('targetInfo')

        # Messier: same direct list behavior, M42 selectable and M43 blocked.
        set_kind('messier')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 2", timeout=3)
        messier_call = [c for c in b.commands('catalog.query')
                        if c['params'].get('kinds') == ['messier']][-1]
        assert messier_call['params'].get('with_altitude') is True, messier_call
        assert h.evaluate("document.getElementById('catalogSearch').disabled") is True
        messier_rows = rows()
        assert messier_rows[0]['name'] == 'M42' and messier_rows[0]['disabled'] is False, messier_rows
        assert '高度 60.0°' in messier_rows[0]['meta'], messier_rows[0]
        assert messier_rows[1]['name'] == 'M43' and messier_rows[1]['disabled'] is True, messier_rows
        assert '高度 10.0° · 低于 30°' in messier_rows[1]['meta'], messier_rows[1]
        h.evaluate("document.querySelectorAll('#catalogResults .result')[1].click()")
        time.sleep(0.2)
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert h.text('targetInfo').strip() == '', h.text('targetInfo')
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        assert 'M42' in h.text('targetInfo'), h.text('targetInfo')

        # Deep sky and bright stars also load as direct lists with numbered display.
        set_kind('deep-sky')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        deep_call = [c for c in b.commands('catalog.query')
                     if c['params'].get('kinds') == ['deep-sky']][-1]
        assert deep_call['params'].get('q') == '', deep_call
        assert deep_call['params'].get('limit') == 20000, deep_call
        assert deep_call['params'].get('with_altitude') is True, deep_call
        assert h.evaluate("document.getElementById('catalogSearch').disabled") is True
        deep_rows = rows()
        assert deep_rows[0]['name'] == 'NGC 7000 / North America Nebula', deep_rows
        assert deep_rows[0]['disabled'] is False, deep_rows
        assert '高度 42.0°' in deep_rows[0]['meta'], deep_rows[0]

        set_kind('star')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        star_call = [c for c in b.commands('catalog.query')
                     if c['params'].get('kinds') == ['star']][-1]
        assert star_call['params'].get('q') == '', star_call
        assert star_call['params'].get('limit') == 20000, star_call
        assert star_call['params'].get('with_altitude') is True, star_call
        assert h.evaluate("document.getElementById('catalogSearch').disabled") is True
        star_rows = rows()
        assert star_rows[0]['name'] == 'HR 7001 · Vega', star_rows
        assert star_rows[0]['disabled'] is True, star_rows
        assert '高度 11.0° · 低于 30°' in star_rows[0]['meta'], star_rows[0]
        h.evaluate("document.querySelectorAll('#catalogResults .result')[0].click()")
        time.sleep(0.2)
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert h.text('targetInfo').strip() == '', h.text('targetInfo')

        # Visibility unavailable: every list target stays unselectable with a clear note.
        def unavailable(c, p, bk):
            target = copy.deepcopy(bk.solar_targets[0])
            target['altitude_deg'] = None
            target['minimum_altitude_deg'] = 30.0
            target['above_min_altitude'] = False
            return {'targets': [target],
                    'visibility': {'available': False, 'minimum_altitude_deg': 30.0,
                                   'error': {'code': 'site_unavailable',
                                             'message': 'no site'}}}
        b.hooks['catalog.query'] = unavailable
        set_kind('solar-system')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        unavailable_rows = rows()
        assert unavailable_rows[0]['disabled'] is True, unavailable_rows
        assert '高度角不可用' in unavailable_rows[0]['meta'], unavailable_rows[0]
        assert '无法读取站点位置或恒星时，列表目标不可选' in h.text('catalogVisibility')
        h.evaluate("document.querySelectorAll('#catalogResults .result')[0].click()")
        time.sleep(0.2)
        assert h.evaluate("document.getElementById('gotoSelected').disabled") is True
        assert h.text('targetInfo').strip() == '', h.text('targetInfo')
        b.hooks.pop('catalog.query', None)

    @scenarios.test('1C: in-flight GoTo target survives search edits; duplicate clicks ignored')
    def catalog_goto_isolation():
        goto_entered = threading.Event()
        goto_release = threading.Event()
        goto_state = {'value': 'running'}
        def goto_hook(c, p, bk):
            goto_entered.set()
            goto_release.wait(6)
            return {'job_id': 'job-A', 'state': 'running'}
        def status_hook(c, p, bk):
            if p.get('job_id'):
                return {'job_id': 'job-A', 'state': goto_state['value']}
            return bk.default_command(c, p)
        def configure(bk):
            bk.mount = fake_mount(tracking=True)
            bk.hooks['mount.goto'] = goto_hook
            bk.hooks['mount.status'] = status_hook
        h.fresh_login(configure=configure)

        def set_search(value):
            h.evaluate(
                "(function(){var e=document.getElementById('catalogSearch');"
                "e.value=%s; e.dispatchEvent(new Event('input',{bubbles:true}));})()" %
                json.dumps(value))

        set_search('M42')
        h.click('#catalogSearchBtn')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1",
                  timeout=3)
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        h.evaluate(
            "(function(){var b=document.getElementById('gotoSelected');"
            "for(var i=0;i<2;i++) b.dispatchEvent(new MouseEvent('click',{bubbles:true}));})()")
        assert goto_entered.wait(3), 'GoTo request did not start'
        assert b.count('mount.goto') == 1
        # Search edits during the pending GoTo must not change its captured target.
        set_search('M43')
        assert h.evaluate("document.querySelectorAll('#catalogResults .result').length") == 0
        goto_release.set()
        h.wait_js("document.getElementById('targetInfo').textContent.includes('M42') && "
                  "document.getElementById('targetInfo').textContent.includes('GoTo')",
                  timeout=3)
        time.sleep(0.2)
        assert b.count('mount.goto') == 1
        goto_params = b.commands('mount.goto')[0]['params']
        assert abs(goto_params['ra_hours'] - (83.8221 / 15.0)) < 1e-6, goto_params
        assert abs(goto_params['dec_deg'] - (-5.3911)) < 1e-6, goto_params
        # A second search edit while the job is running clears results, not GoTo status.
        set_search('M43')
        time.sleep(0.15)
        assert 'M42' in h.text('targetInfo'), h.text('targetInfo')
        assert 'GoTo' in h.text('targetInfo'), h.text('targetInfo')
        assert h.evaluate("document.querySelectorAll('#catalogResults .result').length") == 0
        goto_state['value'] = 'succeeded'
        h.wait_js("document.getElementById('toast').textContent.includes('GoTo 完成')",
                  timeout=3.5)
        assert b.count('mount.goto') == 1
        assert b.count('mount.tracking.set') == 0
        assert b.mount['state']['tracking'] is True



    @scenarios.test('1C: target actions stay above results at phone, desktop, touch-first and compact widths')
    def target_actions_layout():
        h.fresh_login()
        h.evaluate(
            "(function(){var k=document.getElementById('catalogKind');"
            "k.value='messier'; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
        h.wait_js("document.querySelectorAll('#catalogResults .result').length > 0", timeout=4)

        geometry_js = """(function(){
          var g=document.getElementById('gotoSelected');
          var r=document.getElementById('catalogSearchBtn');
          var l=document.getElementById('catalogResults');
          var gr=g.getBoundingClientRect(), rr=r.getBoundingClientRect(), lr=l.getBoundingClientRect();
          return {
            left: [gr.left, gr.top, gr.right, gr.bottom, gr.height],
            right: [rr.left, rr.top, rr.right, rr.bottom, rr.height],
            listTop: lr.top,
            scrollWidth: document.documentElement.scrollWidth,
            clientWidth: document.documentElement.clientWidth,
            subtle: r.classList.contains('subtle'),
            refreshText: r.textContent
          };
        })()"""

        def check(label, min_height):
            geo = h.evaluate(geometry_js)
            assert geo['subtle'] is True, (label, geo)
            assert '刷新列表' in geo['refreshText'], (label, geo)
            assert geo['left'][1] <= geo['listTop'] + 1, (label, geo)
            assert geo['right'][1] <= geo['listTop'] + 1, (label, geo)
            assert abs(geo['left'][1] - geo['right'][1]) <= 1, (label, geo)
            assert geo['left'][0] < geo['right'][0], (label, geo)
            assert geo['left'][2] <= geo['right'][0] + 1, (label, geo)
            assert geo['right'][2] <= geo['clientWidth'] + 1, (label, geo)
            assert geo['scrollWidth'] <= geo['clientWidth'] + 1, (label, geo)
            assert geo['left'][4] >= min_height and geo['right'][4] >= min_height, (label, geo)

        try:
            for width, height, mobile, min_height in (
                    (1280, 900, False, 64), (640, 900, True, 64), (390, 844, True, 64)):
                h.cdp.call('Emulation.setDeviceMetricsOverride', {
                    'width': width, 'height': height,
                    'deviceScaleFactor': 1, 'mobile': mobile})
                time.sleep(0.15)
                check('w%d-touch' % width, min_height)
            h.evaluate("document.documentElement.setAttribute('data-compact','true')")
            time.sleep(0.1)
            for width, height, mobile in ((1280, 900, False), (390, 844, True)):
                h.cdp.call('Emulation.setDeviceMetricsOverride', {
                    'width': width, 'height': height,
                    'deviceScaleFactor': 1, 'mobile': mobile})
                time.sleep(0.15)
                check('w%d-compact' % width, 48)
            h.click('#catalogResults .result')
            h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
            check('w390-compact-selected', 48)
        finally:
            h.evaluate("document.documentElement.removeAttribute('data-compact')")
            h.cdp.call('Emulation.clearDeviceMetricsOverride')


def attach_camera_scenarios(scenarios):
    h = scenarios.h
    b = scenarios.backend

    def exposure_read():
        return h.text('exposureRead')

    def gain_read():
        return h.text('gainRead')

    @scenarios.test('1D: missing camera readback shows unconfirmed and keeps old confirmed')
    def camera_missing_readback():
        h.fresh_login()
        def missing(c, p, bk):
            snap = copy.deepcopy(bk.camera)
            snap['controls']['Exposure']['value'] = None
            return snap
        b.hooks['camera.set'] = missing
        h.click('#exposurePresets button[data-value="250"]')
        h.wait_js("document.getElementById('toast').textContent.includes('写入未确认')",
                  timeout=3)
        toast = h.toast_text()['text']
        assert '曝光' in toast and '写入未确认' in toast, toast
        assert '已恢复设备读回值' not in toast
        assert '100' in exposure_read(), exposure_read()
        assert '250' not in exposure_read(), exposure_read()

    @scenarios.test('1D: camera write failure does not claim restored readback')
    def camera_write_failure():
        h.fresh_login()
        def fail(c, p, bk):
            raise FakeCommandError('busy', 'fake busy')
        b.hooks['camera.set'] = fail
        h.click('#exposurePresets button[data-value="250"]')
        h.wait_js("document.getElementById('toast').textContent.includes('fake busy')",
                  timeout=3)
        toast = h.toast_text()['text']
        assert '曝光 失败：fake busy' in toast, toast
        assert '已恢复设备读回值' not in toast
        assert '100' in exposure_read(), exposure_read()

    @scenarios.test('1D: write response updates only written parameter and honors readback')
    def camera_write_readback():
        h.fresh_login()
        def write_hook(c, p, bk):
            name = p.get('name')
            value = float(p.get('value'))
            with bk.lock:
                control = bk.camera['controls'].get(name)
                if control:
                    control['value'] = value
            snap = copy.deepcopy(bk.camera)
            if name == 'Exposure':
                # A stale value for the other parameter in the response must not leak.
                snap['controls']['Gain']['value'] = 999
            return snap
        b.hooks['camera.set'] = write_hook
        h.click('#exposurePresets button[data-value="250"]')
        h.wait_js("document.getElementById('exposureRead').textContent.includes('250')",
                  timeout=3)
        assert '999' not in gain_read(), gain_read()
        assert '10' in gain_read(), gain_read()

        def changed_readback(c, p, bk):
            with bk.lock:
                bk.camera['controls']['Exposure']['value'] = 222.0
            snap = copy.deepcopy(bk.camera)
            return snap
        b.hooks['camera.set'] = changed_readback
        h.click('#exposurePresets button[data-value="500"]')
        h.wait_js("document.getElementById('exposureRead').textContent.includes('222')",
                  timeout=3)
        assert '500' not in exposure_read(), exposure_read()

    @scenarios.test('1D: newer queued write is not lost to earlier held write')
    def camera_queued_write():
        h.fresh_login()
        entered = threading.Event()
        release = threading.Event()
        calls = []
        def hook(c, p, bk):
            value = float(p.get('value'))
            calls.append(value)
            with bk.lock:
                bk.camera['controls']['Exposure']['value'] = value
                snap = copy.deepcopy(bk.camera)
            if len(calls) == 1:
                entered.set()
                release.wait(6)
            return snap
        b.hooks['camera.set'] = hook
        h.click('#exposurePresets button[data-value="250"]')
        assert entered.wait(2), 'first write did not reach backend'
        h.click('#exposurePresets button[data-value="500"]')
        time.sleep(0.2)
        assert b.count('camera.set') == 1
        release.set()
        h.wait_js("document.getElementById('exposureRead').textContent.includes('500')",
                  timeout=3)
        time.sleep(0.3)
        assert '500' in exposure_read(), exposure_read()
        assert b.count('camera.set') == 2
        assert calls == [250.0, 500.0], calls

    @scenarios.test('1D: stale poll snapshot cannot overwrite newer Exposure/Gain writes')
    def camera_stale_poll():
        h.fresh_login()
        entered = threading.Event()
        release = threading.Event()
        state = {'blocked': False}
        stale = {}
        def get_hook(c, p, bk):
            should_block = False
            with bk.lock:
                if not state['blocked']:
                    state['blocked'] = True
                    stale['snapshot'] = copy.deepcopy(bk.camera)
                    should_block = True
            if should_block:
                entered.set()
                release.wait(8)
                return stale['snapshot']
            return bk.default_command(c, p)
        b.hooks['camera.get'] = get_hook
        assert entered.wait(6), 'camera poll did not start'
        h.click('#exposurePresets button[data-value="250"]')
        h.click('#gainPresets button[data-value="200"]')
        h.wait_js("document.getElementById('exposureRead').textContent.includes('250') && "
                  "document.getElementById('gainRead').textContent.includes('200')",
                  timeout=3)
        release.set()
        time.sleep(0.5)
        assert '250' in exposure_read(), exposure_read()
        assert '200' in gain_read(), gain_read()

    @scenarios.test('1D: device change invalidates old device write response')
    def camera_device_change():
        h.fresh_login()
        entered = threading.Event()
        release = threading.Event()
        state = {'new': False}
        def set_hook(c, p, bk):
            snap = copy.deepcopy(bk.camera)
            snap['controls']['Exposure']['value'] = p.get('value')
            entered.set()
            release.wait(6)
            return snap
        def get_hook(c, p, bk):
            with bk.lock:
                if state['new']:
                    return fake_camera('FakeCam2', 50.0, 20.0)
            return bk.default_command(c, p)
        b.hooks['camera.set'] = set_hook
        b.hooks['camera.get'] = get_hook
        h.click('#exposurePresets button[data-value="250"]')
        assert entered.wait(2), 'camera.set did not reach backend'
        with b.lock:
            state['new'] = True
        h.wait_js("document.getElementById('cameraName').textContent.includes('FakeCam2') && "
                  "document.getElementById('exposureRead').textContent.includes('50')",
                  timeout=6)
        release.set()
        time.sleep(0.5)
        assert 'FakeCam2' in h.text('cameraName'), h.text('cameraName')
        assert '50' in exposure_read(), exposure_read()
        assert '20' in gain_read(), gain_read()
        assert '250' not in exposure_read(), exposure_read()

    @scenarios.test('1D: long-press commits once; single click and cancel do not double-write')
    def camera_long_press():
        h.fresh_login()
        def pointer(kind, pointer_id, selector='#exposurePlus'):
            h.evaluate(
                "(function(){var b=document.querySelector(%s);var r=b.getBoundingClientRect();"
                "b.dispatchEvent(new PointerEvent(%s,{bubbles:true,pointerId:%d,"
                "pointerType:'touch',isPrimary:true,button:0,clientX:r.left+r.width/2,"
                "clientY:r.top+r.height/2}));})()" %
                (json.dumps(selector), json.dumps(kind), pointer_id))
        def click_detail_one(selector='#exposurePlus'):
            h.evaluate(
                "document.querySelector(%s).dispatchEvent("
                "new MouseEvent('click',{bubbles:true,detail:1}))" % json.dumps(selector))

        pointer('pointerdown', 61)
        time.sleep(0.65)
        preview = exposure_read()
        assert '100' not in preview, preview
        pointer('pointerup', 61)
        b.wait_command('camera.set', timeout=3)
        first = b.commands('camera.set')[0]['params']
        assert first['name'] == 'Exposure' and float(first['value']) > 100.0, first
        click_detail_one()
        time.sleep(0.25)
        assert b.count('camera.set') == 1
        pointer('pointerdown', 62)
        pointer('pointerup', 62)
        h.wait_js("true")  # allow queued write microtasks
        deadline = time.time() + 2
        while b.count('camera.set') < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert b.count('camera.set') == 2, b.commands('camera.set')
        click_detail_one()
        time.sleep(0.25)
        assert b.count('camera.set') == 2, b.commands('camera.set')

    @scenarios.test('1D: pointercancel and window blur cancel hold without submitting preview')
    def camera_hold_cancel():
        h.fresh_login()
        def pointer(kind, pointer_id):
            h.evaluate(
                "(function(){var b=document.querySelector('#exposurePlus');"
                "var r=b.getBoundingClientRect(); b.dispatchEvent(new PointerEvent(%s,"
                "{bubbles:true,pointerId:%d,pointerType:'touch',isPrimary:true,button:0,"
                "clientX:r.left+r.width/2,clientY:r.top+r.height/2}));})()" %
                (json.dumps(kind), pointer_id))
        pointer('pointerdown', 71)
        time.sleep(0.55)
        assert '100' not in exposure_read(), exposure_read()
        pointer('pointercancel', 71)
        time.sleep(0.15)
        assert b.count('camera.set') == 0
        assert '100' in exposure_read(), exposure_read()

        pointer('pointerdown', 72)
        time.sleep(0.55)
        assert '100' not in exposure_read(), exposure_read()
        h.evaluate("window.dispatchEvent(new Event('blur'))")
        time.sleep(0.2)
        assert b.count('camera.set') == 0, b.commands('camera.set')
        assert '100' in exposure_read(), exposure_read()
        pointer('pointerup', 72)
        time.sleep(0.25)
        assert b.count('camera.set') == 0, b.commands('camera.set')

    @scenarios.test('1D: exposure log and gain linear sliders keep mapping and bounds')
    def camera_slider_mapping():
        h.fresh_login()
        h.evaluate(
            "(function(){var r=document.getElementById('gainRange'); r.value='500';"
            "r.dispatchEvent(new Event('input',{bubbles:true}));"
            "r.dispatchEvent(new Event('change',{bubbles:true}));})()")
        entry, next_index = b.wait_command('camera.set', timeout=3)
        assert entry['params']['name'] == 'Gain'
        assert abs(float(entry['params']['value']) - 300.0) < 1e-6, entry
        h.wait_js("document.getElementById('gainRead').textContent.includes('300')", timeout=2)

        h.evaluate(
            "(function(){var r=document.getElementById('exposureRange'); r.value='500';"
            "r.dispatchEvent(new Event('input',{bubbles:true}));"
            "r.dispatchEvent(new Event('change',{bubbles:true}));})()")
        entry2, next_index = b.wait_command(
            'camera.set', predicate=lambda p: p.get('name') == 'Exposure',
            after=next_index, timeout=3)
        expected = 0.1 * ((10000.0 / 0.1) ** 0.5)
        assert abs(float(entry2['params']['value']) - expected) <= 0.11, (entry2, expected)

        # Numeric editor clamps out-of-range gain to the device maximum.
        h.click('#gainRead')
        h.wait_js("!document.getElementById('gainEditWrap').hidden", timeout=2)
        h.evaluate(
            "(function(){var i=document.getElementById('gainInput'); i.value='9999';"
            "i.dispatchEvent(new Event('change',{bubbles:true}));})()")
        entry3, _ = b.wait_command(
            'camera.set', predicate=lambda p: p.get('name') == 'Gain',
            after=next_index, timeout=3)
        assert abs(float(entry3['params']['value']) - 600.0) < 1e-6, entry3


def attach_preview_scenarios(scenarios):
    @scenarios.test('1E: optional live preview starts on demand, streams JPEGs and stops')
    def live_preview():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        assert h.evaluate("document.getElementById('livePreviewCard').open") is False
        assert h.evaluate("document.getElementById('livePreviewImage').hidden") is True
        assert h.text('livePreviewState') == '未开启'
        assert b.count('live_preview.start') == 0
        assert not any('/api/live/frame' in url for url in h.cdp.requests), h.cdp.requests
        assert not any('/observing' in url or '/api/preview' in url for url in h.cdp.requests)

        h.click('#livePreviewCard summary')
        h.wait_js("document.getElementById('livePreviewCard').open === true")
        h.wait_js("document.getElementById('livePreviewStart').disabled === false")
        h.click('#livePreviewStart')
        b.wait_command('live_preview.start', timeout=3)
        entry = b.commands('live_preview.start')[0]['params']
        assert entry == {'max_frames': 240, 'max_seconds': 60,
                         'max_edge': 960, 'jpeg_quality': 72}, entry
        h.wait_js("document.getElementById('livePreviewImage').hidden === false && "
                  "document.getElementById('livePreviewImage').naturalWidth > 0", timeout=5)
        deadline = time.time() + 4
        while time.time() < deadline and b.preview_frames < 2:
            time.sleep(0.05)
        assert b.preview_frames >= 2, b.preview_frames
        h.wait_js("document.getElementById('livePreviewState').textContent === '实时'", timeout=3)
        meta = h.text('livePreviewMeta')
        assert '剩余' in meta and '帧' in meta, meta
        assert any('/api/live/frame' in url for url in h.cdp.requests), h.cdp.requests
        for url in h.cdp.requests:
            assert '#token' not in url
            if '/api/live/frame' in url:
                assert '?' not in url and FAKE_TOKEN not in url, url
        assert h.cdp.blocked_requests == [], h.cdp.blocked_requests

        # Close card stops polling and sends live_preview.stop.
        h.click('#livePreviewCard summary')
        h.wait_js("document.getElementById('livePreviewCard').open === false")
        b.wait_command('live_preview.stop', timeout=3)
        h.wait_js("document.getElementById('livePreviewState').textContent === '已停止'", timeout=3)
        assert h.evaluate("document.getElementById('livePreviewImage').hidden") is True
        frames_after = b.preview_frames
        time.sleep(0.6)
        assert b.preview_frames == frames_after, (b.preview_frames, frames_after)

        # Start again, then use the explicit stop button.
        h.click('#livePreviewCard summary')
        h.wait_js("document.getElementById('livePreviewStart').disabled === false")
        h.click('#livePreviewStart')
        deadline = time.time() + 4
        while time.time() < deadline and b.preview_frames <= frames_after:
            time.sleep(0.05)
        assert b.preview_frames > frames_after
        h.click('#livePreviewStop')
        b.wait_command('live_preview.stop', timeout=3)
        h.wait_js("document.getElementById('livePreviewState').textContent === '已停止'", timeout=3)
        assert h.evaluate("document.getElementById('livePreviewImage').hidden") is True
        assert h.evaluate("document.getElementById('livePreviewStop').disabled") is True
        assert b.count('mount.goto') == 0 and b.count('mount.stop') == 0, b.commands()
        assert b.count('mount.tracking.set') == 0


def attach_night_scenarios(scenarios):
    @scenarios.test('1H: touch-first default, red night mode, contrast and compact settings persist')
    def night_modes():
        h = scenarios.h
        b = scenarios.backend
        h.open_fresh()
        h.evaluate("try { localStorage.clear(); } catch (error) {}")
        h.open_fresh()
        b.reset()
        h.login()
        assert h.evaluate("document.documentElement.getAttribute('data-high-contrast')") == 'false'
        assert h.evaluate("document.documentElement.getAttribute('data-compact')") == 'false'
        assert h.evaluate("getComputedStyle(document.getElementById('displayClose')).minHeight") == '64px'
        assert h.evaluate("parseFloat(getComputedStyle(document.querySelector('.jog[data-axis]')).minHeight)") >= 90
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-size').trim()") == '22px'
        assert h.evaluate("document.documentElement.style.getPropertyValue('--ui-brightness')") == '1'
        assert h.evaluate("document.getElementById('displaySheet').hidden") is True
        assert h.evaluate("getComputedStyle(document.documentElement).overscrollBehaviorY") == 'contain'
        assert h.evaluate("getComputedStyle(document.body).overscrollBehaviorY") == 'contain'
        assert h.evaluate("getComputedStyle(document.documentElement).overscrollBehaviorX") == 'contain'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") in (
            '#070b12', '#eef4fa')

        h.click('#themeBtn')
        h.wait_js("document.getElementById('displaySheet').hidden === false")
        display_text = h.evaluate("document.getElementById('displaySheet').innerText")
        for label in ('显示与夜视', '红色夜视', '整体亮度', '高对比度大按钮', '紧凑模式'):
            assert label in display_text, (label, display_text)
        assert '戴手套模式' not in display_text, display_text

        h.click('[data-theme-choice="red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'red' && "
                  "localStorage.getItem('sharpcap-control-theme') === 'red'")
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()") == '#ff6b6b'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#030000'
        h.click('[data-theme-choice="light"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'light'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#eef4fa'
        h.click('[data-theme-choice="dark"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'dark'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#070b12'
        h.click('[data-theme-choice="red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'red' && "
                  "localStorage.getItem('sharpcap-control-theme') === 'red'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#030000'

        h.evaluate("(function(){var r=document.getElementById('brightnessRange');"
                   "r.value='65'; r.dispatchEvent(new Event('input', {bubbles:true}));})()")
        h.wait_js("document.getElementById('brightnessRead').textContent === '65%' && "
                  "document.documentElement.style.getPropertyValue('--ui-brightness') === '0.65'")
        app_filter = h.evaluate("getComputedStyle(document.getElementById('app')).filter")
        assert 'brightness' in app_filter, app_filter
        login_filter = h.evaluate("getComputedStyle(document.getElementById('login')).filter")
        assert 'brightness' in login_filter, login_filter

        h.click('#compactToggle')
        h.wait_js("document.documentElement.getAttribute('data-compact') === 'true'")
        stored = h.evaluate("localStorage.getItem('sharpcap-control-display')")
        assert '"compact":true' in stored, stored
        assert h.evaluate("getComputedStyle(document.getElementById('displayClose')).minHeight") == '48px'
        assert h.evaluate("parseFloat(getComputedStyle(document.querySelector('.jog[data-axis]')).minHeight)") <= 64
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-size').trim()") == '18px'
        h.click('#contrastToggle')
        h.wait_js("document.documentElement.getAttribute('data-high-contrast') === 'true'")
        stored = h.evaluate("localStorage.getItem('sharpcap-control-display')")
        assert '"contrast":true' in stored and '"compact":true' in stored, stored
        assert h.evaluate("getComputedStyle(document.querySelector('.btn')).borderTopWidth") == '2px'

        h.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
        h.wait_js("document.getElementById('displaySheet').hidden === true")

        # Persisted preferences apply before login on the next visit.
        h.open_fresh()
        h.wait_js("document.readyState === 'complete' && "
                  "document.documentElement.getAttribute('data-theme') === 'red' && "
                  "document.getElementById('login').hidden === false")
        assert h.evaluate("document.documentElement.getAttribute('data-high-contrast')") == 'true'
        assert h.evaluate("document.documentElement.getAttribute('data-compact')") == 'true'
        assert h.evaluate("document.documentElement.style.getPropertyValue('--ui-brightness')") == '0.65'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#030000'
        saved = h.evaluate(
            "(function(){var out=[];try{for(var i=0;i<localStorage.length;i++){"
            "var k=localStorage.key(i);out.push(k+'='+localStorage.getItem(k));}}catch(e){}return out.join('|');})()")
        assert FAKE_TOKEN not in saved and 'fake-session' not in saved, saved
        h.evaluate("try { localStorage.clear(); } catch (error) {}")

        # Legacy glove:false storage is superseded by the touch-first default.
        h.evaluate("try { localStorage.setItem('sharpcap-control-display', "
                   "JSON.stringify({contrast:false, glove:false})); } catch (error) {}")
        h.fresh_login()
        assert h.evaluate("document.documentElement.getAttribute('data-compact')") == 'false'
        assert h.evaluate("parseFloat(getComputedStyle(document.querySelector('.jog[data-axis]')).minHeight)") >= 90
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-size').trim()") == '22px'
        h.evaluate("try { localStorage.clear(); } catch (error) {}")


def attach_reticule_scenarios(scenarios):
    @scenarios.test('1I: Mount corner Crosshair button is an explicit toggle')
    def reticule_toggle():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('reticuleBtn').disabled === false")
        h.wait_js("document.getElementById('reticuleBtn').getAttribute('aria-pressed') === 'false'")
        assert b.count('sharpcap.reticule.status') >= 1
        assert b.count('sharpcap.reticule.set') == 0, b.commands()
        assert b.reticule['selected'] == 'Circle'

        geom = h.evaluate(
            "(function(){var card=document.querySelector('.card.area-mount');"
            "var heading=card.querySelector('h2');"
            "var btn=document.getElementById('reticuleBtn');"
            "var cr=card.getBoundingClientRect(); var br=btn.getBoundingClientRect();"
            "var hr=heading.getBoundingClientRect();"
            "return {inCard:card.contains(btn), inHeading:heading.contains(btn),"
            "top:br.top-cr.top, right:cr.right-br.right, headTop:hr.top-cr.top,"
            "atRight:Math.abs((hr.right)-(br.right))<40,"
            "onTop:Math.abs((br.top+br.height/2)-(hr.top+hr.height/2))<20};})()")
        assert geom['inCard'] and geom['inHeading'], geom
        assert geom['atRight'] and geom['onTop'], geom
        assert geom['top'] >= 0 and geom['right'] >= 0, geom
        assert h.evaluate("document.getElementById('reticuleBtn').textContent") == '十字准线'

        h.click('#reticuleBtn')
        h.wait_js("document.getElementById('reticuleBtn').getAttribute('aria-pressed') === 'true'")
        set_entries = b.commands('sharpcap.reticule.set')
        assert len(set_entries) == 1 and set_entries[0]['params'] == {'enabled': True}, set_entries
        assert b.reticule['selected'] == 'Alternative Crosshair' and b.reticule['active'] is True
        h.wait_js("document.getElementById('toast').textContent === '已开启十字准线'")
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat', 'camera.set',
            'camera.save_viewed', 'live_preview.start')]
        assert forbidden == [], forbidden

        h.click('#reticuleBtn')
        h.wait_js("document.getElementById('reticuleBtn').getAttribute('aria-pressed') === 'false'")
        set_entries = b.commands('sharpcap.reticule.set')
        assert len(set_entries) == 2, set_entries
        assert set_entries[1]['params'] == {'enabled': False}, set_entries
        assert b.reticule['selected'] == 'No Reticule' and b.reticule['active'] is False
        h.wait_js("document.getElementById('toast').textContent === '已关闭十字准线'")
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat', 'camera.set',
            'camera.save_viewed', 'live_preview.start')]
        assert forbidden == [], forbidden

        h.fresh_login(configure=lambda bk: bk.reticule.update({
            'available': False, 'active': False, 'selected': None, 'visible': False,
            'crosshair_available': False,
        }))
        assert h.evaluate("document.getElementById('reticuleBtn').disabled") is True
        assert h.evaluate("document.getElementById('reticuleBtn').getAttribute('aria-pressed')") == 'false'
        assert b.count('sharpcap.reticule.set') == 0, b.commands()

        # A failed switch never flips the button on or claims success.
        def failing_switch(cmd, params, backend):
            raise FakeCommandError('reticule_failed', 'SharpCap did not switch')
        h.fresh_login(configure=lambda bk: bk.hooks.update({
            'sharpcap.reticule.set': failing_switch}))
        h.wait_js("document.getElementById('reticuleBtn').disabled === false")
        h.click('#reticuleBtn')
        h.wait_js("document.getElementById('toast').textContent.indexOf('十字准线切换失败：') === 0")
        assert h.evaluate("document.getElementById('reticuleBtn').getAttribute('aria-pressed')") == 'false'
        assert h.evaluate("document.getElementById('reticuleBtn').disabled") is False


def attach_plain_login_scenarios(scenarios):
    @scenarios.test('1G: plain-language login uses the 6-digit code; advanced credential still works')
    def plain_language_login():
        h = scenarios.h
        b = scenarios.backend
        h.open_fresh()
        b.reset()
        login_text = h.evaluate("document.getElementById('login').innerText")
        assert '在浏览器中控制 SharpCap，照片保存在电脑上' in login_text, login_text
        assert '连接 SharpCap' in login_text, login_text
        assert '高级连接选项' in login_text, login_text
        assert '不保存图像' not in login_text, login_text
        assert 'token' not in login_text.lower(), login_text
        assert '短码' not in login_text, login_text
        assert h.evaluate("document.getElementById('advancedLogin').open") is False
        assert h.evaluate("document.getElementById('tokenInput').placeholder") == '输入启动器上显示的 6 位连接码'
        assert h.evaluate("document.getElementById('connectBtn').textContent") == '连接 SharpCap'

        # Primary flow: six-digit code, no technical wording.
        h.evaluate("document.getElementById('tokenInput').value = %s;"
                   "document.getElementById('connectBtn').click();" %
                   json.dumps(FAKE_LOGIN_CODE))
        h.wait_js("!document.getElementById('app').hidden && "
                  "document.getElementById('login').hidden === true",
                  timeout=6, timeout_message='6-digit code login did not complete')
        assert b.count('camera.get') >= 1, b.commands()

        # Invalid primary input shows plain-language guidance.
        h.open_fresh()
        b.reset()
        h.evaluate("document.getElementById('tokenInput').value = '12';"
                   "document.getElementById('connectBtn').click();")
        h.wait_js("document.getElementById('loginError').hidden === false && "
                  "document.getElementById('loginError').textContent.indexOf('6 位连接码') >= 0")
        error_text = h.text('loginError')
        assert 'token' not in error_text.lower() and '短码' not in error_text, error_text

        # Advanced option still accepts the full credential.
        h.evaluate("document.getElementById('advancedLogin').open = true;"
                   "document.getElementById('advancedTokenInput').value = %s;"
                   "document.getElementById('advancedConnectBtn').click();" %
                   json.dumps(FAKE_TOKEN))
        h.wait_js("!document.getElementById('app').hidden && "
                  "document.getElementById('login').hidden === true",
                  timeout=6, timeout_message='Advanced credential login did not complete')
        assert b.count('camera.get') >= 1, b.commands()


def attach_pairing_scenarios(scenarios):
    @scenarios.test('1F: QR fragment pairs once, strips the address and never stores the token')
    def qr_pairing():
        h = scenarios.h
        b = scenarios.backend
        h.open_fresh()
        b.reset()
        code = 'PAIRCODE_test_0123456789a'
        with b.lock:
            b.pair_codes.add(code)
        h.run_number += 1
        search = '?run=%d' % h.run_number
        h.cdp.call('Page.navigate', {
            'url': h.server.base_url + '/control' + search + '#pair=' + code})
        h.wait_js(
            "!document.getElementById('app').hidden && "
            "document.getElementById('login').hidden === true",
            timeout=6, timeout_message='QR pairing did not complete login')
        h.wait_js("location.hash === '' && !location.href.includes('pair=') && "
                  "location.search === %s" % json.dumps(search), timeout=3,
                  timeout_message='Pairing fragment was not stripped')
        assert b.pair_redemptions == 1, b.pair_redemptions
        assert b.count('camera.get') >= 1, b.commands()
        stored = h.evaluate(
            "(function(){var out=[];try{for(var i=0;i<localStorage.length;i++){"
            "var k=localStorage.key(i);out.push(k+'='+localStorage.getItem(k));}}"
            "catch(e){out.push('error:'+e.name);}return {items:out, session:sessionStorage.length};})()")
        joined = ' '.join(stored.get('items') or [])
        assert FAKE_TOKEN not in joined and code not in joined and 'fake-session' not in joined, stored
        assert stored.get('session') == 0, stored

        # The same link cannot pair a second time; the login screen reports expiry.
        h.run_number += 1
        search = '?run=%d' % h.run_number
        h.cdp.call('Page.navigate', {
            'url': h.server.base_url + '/control' + search + '#pair=' + code})
        h.wait_js(
            "document.getElementById('app').hidden === true && "
            "document.getElementById('login').hidden === false && "
            "document.getElementById('loginError').textContent.indexOf('二维码配对已失效') >= 0",
            timeout=6, timeout_message='Reused pairing code was not rejected')
        h.wait_js("location.hash === '' && !location.href.includes('pair=')", timeout=3)
        assert b.pair_redemptions == 1, b.pair_redemptions


def main():
    backend = FakeBackend()
    server = FakeServer(backend)
    browser = None
    try:
        browser = Browser(server.base_url)
        harness = PageHarness(browser, backend, server)
        scenarios = make_scenarios(harness, browser, backend, server)
        selected = sys.argv[1] if len(sys.argv) > 1 else None
        return scenarios.run(selected)
    finally:
        if browser is not None:
            browser.close()
        server.close()


if __name__ == '__main__':
    sys.exit(main())
