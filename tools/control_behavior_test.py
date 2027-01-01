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
import math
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


def fake_identity(prefix='Fake', allowed=True, connected=True):
    return {
        'mount_name': prefix + 'Mount',
        'driver_name': prefix + 'Driver',
        'driver_description': prefix + ' Driver Description',
        'driver_info': prefix + ' Driver Info',
        'driver_version': '1.0',
        'driver_key': 'fake:' + prefix.lower(),
        'ascom_type': 'telescope',
        'mount_type': 'equatorial',
        'sharpcap_connected': connected,
        'connected': connected,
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
            'ColourSpace': {
                'available': True, 'read_only': False, 'connected': True,
                'value': 'RAW8', 'available_values': ['RAW8', 'RAW16'],
            },
            'OutputFormat': {
                'available': True, 'read_only': False, 'connected': True,
                'value': 'PNG files (*.png)',
                'available_values': ['PNG files (*.png)',
                                     'FITS files (*.fits)',
                                     'AVI files (*.avi)',
                                     'SER files (*.ser)'],
            },
        },
    }


def fake_capture_format(value):
    raw = str(value or '').strip()
    lower = raw.lower()
    if '.png' in lower or '(png' in lower or lower.startswith('png'):
        return {'kind': 'still', 'format': 'PNG', 'extension': '.png'}
    if '.fits' in lower or '.fit' in lower or '(fits' in lower or lower.startswith('fits'):
        return {'kind': 'still', 'format': 'FITS', 'extension': '.fits'}
    if '.avi' in lower or '(avi' in lower or lower.startswith('avi'):
        return {'kind': 'video', 'format': 'AVI', 'extension': '.avi'}
    if '.ser' in lower or '(ser' in lower or lower.startswith('ser'):
        return {'kind': 'video', 'format': 'SER', 'extension': '.ser'}
    return {'kind': '', 'format': '', 'extension': None}


def fake_capture_state():
    return {
        'still': {
            'capture_id': None, 'state': 'idle', 'path': None,
            'format': None, 'output_format': None, 'saved': False,
            'file_size': None, 'error': None, 'elapsed_seconds': 0.0,
            'started_utc': None, 'finished_utc': None,
            'cancelling': False, 'cancelled': False,
        },
        'recording': {
            'capture_id': None, 'state': 'idle', 'active': False,
            'external': False, 'confirmed': True, 'capturing': False,
            'format': None, 'output_format': None, 'duration_seconds': None,
            'elapsed_seconds': 0.0, 'remaining_seconds': None,
            'overdue': False, 'last_filename': None, 'frame_count': None,
            'stop_requested': False, 'stop_confirmed': True, 'error': None,
            'started_utc': None, 'finished_utc': None,
        },
        'native': {
            'camera': 'FakeCam', 'connected': True,
            'capturing': False, 'capturing_single_frame': False,
            'can_capture': True, 'can_still_capture': True,
            'captured_frame_count': 0, 'capture_status': 'Idle',
            'capture_provider': 'Fake', 'last_filename': None,
            'output_format': None, 'output_format_kind': None,
            'output_format_label': None, 'output_format_extension': None,
        },
    }


def fake_display():
    return {
        'available': True, 'black': 0.0, 'mid': 0.5,
        'white': 1.0, 'enabled': True,
        'negative': False, 'continuous_auto_stretch': False,
        'zoom_available': True, 'zoom': 100.0,
    }


def fake_mount(tracking=False, slewing=False, allowed=True, prefix='Fake', connected=True):
    identity = fake_identity(prefix, allowed and connected, connected)
    return {
        'selected': True,
        'identity': identity,
        'state': {
            'tracking': tracking if connected else False,
            'slewing': slewing if connected else False,
            'connected': connected,
            'can_set_tracking': True,
            'ra_hours': 10.0,
            'dec_deg': 20.0,
            'epoch': 'J2000',
            'at_park': False,
        },
        'connection': {
            'connected': connected,
            'connected_readable': True,
            'is_connected': connected,
            'is_connected_readable': True,
            'ascom_connected': connected,
            'ascom_connected_readable': True,
            'slewing': slewing if connected else False,
            'slewing_readable': True,
            'tracking': tracking if connected else False,
            'tracking_readable': True,
            'connected_confirmed': connected,
            'disconnected_confirmed': not connected,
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


def fake_scope_state():
    return {
        'target_name': {'available': True, 'value': 'Capture', 'error': None},
        'night_mode': {'available': True, 'enabled': False, 'controllable': True,
                       'error': None},
        'keep_awake': {'available': True, 'enabled': False, 'controllable': True,
                       'error': None},
        'live_view': {'available': True, 'reason': None, 'opened': True,
                      'live_view': True, 'is_previewing': True,
                      'can_run_in_live_mode': True, 'paused': False,
                      'can_start_preview': True, 'error': None},
    }


def fake_thermal_state():
    return {
        'available': True,
        'cooling_supported': True,
        'temperature_available': True,
        'temperature_c': 21.5,
        'heat_sink_available': False,
        'heat_sink_temperature_c': None,
        'cooler_on': False,
        'cooler_on_controllable': True,
        'cooler_power_percent': 0.0,
        'target_temperature_c': 5.0,
        'target_temperature_controllable': True,
        'target_min_c': -10.0,
        'target_max_c': 30.0,
        'target_step_c': 0.5,
        'reason': None,
        'errors': {},
    }


def fake_focuser_state():
    return {
        'available': True,
        'name': 'Fake Focuser',
        'connected': True,
        'position': 1000,
        'is_moving': False,
        'raw_is_moving': False,
        'move_pending': False,
        'target_position': None,
        'move_unconfirmed': False,
        'last_requested_position': None,
        'temperature_available': True,
        'temperature_c': 19.5,
        'min_position': 0,
        'max_step': 5000,
        'step_size_um': 1.0,
        'absolute_supported': True,
        'can_move': True,
        'can_stop': True,
        'stop_method': 'Halt',
        'move_reason': None,
        'reason': None,
        'errors': {},
    }


def fake_livestack_state(active=False):
    return {
        'supported': True,
        'active': bool(active),
        'transform_present': bool(active),
        'paused': False if active else None,
        'stacked_frames': 12 if active else None,
        'total_frames': 16 if active else None,
        'last_saved_at_frames': 0 if active else None,
        'align_active': True if active else None,
        'drift_offset': {'x': 1.25, 'y': -0.5} if active else None,
        'errors': {},
        '_methods': True,
        '_pause_method': True,
        '_resume_method': True,
        '_reset_method': True,
        '_stretch_method': True,
        '_balance_method': True,
        '_save_frame': True,
        '_save_viewed': True,
        '_action_calls': [],
        '_save_calls': [],
    }


def fake_thermal_uncooled():
    return {
        'available': True,
        'cooling_supported': False,
        'temperature_available': True,
        'temperature_c': 24.0,
        'heat_sink_available': False,
        'heat_sink_temperature_c': None,
        'cooler_on': None,
        'cooler_on_controllable': False,
        'cooler_power_percent': None,
        'target_temperature_c': None,
        'target_temperature_controllable': False,
        'target_min_c': None,
        'target_max_c': None,
        'target_step_c': None,
        'reason': 'cooling_unsupported',
        'errors': {},
    }


class FakeBackend:
    def __init__(self):
        self.lock = threading.RLock()
        self.log = []
        self.hooks = {}
        self.camera = fake_camera()
        self.camera_names = ['FakeCam', 'Second Cam']
        self.camera_selected = 0
        self.display = fake_display()
        self.mount = fake_mount()
        self.mount_connected = True
        self.jog = fake_idle_jog()
        self.reticule = fake_reticule()
        self.scope = fake_scope_state()
        self.annotation_status = {'available': False, 'has_plate_solve_info': False}
        self.thermal = fake_thermal_state()
        self.focuser = fake_focuser_state()
        self.livestack = fake_livestack_state()
        self.livestack_seq = 0
        self.capture = fake_capture_state()
        self.capture_seq = 0
        self.recording_stop_confirms = True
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
        self.local_login_codes = set()
        self.local_login_sessions = set()
        self.local_login_redemptions = 0

    def reset(self):
        with self.lock:
            self.log = []
            self.hooks = {}
            self.pair_codes = set()
            self.pair_sessions = set()
            self.pair_redemptions = 0
            self.local_login_codes = set()
            self.local_login_sessions = set()
            self.local_login_redemptions = 0
            self.camera = fake_camera()
            self.camera_names = ['FakeCam', 'Second Cam']
            self.camera_selected = 0
            self.display = fake_display()
            self.mount = fake_mount()
            self.mount_connected = True
            self.jog = fake_idle_jog()
            self.reticule = fake_reticule()
            self.scope = fake_scope_state()
            self.annotation_status = {'available': False, 'has_plate_solve_info': False}
            self.thermal = fake_thermal_state()
            self.focuser = fake_focuser_state()
            self.livestack = fake_livestack_state()
            self.livestack_seq = 0
            self.capture = fake_capture_state()
            self.capture_seq = 0
            self.recording_stop_confirms = True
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

    def _camera_list_result(self):
        return {
            'available': True,
            'selected_index': self.camera_selected,
            'selected': self.camera_names[self.camera_selected],
            'cameras': [
                {'index': index, 'device_name': name,
                 'selected': index == self.camera_selected}
                for index, name in enumerate(self.camera_names)
            ],
        }

    def _mount_prefix(self):
        driver = str((self.mount.get('identity') or {}).get('driver_name') or '')
        return driver[:-6] if driver.endswith('Driver') else 'Fake'

    def _mount_list_result(self):
        name = (self.mount.get('identity') or {}).get('mount_name') or (self._mount_prefix() + 'Mount')
        return {
            'available': True,
            'selected_index': 0,
            'selected': name,
            'mounts': [
                {'index': 0, 'name': name, 'selected': True,
                 'connected': self.mount_connected, 'ascom': True},
                {'index': 1, 'name': 'Spare Mount', 'selected': False,
                 'connected': False, 'ascom': True},
            ],
        }

    def _scope_status_locked(self):
        scope = copy.deepcopy(self.scope)
        live = scope.get('live_view') or {}
        live['opened'] = bool(self.camera.get('device_open', True))
        scope['live_view'] = live
        return scope

    def _scope_with_reply(self, payload):
        result = dict(payload)
        result['scope'] = self._scope_status_locked()
        return result

    def _capture_status_locked(self):
        fmt = (((self.camera or {}).get('controls') or {}).get('OutputFormat') or {}).get('value')
        info = fake_capture_format(fmt)
        native = copy.deepcopy(self.capture['native'])
        native.update({
            'camera': self.camera.get('camera'),
            'connected': bool(self.camera.get('connected')),
            'capturing': bool(self.camera.get('capturing')),
            'output_format': fmt or None,
            'output_format_kind': info['kind'] or None,
            'output_format_label': info['format'] or None,
            'output_format_extension': info['extension'],
        })
        return {'still': copy.deepcopy(self.capture['still']),
                'recording': copy.deepcopy(self.capture['recording']),
                'native': native}

    def _livestack_public_locked(self):
        ls = self.livestack
        supported = bool(ls.get('supported', True))
        transform = bool(ls.get('transform_present')) if supported else False
        active = bool(ls.get('active')) if supported else False
        if not supported:
            reason = 'unsupported'
        elif not active:
            reason = 'not_active'
        elif not transform:
            reason = 'transform_unavailable'
        else:
            reason = None
        on = bool(supported and active and transform and reason is None)
        paused = ls.get('paused') if transform else None
        frames = ls.get('stacked_frames') if transform else None
        total = ls.get('total_frames') if transform else None
        last_saved = ls.get('last_saved_at_frames') if transform else None
        align = ls.get('align_active') if transform else None
        drift = copy.deepcopy(ls.get('drift_offset')) if transform else None
        methods = bool(ls.get('_methods', True))
        save_stack_method = ('SaveFrame' if on and ls.get('_save_frame', True) else None)
        save_viewed_method = ('SaveFrameAsSeen'
                              if on and ls.get('_save_viewed', True) else None)
        frames_ready = (isinstance(frames, int) and not isinstance(frames, bool) and
                        frames > 0)
        errors = copy.deepcopy(ls.get('errors') or {})
        if transform and frames is None:
            errors.setdefault('stacked_frames', 'unavailable')
        return {
            'supported': supported,
            'active': active if supported else None,
            'transform_present': transform,
            'paused': paused,
            'stacked_frames': frames,
            'total_frames': total,
            'last_saved_at_frames': last_saved,
            'drift_offset': drift,
            'align_active': align,
            'can_pause': bool(on and methods and ls.get('_pause_method', True) and
                              paused is False),
            'can_resume': bool(on and methods and ls.get('_resume_method', True) and
                               paused is True),
            'can_reset': bool(on and methods and ls.get('_reset_method', True)),
            'can_auto_stretch': bool(on and methods and ls.get('_stretch_method', True)),
            'can_auto_white_balance': bool(on and methods and
                                           ls.get('_balance_method', True)),
            'can_save_stack': bool(frames_ready and save_stack_method),
            'can_save_viewed': bool(frames_ready and save_viewed_method),
            'save_stack_method': save_stack_method,
            'save_viewed_method': save_viewed_method,
            'reason': reason,
            'errors': errors,
        }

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
        if command == 'camera.list':
            if params:
                raise FakeCommandError('invalid_params', 'camera.list takes no parameters')
            with self.lock:
                return copy.deepcopy(self._camera_list_result())
        if command == 'camera.select':
            index = params.get('index')
            name = params.get('device_name')
            with self.lock:
                names = list(self.camera_names)
                if isinstance(index, bool) or not isinstance(index, int) or \
                        not 0 <= index < len(names) or name != names[index]:
                    raise FakeCommandError('camera_list_changed',
                                           'Camera list changed; refresh the list and try again')
                if self.camera.get('capturing'):
                    raise FakeCommandError('busy', 'Stop capture before switching cameras')
                self.camera_selected = index
                self.camera = fake_camera(device=name)
                return copy.deepcopy(self.camera)
        if command in ('camera.format.set', 'camera.output_format.set'):
            control_name = 'ColourSpace' if command == 'camera.format.set' else 'OutputFormat'
            with self.lock:
                control = self.camera['controls'].get(control_name)
                value = params.get('value')
                if not control or not isinstance(value, str) or \
                        value not in control.get('available_values', []):
                    raise FakeCommandError('invalid_params', 'format must be advertised')
                control['value'] = value
                return copy.deepcopy(self.camera)
        if command == 'display.get':
            with self.lock:
                return copy.deepcopy(self.display)
        if command == 'display.set':
            with self.lock:
                for key in ('black', 'mid', 'white', 'enabled'):
                    if key in params:
                        self.display[key] = params[key]
                return copy.deepcopy(self.display)
        if command == 'display.zoom.set':
            zoom = params.get('zoom')
            if isinstance(zoom, bool) or not isinstance(zoom, (int, float)) or \
                    int(zoom) != zoom or not 0 <= int(zoom) <= 1600:
                raise FakeCommandError('invalid_params', 'zoom must be an integer from 0 to 1600')
            with self.lock:
                self.display['zoom'] = float(int(zoom))
                return copy.deepcopy(self.display)
        if command == 'mount.list':
            if params:
                raise FakeCommandError('invalid_params', 'mount.list takes no parameters')
            with self.lock:
                return copy.deepcopy(self._mount_list_result())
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
            with self.lock:
                return copy.deepcopy(self.annotation_status)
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
        if command == 'scope.status':
            if params:
                raise FakeCommandError('invalid_params', 'scope.status takes no parameters')
            with self.lock:
                return self._scope_status_locked()
        if command == 'scope.target_name.set':
            if not isinstance(params, dict) or set(params) != {'value'}:
                raise FakeCommandError('invalid_params', 'scope.target_name.set needs value')
            raw = params.get('value')
            if not isinstance(raw, str):
                raise FakeCommandError('invalid_params', 'value must be a string')
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
                raise FakeCommandError('invalid_params', 'Target name contains control characters')
            value = raw.strip()
            if not value:
                raise FakeCommandError('invalid_params', 'Target name must not be empty')
            if len(value) > 128:
                raise FakeCommandError('invalid_params', 'Target name must be 128 characters or fewer')
            if any(ch in '/\\:*?"<>|' for ch in value) or value in ('.', '..'):
                raise FakeCommandError('invalid_params',
                                       'Target name cannot contain path or reserved filename characters')
            with self.lock:
                target = self.scope.setdefault('target_name', {})
                if not target.get('available'):
                    raise FakeCommandError('unsupported', 'SharpCap TargetName is unavailable')
                target['value'] = value
                return self._scope_with_reply({'requested': value, 'readback': value,
                                               'confirmed': True})
        if command in ('scope.night_mode.set', 'scope.keep_awake.set'):
            field = 'night_mode' if command == 'scope.night_mode.set' else 'keep_awake'
            if not isinstance(params, dict) or set(params) != {'enabled'}:
                raise FakeCommandError('invalid_params', command + ' needs enabled')
            enabled = params.get('enabled')
            if not isinstance(enabled, bool):
                raise FakeCommandError('invalid_params', 'enabled must be true or false')
            with self.lock:
                item = self.scope.setdefault(field, {})
                if not item.get('available') or item.get('controllable') is False:
                    raise FakeCommandError('unsupported', 'SharpCap shortcut is unavailable')
                item['enabled'] = enabled
                return self._scope_with_reply({'requested': enabled, 'readback': enabled,
                                               'confirmed': True})
        if command == 'scope.live_view.restore':
            if params:
                raise FakeCommandError('invalid_params', 'scope.live_view.restore takes no parameters')
            with self.lock:
                if not self.camera.get('device_open', True):
                    raise FakeCommandError('camera_closed', 'Camera is not open in SharpCap')
                if self.camera.get('capturing') or self.capture['still'].get('state') in ('capturing', 'cancelling') or self.capture['recording'].get('state') in ('starting', 'recording', 'stopping'):
                    raise FakeCommandError('busy', 'Wait for the active capture or recording to finish')
                live = self.scope.get('live_view') or {}
                if not live.get('available'):
                    raise FakeCommandError('unsupported', 'SharpCap camera live view state is unavailable')
                before = copy.deepcopy(live)
                changes = []
                if live.get('live_view') is False and live.get('can_run_in_live_mode') is not False:
                    live['live_view'] = True
                    changes.append('live_view')
                if live.get('is_previewing') is False:
                    if not live.get('can_start_preview'):
                        raise FakeCommandError('unsupported', 'SharpCap camera preview cannot be started')
                    live['is_previewing'] = True
                    changes.append('start_preview')
                self.scope['live_view'] = live
                after = copy.deepcopy(live)
                confirmed = bool(after.get('is_previewing') is True and not (
                    after.get('live_view') is False and
                    after.get('can_run_in_live_mode') is not False))
                return {'requested': 'restore_live_view', 'before': before, 'after': after,
                        'changes': changes, 'changed': bool(changes),
                        'confirmed': confirmed, 'scope': self._scope_status_locked()}
        if command == 'camera.thermal.status':
            if params:
                raise FakeCommandError('invalid_params', 'camera.thermal.status takes no parameters')
            with self.lock:
                return copy.deepcopy(self.thermal)
        if command == 'camera.thermal.set':
            if not isinstance(params, dict) or not params:
                raise FakeCommandError('invalid_params',
                                       'camera.thermal.set needs target_temperature or cooler_on')
            keys = set(params)
            if keys == {'target_temperature'}:
                value = params.get('target_temperature')
                if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                        not math.isfinite(float(value))):
                    raise FakeCommandError('invalid_params',
                                           'target_temperature must be a finite number')
                action = 'target'
            elif keys == {'cooler_on'}:
                if not isinstance(params.get('cooler_on'), bool):
                    raise FakeCommandError('invalid_params', 'cooler_on must be true or false')
                action = 'cooler'
            else:
                raise FakeCommandError('invalid_params',
                                       'camera.thermal.set needs exactly one of target_temperature or cooler_on')
            with self.lock:
                if self.camera.get('capturing'):
                    raise FakeCommandError('busy', 'Do not change controls during a capture')
                thermal = self.thermal
                if not thermal.get('available') or not thermal.get('cooling_supported'):
                    raise FakeCommandError('unsupported',
                                           'Camera does not expose cooling controls; cooling commands were not sent')
                if action == 'target':
                    if not thermal.get('target_temperature_controllable'):
                        raise FakeCommandError('read_only', 'Target temperature control is read-only')
                    value = float(params['target_temperature'])
                    low = thermal.get('target_min_c')
                    high = thermal.get('target_max_c')
                    if (isinstance(low, (int, float)) and value < low) or \
                            (isinstance(high, (int, float)) and value > high):
                        raise FakeCommandError('out_of_range',
                                               'Target temperature is outside the device range')
                    before = thermal.get('target_temperature_c')
                    thermal['target_temperature_c'] = value
                    return {'requested_temperature_c': value,
                            'before_temperature_c': before,
                            'readback_temperature_c': value,
                            'confirmed': True,
                            'thermal': copy.deepcopy(thermal)}
                if not thermal.get('cooler_on_controllable'):
                    raise FakeCommandError('read_only', 'Cooler switch is read-only')
                enabled = params['cooler_on']
                before = thermal.get('cooler_on')
                thermal['cooler_on'] = enabled
                thermal['cooler_power_percent'] = 60.0 if enabled else 0.0
                return {'requested_cooler_on': enabled,
                        'before_cooler_on': before,
                        'readback_cooler_on': enabled,
                        'confirmed': True,
                        'thermal': copy.deepcopy(thermal)}
        if command == 'focuser.status':
            if params:
                raise FakeCommandError('invalid_params', 'focuser.status takes no parameters')
            with self.lock:
                return copy.deepcopy(self.focuser)
        if command == 'focuser.move':
            if not isinstance(params, dict) or set(params) != {'position'}:
                raise FakeCommandError('invalid_params', 'focuser.move needs position')
            position = params.get('position')
            if isinstance(position, bool) or not isinstance(position, int):
                raise FakeCommandError('invalid_params', 'position must be an integer step value')
            if position < 0:
                raise FakeCommandError('out_of_range', 'Focuser position must not be negative')
            with self.lock:
                focuser = self.focuser
                if not focuser.get('available'):
                    raise FakeCommandError('no_focuser', 'No focuser selected in SharpCap')
                if focuser.get('connected') is False:
                    raise FakeCommandError('focuser_disconnected', 'Focuser is not connected in SharpCap')
                if focuser.get('connected') is not True:
                    raise FakeCommandError('focuser_connection_unknown',
                                           'Focuser connection state is unavailable')
                if not focuser.get('can_move'):
                    raise FakeCommandError('unsupported', 'Focuser cannot be moved safely')
                if focuser.get('is_moving') is True or focuser.get('move_pending') is True:
                    raise FakeCommandError('busy', 'Focuser is already moving')
                if position > focuser.get('max_step', 0):
                    raise FakeCommandError('out_of_range', 'Focuser position is outside range')
                before = focuser.get('position')
                if position == before:
                    return {'requested_position': position, 'before_position': before,
                            'readback_position': before, 'arrived': True,
                            'accepted': True, 'changed': False, 'moving': False,
                            'focuser': copy.deepcopy(focuser)}
                focuser['position'] = position
                focuser['is_moving'] = True
                focuser['raw_is_moving'] = True
                focuser['move_pending'] = True
                focuser['target_position'] = position
                focuser['move_unconfirmed'] = False
                focuser['last_requested_position'] = position
                return {'requested_position': position, 'before_position': before,
                        'readback_position': position, 'arrived': False,
                        'accepted': True, 'changed': True, 'moving': True,
                        'focuser': copy.deepcopy(focuser)}
        if command == 'focuser.stop':
            if params:
                raise FakeCommandError('invalid_params', 'focuser.stop takes no parameters')
            with self.lock:
                focuser = self.focuser
                if not focuser.get('available'):
                    raise FakeCommandError('no_focuser', 'No focuser selected in SharpCap')
                if focuser.get('connected') is False:
                    raise FakeCommandError('focuser_disconnected', 'Focuser is not connected in SharpCap')
                if focuser.get('connected') is not True:
                    raise FakeCommandError('focuser_connection_unknown',
                                           'Focuser connection state is unavailable')
                if not focuser.get('can_stop'):
                    raise FakeCommandError('unsupported', 'Focuser driver does not expose a stop command')
                before = focuser.get('position')
                focuser['is_moving'] = False
                focuser['raw_is_moving'] = False
                focuser['move_pending'] = False
                focuser['target_position'] = None
                focuser['last_requested_position'] = None
                focuser['move_unconfirmed'] = False
                return {'requested': 'stop', 'stop_method': focuser.get('stop_method'),
                        'before_position': before, 'readback_position': before,
                        'moving': False, 'confirmed': True,
                        'focuser': copy.deepcopy(focuser)}
        if command == 'camera.capture.status':
            if params:
                raise FakeCommandError('invalid_params', 'camera.capture.status takes no parameters')
            with self.lock:
                return self._capture_status_locked()
        if command == 'camera.capture.still':
            if params:
                raise FakeCommandError('invalid_params', 'camera.capture.still takes no parameters')
            with self.lock:
                fmt = ((self.camera.get('controls') or {}).get('OutputFormat') or {}).get('value')
                info = fake_capture_format(fmt)
                if info['kind'] != 'still':
                    raise FakeCommandError('capture_format_unsupported',
                                           'Select PNG or FITS in SharpCap OutputFormat for a still capture')
                still = self.capture['still']
                recording = self.capture['recording']
                if self.camera.get('capturing') or still.get('state') in ('capturing', 'cancelling'):
                    raise FakeCommandError('busy', 'Stop the active capture before taking a still')
                if recording.get('state') in ('starting', 'recording', 'stopping'):
                    raise FakeCommandError('busy', 'Stop recording before taking a still')
                self.capture_seq += 1
                capture_id = 'fake-still-%d' % self.capture_seq
                still.update({
                    'capture_id': capture_id, 'state': 'capturing',
                    'path': '/fake/captures/TouchUI_%d%s' % (self.capture_seq, info['extension']),
                    'format': info['format'], 'output_format': fmt,
                    'saved': False, 'file_size': None, 'error': None,
                    'elapsed_seconds': 0.0, 'started_utc': '2026-12-19T00:00:00Z',
                    'finished_utc': None, 'cancelling': False, 'cancelled': False,
                })
                self.capture['native']['capturing_single_frame'] = True
                return self._capture_status_locked()
        if command == 'camera.capture.cancel':
            if not isinstance(params, dict) or set(params) != {'capture_id'}:
                raise FakeCommandError('invalid_params', 'capture_id is required')
            with self.lock:
                still = self.capture['still']
                if still.get('capture_id') != params.get('capture_id'):
                    raise FakeCommandError('capture_not_found', 'Still capture job not found')
                if still.get('state') in ('capturing', 'cancelling'):
                    still['state'] = 'cancelling'
                    still['cancelling'] = True
                return self._capture_status_locked()
        if command == 'camera.recording.start':
            if not isinstance(params, dict) or set(params) != {'duration_seconds'}:
                raise FakeCommandError('invalid_params', 'duration_seconds is required')
            seconds = params.get('duration_seconds')
            if (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or
                    not 1 <= float(seconds) <= 3600):
                raise FakeCommandError('invalid_params',
                                       'duration_seconds must be between 1 and 3600')
            with self.lock:
                fmt = ((self.camera.get('controls') or {}).get('OutputFormat') or {}).get('value')
                info = fake_capture_format(fmt)
                if info['kind'] != 'video':
                    raise FakeCommandError('capture_format_unsupported',
                                           'Select AVI or SER in SharpCap OutputFormat for recording')
                still = self.capture['still']
                recording = self.capture['recording']
                if self.camera.get('capturing'):
                    raise FakeCommandError('busy', 'SharpCap is already capturing')
                if still.get('state') in ('capturing', 'cancelling'):
                    raise FakeCommandError('busy', 'Wait for the still capture to finish before recording')
                if recording.get('state') in ('starting', 'recording', 'stopping'):
                    raise FakeCommandError('busy', 'A recording is already active')
                self.capture_seq += 1
                capture_id = 'fake-rec-%d' % self.capture_seq
                self.camera['capturing'] = True
                recording.update({
                    'capture_id': capture_id, 'state': 'recording', 'active': True,
                    'external': False, 'confirmed': True, 'capturing': True,
                    'format': info['format'], 'output_format': fmt,
                    'duration_seconds': float(seconds), 'elapsed_seconds': 0.0,
                    'remaining_seconds': float(seconds), 'overdue': False,
                    'last_filename': '/fake/captures/TouchUI_%d%s' % (
                        self.capture_seq, info['extension']),
                    'frame_count': 0, 'stop_requested': False, 'stop_confirmed': None,
                    'error': None, 'started_utc': '2026-12-19T00:00:00Z',
                    'finished_utc': None,
                })
                return self._capture_status_locked()
        if command == 'camera.recording.stop':
            if params:
                raise FakeCommandError('invalid_params', 'camera.recording.stop takes no parameters')
            with self.lock:
                recording = self.capture['recording']
                native_cap = bool(self.camera.get('capturing'))
                active = recording.get('state') in ('starting', 'recording', 'stopping')
                if not native_cap and not active:
                    return self._capture_status_locked()
                recording['stop_requested'] = True
                if not active and native_cap:
                    recording['external'] = True
                if self.recording_stop_confirms:
                    self.camera['capturing'] = False
                    recording.update({
                        'state': 'stopped', 'active': False, 'confirmed': True,
                        'capturing': False, 'stop_confirmed': True,
                        'remaining_seconds': 0.0,
                        'elapsed_seconds': float(recording.get('duration_seconds') or 0.0),
                        'finished_utc': '2026-12-19T00:00:05Z',
                    })
                else:
                    recording.update({
                        'state': 'stopping', 'active': True, 'capturing': True,
                        'confirmed': False, 'stop_confirmed': False,
                    })
                return self._capture_status_locked()
        if command == 'camera.save_viewed':
            if params:
                raise FakeCommandError('invalid_params', 'camera.save_viewed takes no parameters')
            with self.lock:
                fmt = ((self.camera.get('controls') or {}).get('OutputFormat') or {}).get('value')
                if fake_capture_format(fmt)['kind'] == 'video':
                    raise FakeCommandError('capture_format_unsupported',
                                           'Switch OutputFormat to PNG or FITS to save the viewed image')
                still = self.capture['still']
                recording = self.capture['recording']
                if (self.camera.get('capturing') or
                        still.get('state') in ('capturing', 'cancelling') or
                        recording.get('state') in ('starting', 'recording', 'stopping')):
                    raise FakeCommandError('busy', 'Wait for the active capture or recording to finish')
            return {'saved': True}
        if command == 'livestack.status':
            if params:
                raise FakeCommandError('invalid_params', 'livestack.status takes no parameters')
            with self.lock:
                return self._livestack_public_locked()
        if command == 'livestack.action':
            if not isinstance(params, dict) or set(params) != {'action'}:
                raise FakeCommandError('invalid_params', 'livestack.action needs action')
            action = params.get('action')
            if action not in ('pause', 'resume', 'reset', 'auto_stretch',
                              'auto_white_balance'):
                raise FakeCommandError('invalid_params', 'Unsupported Live Stacking action')
            with self.lock:
                st = self._livestack_public_locked()
                if not st['supported']:
                    raise FakeCommandError('unsupported',
                                           'SharpCap Live Stacking API is unavailable')
                if st['reason'] == 'transform_unavailable':
                    raise FakeCommandError('livestack_unavailable',
                                           'SharpCap Live Stacking transform is unavailable')
                if st['reason'] == 'state_unavailable':
                    raise FakeCommandError('livestack_state_unavailable',
                                           'SharpCap Live Stacking state is unavailable')
                if st['active'] is not True:
                    raise FakeCommandError(
                        'livestack_inactive',
                        'Start Live Stacking in SharpCap first; TouchUI cannot start it')
                ls = self.livestack
                if action in ('pause', 'resume'):
                    if action == 'pause':
                        if not st['can_pause']:
                            code = 'invalid_state' if st['paused'] is True else 'unsupported'
                            raise FakeCommandError(code, 'Cannot pause live stacking')
                        ls['paused'] = True
                    else:
                        if not st['can_resume']:
                            code = 'invalid_state' if st['paused'] is False else 'unsupported'
                            raise FakeCommandError(code, 'Cannot resume live stacking')
                        ls['paused'] = False
                    ls.setdefault('_action_calls', []).append(action)
                    after = self._livestack_public_locked()
                    return {'action': action,
                            'method': 'Actions.Pause' if action == 'pause' else 'Actions.Resume',
                            'dispatched': True, 'confirmed': True,
                            'readback_paused': after['paused'], 'livestack': after}
                if action == 'reset':
                    if not st['can_reset']:
                        raise FakeCommandError('unsupported', 'Live Stacking Reset is unavailable')
                    before = st['stacked_frames']
                    ls['stacked_frames'] = 0
                    ls['total_frames'] = 0
                    ls['last_saved_at_frames'] = 0
                    ls.setdefault('_action_calls', []).append(action)
                    after = self._livestack_public_locked()
                    return {'action': action, 'method': 'Reset', 'dispatched': True,
                            'confirmed': True, 'frames_before': before,
                            'readback_stacked_frames': after['stacked_frames'],
                            'livestack': after}
                if action == 'auto_stretch':
                    if not st['can_auto_stretch']:
                        raise FakeCommandError('unsupported',
                                               'Live Stacking auto stretch is unavailable')
                    method = 'Actions.DoAutoStretch'
                else:
                    if not st['can_auto_white_balance']:
                        raise FakeCommandError('unsupported',
                                               'Live Stacking auto white balance is unavailable')
                    method = 'Actions.DoAutoWhiteBalance'
                ls.setdefault('_action_calls', []).append(action)
                after = self._livestack_public_locked()
                return {'action': action, 'method': method, 'dispatched': True,
                        'confirmed': None, 'readback_paused': after['paused'],
                        'livestack': after}
        if command == 'livestack.save':
            if not isinstance(params, dict):
                raise FakeCommandError('invalid_params', 'livestack.save needs a parameter object')
            keys = set(params)
            if keys - {'mode', 'bit_depth'}:
                raise FakeCommandError('invalid_params', 'Unexpected save parameter')
            mode = params.get('mode')
            if mode not in ('stack', 'viewed'):
                raise FakeCommandError('invalid_params', "mode must be 'stack' or 'viewed'")
            if mode == 'viewed':
                if 'bit_depth' in params:
                    raise FakeCommandError('invalid_params',
                                           'bit_depth is only valid for stack saves')
                bit_depth = None
            else:
                bit_depth = params.get('bit_depth', 16)
                if (isinstance(bit_depth, bool) or not isinstance(bit_depth, int) or
                        bit_depth not in (8, 16)):
                    raise FakeCommandError('invalid_params', 'bit_depth must be 8 or 16')
            with self.lock:
                st = self._livestack_public_locked()
                if not st['supported']:
                    raise FakeCommandError('unsupported',
                                           'SharpCap Live Stacking API is unavailable')
                if st['reason'] == 'transform_unavailable':
                    raise FakeCommandError('livestack_unavailable',
                                           'SharpCap Live Stacking transform is unavailable')
                if st['reason'] == 'state_unavailable':
                    raise FakeCommandError('livestack_state_unavailable',
                                           'SharpCap Live Stacking state is unavailable')
                if st['active'] is not True:
                    raise FakeCommandError(
                        'livestack_inactive',
                        'Start Live Stacking in SharpCap first; TouchUI cannot start it')
                if st['stacked_frames'] is None:
                    raise FakeCommandError('livestack_state_unavailable',
                                           'Stacked frame count is unavailable; save refused')
                if st['stacked_frames'] <= 0:
                    raise FakeCommandError('empty_stack',
                                           'No frames have been stacked yet; nothing was saved')
                if mode == 'stack' and not st['can_save_stack']:
                    raise FakeCommandError('unsupported', 'Live Stacking SaveFrame is unavailable')
                if mode == 'viewed' and not st['can_save_viewed']:
                    raise FakeCommandError('unsupported',
                                           'Live Stacking displayed-view save is unavailable')
                self.livestack_seq += 1
                method = 'SaveFrame' if mode == 'stack' else 'SaveFrameAsSeen'
                file_path = ('/fake/captures/LiveStack_%d.fits' % self.livestack_seq
                             if mode == 'stack'
                             else '/fake/captures/LiveStackSeen_%d.png' % self.livestack_seq)
                override = self.livestack.get('_save_result')
                if isinstance(override, dict):
                    confirmed = bool(override.get('confirmed'))
                    reason = override.get('reason')
                    file_path = override.get('file', file_path if confirmed else None)
                    file_exists = override.get('file_exists', True if confirmed else None)
                    file_size = override.get('file_size', 102400 if confirmed else None)
                else:
                    confirmed = True
                    reason = None
                    file_exists = True
                    file_size = 102400
                self.livestack.setdefault('_save_calls', []).append(copy.deepcopy(params))
                if confirmed:
                    self.livestack['last_saved_at_frames'] = st['stacked_frames']
                after = self._livestack_public_locked()
                return {
                    'mode': mode, 'bit_depth': bit_depth, 'method': method,
                    'dispatched': True, 'confirmed': confirmed, 'reason': reason,
                    'file': file_path, 'new_files': [file_path] if file_path else [],
                    'file_exists': file_exists, 'file_size': file_size, 'file_error': None,
                    'frames_before': st['stacked_frames'],
                    'frames_after': after['stacked_frames'],
                    'last_saved_at_frames_before': st['last_saved_at_frames'],
                    'last_saved_at_frames_after': after['last_saved_at_frames'],
                    'livestack': after,
                }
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
        if path == '/api/local/redeem':
            try:
                request = json.loads(raw.decode('utf-8'))
            except Exception:
                self._send(400, {'ok': False, 'error': 'bad_json'})
                return
            code = request.get('login_token') if isinstance(request, dict) else None
            backend = self.server.backend
            with backend.lock:
                valid = isinstance(code, str) and code in backend.local_login_codes
                if valid:
                    backend.local_login_codes.discard(code)
                    backend.local_login_redemptions += 1
                    session = 'fake-local-session-%032d' % backend.local_login_redemptions
                    backend.local_login_sessions.add(session)
                else:
                    session = None
            if not valid:
                self._send(401, {'ok': False, 'error': {'code': 'local_login_invalid',
                                                        'message': 'Local login code is invalid or expired'}})
                return
            self._send(200, {'ok': True, 'session_token': session, 'expires_in': 7200})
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
            valid_session = (request.get('token') in backend.pair_sessions or
                             request.get('token') in backend.local_login_sessions)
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


class FakeHTTPServer(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True


class FakeServer:
    def __init__(self, backend):
        self.backend = backend
        self.httpd = FakeHTTPServer(('127.0.0.1', 0), FakeHandler)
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
        # 15R4B-7: one bounded retry when headless Chrome does not answer its
        # DevTools endpoint within the normal startup window (a busy Windows
        # CI runner: the first launch timed out once in pytest already
        # passed; the browser binary itself is unchanged - no retries and no
        # test behaviour are added anywhere else).
        last_error = None
        for _attempt in range(2):
            try:
                self._start(base_url)
                return
            except RuntimeError as error:
                if not str(error).startswith('Chrome DevTools target unavailable'):
                    raise
                last_error = error
        raise last_error

    def _start(self, base_url):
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
    attach_goto_stop_scenarios(scenarios)
    attach_camera_scenarios(scenarios)
    attach_preview_scenarios(scenarios)
    attach_pairing_scenarios(scenarios)
    attach_plain_login_scenarios(scenarios)
    attach_night_scenarios(scenarios)
    attach_reticule_scenarios(scenarios)
    attach_scope_thermal_scenarios(scenarios)
    attach_focuser_scenarios(scenarios)
    attach_livestack_scenarios(scenarios)
    attach_p1_scenarios(scenarios)
    attach_p2_scenarios(scenarios)
    attach_batch5_scenarios(scenarios)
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

    @scenarios.test('1C: single-column layout keeps card order and a centered 760px width')
    def single_column_layout():
        h.fresh_login()
        geometry_js = """(function(){
          function box(sel){
            var r = document.querySelector(sel).getBoundingClientRect();
            return {left:r.left, right:r.right, top:r.top+scrollY, bottom:r.bottom+scrollY,
                    width:r.width, height:r.height};
          }
          var order = ['.area-camera', '.area-mount', '.area-camera-controls',
                       '.area-catalog', '.area-preview', '.area-livestack',
                       '.area-capture', '.area-features', '.area-display'];
          var root = document.documentElement;
          return {
            order: order.map(box),
            parent: document.querySelector('.area-camera').parentElement.className,
            columns: document.querySelectorAll('.column').length,
            header: box('.top-inner'),
            viewportWidth: window.innerWidth,
            scrollWidth: root.scrollWidth,
            clientWidth: root.clientWidth
          };
        })()"""
        try:
            for width, height, mobile in ((1280, 900, False), (820, 1180, True),
                                          (640, 900, True), (390, 844, True)):
                h.cdp.call('Emulation.setDeviceMetricsOverride', {
                    'width': width, 'height': height,
                    'deviceScaleFactor': 1, 'mobile': mobile})
                time.sleep(0.15)
                g = h.evaluate(geometry_js)
                label = 'w%d' % width
                assert g['parent'] == 'layout', (label, g)
                assert g['columns'] == 0, (label, g['columns'])
                assert g['scrollWidth'] <= g['clientWidth'] + 1, (label, g)
                boxes = g['order']
                for current, following in zip(boxes, boxes[1:]):
                    assert abs(current['left'] - following['left']) <= 1, (label, g)
                    assert abs(current['right'] - following['right']) <= 1, (label, g)
                    assert following['top'] >= current['bottom'] - 1, (label, g)
                assert boxes[0]['width'] <= 740.5, (label, boxes[0])
                assert g['header']['width'] <= 760.5, (label, g['header'])
                expected_header_left = (g['clientWidth'] - g['header']['width']) / 2.0
                assert abs(g['header']['left'] - expected_header_left) <= 1, (label, g['header'])
                if width >= 760:
                    assert abs(boxes[0]['width'] - 740.0) <= 1.0, (label, boxes[0])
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
                  "document.getElementById('stopNotice').textContent.includes('等待设备确认停止')",
                  timeout=1)
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('已确认停止') && "
                  "document.getElementById('toast').textContent.includes('已停止移动')",
                  timeout=5)
        assert 'stop-notice ready' in h.evaluate("document.getElementById('stopNotice').className")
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('已确认停止') && "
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
        h.evaluate("document.activeElement.blur()")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)

    @scenarios.test('1B: window blur and hidden page release held keyboard jog')
    def window_blur_and_hidden():
        h.fresh_login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        b.wait_command('mount.jog.start')
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
        h.evaluate("window.dispatchEvent(new Event('blur'))")
        b.wait_command('mount.jog.stop', timeout=3)
        h.key_event('keyUp', 'Enter', 'Enter', 13)
        h.wait_js("!document.getElementById('stopNotice').hidden && "
                  "document.getElementById('stopNotice').textContent.includes('已确认停止')",
                  timeout=2)
        # Fresh hold, then page hidden.
        before = b.count('mount.jog.stop')
        h.open_fresh()
        h.login()
        jog_focus()
        h.key_event('rawKeyDown', 'Enter', 'Enter', 13)
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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
        h.wait_js("document.getElementById('jogState').textContent.match(/°|租约/)", timeout=3)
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


def attach_goto_stop_scenarios(scenarios):
    h = scenarios.h
    b = scenarios.backend

    @scenarios.test('1S: Stop during GoTo busy backoff suppresses every retry')
    def stop_during_goto_backoff():
        def configure(bk):
            bk.mount = fake_mount(tracking=True)
            def busy(c, p, backend):
                raise FakeCommandError('busy', 'Stop capture before moving the mount')
            bk.hooks['mount.goto'] = busy
        h.fresh_login(configure=configure)
        h.evaluate(
            "(function(){var e=document.getElementById('catalogSearch');"
            "e.value='M42'; e.dispatchEvent(new Event('input',{bubbles:true}));})()")
        h.click('#catalogSearchBtn')
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        h.click('#gotoSelected')
        b.wait_command('mount.goto', timeout=3)
        h.click('#headerStop')
        b.wait_command('mount.stop', timeout=3)
        time.sleep(1.7)
        assert b.count('mount.goto') == 1, b.commands('mount.goto')
        assert b.count('mount.stop') >= 1, b.commands('mount.stop')
        assert 'GoTo 已启动' not in h.toast_text()['text'], h.toast_text()
        assert 'GoTo 已启动' not in h.text('targetInfo'), h.text('targetInfo')

    @scenarios.test('1S: Stop during dynamic target refresh suppresses GoTo')
    def stop_during_dynamic_refresh():
        refresh_entered = threading.Event()
        refresh_release = threading.Event()
        def configure(bk):
            bk.mount = fake_mount(tracking=True)
            bk.solar_targets = [
                {'id': 'Mars', 'name': 'Mars', 'type': 'Planet', 'kind': 'solar-system',
                 'ra_deg': 180.0, 'dec_deg': -5.0, 'epoch': 'J2000',
                 'source': 'SharpCap Solar System', 'dynamic': True,
                 'position_time_utc': '2026-12-15T12:00:00Z'}
            ]
        h.fresh_login(configure=configure)
        h.evaluate(
            "(function(){var k=document.getElementById('catalogKind');"
            "k.value='solar-system'; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
        h.wait_js("document.querySelectorAll('#catalogResults .result').length === 1", timeout=3)
        h.click('#catalogResults .result')
        h.wait_js("document.getElementById('gotoSelected').disabled === false", timeout=2)
        def query_hook(c, p, bk):
            if p.get('id') == 'Mars' and p.get('kinds') == ['solar-system']:
                refresh_entered.set()
                refresh_release.wait(6)
            return bk.default_command(c, p)
        b.hooks['catalog.query'] = query_hook
        h.click('#gotoSelected')
        assert refresh_entered.wait(3), 'dynamic refresh did not start'
        try:
            h.click('#headerStop')
            b.wait_command('mount.stop', timeout=3)
        finally:
            refresh_release.set()
        time.sleep(0.6)
        assert b.count('mount.goto') == 0, b.commands('mount.goto')
        assert 'GoTo 已启动' not in h.toast_text()['text'], h.toast_text()
        assert 'GoTo 已启动' not in h.text('targetInfo'), h.text('targetInfo')
        assert b.count('mount.tracking.set') == 0
        assert b.mount['state']['tracking'] is True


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


    @scenarios.test('1D: bit depth, save format and SharpCap zoom are explicit with readback')
    def camera_format_and_zoom():
        h.fresh_login()
        assert h.text('formatRead') == 'RAW8 · PNG', h.text('formatRead')
        assert h.text('colourSpaceRead') == 'RAW8'
        assert h.text('outputFormatRead') == 'PNG'
        options = h.evaluate(
            "(function(){var s=document.getElementById('outputFormatSelect');"
            "return Array.from(s.options).map(function(o){return {value:o.value,text:o.textContent};});})()")
        assert [item['value'] for item in options] == [
            'PNG files (*.png)', 'FITS files (*.fits)',
            'AVI files (*.avi)', 'SER files (*.ser)'], options
        assert [item['text'] for item in options] == [
            'PNG (*.png)', 'FITS (*.fits)', 'AVI (*.avi)', 'SER (*.ser)'], options

        h.click('#formatCard summary')
        h.wait_js("document.getElementById('formatCard').open === true")
        h.evaluate(
            "(function(){var s=document.getElementById('colourSpaceSelect');"
            "s.value='RAW16';s.dispatchEvent(new Event('change',{bubbles:true}));"
            "document.getElementById('colourSpaceApply').click();})()")
        entry, _ = b.wait_command(
            'camera.format.set', predicate=lambda p: p.get('value') == 'RAW16', timeout=3)
        assert entry['params'] == {'value': 'RAW16'}, entry
        h.wait_js("document.getElementById('colourSpaceRead').textContent === 'RAW16'")
        assert h.text('formatRead') == 'RAW16 · PNG', h.text('formatRead')

        h.evaluate(
            "(function(){var s=document.getElementById('outputFormatSelect');"
            "s.value='FITS files (*.fits)';s.dispatchEvent(new Event('change',{bubbles:true}));"
            "document.getElementById('outputFormatApply').click();})()")
        entry, _ = b.wait_command(
            'camera.output_format.set',
            predicate=lambda p: p.get('value') == 'FITS files (*.fits)', timeout=3)
        assert entry['params'] == {'value': 'FITS files (*.fits)'}, entry
        h.wait_js("document.getElementById('outputFormatRead').textContent === 'FITS' && "
                  "document.getElementById('formatRead').textContent === 'RAW16 · FITS'")

        h.click('.area-display summary')
        h.wait_js("document.querySelector('.area-display').open === true")
        assert h.text('zoomRead') == '100%', h.text('zoomRead')
        assert h.evaluate("document.getElementById('zoomRange').disabled") is False
        h.click('#zoomPlus')
        entry, _ = b.wait_command(
            'display.zoom.set', predicate=lambda p: p.get('zoom') == 125, timeout=3)
        assert entry['params'] == {'zoom': 125}, entry
        h.wait_js("document.getElementById('zoomRead').textContent === '125%'")
        h.click('#zoomAuto')
        b.wait_command('display.zoom.set', predicate=lambda p: p.get('zoom') == 0, timeout=3)
        h.wait_js("document.getElementById('zoomRead').textContent === '自动'")
        h.click('#zoomReset')
        b.wait_command('display.zoom.set', predicate=lambda p: p.get('zoom') == 100, timeout=3)
        h.wait_js("document.getElementById('zoomRead').textContent === '100%'")
        h.evaluate(
            "(function(){var r=document.getElementById('zoomRange');r.value='250';"
            "r.dispatchEvent(new Event('input',{bubbles:true}));"
            "r.dispatchEvent(new Event('change',{bubbles:true}));})()")
        b.wait_command('display.zoom.set', predicate=lambda p: p.get('zoom') == 250, timeout=3)
        h.wait_js("document.getElementById('zoomRead').textContent === '250%'")
        assert b.count('mount.goto') == 0 and b.count('mount.tracking.set') == 0
        assert b.count('mount.jog.start') == 0 and b.count('mount.stop') == 0


    @scenarios.test('1D: camera list switch is explicit, guarded and refreshes selection')
    def camera_picker():
        h.fresh_login()
        assert h.text('cameraListRead') == 'FakeCam', h.text('cameraListRead')
        h.click('#cameraPicker summary')
        h.wait_js("document.getElementById('cameraPicker').open === true")
        rows = h.evaluate(
            "(function(){return Array.from(document.querySelectorAll('#cameraList .camera-option')).map("
            "function(row){var b=row.querySelector('button'); return {name:row.querySelector('.name').textContent,"
            "text:b.textContent, disabled:b.disabled, selected:row.classList.contains('selected')};});})()")
        assert [row['name'] for row in rows] == ['FakeCam', 'Second Cam'], rows
        assert rows[0]['selected'] is True and rows[0]['disabled'] is True and rows[0]['text'] == '当前', rows
        assert rows[1]['selected'] is False and rows[1]['disabled'] is False and rows[1]['text'] == '切换', rows

        h.evaluate(
            "(function(){var b=document.querySelectorAll('#cameraList .camera-option button')[1];"
            "b.click();})()")
        entry, _ = b.wait_command(
            'camera.select', predicate=lambda p: p.get('device_name') == 'Second Cam', timeout=3)
        assert entry['params'] == {'index': 1, 'device_name': 'Second Cam'}, entry
        h.wait_js("document.getElementById('cameraName').textContent === 'Second Cam' && "
                  "document.getElementById('cameraListRead').textContent === 'Second Cam'", timeout=3)
        rows = h.evaluate(
            "(function(){return Array.from(document.querySelectorAll('#cameraList .camera-option')).map("
            "function(row){var b=row.querySelector('button'); return {name:row.querySelector('.name').textContent,"
            "text:b.textContent, disabled:b.disabled, selected:row.classList.contains('selected')};});})()")
        assert rows[1]['selected'] is True and rows[1]['disabled'] is True, rows
        assert rows[0]['selected'] is False and rows[0]['disabled'] is False, rows
        assert b.count('mount.goto') == 0 and b.count('mount.tracking.set') == 0
        assert b.count('mount.jog.start') == 0 and b.count('mount.stop') == 0

        # A busy/refused switch reports failure and leaves the current camera visible.
        def select_busy(command, params, backend):
            raise FakeCommandError('busy', 'Stop capture before switching cameras')
        h.fresh_login(configure=lambda bk: bk.hooks.update({'camera.select': select_busy}))
        h.evaluate(
            "(function(){var b=document.querySelectorAll('#cameraList .camera-option button')[1];"
            "b.click();})()")
        h.wait_js("document.getElementById('toast').textContent.indexOf('摄像头切换失败：') === 0", timeout=3)
        assert h.text('cameraName') == 'FakeCam', h.text('cameraName')
        assert h.text('cameraListRead') == 'FakeCam', h.text('cameraListRead')

        # Refresh button re-reads the list without selecting anything.
        before = b.count('camera.list')
        selects_before = b.count('camera.select')
        h.click('#cameraListRefresh')
        deadline = time.time() + 3
        while time.time() < deadline and b.count('camera.list') <= before:
            time.sleep(0.05)
        assert b.count('camera.list') > before
        assert b.count('camera.select') == selects_before


    @scenarios.test('1D: mount and focuser connect/disconnect controls are absent and SharpCap owns connection')
    def mount_and_focuser_connection_removed():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('mountName').textContent === 'FakeMount'", timeout=3)
        assert h.evaluate("document.getElementById('mountConnection') === null") is True
        assert h.evaluate("document.getElementById('mountConnectionApply') === null") is True
        assert h.evaluate("document.getElementById('mountConnectionRead') === null") is True
        assert h.evaluate("document.getElementById('mountConnectionNote') === null") is True
        assert h.evaluate("document.getElementById('mountList') === null") is True
        assert h.evaluate("document.getElementById('mountListRefresh') === null") is True
        assert h.evaluate("document.getElementById('focuserCard') !== null") is True
        page_text = h.evaluate("document.body.innerText")
        for removed_label in ('底座连接', '断开底座',
                              '连接调焦器', '断开调焦器'):
            assert removed_label not in page_text, removed_label
        time.sleep(0.3)
        assert b.count('mount.status') > 0
        assert b.count('mount.list') == 0, b.count('mount.list')
        for forbidden in ('mount.connection.set', 'focuser.connection.set',
                          'focuser.connect', 'focuser.disconnect'):
            assert b.count(forbidden) == 0, (forbidden, b.commands(forbidden))

        # A mount loaded as disconnected stays visible as unavailable with no
        # connect button; selecting/connecting remains SharpCap's job.
        def disconnected(bk):
            bk.mount = fake_mount(connected=False)
            bk.mount_connected = False

        h.fresh_login(configure=disconnected)
        h.wait_js("document.getElementById('mountPill').textContent === '底座不可用'", timeout=3)
        assert h.text('mountName') == 'FakeMount', h.text('mountName')
        assert h.evaluate("document.getElementById('mountConnection') === null") is True
        assert h.evaluate("document.getElementById('mountConnectionApply') === null") is True
        time.sleep(0.3)
        assert b.count('mount.connection.set') == 0
        assert b.count('mount.list') == 0, b.count('mount.list')
        for forbidden in ('mount.goto', 'mount.sync', 'mount.tracking.set',
                          'mount.jog.start', 'mount.stop', 'focuser.move',
                          'focuser.stop'):
            assert b.count(forbidden) == 0, (forbidden, b.commands(forbidden))


    @scenarios.test('1J: raw still and native recording are explicit, guarded and read back')
    def real_capture_and_recording():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('captureFormatNote').textContent.indexOf('PNG') === 0")
        assert h.evaluate("document.getElementById('captureCard').open") is False
        assert h.text('captureSummary') == '空闲', h.text('captureSummary')
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        h.click('#captureCard summary')
        h.wait_js("document.getElementById('captureCard').open === true")
        assert h.text('stillStateRead') == '空闲', h.text('stillStateRead')
        assert h.text('recordStateRead') == '空闲', h.text('recordStateRead')
        assert h.evaluate("document.getElementById('stillStateRead').getAttribute('data-symbol')") == '—'
        assert h.evaluate("document.getElementById('recordStateRead').getAttribute('data-symbol')") == '—'
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCancelBtn').disabled") is True
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is False
        assert h.evaluate("document.getElementById('recordStopBtn').disabled") is True
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False
        assert h.text('stillInfo') == '尚未进行原始拍摄', h.text('stillInfo')
        assert h.text('recordInfo') == '未录制', h.text('recordInfo')

        # Async raw still capture: begins, blocks header SaveAsViewed and duplicates, then saves.
        h.click('#stillCaptureBtn')
        entry, still_after = b.wait_command('camera.capture.still', timeout=3)
        assert entry['params'] == {}, entry
        h.wait_js("document.getElementById('stillStateRead').textContent === '单帧采集中'", timeout=3)
        assert h.evaluate("document.getElementById('stillStateRead').getAttribute('data-symbol')") == '◷'
        h.wait_js("document.getElementById('toast').textContent === '原始拍摄已开始'", timeout=3)
        assert h.evaluate("document.getElementById('activeTasks').hidden") is False
        assert h.evaluate("document.getElementById('activeStillTask').hidden") is False
        assert h.text('activeStillText') == '原始拍摄 · 原始帧采集中', h.text('activeStillText')
        assert h.evaluate("document.getElementById('activeStillCancel').disabled") is False
        assert h.text('captureSummary') == '单帧采集中', h.text('captureSummary')
        assert h.evaluate("document.getElementById('stillCancelBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is True
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is True
        assert h.evaluate("document.getElementById('captureBtn').disabled") is True
        with b.lock:
            still = b.capture['still']
            still.update({'state': 'saved', 'saved': True, 'file_size': 2048,
                          'finished_utc': '2026-12-19T00:00:01Z'})
            still_path = still['path']
        h.wait_js("document.getElementById('stillStateRead').textContent === '已保存'", timeout=4)
        assert h.evaluate("document.getElementById('stillStateRead').getAttribute('data-symbol')") == '✓'
        assert h.text('stillInfo') == '原始拍摄已保存：%s（2048 字节）' % still_path, h.text('stillInfo')
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        assert h.text('captureSummary') == '已保存', h.text('captureSummary')
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCancelBtn').disabled") is True

        # Cancel a second still job; no file is claimed saved.
        h.click('#stillCaptureBtn')
        entry, _ = b.wait_command('camera.capture.still', after=still_after, timeout=3)
        assert entry['params'] == {}, entry
        h.wait_js("document.getElementById('stillStateRead').textContent === '单帧采集中'", timeout=3)
        h.wait_js("document.getElementById('activeStillCancel').disabled === false", timeout=3)
        capture_id = b.capture['still']['capture_id']
        h.click('#activeStillCancel')
        cancel_entry, _ = b.wait_command('camera.capture.cancel', timeout=3)
        assert cancel_entry['params'] == {'capture_id': capture_id}, cancel_entry
        h.wait_js("document.getElementById('stillStateRead').textContent === '正在取消'", timeout=3)
        assert h.text('activeStillText') == '原始拍摄 · 正在取消', h.text('activeStillText')
        assert h.text('captureSummary') == '正在取消', h.text('captureSummary')
        with b.lock:
            b.capture['still'].update({'state': 'cancelled', 'saved': False,
                                       'cancelled': True, 'cancelling': False,
                                       'finished_utc': '2026-12-19T00:00:02Z'})
        h.wait_js("document.getElementById('stillStateRead').textContent === '已取消'", timeout=4)
        assert h.text('stillInfo') == '原始拍摄已取消；未保存文件', h.text('stillInfo')
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        assert h.text('captureSummary') == '空闲', h.text('captureSummary')
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False

        # Duration validation gates recording even while output is still PNG.
        h.evaluate(
            "(function(){var i=document.getElementById('recordDuration');i.value='0';"
            "i.dispatchEvent(new Event('input',{bubbles:true}));})()")
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is True
        assert h.text('recordDisabledReason') == '请输入 1 到 3600 秒的录制时长', h.text('recordDisabledReason')
        assert h.evaluate("document.getElementById('recordDisabledReason').hidden") is False
        h.evaluate(
            "(function(){var i=document.getElementById('recordDuration');i.value='3601';"
            "i.dispatchEvent(new Event('input',{bubbles:true}));})()")
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is True
        assert h.text('recordDisabledReason') == '请输入 1 到 3600 秒的录制时长', h.text('recordDisabledReason')
        h.evaluate(
            "(function(){var i=document.getElementById('recordDuration');i.value='5';"
            "i.dispatchEvent(new Event('input',{bubbles:true}));})()")
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is False
        assert h.evaluate("document.getElementById('recordDisabledReason').hidden") is True
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False

        # Starting recording from PNG auto-switches SharpCap to preferred video format SER.
        h.click('#recordStartBtn')
        fmt_entry, rec_before = b.wait_command(
            'camera.output_format.set',
            predicate=lambda p: p.get('value') == 'SER files (*.ser)', timeout=3)
        assert fmt_entry['params'] == {'value': 'SER files (*.ser)'}, fmt_entry
        entry, _ = b.wait_command('camera.recording.start', after=rec_before, timeout=3)
        assert entry['params'] == {'duration_seconds': 5}, entry
        h.wait_js("document.getElementById('captureFormatNote').textContent.indexOf('SER') === 0",
                  timeout=3)
        h.wait_js("document.getElementById('recordStateRead').textContent === '录制中'", timeout=3)
        h.wait_js("document.getElementById('toast').textContent === '录制已开始'", timeout=3)
        h.wait_js("document.getElementById('activeRecordStop').disabled === false", timeout=3)
        assert h.evaluate("document.getElementById('activeTasks').hidden") is False
        assert h.evaluate("document.getElementById('activeRecordTask').hidden") is False
        assert h.text('activeRecordText') == '录制中 · 帧数 0', h.text('activeRecordText')
        assert h.text('captureSummary') == '录制中 · 帧数 0', h.text('captureSummary')
        assert h.evaluate("document.getElementById('recordStopBtn').disabled") is False
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is True
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is True
        assert h.evaluate("document.getElementById('captureBtn').disabled") is True
        assert '5' in h.text('recordInfo'), h.text('recordInfo')
        with b.lock:
            b.capture['recording'].update({'frame_count': 90, 'remaining_seconds': 2.0})
            b.capture['native']['captured_frame_count'] = 90
        h.wait_js("document.getElementById('recordInfo').textContent.indexOf('帧数 90') >= 0",
                  timeout=4)
        h.wait_js("document.getElementById('activeRecordText').textContent === '录制中 · 帧数 90'",
                  timeout=4)
        assert h.text('captureSummary') == '录制中 · 帧数 90', h.text('captureSummary')

        # Unconfirmed stop never claims stopped.
        with b.lock:
            b.recording_stop_confirms = False
        h.click('#recordStopBtn')
        stop_entry, stop_after = b.wait_command('camera.recording.stop', timeout=3)
        assert stop_entry['params'] == {}, stop_entry
        h.wait_js("document.getElementById('recordStateRead').textContent === '停止中'", timeout=3)
        assert h.text('recordInfo') == '停止请求已发送，等待 SharpCap 确认…', h.text('recordInfo')
        assert h.evaluate("document.getElementById('toast').textContent") == '停止请求已发送，等待 SharpCap 确认…'
        h.wait_js("document.getElementById('activeRecordText').textContent === '录制中 · 停止中' && "
                  "document.getElementById('activeRecordStop').disabled === false", timeout=3)
        assert h.text('captureSummary') == '录制中 · 停止中', h.text('captureSummary')
        assert h.evaluate("document.getElementById('recordStopBtn').disabled") is False
        with b.lock:
            b.recording_stop_confirms = True
        h.click('#activeRecordStop')
        stop2, _ = b.wait_command('camera.recording.stop', after=stop_after, timeout=3)
        assert stop2['params'] == {}, stop2
        h.wait_js("document.getElementById('recordStateRead').textContent === '已停止'", timeout=3)
        h.wait_js("document.getElementById('toast').textContent === '录制已停止'", timeout=3)
        assert '录制已停止 · 文件：' in h.text('recordInfo'), h.text('recordInfo')
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        assert h.text('captureSummary') == '已停止', h.text('captureSummary')
        assert h.evaluate("document.getElementById('recordStartBtn').disabled") is False

        # While SER is selected, both still buttons stay available; header Capture
        # auto-switches to PNG and then calls SaveAsViewed.
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False
        h.click('#captureBtn')
        cap_fmt, cap_after = b.wait_command(
            'camera.output_format.set',
            predicate=lambda p: p.get('value') == 'PNG files (*.png)', timeout=3)
        assert cap_fmt['params'] == {'value': 'PNG files (*.png)'}, cap_fmt
        b.wait_command('camera.save_viewed', after=cap_after, timeout=3)
        h.wait_js("document.getElementById('captureFormatNote').textContent.indexOf('PNG') === 0",
                  timeout=3)
        h.wait_js("document.getElementById('toast').textContent === '已保存显示画面'", timeout=3)
        assert h.evaluate("document.getElementById('captureBtn').disabled") is False
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False

        # Select SER manually, then raw still auto-switches to PNG and starts capture.
        h.click('#formatCard summary')
        h.wait_js("document.getElementById('formatCard').open === true")
        h.evaluate(
            "(function(){var s=document.getElementById('outputFormatSelect');"
            "s.value='SER files (*.ser)';s.dispatchEvent(new Event('change',{bubbles:true}));"
            "document.getElementById('outputFormatApply').click();})()")
        b.wait_command('camera.output_format.set',
                       predicate=lambda p: p.get('value') == 'SER files (*.ser)', timeout=3)
        h.wait_js("document.getElementById('captureFormatNote').textContent.indexOf('SER') === 0",
                  timeout=3)
        assert h.evaluate("document.getElementById('stillCaptureBtn').disabled") is False
        h.click('#stillCaptureBtn')
        still_fmt, still_after = b.wait_command(
            'camera.output_format.set',
            predicate=lambda p: p.get('value') == 'PNG files (*.png)', timeout=3)
        assert still_fmt['params'] == {'value': 'PNG files (*.png)'}, still_fmt
        entry, _ = b.wait_command('camera.capture.still', after=still_after, timeout=3)
        assert entry['params'] == {}, entry
        h.wait_js("document.getElementById('stillStateRead').textContent === '单帧采集中'", timeout=3)
        with b.lock:
            b.capture['still'].update({'state': 'saved', 'saved': True, 'file_size': 4096,
                                       'finished_utc': '2026-12-19T00:00:03Z'})
            still_path = b.capture['still']['path']
        h.wait_js("document.getElementById('stillStateRead').textContent === '已保存'", timeout=4)
        assert h.text('stillInfo') == '原始拍摄已保存：%s（4096 字节）' % still_path, h.text('stillInfo')
        assert h.text('captureSummary') == '已保存', h.text('captureSummary')
        assert b.count('camera.set') == 0

        # Unsupported advertised format families show a visible reason next to the disabled action.
        with b.lock:
            saved_formats = list(b.camera['controls']['OutputFormat']['available_values'])
            b.camera['controls']['OutputFormat']['available_values'] = ['SER files (*.ser)']
        h.wait_js("document.getElementById('stillCaptureBtn').disabled === true && "
                  "document.getElementById('stillDisabledReason').hidden === false", timeout=6)
        assert h.text('stillDisabledReason') == '请选择 PNG 或 FITS 输出格式后再进行原始拍摄', h.text('stillDisabledReason')
        with b.lock:
            b.camera['controls']['OutputFormat']['available_values'] = ['PNG files (*.png)']
        h.wait_js("document.getElementById('recordStartBtn').disabled === true && "
                  "document.getElementById('recordDisabledReason').hidden === false", timeout=6)
        assert h.text('recordDisabledReason') == '视频录制需要 AVI 或 SER 输出格式', h.text('recordDisabledReason')
        with b.lock:
            b.camera['controls']['OutputFormat']['available_values'] = saved_formats
        h.wait_js("document.getElementById('stillCaptureBtn').disabled === false && "
                  "document.getElementById('recordStartBtn').disabled === false", timeout=6)
        for forbidden in ('mount.goto', 'mount.sync', 'mount.tracking.set', 'mount.jog.start',
                          'mount.jog.stop', 'mount.jog.heartbeat', 'mount.connection.set'):
            assert b.count(forbidden) == 0, (forbidden, b.commands(forbidden))


def attach_preview_scenarios(scenarios):
    @scenarios.test('1E: optional live preview starts on demand, streams JPEGs and stops')
    def live_preview():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        assert h.evaluate("document.getElementById('livePreviewCard').open") is False
        assert h.evaluate("document.getElementById('livePreviewImage').hidden") is True
        assert h.evaluate("document.getElementById('activePreviewTask').hidden") is True
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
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
        h.wait_js("document.getElementById('activePreviewTask').hidden === false && "
                  "document.getElementById('activePreviewStop').disabled === false", timeout=3)
        assert h.evaluate("document.getElementById('activeTasks').hidden") is False
        assert h.text('activePreviewText') == '实时预览 · 实时', h.text('activePreviewText')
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
        assert h.evaluate("document.getElementById('activePreviewTask').hidden") is True
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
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
        h.wait_js("document.getElementById('activePreviewStop').disabled === false", timeout=3)
        h.click('#activeTasksToggle')
        h.wait_js("getComputedStyle(document.getElementById('activePreviewTask')).display !== 'none'", timeout=3)
        h.click('#activePreviewStop')
        b.wait_command('live_preview.stop', timeout=3)
        h.wait_js("document.getElementById('livePreviewState').textContent === '已停止'", timeout=3)
        assert h.evaluate("document.getElementById('livePreviewImage').hidden") is True
        assert h.evaluate("document.getElementById('livePreviewStop').disabled") is True
        assert h.evaluate("document.getElementById('livePreviewCard').open === true")
        assert h.evaluate("document.getElementById('activePreviewTask').hidden") is True
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True

        # The card's own stop button remains an explicit stop path.
        h.click('#livePreviewStart')
        h.wait_js("document.getElementById('livePreviewState').textContent === '实时' && "
                  "document.getElementById('activePreviewTask').hidden === false", timeout=5)
        h.click('#livePreviewStop')
        b.wait_command('live_preview.stop', timeout=3)
        h.wait_js("document.getElementById('livePreviewState').textContent === '已停止'", timeout=3)
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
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
        for label in ('显示与夜视', '红色夜视', '深红夜视', '整体亮度', '高对比度大按钮',
                      '紧凑模式', '实时预览深红滤镜'):
            assert label in display_text, (label, display_text)
        assert '戴手套模式' not in display_text, display_text

        h.click('[data-theme-choice="red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'red' && "
                  "localStorage.getItem('sharpcap-control-theme') === 'red'")
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()") == '#ff6b6b'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#030000'
        h.click('[data-theme-choice="deep-red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'deep-red' && "
                  "localStorage.getItem('sharpcap-control-theme') === 'deep-red'")
        assert h.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()") == '#f06a58'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#080000'
        # Preview red filter is display-only, persisted locally and sends no command.
        commands_before_filter = len(b.commands())
        h.click('#previewRedFilterToggle')
        h.wait_js("document.documentElement.getAttribute('data-preview-red') === 'true'")
        stored_filter = h.evaluate("localStorage.getItem('sharpcap-control-display')")
        assert '"previewRedFilter":true' in stored_filter, stored_filter
        preview_filter = h.evaluate(
            "getComputedStyle(document.querySelector('.live-preview-stage img')).filter")
        assert 'sepia' in preview_filter, preview_filter
        time.sleep(0.2)
        assert len(b.commands()) == commands_before_filter, b.commands()[commands_before_filter:]
        h.click('[data-theme-choice="light"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'light'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#eef4fa'
        h.click('[data-theme-choice="dark"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'dark'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#070b12'
        h.click('[data-theme-choice="deep-red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'deep-red' && "
                  "localStorage.getItem('sharpcap-control-theme') === 'deep-red'")
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#080000'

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
                  "document.documentElement.getAttribute('data-theme') === 'deep-red' && "
                  "document.getElementById('login').hidden === false")
        assert h.evaluate("document.documentElement.getAttribute('data-high-contrast')") == 'true'
        assert h.evaluate("document.documentElement.getAttribute('data-compact')") == 'true'
        assert h.evaluate("document.documentElement.getAttribute('data-preview-red')") == 'true'
        assert h.evaluate("document.documentElement.style.getPropertyValue('--ui-brightness')") == '0.65'
        assert h.evaluate("document.querySelector('meta[name=\"theme-color\"]').getAttribute('content')") == '#080000'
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


def attach_scope_thermal_scenarios(scenarios):
    @scenarios.test('1K: target name, SharpCap night mode and native live view are explicit')
    def sharpcap_shortcuts():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('targetNameRead').textContent === 'Capture'", timeout=4)
        assert h.text('targetNameRead') == 'Capture'
        assert h.evaluate("document.getElementById('targetNameInput').value") == 'Capture'
        assert h.evaluate("document.getElementById('targetNameApply').disabled") is False
        assert h.evaluate("document.getElementById('nightModeRead').textContent") == '已关闭'
        assert h.evaluate("document.getElementById('nightModeBtn').textContent") == '开启夜视模式'
        assert h.evaluate("document.getElementById('keepAwakeRead').textContent") == '已关闭'
        assert h.evaluate("document.getElementById('nativeLiveViewRead').textContent") == '实时画面'
        assert h.evaluate("document.getElementById('nativeLiveViewBtn').disabled") is True
        assert h.evaluate("document.getElementById('nativeSummary').textContent") == '实时画面'
        assert h.evaluate("document.getElementById('targetNameFold').open") is False
        assert h.evaluate("document.getElementById('targetNameInput').checkVisibility()") is False
        h.click('#targetNameFold summary')
        h.wait_js("document.getElementById('targetNameFold').open === true")
        assert h.evaluate("document.getElementById('targetNameInput').checkVisibility()") is True

        # Reserved path characters are rejected before any command is sent.
        h.evaluate(
            "(function(){var i=document.getElementById('targetNameInput');"
            "i.value='M/42';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('targetNameApply').click();})()")
        h.wait_js("document.getElementById('toast').textContent === '目标名称不能包含路径或保留字符'",
                  timeout=3)
        assert b.count('scope.target_name.set') == 0, b.commands('scope.target_name.set')

        # Explicit target name write and readback.
        h.evaluate(
            "(function(){var i=document.getElementById('targetNameInput');"
            "i.value='M42';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('targetNameApply').click();})()")
        entry, _ = b.wait_command('scope.target_name.set', timeout=3)
        assert entry['params'] == {'value': 'M42'}, entry
        h.wait_js("document.getElementById('targetNameRead').textContent === 'M42'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '目标名称已设置：M42'", timeout=3)
        assert b.scope['target_name']['value'] == 'M42'

        # Use selected catalog target is also an explicit click.
        h.evaluate(
            "(function(){var s=document.getElementById('catalogSearch');"
            "s.value='NGC';s.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('catalogSearchBtn').click();})()")
        h.wait_js("document.querySelectorAll('#catalogResults .result').length >= 1", timeout=4)
        h.evaluate("document.querySelector('#catalogResults .result').click();")
        h.wait_js("document.getElementById('targetNameUseSelected').disabled === false", timeout=3)
        h.click('#targetNameUseSelected')
        expected_name = 'NGC 7000 North America Nebula'
        entry, _ = b.wait_command('scope.target_name.set',
                                  predicate=lambda p: p.get('value') == expected_name, timeout=3)
        assert entry['params'] == {'value': expected_name}, entry
        h.wait_js("document.getElementById('targetNameRead').textContent === %s" %
                  json.dumps(expected_name), timeout=4)

        # SharpCap native night mode and keep-awake toggles read back.
        h.click('#nativeCard summary')
        h.wait_js("document.getElementById('nativeCard').open === true")
        h.click('#nightModeBtn')
        entry, _ = b.wait_command('scope.night_mode.set', timeout=3)
        assert entry['params'] == {'enabled': True}, entry
        h.wait_js("document.getElementById('nightModeRead').textContent === '已开启'", timeout=4)
        assert h.evaluate("document.getElementById('nightModeBtn').textContent") == '关闭夜视模式'
        h.wait_js("document.getElementById('toast').textContent === 'SharpCap 夜视模式已开启'", timeout=3)
        h.click('#nightModeBtn')
        entry, _ = b.wait_command('scope.night_mode.set',
                                  predicate=lambda p: p.get('enabled') is False, timeout=3)
        assert entry['params'] == {'enabled': False}, entry
        h.wait_js("document.getElementById('nightModeRead').textContent === '已关闭'", timeout=4)

        h.click('#keepAwakeBtn')
        entry, _ = b.wait_command('scope.keep_awake.set', timeout=3)
        assert entry['params'] == {'enabled': True}, entry
        h.wait_js("document.getElementById('keepAwakeRead').textContent === '已开启'", timeout=4)
        assert h.evaluate("document.getElementById('keepAwakeBtn').textContent") == '关闭保持唤醒'
        h.click('#keepAwakeBtn')
        b.wait_command('scope.keep_awake.set',
                       predicate=lambda p: p.get('enabled') is False, timeout=3)
        h.wait_js("document.getElementById('keepAwakeRead').textContent === '已关闭'", timeout=4)

        # Restore native live view after SharpCap leaves preview/live mode.
        with b.lock:
            b.scope['live_view']['is_previewing'] = False
            b.scope['live_view']['live_view'] = False
        h.wait_js("document.getElementById('nativeLiveViewBtn').disabled === false", timeout=8)
        h.wait_js("document.getElementById('nativeLiveViewRead').textContent === '未预览'", timeout=8)
        h.click('#nativeLiveViewBtn')
        entry, _ = b.wait_command('scope.live_view.restore', timeout=3)
        assert entry['params'] == {}, entry
        h.wait_js("document.getElementById('nativeLiveViewRead').textContent === '实时画面'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '实时画面已恢复'", timeout=3)
        assert b.scope['live_view']['live_view'] is True
        assert b.scope['live_view']['is_previewing'] is True
        assert h.evaluate("document.getElementById('nativeLiveViewBtn').disabled") is True
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat',
            'mount.connection.set', 'camera.set', 'camera.save_viewed')]
        assert forbidden == [], forbidden

    @scenarios.test('1L: temperature and cooling are capability-gated and never forced')
    def thermal_capability_gate():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('thermalTempRead').textContent === '21.5 °C'", timeout=4)
        h.click('#thermalCard summary')
        h.wait_js("document.getElementById('thermalCard').open === true")
        assert h.text('thermalSummary') == '21.5 °C', h.text('thermalSummary')
        assert h.text('thermalCoolerRead') == '已关闭', h.text('thermalCoolerRead')
        assert h.text('thermalPowerRead') == '0%', h.text('thermalPowerRead')
        assert h.text('thermalTargetRead') == '5.0 °C', h.text('thermalTargetRead')
        assert h.evaluate("document.getElementById('thermalTargetInput').value") == '5'
        assert h.evaluate("document.getElementById('thermalTargetApply').disabled") is False
        assert h.evaluate("document.getElementById('thermalCoolerBtn').textContent") == '开启制冷'
        assert h.evaluate("document.getElementById('thermalCoolerBtn').disabled") is False
        assert '目标温度范围：-10 ~ 30 °C' in h.text('thermalNote'), h.text('thermalNote')

        # Out-of-range target is rejected client-side without a command.
        h.evaluate(
            "(function(){var i=document.getElementById('thermalTargetInput');"
            "i.value='99';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('thermalTargetApply').click();})()")
        h.wait_js("document.getElementById('toast').textContent === '目标温度超出设备范围'", timeout=3)
        assert b.count('camera.thermal.set') == 0, b.commands('camera.thermal.set')

        # Explicit target temperature write.
        h.evaluate(
            "(function(){var i=document.getElementById('thermalTargetInput');"
            "i.value='3.5';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('thermalTargetApply').click();})()")
        entry, _ = b.wait_command('camera.thermal.set', timeout=3)
        assert entry['params'] == {'target_temperature': 3.5}, entry
        h.wait_js("document.getElementById('thermalTargetRead').textContent === '3.5 °C'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '目标温度已设置：3.5 °C'", timeout=3)

        # Explicit cooler toggle and power readback.
        h.click('#thermalCoolerBtn')
        entry, _ = b.wait_command('camera.thermal.set',
                                  predicate=lambda p: p.get('cooler_on') is True, timeout=3)
        assert entry['params'] == {'cooler_on': True}, entry
        h.wait_js("document.getElementById('thermalCoolerRead').textContent === '已开启'", timeout=4)
        assert h.evaluate("document.getElementById('thermalCoolerBtn').textContent") == '关闭制冷'
        assert h.text('thermalPowerRead') == '60%', h.text('thermalPowerRead')
        h.wait_js("document.getElementById('toast').textContent === '制冷已开启'", timeout=3)
        h.click('#thermalCoolerBtn')
        entry, _ = b.wait_command('camera.thermal.set',
                                  predicate=lambda p: p.get('cooler_on') is False, timeout=3)
        assert entry['params'] == {'cooler_on': False}, entry
        h.wait_js("document.getElementById('thermalCoolerRead').textContent === '已关闭'", timeout=4)

        # An uncooled camera that only exposes sensor temperature disables all cooling controls.
        with b.lock:
            b.thermal = fake_thermal_uncooled()
        h.wait_js("document.getElementById('thermalTempRead').textContent === '24.0 °C'", timeout=8)
        h.wait_js("document.getElementById('thermalCoolerRead').textContent === '不支持制冷'", timeout=8)
        assert h.text('thermalSummary') == '24.0 °C', h.text('thermalSummary')
        assert h.evaluate("document.getElementById('thermalTargetInput').disabled") is True
        assert h.evaluate("document.getElementById('thermalTargetApply').disabled") is True
        assert h.evaluate("document.getElementById('thermalCoolerBtn').disabled") is True
        assert h.evaluate("document.getElementById('thermalCoolerBtn').textContent") == '不支持制冷'
        assert '当前相机不支持制冷；只读取温度，不会发送制冷指令。' in h.text('thermalNote'), h.text('thermalNote')
        before = b.count('camera.thermal.set')
        h.evaluate(
            "document.getElementById('thermalCoolerBtn').click();"
            "document.getElementById('thermalTargetApply').click();")
        time.sleep(0.3)
        assert b.count('camera.thermal.set') == before, b.commands('camera.thermal.set')
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat',
            'mount.connection.set', 'camera.set')]
        assert forbidden == [], forbidden


def attach_focuser_scenarios(scenarios):
    @scenarios.test('1M: electric focuser footer is folded, capability-gated and explicit')
    def focuser_footer_controls():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('focuserNameRead').textContent === 'Fake Focuser'", timeout=4)
        # Non-prominent placement: footer outside main, folded by default.
        placement = h.evaluate(
            "(function(){var c=document.getElementById('focuserCard');"
            "var f=document.querySelector('footer.focuser-footer');"
            "return {hasFooter:!!f, outsideMain:!!f && !document.querySelector('main').contains(f),"
            "closed: c.open === false, summary: c.querySelector('summary span').textContent};})()")
        assert placement == {'hasFooter': True, 'outsideMain': True, 'closed': True,
                             'summary': '电动调焦'}, placement
        assert h.text('focuserSummary') == '位置 1000', h.text('focuserSummary')
        assert h.text('focuserPositionRead') == '1000', h.text('focuserPositionRead')
        assert h.evaluate("document.getElementById('focuserPositionRead').getAttribute('data-symbol')") == '✓'
        assert h.evaluate("document.getElementById('activeFocuserTask').hidden") is True
        assert h.text('focuserTempRead') == '19.5 °C', h.text('focuserTempRead')
        assert h.text('focuserRangeRead') == '0 ~ 5000', h.text('focuserRangeRead')
        h.click('#focuserCard summary')
        h.wait_js("document.getElementById('focuserCard').open === true")
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is False
        assert h.evaluate("document.getElementById('focuserStopBtn').disabled") is False
        assert h.evaluate("document.getElementById('focuserStepInput').value") == '50'

        # Step button computes current + step and sends an explicit absolute target.
        before = len(b.commands())
        h.click('#focuserPlusBtn')
        entry, after = b.wait_command('focuser.move',
                                      predicate=lambda p: p == {'position': 1050}, timeout=3)
        assert entry['params'] == {'position': 1050}, entry
        h.wait_js("document.getElementById('focuserSummary').textContent === '移动中 → 1050'", timeout=4)
        h.wait_js("document.getElementById('focuserPositionRead').textContent === '移动中 → 1050'", timeout=4)
        assert h.evaluate("document.getElementById('focuserPositionRead').getAttribute('data-symbol')") == '●'
        h.wait_js("document.getElementById('activeFocuserTask').hidden === false && "
                  "document.getElementById('activeFocuserText').textContent === '电动调焦 · 移动中 → 1050'", timeout=3)
        assert h.evaluate("document.getElementById('activeFocuserStop').disabled") is False
        h.wait_js("document.getElementById('toast').textContent === '调焦移动已发送：1050（等待读回确认）'", timeout=3)
        # While moving, movement inputs are disabled; stop remains available.
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        assert h.evaluate("document.getElementById('focuserMinusBtn').disabled") is True
        assert h.evaluate("document.getElementById('focuserPlusBtn').disabled") is True
        assert h.evaluate("document.getElementById('focuserTargetInput').disabled") is True
        assert h.evaluate("document.getElementById('focuserStopBtn').disabled") is False
        moves_before = b.count('focuser.move')
        h.click('#focuserPlusBtn')
        time.sleep(0.2)
        assert b.count('focuser.move') == moves_before

        # Stop is explicit and only confirms after readback.
        h.click('#focuserStopBtn')
        stop_entry, after = b.wait_command('focuser.stop', timeout=3)
        assert stop_entry['params'] == {}, stop_entry
        h.wait_js("document.getElementById('focuserSummary').textContent === '位置 1050'", timeout=4)
        h.wait_js("document.getElementById('focuserPositionRead').textContent === '1050'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '调焦已停止：1050'", timeout=3)
        h.wait_js("document.getElementById('activeFocuserTask').hidden === true", timeout=3)
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is False

        # Target input validates client-side and moves; out-of-range sends no command.
        command_index = len(b.commands())
        h.evaluate(
            "(function(){var i=document.getElementById('focuserTargetInput');"
            "i.value='6000';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMoveBtn').click();})()")
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        h.evaluate(
            "(function(){var i=document.getElementById('focuserTargetInput');"
            "i.value='12.5';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMoveBtn').click();})()")
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        assert len(b.commands()) == command_index, b.commands()[command_index:]
        # Step that would carry the focuser past MaxStep is rejected client-side.
        h.evaluate(
            "(function(){var i=document.getElementById('focuserStepInput');"
            "i.value='5000';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserPlusBtn').click();})()")
        h.wait_js("document.getElementById('toast').textContent === '目标位置超出调焦器范围'", timeout=3)
        assert len(b.commands()) == command_index, b.commands()[command_index:]

        h.evaluate(
            "(function(){var i=document.getElementById('focuserTargetInput');"
            "i.value='1080';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMoveBtn').click();})()")
        entry, _ = b.wait_command('focuser.move',
                                  predicate=lambda p: p == {'position': 1080}, timeout=3)
        assert entry['params'] == {'position': 1080}, entry
        h.wait_js("document.getElementById('focuserSummary').textContent === '移动中 → 1080'", timeout=4)
        h.wait_js("document.getElementById('activeFocuserTask').hidden === false && "
                  "document.getElementById('activeFocuserStop').disabled === false", timeout=3)
        h.click('#activeFocuserStop')
        b.wait_command('focuser.stop', timeout=3)
        h.wait_js("document.getElementById('focuserSummary').textContent === '位置 1080'", timeout=4)
        h.wait_js("document.getElementById('activeFocuserTask').hidden === true", timeout=3)

        # Step input validation and minus direction.
        h.evaluate(
            "(function(){var i=document.getElementById('focuserStepInput');"
            "i.value='0';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMinusBtn').click();})()")
        h.wait_js("document.getElementById('toast').textContent === '调焦步进必须是正整数'", timeout=3)
        h.evaluate(
            "(function(){var i=document.getElementById('focuserStepInput');"
            "i.value='30';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMinusBtn').click();})()")
        entry, _ = b.wait_command('focuser.move',
                                  predicate=lambda p: p == {'position': 1050}, timeout=3)
        assert entry['params'] == {'position': 1050}, entry
        h.wait_js("document.getElementById('focuserSummary').textContent === '移动中 → 1050'", timeout=4)
        h.click('#focuserStopBtn')
        b.wait_command('focuser.stop', timeout=3)
        h.wait_js("document.getElementById('focuserSummary').textContent === '位置 1050'", timeout=4)

        # Unconfirmed stop stays visible across idle status polls until confirmed again.
        h.evaluate(
            "(function(){var i=document.getElementById('focuserTargetInput');"
            "i.value='1100';i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.getElementById('focuserMoveBtn').click();})()")
        h.wait_js("document.getElementById('focuserSummary').textContent === '移动中 → 1100'", timeout=4)
        def unconfirmed_focuser_stop(command, params, backend):
            result = backend.default_command(command, params)
            result['confirmed'] = False
            return result
        b.hooks['focuser.stop'] = unconfirmed_focuser_stop
        h.click('#focuserStopBtn')
        h.wait_js("document.getElementById('toast').textContent === '停止调焦未确认，请检查调焦器状态'", timeout=4)
        assert '停止调焦未确认；请检查调焦器状态后重新确认停止。' in h.text('focuserNote'), h.text('focuserNote')
        time.sleep(1.3)
        assert '停止调焦未确认；请检查调焦器状态后重新确认停止。' in h.text('focuserNote'), h.text('focuserNote')
        b.hooks.pop('focuser.stop', None)
        h.click('#focuserStopBtn')
        h.wait_js("document.getElementById('toast').textContent === '调焦已停止：1100'", timeout=4)
        h.wait_js("!document.getElementById('focuserNote').textContent.includes('停止调焦未确认')", timeout=3)

        # Disconnected focuser disables movement/stop with no commands.
        with b.lock:
            b.focuser.update({'connected': False, 'can_move': False, 'can_stop': False,
                              'move_reason': 'disconnected'})
        h.wait_js("document.getElementById('focuserSummary').textContent === '未连接'", timeout=8)
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        assert h.evaluate("document.getElementById('focuserStopBtn').disabled") is True
        assert '调焦器未连接；请在 SharpCap 中连接（本页不提供连接或断开）。' in h.text('focuserNote'), h.text('focuserNote')
        before = len(b.commands())
        h.evaluate("document.getElementById('focuserPlusBtn').click();"
                   "document.getElementById('focuserStopBtn').click();")
        time.sleep(0.25)
        assert len(b.commands()) == before, b.commands()[before:]

        # Relative-only focuser is refused for absolute moves.
        with b.lock:
            b.focuser.update({'connected': True, 'can_move': False, 'can_stop': True,
                              'move_reason': 'relative_only'})
        h.wait_js("document.getElementById('focuserSummary').textContent === '不支持移动'", timeout=8)
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        assert '当前调焦器不支持绝对位置移动。' in h.text('focuserNote'), h.text('focuserNote')

        # Missing focuser is reported without trying to select or connect one.
        with b.lock:
            b.focuser = {
                'available': False, 'name': None, 'connected': None, 'position': None,
                'is_moving': None, 'raw_is_moving': None, 'move_pending': False,
                'target_position': None, 'move_unconfirmed': False,
                'last_requested_position': None, 'temperature_available': False,
                'temperature_c': None, 'min_position': None, 'max_step': None,
                'step_size_um': None, 'absolute_supported': None, 'can_move': False,
                'can_stop': False, 'stop_method': None, 'move_reason': 'no_focuser',
                'reason': 'no_focuser', 'errors': {},
            }
        h.wait_js("document.getElementById('focuserSummary').textContent === '未选择'", timeout=8)
        assert h.text('focuserNameRead') == '未选择', h.text('focuserNameRead')
        assert h.evaluate("document.getElementById('focuserMoveBtn').disabled") is True
        assert '未在 SharpCap 中选择电动调焦器；请在 SharpCap 中选择并连接（本页不提供选择、连接或断开）。' in h.text('focuserNote'), h.text('focuserNote')

        # Focuser control never sends mount, tracking, capture or camera commands.
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat',
            'mount.connection.set', 'camera.set', 'camera.thermal.set',
            'camera.save_viewed', 'camera.capture.still', 'camera.capture.record.start')]
        assert forbidden == [], forbidden


def attach_livestack_scenarios(scenarios):
    @scenarios.test('1O: Live Stacking card controls only an active SharpCap session, capability-gated and explicit')
    def live_stacking_controls():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('liveStackSummary').textContent === '未开启'", timeout=4)
        assert h.evaluate("document.getElementById('activeStackTask').hidden") is True
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        placement = h.evaluate(
            "(function(){var c=document.getElementById('liveStackCard');"
            "var p=document.querySelector('.area-preview');"
            "var cap=document.getElementById('captureCard');"
            "var bin=document.querySelector('.area-binning');"
            "return {parent:c.parentElement.className, closed:c.open===false,"
            "afterPreview:!!(p.compareDocumentPosition(c) & Node.DOCUMENT_POSITION_FOLLOWING),"
            "beforeCapture:!!(c.compareDocumentPosition(cap) & Node.DOCUMENT_POSITION_FOLLOWING),"
            "beforeBinning:!!(c.compareDocumentPosition(bin) & Node.DOCUMENT_POSITION_FOLLOWING),"
            "buttons:document.querySelectorAll('#liveStackCard button').length};})()")
        assert placement == {'parent': 'layout', 'closed': True,
                             'afterPreview': True, 'beforeCapture': True,
                             'beforeBinning': True, 'buttons': 7}, placement
        assert h.text('liveStackStateRead') == '未开启', h.text('liveStackStateRead')
        assert h.text('liveStackFramesRead') == '—', h.text('liveStackFramesRead')
        assert h.text('liveStackTotalRead') == '—', h.text('liveStackTotalRead')
        assert h.text('liveStackDriftRead') == '—', h.text('liveStackDriftRead')
        for button in ('liveStackPauseBtn', 'liveStackResumeBtn', 'liveStackAutoStretchBtn',
                       'liveStackAutoBalanceBtn', 'liveStackSaveStackBtn',
                       'liveStackSaveViewedBtn', 'liveStackResetBtn'):
            assert h.evaluate("document.getElementById(%s).disabled" % json.dumps(button)) is True, button
        assert '请先在 SharpCap 中开始 Live Stacking；TouchUI 不会启动或停止叠加。' in h.text('liveStackNote'), h.text('liveStackNote')
        assert h.evaluate("document.querySelectorAll('#liveStackStartBtn, #liveStackStopBtn').length") == 0
        h.click('#liveStackCard summary')
        h.wait_js("document.getElementById('liveStackCard').open === true")

        # An active stack exposes counters and explicit controls.
        with b.lock:
            b.livestack = fake_livestack_state(active=True)
        h.wait_js("document.getElementById('liveStackSummary').textContent === '叠加中 · 12 帧'", timeout=8)
        assert h.evaluate("document.getElementById('activeTasks').hidden") is False
        assert h.evaluate("document.getElementById('activeStackTask').hidden") is False
        assert h.text('activeStackText') == '实时叠加 · 叠加中 · 12 帧', h.text('activeStackText')
        assert h.evaluate("document.getElementById('activeStackToggle').textContent") == '暂停叠加'
        assert h.evaluate("document.getElementById('activeStackToggle').disabled") is False
        assert h.evaluate("document.getElementById('activeStackSave').disabled") is False
        assert h.evaluate("document.getElementById('activeTasks').classList.contains('compressed')") is True
        assert h.text('activeSecondaryText') == '叠加 12 帧', h.text('activeSecondaryText')
        h.click('#activeTasksToggle')
        h.wait_js("getComputedStyle(document.getElementById('activeStackTask')).display !== 'none'", timeout=3)
        assert h.text('liveStackStateRead') == '叠加中', h.text('liveStackStateRead')
        assert h.text('liveStackFramesRead') == '12', h.text('liveStackFramesRead')
        assert h.text('liveStackTotalRead') == '16', h.text('liveStackTotalRead')
        assert h.text('liveStackDriftRead') == '1.25, -0.5 px', h.text('liveStackDriftRead')
        assert h.evaluate("document.getElementById('liveStackPauseBtn').disabled") is False
        assert h.evaluate("document.getElementById('liveStackResumeBtn').disabled") is True
        for button in ('liveStackAutoStretchBtn', 'liveStackAutoBalanceBtn',
                       'liveStackSaveStackBtn', 'liveStackSaveViewedBtn', 'liveStackResetBtn'):
            assert h.evaluate("document.getElementById(%s).disabled" % json.dumps(button)) is False, button
        assert '仅控制已在 SharpCap 中开启的实时叠加；不会启动或停止叠加，也不会更改 Tracking 或底座。' in h.text('liveStackNote'), h.text('liveStackNote')

        # Pause/resume require readback and reflect paused state.
        h.click('#liveStackPauseBtn')
        entry, _ = b.wait_command('livestack.action',
                                  predicate=lambda p: p == {'action': 'pause'}, timeout=3)
        assert entry['params'] == {'action': 'pause'}, entry
        h.wait_js("document.getElementById('liveStackSummary').textContent === '已暂停 · 12 帧'", timeout=4)
        h.wait_js("document.getElementById('activeStackText').textContent === '实时叠加 · 已暂停 · 12 帧'",
                  timeout=4)
        assert h.evaluate("document.getElementById('activeStackToggle').textContent") == '继续叠加'
        assert h.evaluate("document.getElementById('activeStackToggle').disabled") is False
        assert h.text('liveStackStateRead') == '已暂停', h.text('liveStackStateRead')
        assert h.evaluate("document.getElementById('liveStackPauseBtn').disabled") is True
        assert h.evaluate("document.getElementById('liveStackResumeBtn').disabled") is False
        h.wait_js("document.getElementById('toast').textContent === '实时叠加已暂停'", timeout=3)
        assert '实时叠加已暂停。' in h.text('liveStackNote'), h.text('liveStackNote')
        h.click('#activeStackToggle')
        b.wait_command('livestack.action', predicate=lambda p: p == {'action': 'resume'}, timeout=3)
        h.wait_js("document.getElementById('liveStackSummary').textContent === '叠加中 · 12 帧'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '实时叠加已继续'", timeout=3)
        h.wait_js("document.getElementById('activeStackText').textContent === '实时叠加 · 叠加中 · 12 帧' && "
                  "document.getElementById('activeStackToggle').textContent === '暂停叠加'", timeout=4)

        # Auto adjustments are explicit dispatched actions without fake confirmation.
        h.click('#liveStackAutoStretchBtn')
        b.wait_command('livestack.action',
                       predicate=lambda p: p == {'action': 'auto_stretch'}, timeout=3)
        h.wait_js("document.getElementById('toast').textContent === '已请求 SharpCap 自动拉伸'", timeout=3)
        h.click('#liveStackAutoBalanceBtn')
        b.wait_command('livestack.action',
                       predicate=lambda p: p == {'action': 'auto_white_balance'}, timeout=3)
        h.wait_js("document.getElementById('toast').textContent === '已请求 SharpCap 自动白平衡'", timeout=3)

        # Stack save is 16-bit and sends no caller filename; viewed save uses viewed mode.
        h.click('#activeStackSave')
        entry, _ = b.wait_command('livestack.save',
                                  predicate=lambda p: p.get('mode') == 'stack', timeout=3)
        assert entry['params'] == {'mode': 'stack', 'bit_depth': 16}, entry
        h.wait_js("document.getElementById('liveStackSaveRead').textContent === "
                  "'已保存：/fake/captures/LiveStack_1.fits'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '叠加已保存：LiveStack_1.fits'", timeout=3)
        h.click('#liveStackSaveViewedBtn')
        entry, _ = b.wait_command('livestack.save',
                                  predicate=lambda p: p.get('mode') == 'viewed', timeout=3)
        assert entry['params'] == {'mode': 'viewed'}, entry
        h.wait_js("document.getElementById('toast').textContent === '叠加已保存：LiveStackSeen_2.png'", timeout=4)

        # An unconfirmed save is reported honestly, never as saved.
        with b.lock:
            b.livestack['_save_result'] = {'confirmed': False, 'reason': 'no_new_file'}
        h.click('#liveStackSaveStackBtn')
        h.wait_js("document.getElementById('liveStackSaveRead').textContent === 'SharpCap 未报告新的保存文件'", timeout=4)
        h.wait_js("document.getElementById('toast').textContent === '实时叠加保存未确认：SharpCap 未报告新的保存文件'", timeout=4)
        with b.lock:
            b.livestack.pop('_save_result', None)

        # Reset requires in-page confirmation; cancel/Escape send nothing.
        action_count = b.count('livestack.action')
        h.click('#liveStackResetBtn')
        h.wait_js("document.getElementById('confirmDialog').hidden === false", timeout=2)
        assert '重置实时叠加' in h.text('confirmMessage'), h.text('confirmMessage')
        assert h.evaluate("document.activeElement.id") == 'confirmCancelBtn'
        h.click('#confirmCancelBtn')
        h.wait_js("document.getElementById('confirmDialog').hidden === true", timeout=2)
        time.sleep(0.2)
        assert b.count('livestack.action') == action_count, b.commands('livestack.action')
        h.click('#liveStackResetBtn')
        h.wait_js("document.getElementById('confirmDialog').hidden === false", timeout=2)
        h.key_event('rawKeyDown', 'Escape', 'Escape', 27)
        h.key_event('keyUp', 'Escape', 'Escape', 27)
        h.wait_js("document.getElementById('confirmDialog').hidden === true", timeout=2)
        time.sleep(0.2)
        assert b.count('livestack.action') == action_count, b.commands('livestack.action')
        h.click('#liveStackResetBtn')
        h.wait_js("document.getElementById('confirmDialog').hidden === false", timeout=2)
        h.click('#confirmOkBtn')
        b.wait_command('livestack.action', predicate=lambda p: p == {'action': 'reset'}, timeout=3)
        h.wait_js("document.getElementById('liveStackSummary').textContent === '叠加中 · 0 帧'", timeout=4)
        assert h.text('liveStackStateRead') == '叠加中', h.text('liveStackStateRead')
        assert h.text('liveStackFramesRead') == '0', h.text('liveStackFramesRead')
        assert h.text('liveStackTotalRead') == '0', h.text('liveStackTotalRead')
        assert h.evaluate("document.getElementById('liveStackSaveStackBtn').disabled") is True
        assert h.evaluate("document.getElementById('liveStackSaveViewedBtn').disabled") is True
        h.wait_js("document.getElementById('activeStackText').textContent === '实时叠加 · 叠加中 · 0 帧' && "
                  "document.getElementById('activeStackSave').disabled === true", timeout=4)
        assert '等待叠加首帧；有帧后才能保存。' in h.text('liveStackNote'), h.text('liveStackNote')

        # Active session without a transform is unavailable, never guessed.
        with b.lock:
            b.livestack = fake_livestack_state(active=True)
            b.livestack['transform_present'] = False
        h.wait_js("document.getElementById('liveStackSummary').textContent === '不可用'", timeout=8)
        assert h.evaluate("document.getElementById('activeStackTask').hidden") is True
        assert h.evaluate("document.getElementById('activeTasks').hidden") is True
        assert h.text('liveStackStateRead') == '不可用', h.text('liveStackStateRead')
        assert h.evaluate("document.getElementById('liveStackPauseBtn').disabled") is True
        assert h.evaluate("document.getElementById('liveStackResetBtn').disabled") is True
        assert '实时叠加对象不可用；请确认 SharpCap 正在叠加。' in h.text('liveStackNote'), h.text('liveStackNote')

        # Backend refusals are surfaced; no movement, Tracking or camera commands are sent.
        with b.lock:
            b.livestack = fake_livestack_state(active=True)
        h.wait_js("document.getElementById('liveStackSummary').textContent === '叠加中 · 12 帧'", timeout=8)
        assert h.evaluate("document.getElementById('activeStackTask').hidden") is False
        assert h.evaluate("document.getElementById('activeTasks').hidden") is False
        def save_busy(command, params, backend):
            raise FakeCommandError('busy', 'A capture is already active')
        with b.lock:
            b.hooks['livestack.save'] = save_busy
        h.click('#liveStackSaveStackBtn')
        h.wait_js("document.getElementById('toast').textContent === '保存实时叠加失败：当前有其他操作进行中，请稍后再试'", timeout=4)
        forbidden = [e for e in b.commands() if e['command'] in (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat',
            'mount.connection.set', 'camera.set', 'camera.select',
            'camera.thermal.set', 'focuser.move', 'livestack.start', 'livestack.stop')]
        assert forbidden == [], forbidden
        livestack_commands = sorted(set(e['command'] for e in b.commands()
                                        if e['command'].startswith('livestack.')))
        assert livestack_commands == ['livestack.action', 'livestack.save',
                                      'livestack.status'], livestack_commands


def attach_p1_scenarios(scenarios):
    @scenarios.test('1P: P1 folds, dynamic summaries, active-task bar and sticky header offset')
    def p1_folds_and_active_tasks():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('targetNameRead').textContent === 'Capture' && "
                  "document.getElementById('sharpcapSummary').textContent === '深空标注不可用' && "
                  "document.getElementById('captureSummary').textContent === '空闲'", timeout=5)
        initial = h.evaluate("""(function(){
          function closed(id){return document.getElementById(id).open === false;}
          return {
            captureClosed: closed('captureCard'),
            sharpcapClosed: closed('sharpcapCard'),
            targetClosed: closed('targetNameFold'),
            previewClosed: closed('livePreviewCard'),
            stackClosed: closed('liveStackCard'),
            captureSummary: document.getElementById('captureSummary').textContent,
            sharpcapSummary: document.getElementById('sharpcapSummary').textContent,
            targetRead: document.getElementById('targetNameRead').textContent,
            activeHidden: document.getElementById('activeTasks').hidden,
            targetInputVisible: document.getElementById('targetNameInput').checkVisibility()
          };
        })()""")
        assert initial == {
            'captureClosed': True, 'sharpcapClosed': True, 'targetClosed': True,
            'previewClosed': True, 'stackClosed': True,
            'captureSummary': '空闲', 'sharpcapSummary': '深空标注不可用',
            'targetRead': 'Capture', 'activeHidden': True, 'targetInputVisible': False
        }, initial

        # Folded SharpCap card summary follows readback without opening the card.
        with b.lock:
            b.annotation_status = {'available': True, 'has_plate_solve_info': True, 'active': True}
        h.wait_js("document.getElementById('sharpcapSummary').textContent === '已解析 · 标注已打开'",
                  timeout=8)
        assert h.evaluate("document.getElementById('sharpcapCard').open") is False
        h.click('#sharpcapCard summary')
        h.wait_js("document.getElementById('sharpcapCard').open === true")
        assert '已解析 · 标注已打开' in h.text('sharpcapStatus'), h.text('sharpcapStatus')
        with b.lock:
            b.annotation_status = {'available': True, 'has_plate_solve_info': False, 'active': False}
        h.wait_js("document.getElementById('sharpcapSummary').textContent === '待解析'", timeout=8)

        # Target name is folded inside the target card and opens on demand.
        assert h.evaluate("document.getElementById('targetNameFold').open") is False
        h.click('#targetNameFold summary')
        h.wait_js("document.getElementById('targetNameFold').open === true")
        assert h.evaluate("document.getElementById('targetNameInput').checkVisibility()") is True
        assert h.text('targetNameRead') == 'Capture'

        # Narrow touch layout keeps readable header pills and tracks sticky header height
        # as the active-task bar appears and clears.
        h.cdp.call('Emulation.setDeviceMetricsOverride', {
            'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        try:
            time.sleep(0.2)
            h.wait_js("document.documentElement.style.scrollPaddingTop !== ''", timeout=3)
            baseline = h.evaluate("""(function(){
              var top = document.querySelector('.top');
              var style = getComputedStyle(document.getElementById('connPill'));
              return {
                headerHeight: Math.ceil(top.getBoundingClientRect().height),
                scrollPad: parseFloat(document.documentElement.style.scrollPaddingTop),
                pillFont: style.fontSize,
                pillPadTop: style.paddingTop,
                pillPadLeft: style.paddingLeft,
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth
              };
            })()""")
            assert baseline['scrollPad'] >= max(92, baseline['headerHeight'] + 8) - 1, baseline
            assert baseline['pillFont'] == '11.5px', baseline
            assert baseline['pillPadTop'] == '4px' and baseline['pillPadLeft'] == '8px', baseline
            assert baseline['scrollWidth'] <= baseline['clientWidth'] + 1, baseline

            h.click('#livePreviewCard summary')
            h.wait_js("document.getElementById('livePreviewCard').open === true && "
                      "document.getElementById('livePreviewStart').disabled === false", timeout=4)
            h.click('#livePreviewStart')
            h.wait_js("document.getElementById('activePreviewTask').hidden === false && "
                      "document.getElementById('activePreviewStop').disabled === false", timeout=5)
            scroll_expr = ("Math.abs(parseFloat(document.documentElement.style.scrollPaddingTop) - "
                           "(Math.max(92, Math.ceil(document.querySelector('.top')"
                           ".getBoundingClientRect().height) + 8))) <= 1")
            h.wait_js(scroll_expr, timeout=4)
            active = h.evaluate("""(function(){
              var top = document.querySelector('.top');
              return {
                headerHeight: Math.ceil(top.getBoundingClientRect().height),
                scrollPad: parseFloat(document.documentElement.style.scrollPaddingTop),
                taskHidden: document.getElementById('activeTasks').hidden,
                previewTaskHidden: document.getElementById('activePreviewTask').hidden,
                previewText: document.getElementById('activePreviewText').textContent,
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth
              };
            })()""")
            assert active['taskHidden'] is False and active['previewTaskHidden'] is False, active
            assert active['previewText'].startswith('实时预览 · '), active
            assert active['headerHeight'] > baseline['headerHeight'], (baseline, active)
            assert active['scrollPad'] >= active['headerHeight'] + 8 - 1, active
            assert active['scrollPad'] > baseline['scrollPad'], (baseline, active)
            assert active['scrollWidth'] <= active['clientWidth'] + 1, active
            assert h.evaluate("document.getElementById('activeTasks').classList.contains('compressed')") is True
            assert h.text('activeSecondaryText').startswith('预览'), h.text('activeSecondaryText')
            h.click('#activeTasksToggle')
            h.wait_js("document.getElementById('activeTasksToggle').getAttribute('aria-expanded') === 'true' && "
                      "getComputedStyle(document.getElementById('activePreviewTask')).display !== 'none'", timeout=3)
            h.wait_js(scroll_expr, timeout=4)
            h.click('#activePreviewStop')
            b.wait_command('live_preview.stop', timeout=3)
            h.wait_js("document.getElementById('activeTasks').hidden === true && "
                      "document.getElementById('livePreviewState').textContent === '已停止'", timeout=4)
            h.wait_js(scroll_expr, timeout=4)
        finally:
            h.cdp.call('Emulation.clearDeviceMetricsOverride')


def attach_p2_scenarios(scenarios):
    @scenarios.test('1Q: P2 demo columns, camera dependency notice and paged catalogs')
    def p2_demo_columns_and_details():
        h = scenarios.h
        b = scenarios.backend
        try:
            h.open_fresh()
            h.evaluate("try { localStorage.clear(); } catch (error) {}")
            h.fresh_login()
            h.wait_js("document.getElementById('captureSummary').textContent === '空闲' && "
                      "document.getElementById('mountCameraNotice').hidden === true", timeout=5)
            h.cdp.call('Emulation.setDeviceMetricsOverride', {
                'width': 1280, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
            time.sleep(0.25)

            # Default remains single column even on a 1280px wide screen.
            default_state = h.evaluate("""(function(){
              var layout = document.querySelector('.layout');
              var style = getComputedStyle(layout);
              var lefts = Array.from(layout.children).map(function(e){
                return Math.round(e.getBoundingClientRect().left);});
              var unique = lefts.filter(function(v, i){ return lefts.indexOf(v) === i; });
              return {
                attr: document.documentElement.getAttribute('data-demo-columns'),
                display: style.display,
                columns: style.columnCount,
                distinctLefts: unique.length,
                layoutWidth: Math.round(layout.getBoundingClientRect().width),
                headerWidth: Math.round(document.querySelector('.top-inner').getBoundingClientRect().width)
              };
            })()""")
            assert default_state == {
                'attr': 'false', 'display': 'grid', 'columns': 'auto',
                'distinctLefts': 1, 'layoutWidth': 760, 'headerWidth': 760
            }, default_state

            # The three-column layout is an explicit display-sheet demo option.
            h.click('#themeBtn')
            h.wait_js("document.getElementById('displaySheet').hidden === false")
            sheet = h.text('displaySheet')
            assert '宽屏多列（演示）' in sheet and '≥1024px' in sheet, sheet
            assert h.evaluate("document.getElementById('demoColumnsToggle').disabled") is False
            assert h.evaluate("document.getElementById('demoColumnsToggle').checked") is False
            h.click('#demoColumnsToggle')
            h.wait_js("document.documentElement.getAttribute('data-demo-columns') === 'true'", timeout=2)
            stored = h.evaluate("localStorage.getItem('sharpcap-control-display')")
            assert '"demoColumns":true' in stored, stored
            demo = h.evaluate("""(function(){
              var layout = document.querySelector('.layout');
              var style = getComputedStyle(layout);
              var columns = {};
              Array.from(layout.children).forEach(function(e){
                var left = Math.round(e.getBoundingClientRect().left);
                columns[left] = (columns[left] || 0) + 1;
              });
              var bad = [];
              layout.querySelectorAll('button,input,select,summary').forEach(function(e){
                if (e.classList.contains('sr-only')) return;
                if (e.checkVisibility && !e.checkVisibility()) return;
                var r = e.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) return;
                if (r.width < 43.5 || r.height < 43.5) {
                  bad.push({tag: e.tagName, id: e.id, w: r.width, h: r.height});
                }
              });
              var breaks = Array.from(layout.children).map(function(e){
                return getComputedStyle(e).breakInside;});
              var order = Array.from(layout.children).map(function(e){
                var area = Array.from(e.classList).find(function(c){
                  return c.indexOf('area-') === 0;});
                return area || e.id || e.tagName;
              });
              return {
                display: style.display, columns: style.columnCount, columnCounts: columns,
                breakInside: breaks, order: order,
                layoutWidth: Math.round(layout.getBoundingClientRect().width),
                headerWidth: Math.round(document.querySelector('.top-inner').getBoundingClientRect().width),
                footerWidth: Math.round(document.querySelector('.focuser-footer').getBoundingClientRect().width),
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                bad: bad,
                captureClosed: document.getElementById('captureCard').open === false,
                sharpcapClosed: document.getElementById('sharpcapCard').open === false
              };
            })()""")
            assert demo['display'] == 'block' and demo['columns'] == '3', demo
            assert len(demo['columnCounts']) == 3, demo['columnCounts']
            assert sum(demo['columnCounts'].values()) == 14, demo['columnCounts']
            assert all(value == 'avoid' for value in demo['breakInside']), demo['breakInside']
            assert demo['layoutWidth'] == demo['headerWidth'] == demo['footerWidth'], demo
            assert demo['scrollWidth'] <= demo['clientWidth'] + 1, demo
            assert demo['bad'] == [], demo['bad']
            assert demo['captureClosed'] and demo['sharpcapClosed'], demo
            assert demo['order'] == [
                'area-camera', 'area-mount', 'area-camera-controls', 'area-catalog',
                'area-preview', 'area-livestack', 'area-capture', 'area-features',
                'area-display', 'area-binning', 'area-format', 'area-thermal',
                'area-native', 'area-diag'
            ], demo['order']
            h.click('#displayClose')
            h.wait_js("document.getElementById('displaySheet').hidden === true")

            # Preference survives reload at wide width, falls back to single column
            # below 1024px, and returns when wide again; the narrow toggle is disabled.
            h.fresh_login()
            h.wait_js("document.documentElement.getAttribute('data-demo-columns') === 'true' && "
                      "getComputedStyle(document.querySelector('.layout')).columnCount === '3'", timeout=5)
            h.cdp.call('Emulation.setDeviceMetricsOverride', {
                'width': 640, 'height': 900, 'deviceScaleFactor': 1, 'mobile': True})
            time.sleep(0.25)
            narrow = h.evaluate("""(function(){
              var layout = document.querySelector('.layout');
              var style = getComputedStyle(layout);
              var lefts = Array.from(layout.children).map(function(e){
                return Math.round(e.getBoundingClientRect().left);});
              var unique = lefts.filter(function(v, i){ return lefts.indexOf(v) === i; });
              return {
                attr: document.documentElement.getAttribute('data-demo-columns'),
                display: style.display, columns: style.columnCount,
                distinctLefts: unique.length,
                toggleDisabled: document.getElementById('demoColumnsToggle').disabled,
                toggleChecked: document.getElementById('demoColumnsToggle').checked,
                rowDisabled: document.getElementById('demoColumnsRow').classList.contains('disabled'),
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth
              };
            })()""")
            assert narrow == {
                'attr': 'false', 'display': 'grid', 'columns': 'auto',
                'distinctLefts': 1, 'toggleDisabled': True, 'toggleChecked': False,
                'rowDisabled': True, 'scrollWidth': 640, 'clientWidth': 640
            }, narrow
            h.cdp.call('Emulation.setDeviceMetricsOverride', {
                'width': 1280, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
            time.sleep(0.25)
            h.wait_js("document.documentElement.getAttribute('data-demo-columns') === 'true' && "
                      "getComputedStyle(document.querySelector('.layout')).columnCount === '3' && "
                      "document.getElementById('demoColumnsToggle').checked === true && "
                      "document.getElementById('demoColumnsToggle').disabled === false", timeout=3)
            h.click('#themeBtn')
            h.wait_js("document.getElementById('displaySheet').hidden === false")
            h.click('#demoColumnsToggle')
            h.wait_js("document.documentElement.getAttribute('data-demo-columns') === 'false' && "
                      "getComputedStyle(document.querySelector('.layout')).display === 'grid'", timeout=2)
            stored = h.evaluate("localStorage.getItem('sharpcap-control-display')")
            assert '"demoColumns":false' in stored, stored
            h.click('#displayClose')
            h.wait_js("document.getElementById('displaySheet').hidden === true")

            # Camera dependency notice appears at the top of the mount card when
            # SharpCap has no opened camera, and clears when the camera returns.
            with b.lock:
                b.camera['connected'] = False
                b.camera['device_open'] = False
            h.wait_js("document.getElementById('mountCameraNotice').hidden === false && "
                      "document.getElementById('mountCameraNotice').textContent === "
                      "'相机未连接，底座控制不可用；请先在 SharpCap 中连接相机'", timeout=8)
            geometry = h.evaluate("""(function(){
              var n = document.getElementById('mountCameraNotice').getBoundingClientRect();
              var m = document.getElementById('mountName').getBoundingClientRect();
              return {noticeTop: n.top, mountNameTop: m.top, height: n.height};
            })()""")
            assert geometry['noticeTop'] < geometry['mountNameTop'], geometry
            assert geometry['height'] > 0, geometry
            with b.lock:
                b.camera = fake_camera()
            h.wait_js("document.getElementById('mountCameraNotice').hidden === true && "
                      "document.getElementById('mountCameraNotice').textContent === ''", timeout=8)

            # Direct catalog lists expand page by page instead of using a nested scroller.
            with b.lock:
                b.catalog_targets = [
                    {'id': 'M%d' % (i + 1), 'name': 'M%d' % (i + 1), 'type': 'nebula',
                     'kind': 'messier', 'ra_deg': 10.0 + i, 'dec_deg': 10.0 + i,
                     'altitude_deg': 50.0}
                    for i in range(10)
                ]
            h.evaluate(
                "(function(){var k=document.getElementById('catalogKind');"
                "k.value='messier'; k.dispatchEvent(new Event('change',{bubbles:true}));})()")
            h.wait_js("document.querySelectorAll('#catalogResults .result').length === 8", timeout=4)
            paging = h.evaluate("""(function(){
              var list = document.getElementById('catalogResults');
              var style = getComputedStyle(list);
              var more = document.getElementById('catalogMore');
              return {
                rows: list.querySelectorAll('.result').length,
                directClass: list.classList.contains('direct-list'),
                overflowY: style.overflowY, maxHeight: style.maxHeight,
                scrollHeight: list.scrollHeight, clientHeight: list.clientHeight,
                moreHidden: more.hidden, moreText: more.textContent
              };
            })()""")
            assert paging['rows'] == 8 and paging['directClass'] is True, paging
            assert paging['overflowY'] == 'visible', paging
            assert paging['maxHeight'] == 'none', paging
            assert paging['scrollHeight'] <= paging['clientHeight'] + 1, paging
            assert paging['moreHidden'] is False, paging
            assert paging['moreText'] == '显示更多（剩余 2）', paging
            h.click('#catalogMore')
            h.wait_js("document.querySelectorAll('#catalogResults .result').length === 10 && "
                      "document.getElementById('catalogMore').hidden === true", timeout=3)
        finally:
            h.cdp.call('Emulation.clearDeviceMetricsOverride')
            try:
                h.evaluate("try { localStorage.clear(); } catch (error) {}")
            except Exception:
                pass


    @scenarios.test('1R: mount jog rates refresh after the mount becomes ready and on mount change')
    def mount_rates_refresh():
        h = scenarios.h
        b = scenarios.backend
        try:
            h.open_fresh()
            b.reset()

            def rates_hook(command, params, backend):
                with backend.lock:
                    connected = bool((backend.mount.get('state') or {}).get('connected'))
                    prefix = backend._mount_prefix()
                if not connected:
                    raise FakeCommandError('not_available', 'mount not ready')
                base = 1.0 if prefix == 'Fake' else 4.0
                return {'available': True, 'rates': [
                    {'index': 0, 'label': prefix + ' slow', 'rate_deg_s': base},
                    {'index': 1, 'label': prefix + ' fast', 'rate_deg_s': base * 2},
                ]}

            # Login happens while SharpCap has not made the mount ready; the rate
            # endpoint fails at login, mirroring the real-device stale-rate bug.
            with b.lock:
                b.mount = fake_mount(connected=False)
                b.mount_connected = False
                b.hooks['mount.jog.rates'] = rates_hook
            h.login()
            h.wait_js("document.getElementById('mountPill').textContent === '底座不可用' && "
                      "document.getElementById('rateSelect').disabled === true", timeout=5)
            initial_calls = b.count('mount.jog.rates')
            assert initial_calls >= 1, initial_calls
            initial = h.evaluate("""(function(){
              return {
                rateDisabled: document.getElementById('rateSelect').disabled,
                rateOptions: Array.from(document.querySelectorAll('#rateSelect option'))
                  .map(function(o){ return o.textContent; }),
                jogDisabled: Array.from(document.querySelectorAll('.jog[data-axis]'))
                  .every(function(b){ return b.disabled; })
              };
            })()""")
            assert initial == {'rateDisabled': True, 'rateOptions': ['速度不可用'],
                               'jogDisabled': True}, initial

            # Once polling sees the ready/allowed mount, rates are re-fetched and
            # the rate selector plus jog arrows become usable without re-login.
            with b.lock:
                b.mount = fake_mount()
                b.mount_connected = True
            h.wait_js("document.getElementById('mountPill').textContent === '底座就绪' && "
                      "document.getElementById('rateSelect').disabled === false && "
                      "document.querySelectorAll('#rateSelect option').length === 2 && "
                      "Array.from(document.querySelectorAll('.jog[data-axis]'))"
                      ".every(function(b){ return !b.disabled; })", timeout=8)
            ready = h.evaluate("""(function(){
              return {
                options: Array.from(document.querySelectorAll('#rateSelect option'))
                  .map(function(o){ return o.textContent; }),
                selected: document.getElementById('rateSelect').value
              };
            })()""")
            assert ready == {'options': ['1°/s', '2°/s'], 'selected': '0'}, ready
            assert b.count('mount.jog.rates') > initial_calls

            # A different mount identity from SharpCap refreshes the rate list too.
            calls_before = b.count('mount.jog.rates')
            with b.lock:
                b.mount = fake_mount(prefix='Other')
            h.wait_js("document.getElementById('mountName').textContent === 'OtherMount' && "
                      "document.querySelectorAll('#rateSelect option').length === 2 && "
                      "document.querySelector('#rateSelect option').textContent === '4°/s' && "
                      "document.getElementById('rateSelect').disabled === false", timeout=8)
            assert b.count('mount.jog.rates') > calls_before
            assert b.count('mount.jog.start') == 0 and b.count('mount.jog.stop') == 0
            allowed_commands = {
                'camera.get', 'camera.list', 'mount.status', 'mount.jog.rates',
                'camera.capture.status', 'scope.status', 'camera.thermal.status',
                'focuser.status', 'livestack.status', 'display.get',
                'sharpcap.annotation.status', 'sharpcap.reticule.status'
            }
            unexpected = [e for e in b.commands() if e['command'] not in allowed_commands]
            assert unexpected == [], unexpected
        finally:
            try:
                h.evaluate("try { localStorage.clear(); } catch (error) {}")
            except Exception:
                pass


def attach_batch5_scenarios(scenarios):
    @scenarios.test('1T: quick nav, preview quick focus and filtered 10s presets')
    def quick_nav_focus_presets():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('focuserSummary').textContent === '位置 1000'", timeout=5)
        assert h.evaluate("document.getElementById('quickNav').hidden") is True
        assert h.evaluate("document.getElementById('quickNavToggle').getAttribute('aria-expanded')") == 'false'
        h.click('#quickNavToggle')
        h.wait_js("document.getElementById('quickNav').hidden === false && "
                  "document.getElementById('quickNavToggle').getAttribute('aria-expanded') === 'true'", timeout=2)
        labels = h.evaluate(
            "(function(){return Array.from(document.querySelectorAll('#quickNav button')).map(function(x){return x.textContent;});})()")
        assert labels == ['相机', '底座', '曝光', '目标', '预览', '调焦'], labels
        assert h.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")

        forbidden = (
            'mount.goto', 'mount.sync', 'mount.stop', 'mount.tracking.set',
            'mount.jog.start', 'mount.jog.stop', 'mount.jog.heartbeat',
            'mount.connection.set', 'focuser.move', 'focuser.stop', 'focuser.connect',
            'focuser.disconnect', 'camera.set', 'camera.save_viewed', 'camera.select',
            'camera.capture.still', 'camera.recording.start', 'live_preview.start',
            'live_preview.stop', 'livestack.action', 'livestack.save')
        commands_before = len(b.commands())

        # Escape closes the nav without touching devices.
        h.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
        h.wait_js("document.getElementById('quickNav').hidden === true", timeout=2)

        # Preview jump opens the folded card but never starts preview.
        h.click('#quickNavToggle')
        h.wait_js("document.getElementById('quickNav').hidden === false", timeout=2)
        h.click('#quickNav [data-quick-target="livePreviewCard"]')
        h.wait_js("document.getElementById('quickNav').hidden === true && "
                  "document.getElementById('livePreviewCard').open === true", timeout=3)
        time.sleep(0.2)
        assert b.count('live_preview.start') == 0, b.commands('live_preview.start')

        # Focuser jump opens the footer focuser card and scrolls it into view.
        h.click('#quickNavToggle')
        h.wait_js("document.getElementById('quickNav').hidden === false", timeout=2)
        h.click('#quickNav [data-quick-target="focuserCard"]')
        h.wait_js("document.getElementById('quickNav').hidden === true && "
                  "document.getElementById('focuserCard').open === true", timeout=3)
        h.wait_js("document.getElementById('focuserCard').getBoundingClientRect().top < window.innerHeight", timeout=3)
        assert h.evaluate("window.scrollY > 0") is True
        nav_forbidden = [e['command'] for e in b.commands()[commands_before:]
                         if e['command'] in forbidden]
        assert nav_forbidden == [], nav_forbidden

        # Quick focus uses the existing absolute move interface with latest readback.
        assert h.evaluate("document.getElementById('previewFocus').open") is False
        h.click('#previewFocus summary')
        h.wait_js("document.getElementById('previewFocus').open === true && "
                  "document.getElementById('previewFocusName').textContent === 'Fake Focuser' && "
                  "document.getElementById('previewFocusSummary').textContent === '位置 1000'", timeout=4)
        assert h.text('previewFocusState') == '已连接', h.text('previewFocusState')
        assert h.evaluate("document.getElementById('previewFocusState').getAttribute('data-symbol')") == '✓'
        plus10 = "document.querySelector('#previewFocus [data-focus-delta=\"10\"]')"
        plus100 = "document.querySelector('#previewFocus [data-focus-delta=\"100\"]')"
        minus10 = "document.querySelector('#previewFocus [data-focus-delta=\"-10\"]')"
        minus100 = "document.querySelector('#previewFocus [data-focus-delta=\"-100\"]')"
        for expr in (plus10, plus100, minus10, minus100):
            assert h.evaluate(expr + '.disabled') is False, expr
        h.click('#previewFocus [data-focus-delta="10"]')
        move_entry, _ = b.wait_command('focuser.move',
                                       predicate=lambda p: p == {'position': 1010}, timeout=3)
        assert move_entry['params'] == {'position': 1010}, move_entry
        h.wait_js("document.getElementById('previewFocusSummary').textContent === '移动中 → 1010'", timeout=4)
        assert h.evaluate(plus10 + '.disabled') is True
        assert h.evaluate(plus100 + '.disabled') is True
        assert h.evaluate("document.getElementById('previewFocusStop').disabled") is False
        assert h.text('previewFocusState') == '移动中', h.text('previewFocusState')
        assert h.evaluate("document.getElementById('previewFocusState').getAttribute('data-symbol')") == '●'
        # While moving/unconfirmed, repeated taps cannot accumulate another move.
        moves_before = b.count('focuser.move')
        h.evaluate(plus10 + '.click()')
        time.sleep(0.25)
        assert b.count('focuser.move') == moves_before, b.commands('focuser.move')
        h.click('#previewFocusStop')
        b.wait_command('focuser.stop', timeout=3)
        h.wait_js("document.getElementById('previewFocusSummary').textContent === '位置 1010' && "
                  "document.getElementById('toast').textContent === '调焦已停止：1010'", timeout=4)
        assert h.evaluate(plus10 + '.disabled') is False

        # Out-of-range quick steps are disabled from the latest position.
        with b.lock:
            b.focuser.update({'position': 4995, 'is_moving': False, 'raw_is_moving': False,
                              'move_pending': False, 'target_position': None,
                              'last_requested_position': None, 'move_unconfirmed': False})
        h.wait_js("document.getElementById('previewFocusSummary').textContent === '位置 4995'", timeout=8)
        assert h.evaluate(plus10 + '.disabled') is True
        assert h.evaluate(plus100 + '.disabled') is True
        assert h.evaluate(minus10 + '.disabled') is False
        assert h.evaluate(minus100 + '.disabled') is False
        for command in ('focuser.connect', 'focuser.disconnect', 'focuser.select',
                        'camera.select', 'mount.tracking.set', 'live_preview.start',
                        'livestack.action', 'livestack.save'):
            assert b.count(command) == 0, (command, b.commands(command))

        # 10 s exposure preset is shown and usable, while out-of-range or unsupported
        # preset chips are not shown as actions.
        h.click('#exposurePresets .preset-more')
        h.wait_js("document.getElementById('exposurePresets').classList.contains('expanded')", timeout=2)
        ten = "document.querySelector('#exposurePresets button[data-value=\"10000\"]')"
        h.wait_js(ten + ".hidden === false && " + ten + ".checkVisibility() === true", timeout=3)
        assert h.evaluate(ten + ".textContent") == '10 s'
        assert h.evaluate(ten + ".disabled") is False
        h.click('#exposurePresets button[data-value="10000"]')
        entry, _ = b.wait_command(
            'camera.set', predicate=lambda p: p.get('name') == 'Exposure' and
            abs(float(p.get('value', 0)) - 10000.0) < 1e-6, timeout=3)
        assert entry['params']['name'] == 'Exposure', entry
        h.wait_js("document.getElementById('exposureRead').textContent.includes('10.0 s')", timeout=3)

        with b.lock:
            b.camera['controls']['Exposure']['max'] = 1000.0
        h.wait_js("document.querySelector('#exposurePresets button[data-value=\"2000\"]').hidden === true && "
                  "document.querySelector('#exposurePresets button[data-value=\"1000\"]').hidden === false",
                  timeout=8)
        with b.lock:
            b.camera['controls']['Exposure']['available'] = False
        h.wait_js("document.getElementById('exposurePresets').hidden === true", timeout=8)

    @scenarios.test('1U: active task bar compresses secondary tasks and keeps primary stop controls')
    def active_task_compression():
        h = scenarios.h
        b = scenarios.backend
        h.fresh_login()
        h.wait_js("document.getElementById('focuserSummary').textContent === '位置 1000'", timeout=5)
        h.click('#livePreviewCard summary')
        h.wait_js("document.getElementById('livePreviewCard').open === true && "
                  "document.getElementById('livePreviewStart').disabled === false", timeout=4)
        h.click('#livePreviewStart')
        b.wait_command('live_preview.start', timeout=3)
        h.wait_js("document.getElementById('livePreviewState').textContent === '实时' && "
                  "document.getElementById('activeSecondarySummary').hidden === false", timeout=5)
        h.wait_js("document.getElementById('activeSecondaryText').textContent.includes('预览')", timeout=3)
        assert h.evaluate("document.getElementById('activeTasks').classList.contains('compressed')") is True
        assert h.evaluate("getComputedStyle(document.getElementById('activePreviewTask')).display") == 'none'
        assert h.evaluate("document.getElementById('activeTasksToggle').textContent") == '展开'
        assert h.evaluate("document.getElementById('activeTasksToggle').getAttribute('aria-expanded')") == 'false'

        # Motion/focuser is a primary task and stays visible even while secondary tasks are compressed.
        h.click('#previewFocus summary')
        h.wait_js("document.getElementById('previewFocus').open === true", timeout=2)
        h.click('#previewFocus [data-focus-delta="10"]')
        b.wait_command('focuser.move', predicate=lambda p: p == {'position': 1010}, timeout=3)
        h.wait_js("document.getElementById('activeFocuserTask').hidden === false && "
                  "document.getElementById('activeFocuserStop').disabled === false", timeout=3)
        assert h.evaluate("getComputedStyle(document.getElementById('activeFocuserTask')).display") != 'none'
        assert h.evaluate("getComputedStyle(document.getElementById('activePreviewTask')).display") == 'none'
        h.click('#activeFocuserStop')
        b.wait_command('focuser.stop', timeout=3)
        h.wait_js("document.getElementById('activeFocuserTask').hidden === true", timeout=4)

        # Stack + preview merge into one single-line summary.
        with b.lock:
            b.livestack = fake_livestack_state(active=True)
        h.wait_js("document.getElementById('activeSecondarySummary').hidden === false && "
                  "document.getElementById('activeSecondaryText').textContent.includes('叠加 12 帧') && "
                  "document.getElementById('activeSecondaryText').textContent.includes('预览')", timeout=8)
        summary_text = h.text('activeSecondaryText')
        assert '叠加 12 帧' in summary_text and '预览' in summary_text, summary_text
        collapsed_height = h.evaluate("Math.ceil(document.querySelector('.top').getBoundingClientRect().height)")
        assert h.evaluate("document.getElementById('activeSecondarySummary').getBoundingClientRect().height") < 82

        h.click('#activeTasksToggle')
        h.wait_js("document.getElementById('activeTasksToggle').getAttribute('aria-expanded') === 'true' && "
                  "document.getElementById('activeTasksToggle').textContent === '收起' && "
                  "getComputedStyle(document.getElementById('activeStackTask')).display !== 'none' && "
                  "getComputedStyle(document.getElementById('activePreviewTask')).display !== 'none'", timeout=3)
        expanded_height = h.evaluate("Math.ceil(document.querySelector('.top').getBoundingClientRect().height)")
        assert expanded_height > collapsed_height, (collapsed_height, expanded_height)
        h.click('#activeTasksToggle')
        h.wait_js("document.getElementById('activeTasksToggle').getAttribute('aria-expanded') === 'false' && "
                  "getComputedStyle(document.getElementById('activePreviewTask')).display === 'none'", timeout=3)
        collapsed_again = h.evaluate("Math.ceil(document.querySelector('.top').getBoundingClientRect().height)")
        assert collapsed_again <= collapsed_height + 2, (collapsed_height, collapsed_again)

        # Expanded stop controls remain explicit and summary reflects remaining tasks.
        h.click('#activeTasksToggle')
        h.wait_js("getComputedStyle(document.getElementById('activePreviewTask')).display !== 'none'", timeout=3)
        h.click('#activePreviewStop')
        b.wait_command('live_preview.stop', timeout=3)
        h.wait_js("document.getElementById('activePreviewTask').hidden === true", timeout=4)
        h.wait_js("document.getElementById('activeSecondarySummary').hidden === false && "
                  "document.getElementById('activeSecondaryText').textContent === '叠加 12 帧' && "
                  "!document.getElementById('activeSecondaryText').textContent.includes('预览')", timeout=4)
        with b.lock:
            b.livestack = fake_livestack_state(active=False)
        h.wait_js("document.getElementById('activeTasks').hidden === true", timeout=8)


    @scenarios.test('1V: narrow header wraps into clean rows and deep-red disabled actions stay legible')
    def narrow_header_and_deep_red_disabled():
        h = scenarios.h
        browser = scenarios.browser
        h.fresh_login()
        h.evaluate("try { localStorage.clear(); } catch (error) {}")
        geom_js = """(function(){
          var inner = document.querySelector('.top-inner').getBoundingClientRect();
          var items = [];
          document.querySelectorAll('#captureBtn, #quickNavToggle, #themeBtn, #headerStop, .top-status .pill, .top-status .header-logo').forEach(function(e){
            var r = e.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0) return;
            items.push({id: e.id || e.className, x: r.x, y: r.y, r: r.right, b: r.bottom});
          });
          var overlaps = [];
          for (var i = 0; i < items.length; i++) {
            for (var j = i + 1; j < items.length; j++) {
              var a = items[i], b = items[j];
              var ox = Math.min(a.r, b.r) - Math.max(a.x, b.x);
              var oy = Math.min(a.b, b.b) - Math.max(a.y, b.y);
              if (ox > 1 && oy > 1) overlaps.push([a.id, b.id, Math.round(ox), Math.round(oy)]);
            }
          }
          var outside = items.filter(function(e){
            return e.x < inner.x - 1 || e.r > inner.right + 1 || e.y < inner.y - 1 || e.b > inner.bottom + 1;
          }).map(function(e){ return e.id; });
          return {
            overlaps: overlaps, outside: outside,
            scrollWidth: document.documentElement.scrollWidth,
            clientWidth: document.documentElement.clientWidth,
            innerHeight: Math.ceil(inner.height),
            headerHeight: Math.ceil(document.querySelector('.top').getBoundingClientRect().height)
          };
        })()"""
        for width, height, mobile in ((1280, 800, False), (760, 800, False), (759, 800, False),
                                      (600, 800, False), (390, 844, True), (360, 740, True),
                                      (320, 700, True)):
            browser.cdp.call('Emulation.setDeviceMetricsOverride', {
                'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile})
            time.sleep(0.2)
            geom = h.evaluate(geom_js)
            assert not geom['overlaps'], (width, geom)
            assert not geom['outside'], (width, geom)
            assert geom['scrollWidth'] <= geom['clientWidth'] + 1, (width, geom)

        # At phone width the status pills sit on their own full-width row beneath
        # the primary action row, and the quick-nav menu opens below both.
        browser.cdp.call('Emulation.setDeviceMetricsOverride', {
            'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
        time.sleep(0.2)
        rows = h.evaluate("""(function(){
          function r(sel){ var e = document.querySelector(sel); var x = e.getBoundingClientRect();
            return {x: x.x, y: x.y, r: x.right, b: x.bottom}; }
          return {capture: r('#captureBtn'), right: r('.top-right'), status: r('.top-status')};
        })()""")
        assert rows['status']['y'] >= max(rows['capture']['b'], rows['right']['b']) - 1, rows
        assert rows['status']['x'] <= rows['capture']['x'] + 1, rows
        h.click('#quickNavToggle')
        h.wait_js("document.getElementById('quickNav').hidden === false", timeout=2)
        nav = h.evaluate("""(function(){
          var n = document.getElementById('quickNav').getBoundingClientRect();
          var s = document.querySelector('.top-status').getBoundingClientRect();
          return {x: n.x, y: n.y, r: n.right, b: n.bottom, sw: document.documentElement.scrollWidth,
                  cw: document.documentElement.clientWidth, statusBottom: s.bottom,
                  navHeight: Math.round(n.height)};
        })()""")
        assert nav['y'] >= nav['statusBottom'] - 1, nav
        assert nav['sw'] <= nav['cw'] + 1, nav
        assert nav['x'] >= 0 and nav['r'] <= nav['cw'] + 1, nav
        h.click('#quickNavToggle')
        h.wait_js("document.getElementById('quickNav').hidden === true", timeout=2)

        # Deep-red night mode must keep disabled primary actions readable on
        # their colored backgrounds (not dark --disabled text over capture/stop fill).
        h.evaluate("document.getElementById('captureBtn').disabled = true;"
                   "document.getElementById('headerStop').disabled = true;")
        h.click('#themeBtn')
        h.wait_js("document.getElementById('displaySheet').hidden === false", timeout=3)
        h.click('[data-theme-choice="deep-red"]')
        h.wait_js("document.documentElement.getAttribute('data-theme') === 'deep-red'", timeout=3)
        colors = h.evaluate("""({
          capture: getComputedStyle(document.getElementById('captureBtn')).color,
          captureBg: getComputedStyle(document.getElementById('captureBtn')).backgroundColor,
          stop: getComputedStyle(document.getElementById('headerStop')).color,
          stopBg: getComputedStyle(document.getElementById('headerStop')).backgroundColor
        })""")
        assert colors['capture'] == 'rgb(255, 231, 226)', colors
        assert colors['stop'] == 'rgb(24, 0, 0)', colors
        assert colors['capture'] != colors['captureBg'], colors
        assert colors['stop'] != colors['stopBg'], colors
        h.click('#displayClose')
        h.wait_js("document.getElementById('displaySheet').hidden === true", timeout=3)
        h.evaluate("document.getElementById('captureBtn').disabled = false;"
                   "document.getElementById('headerStop').disabled = false;"
                   "try { localStorage.clear(); } catch (error) {}")
        browser.cdp.call('Emulation.clearDeviceMetricsOverride')
        h.fresh_login()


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

    @scenarios.test('1N: local auto-login fragment signs in once, strips the address and keeps memory-only')
    def local_auto_login():
        h = scenarios.h
        b = scenarios.backend
        h.open_fresh()
        b.reset()
        code = 'LOCALLOGIN_test_0123456789'
        with b.lock:
            b.local_login_codes.add(code)
        h.run_number += 1
        search = '?run=%d' % h.run_number
        h.cdp.call('Page.navigate', {
            'url': h.server.base_url + '/control' + search + '#local=' + code})
        h.wait_js(
            "!document.getElementById('app').hidden && "
            "document.getElementById('login').hidden === true",
            timeout=6, timeout_message='Local automatic login did not complete')
        h.wait_js("location.hash === '' && !location.href.includes('local=') && "
                  "location.search === %s" % json.dumps(search), timeout=3,
                  timeout_message='Local login fragment was not stripped')
        assert b.local_login_redemptions == 1, b.local_login_redemptions
        assert b.count('camera.get') >= 1, b.commands()
        stored = h.evaluate(
            "(function(){var out=[];try{for(var i=0;i<localStorage.length;i++){"
            "var k=localStorage.key(i);out.push(k+'='+localStorage.getItem(k));}}"
            "catch(e){out.push('error:'+e.name);}return {items:out, session:sessionStorage.length};})()")
        joined = ' '.join(stored.get('items') or [])
        assert FAKE_TOKEN not in joined and code not in joined and 'fake-local-session' not in joined, stored
        assert stored.get('session') == 0, stored

        # The same link cannot sign in twice; the login screen reports expiry.
        h.run_number += 1
        search = '?run=%d' % h.run_number
        h.cdp.call('Page.navigate', {
            'url': h.server.base_url + '/control' + search + '#local=' + code})
        h.wait_js(
            "document.getElementById('app').hidden === true && "
            "document.getElementById('login').hidden === false && "
            "document.getElementById('loginError').textContent.indexOf('本机自动登录已失效') >= 0",
            timeout=6, timeout_message='Reused local login code was not rejected')
        h.wait_js("location.hash === '' && !location.href.includes('local=')", timeout=3)
        assert b.local_login_redemptions == 1, b.local_login_redemptions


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
