"""Tests for the native Tkinter control console and its launcher entry.

These tests use a local fake HTTP Gateway and a hidden Tk window; no real
SharpCap, camera, mount or network is required.  The real Windows DWM dark
title bar call cannot be verified on non-Windows hosts.
"""
import copy
import json
import os
import queue
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from scripts import native_console as nc
from scripts.native_console import (
    EN, ZH_CN, ZH_TW, NATIVE_I18N, THEMES, GatewayClient, GatewayError,
    NativeConsoleApp, capture_format_info, evaluate_jog_stop_result,
    evaluate_mount_stop_result, evaluate_stop_status, format_exposure,
    format_option_label, mount_identity_key, short_format_label,
    solve_coordinates, still_format_kind,
)

TOKEN = 'native-test-token-0123456789abcdef'
ROOT = Path(__file__).resolve().parents[1]


def shared_tk_root():
    import tkinter as tk
    root = getattr(tk, '_touchui_shared_test_root', None)
    try:
        if root is not None and root.winfo_exists():
            return root
    except Exception:
        root = None
    root = tk.Tk()
    root.withdraw()
    tk._touchui_shared_test_root = root
    return root


def default_state():
    identity = {
        'mount_name': 'Sim Mount', 'driver_name': 'Sim.Driver', 'driver_key': 'sim',
        'ascom_type': 'Telescope', 'mount_type': 'AltAz', 'allowed': True,
        'connected': True,
    }
    return {
        'camera': {
            'camera': 'Test Camera', 'connected': True, 'device_open': True,
            'capturing': False,
            'controls': {
                'Exposure': {'available': True, 'value': 100.0, 'min': 0.1,
                             'max': 10000.0, 'resolution': 0.1, 'connected': True},
                'Gain': {'available': True, 'value': 10.0, 'min': 0, 'max': 600,
                         'step': 1, 'connected': True},
                'OutputFormat': {
                    'available': True, 'connected': True, 'read_only': False,
                    'value': 'AVI file (*.avi)',
                    'available_values': ['AVI file (*.avi)', 'SER file (*.ser)',
                                         'PNG file (*.png)', 'FITS file (*.fits)'],
                },
                'Binning': {
                    'available': True, 'connected': True, 'read_only': False,
                    'value': '1', 'numeric_values': [1, 2, 3],
                },
                'ColourSpace': {
                    'available': True, 'connected': True, 'read_only': False,
                    'value': 'RAW16', 'available_values': ['RAW8', 'RAW16'],
                },
            },
        },
        'cameras': {
            'available': True, 'selected': 'Test Camera',
            'cameras': [
                {'index': 0, 'device_name': 'Test Camera', 'selected': True},
                {'index': 1, 'device_name': 'Other Camera', 'selected': False},
            ],
        },
        'mount': {
            'selected': True, 'identity': identity,
            'state': {
                'tracking': True, 'slewing': False, 'connected': True,
                'can_set_tracking': True, 'ra_hours': 1.5, 'dec_deg': 20.0,
                'epoch': 'J2000', 'at_park': False,
            },
            'connection': {'connected': True},
            'site': {'available': True},
        },
        'jog': {'state': 'idle'},
        'capture': {'still': {'state': 'idle'}, 'recording': {},
                    'native': {'capturing': False}},
        'focuser': {
            'available': True, 'name': 'Sim Focuser', 'connected': True,
            'position': 1000, 'is_moving': False, 'raw_is_moving': False,
            'move_pending': False, 'target_position': None,
            'move_unconfirmed': False, 'last_requested_position': None,
            'temperature_available': True, 'temperature_c': 21.5,
            'min_position': 0, 'max_step': 30000, 'step_size_um': 0.5,
            'absolute_supported': True, 'can_move': True, 'can_stop': True,
            'stop_method': 'Halt', 'move_reason': None, 'reason': None,
            'errors': {},
        },
        'rates': {'available': True, 'rates': [
            {'index': 0, 'label': 'Guide', 'rate_deg_s': 0.5},
            {'index': 1, 'label': 'Slew', 'rate_deg_s': 8.0},
        ]},
        'catalog': {'targets': [{
            'id': 'm42', 'name': 'M 42', 'type': 'Cluster + Nebula',
            'kind': 'deep-sky', 'ra_deg': 83.8, 'dec_deg': -5.4,
        }], 'visibility': {'available': True}},
        'goto_status': {'job_id': 'job-1', 'state': 'succeeded'},
        'sharpcap': {
            'available': True, 'active': False, 'has_plate_solve_info': False,
            'describe': None, 'failure': None, 'can_map_pixel': False,
            'can_goto': False,
        },
    }


def default_solve_result(epoch='JNOW'):
    position = {
        'right_ascension_raw': 5.5881, 'declination_raw': -5.391,
        'epoch': epoch, 'text': 'RA 5.5881h Dec -5.391°', 'units_verified': False,
    }
    return {
        'success': True, 'stars_found': 123, 'downscaled': False, 'hi_res': True,
        'field_size_degrees': [0.5, 0.3], 'orientation_raw': 0.0,
        'error_message': None, 'position': position,
    }


class FakeGateway(object):
    """Loopback-only fake /api/command server with scriptable behavior."""

    def __init__(self, token=TOKEN, state=None):
        self.token = token
        self.state = state or default_state()
        self.behavior = {}
        self.lock = threading.RLock()
        self.calls = []
        self.requests = []
        self.leases = 0
        self.gates = {}
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length', 0))
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode('utf-8'))
                except Exception:
                    body = {}
                with gateway.lock:
                    gateway.requests.append({
                        'path': self.path, 'token_in_body': body.get('token') == gateway.token,
                        'raw_has_token': gateway.token in raw.decode('utf-8', 'replace'),
                    })
                if self.path != '/api/command':
                    self.send_response(404)
                    self.end_headers()
                    return
                if body.get('token') != gateway.token:
                    data = json.dumps({'id': body.get('id'), 'ok': False,
                                       'error': {'code': 'unauthorized',
                                                 'message': 'bad token'}}).encode()
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                command = body.get('command')
                params = body.get('params') or {}
                with gateway.lock:
                    gateway.calls.append((command, copy.deepcopy(params)))
                gate = None
                with gateway.lock:
                    if command == 'mount.jog.start':
                        gate = gateway.behavior.get('jog_start_gate')
                    elif command == 'mount.jog.heartbeat':
                        gate = gateway.behavior.get('heartbeat_gate')
                    elif command == 'mount.goto':
                        gate = gateway.behavior.get('goto_gate')
                    elif command == 'camera.select':
                        gate = gateway.behavior.get('camera_select_gate')
                    elif command == 'catalog.query':
                        gate_queue = gateway.behavior.get('catalog_gate_queue')
                        if gate_queue:
                            gate = gate_queue.pop(0)
                    elif command == 'focuser.move':
                        gate = gateway.behavior.get('focuser_move_gate')
                    elif command == 'focuser.stop':
                        gate = gateway.behavior.get('focuser_stop_gate')
                if gate is not None:
                    gate.wait(3.0)
                try:
                    result = gateway.handle(command, params)
                    payload = {'id': body.get('id'), 'ok': True, 'result': result}
                except GatewayError as error:
                    payload = {'id': body.get('id'), 'ok': False,
                               'error': {'code': error.code, 'message': error.message}}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def calls_for(self, command):
        with self.lock:
            return [params for name, params in self.calls if name == command]

    def count(self, command):
        return len(self.calls_for(command))

    def handle(self, command, params):
        b = self.behavior
        with self.lock:
            s = self.state
            if command == 'camera.get':
                return copy.deepcopy(s['camera'])
            if command == 'camera.list':
                if b.get('camera_list_error'):
                    raise GatewayError('camera_list_failed', 'list failed')
                return copy.deepcopy(s['cameras'])
            if command == 'camera.capture.status':
                return copy.deepcopy(s['capture'])
            if command == 'mount.jog.rates':
                return copy.deepcopy(s['rates'])
            if command == 'mount.status':
                if params.get('job_id'):
                    if b.get('goto_status_error'):
                        raise GatewayError('status_failed', 'job status failed')
                    status = dict(s.get('goto_status') or {'state': 'succeeded'})
                    status['job_id'] = params['job_id']
                    return status
                if b.get('mount_status_error'):
                    raise GatewayError(b['mount_status_error'], 'status error')
                identity = b.get('status_identity', s['mount']['identity'])
                mount = copy.deepcopy(s['mount'])
                if b.get('status_identity') is not None:
                    mount['identity'] = copy.deepcopy(identity)
                if b.get('mount_status_slewing') is not None:
                    mount['state']['slewing'] = bool(b['mount_status_slewing'])
                jog = copy.deepcopy(b.get('status_jog', s.get('jog') or {'state': 'idle'}))
                return {'state': 'idle', 'mount': mount, 'jog': jog}
            if command == 'camera.set':
                if b.get('camera_set_error'):
                    err = b['camera_set_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                control = s['camera']['controls'].get(params.get('name'))
                if control is None:
                    raise GatewayError('unsupported', 'unknown control')
                control['value'] = params.get('value')
                if params.get('name') == 'Binning' and b.get('binning_capture_area'):
                    s['camera']['capture_area'] = {'value': b['binning_capture_area']}
                return copy.deepcopy(s['camera'])
            if command == 'camera.format.set':
                if b.get('colour_set_error'):
                    err = b['colour_set_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                colour = s['camera']['controls'].get('ColourSpace')
                if not isinstance(colour, dict) or params.get('value') not in colour.get('available_values', []):
                    raise GatewayError('invalid_params', 'format not advertised')
                colour['value'] = params.get('value')
                return copy.deepcopy(s['camera'])
            if command == 'camera.output_format.set':
                if b.get('format_set_error'):
                    raise GatewayError('unsupported', b['format_set_error'])
                output = s['camera']['controls']['OutputFormat']
                if params.get('value') not in output.get('available_values', []):
                    raise GatewayError('invalid_params', 'format not advertised')
                output['value'] = params.get('value')
                return copy.deepcopy(s['camera'])
            if command == 'camera.save_viewed':
                if b.get('save_view_error'):
                    raise GatewayError(b['save_view_error'], 'save failed')
                return {'ok': True}
            if command == 'camera.capture.still':
                if b.get('capture_error'):
                    raise GatewayError(b['capture_error'], 'capture failed')
                if b.get('require_still_format'):
                    output = s['camera']['controls'].get('OutputFormat') or {}
                    if capture_format_info(output.get('value')).get('kind') != 'still':
                        raise GatewayError('capture_format_unsupported',
                                           'Select PNG or FITS in SharpCap OutputFormat for a still capture')
                still = b.get('still_result') or {'state': 'saved', 'path': '/tmp/raw.png'}
                s['capture'] = {'still': dict(still), 'recording': {},
                                'native': {'capturing': False}}
                return copy.deepcopy(s['capture'])
            if command == 'camera.capture.cancel':
                if b.get('cancel_raw_error'):
                    err = b['cancel_raw_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                still = copy.deepcopy((s.get('capture') or {}).get('still') or {})
                if still.get('state') != 'capturing' or still.get('capture_id') != params.get('capture_id'):
                    raise GatewayError('capture_not_found', 'Still capture job not found')
                still['state'] = 'cancelling'
                capture = copy.deepcopy(s['capture'])
                capture['still'] = still
                s['capture'] = capture
                return copy.deepcopy(s['capture'])
            if command == 'camera.recording.start':
                if b.get('recording_start_error'):
                    err = b['recording_start_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                seconds = params.get('duration_seconds')
                if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= 3600:
                    raise GatewayError('invalid_params', 'duration_seconds must be between 1 and 3600')
                if b.get('require_video_format'):
                    output = s['camera']['controls'].get('OutputFormat') or {}
                    if capture_format_info(output.get('value')).get('kind') != 'video':
                        raise GatewayError('capture_format_unsupported',
                                           'Select AVI or SER in SharpCap OutputFormat for recording')
                result = b.get('recording_start_result')
                if result is not None:
                    s['capture'] = copy.deepcopy(result)
                    return copy.deepcopy(s['capture'])
                recording = {
                    'capture_id': 'rec-1', 'state': 'recording', 'active': True,
                    'external': False, 'confirmed': True, 'capturing': True,
                    'format': 'SER', 'output_format': 'SER file (*.ser)',
                    'duration_seconds': seconds, 'elapsed_seconds': 0.0,
                    'remaining_seconds': seconds, 'overdue': False,
                    'last_filename': None, 'frame_count': 0,
                    'stop_requested': False, 'stop_confirmed': False,
                    'error': None, 'camera_changed': False,
                    'start_unconfirmed': False,
                }
                s['capture'] = {'still': {'state': 'idle'}, 'recording': recording,
                                'native': {'capturing': True}}
                return copy.deepcopy(s['capture'])
            if command == 'camera.recording.stop':
                if b.get('recording_stop_error'):
                    err = b['recording_stop_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                override = b.get('recording_stop_result')
                if override is not None:
                    s['capture'] = copy.deepcopy(override)
                    return copy.deepcopy(s['capture'])
                capture = copy.deepcopy(s.get('capture') or {})
                recording = capture.get('recording') if isinstance(capture.get('recording'), dict) else {}
                native = capture.get('native') if isinstance(capture.get('native'), dict) else {}
                if not recording.get('active') and not native.get('capturing'):
                    raise GatewayError('not_recording', 'No active recording')
                was_external = bool(recording.get('external')) or not recording.get('active')
                if b.get('recording_stop_unconfirmed'):
                    recording.update({'state': 'stopping', 'active': True,
                                      'stop_requested': True, 'stop_confirmed': False,
                                      'capturing': True})
                    native['capturing'] = True
                else:
                    recording.update({'state': 'stopped', 'active': False,
                                      'capturing': False, 'stop_requested': True,
                                      'stop_confirmed': True,
                                      'external': was_external,
                                      'last_filename': b.get('recording_last_filename',
                                                             '/tmp/capture.ser')})
                    native['capturing'] = False
                capture['recording'] = recording
                capture['native'] = native
                s['capture'] = capture
                return copy.deepcopy(s['capture'])
            if command == 'camera.select':
                index = params.get('index')
                name = params.get('device_name')
                if name == 'Missing Camera':
                    raise GatewayError('camera_select_failed', 'camera missing')
                for item in s['cameras']['cameras']:
                    item['selected'] = item.get('index') == index
                s['cameras']['selected'] = name
                s['camera']['camera'] = name
                return copy.deepcopy(s['camera'])
            if command == 'mount.jog.start':
                if b.get('jog_start_error'):
                    raise GatewayError(b['jog_start_error'], 'jog start failed')
                self.leases += 1
                jog = {
                    'state': 'moving', 'lease_id': 'lease-%d' % self.leases,
                    'axis': params.get('axis'), 'direction': params.get('direction'),
                    'rate_deg_s': 8.0, 'remaining_seconds': 5.0,
                }
                s['jog'] = jog
                return copy.deepcopy(jog)
            if command == 'mount.jog.heartbeat':
                if b.get('heartbeat_error'):
                    raise GatewayError(b['heartbeat_error'], 'heartbeat failed')
                return copy.deepcopy(s.get('jog') or {'state': 'idle'})
            if command == 'mount.jog.stop':
                if b.get('jog_stop_error'):
                    raise GatewayError(b['jog_stop_error'], 'jog stop failed')
                result = b.get('jog_stop_result')
                if result is None:
                    result = {'state': 'idle', 'stopped': True,
                              'identity': s['mount']['identity']}
                if result.get('stopped') is True:
                    s['jog'] = {'state': 'idle'}
                return copy.deepcopy(result)
            if command == 'mount.stop':
                if b.get('mount_stop_error'):
                    raise GatewayError(b['mount_stop_error'], 'mount stop failed')
                result = b.get('mount_stop_result')
                if result is None:
                    result = {'state': 'cancelled', 'stopped': True,
                              'mount': copy.deepcopy(s['mount']),
                              'identity': s['mount']['identity']}
                if result.get('stopped') is True:
                    s['jog'] = {'state': 'idle'}
                    s['mount']['state']['slewing'] = False
                return copy.deepcopy(result)
            if command == 'mount.tracking.set':
                if b.get('tracking_error'):
                    raise GatewayError(b['tracking_error'], 'tracking failed')
                s['mount']['state']['tracking'] = bool(params.get('tracking'))
                return {'mount': copy.deepcopy(s['mount'])}
            if command == 'catalog.query':
                handler = b.get('catalog_handler')
                if handler is not None:
                    return handler(params)
                return copy.deepcopy(s['catalog'])
            if command == 'mount.goto':
                if b.get('goto_error'):
                    raise GatewayError(b['goto_error'][0], b['goto_error'][1])
                return {'job_id': 'job-1', 'state': 'running'}
            if command == 'focuser.status':
                if b.get('focuser_status_error'):
                    err = b['focuser_status_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                return copy.deepcopy(s['focuser'])
            if command == 'focuser.move':
                if b.get('focuser_move_error'):
                    err = b['focuser_move_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                fx = s['focuser']
                position = params.get('position')
                if not fx.get('available'):
                    raise GatewayError('no_focuser', 'No focuser selected in SharpCap')
                if fx.get('connected') is False:
                    raise GatewayError('focuser_disconnected', 'Focuser is not connected in SharpCap')
                if not fx.get('can_move'):
                    raise GatewayError('unsupported', 'Focuser cannot be moved safely')
                if isinstance(position, bool) or not isinstance(position, int):
                    raise GatewayError('invalid_params', 'position must be an integer step value')
                if position < 0 or position > fx.get('max_step', 0):
                    raise GatewayError('out_of_range', 'Focuser position is out of range')
                before = fx.get('position')
                if position == before:
                    result = {'requested_position': position, 'before_position': before,
                              'readback_position': before, 'arrived': True,
                              'accepted': True, 'changed': False,
                              'moving': bool(fx.get('is_moving')),
                              'focuser': copy.deepcopy(fx)}
                    return copy.deepcopy(result)
                if b.get('focuser_move_pending'):
                    fx.update({'is_moving': True, 'move_pending': True,
                               'target_position': position,
                               'last_requested_position': position})
                    result = {'requested_position': position, 'before_position': before,
                              'readback_position': before, 'arrived': False,
                              'accepted': True, 'changed': True,
                              'moving': True, 'focuser': copy.deepcopy(fx)}
                    return copy.deepcopy(result)
                fx.update({'position': position, 'is_moving': False,
                           'raw_is_moving': False, 'move_pending': False,
                           'target_position': None,
                           'last_requested_position': position})
                result = {'requested_position': position, 'before_position': before,
                          'readback_position': position, 'arrived': True,
                          'accepted': True, 'changed': True, 'moving': False,
                          'focuser': copy.deepcopy(fx)}
                return copy.deepcopy(result)
            if command == 'focuser.stop':
                if b.get('focuser_stop_error'):
                    err = b['focuser_stop_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                fx = s['focuser']
                if not fx.get('available'):
                    raise GatewayError('no_focuser', 'No focuser selected in SharpCap')
                if fx.get('connected') is False:
                    raise GatewayError('focuser_disconnected', 'Focuser is not connected in SharpCap')
                if not fx.get('can_stop'):
                    raise GatewayError('unsupported', 'Focuser driver does not expose a stop command')
                override = b.get('focuser_stop_result')
                if override is not None:
                    if isinstance(override.get('focuser'), dict):
                        s['focuser'] = copy.deepcopy(override['focuser'])
                    return copy.deepcopy(override)
                before = fx.get('position')
                confirmed = not b.get('focuser_stop_unconfirmed')
                if confirmed:
                    fx.update({'is_moving': False, 'raw_is_moving': False,
                               'move_pending': False, 'target_position': None})
                result = {'requested': 'stop', 'stop_method': 'Halt',
                          'before_position': before,
                          'readback_position': fx.get('position'),
                          'moving': bool(fx.get('is_moving')),
                          'confirmed': confirmed, 'device_changed': False,
                          'focuser': copy.deepcopy(fx)}
                return copy.deepcopy(result)
            if command == 'sharpcap.annotation.status':
                if b.get('sharpcap_status_error'):
                    err = b['sharpcap_status_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                status = copy.deepcopy(s['sharpcap'])
                if isinstance(b.get('sharpcap_status_override'), dict):
                    status.update(copy.deepcopy(b['sharpcap_status_override']))
                return status
            if command == 'annotation.identify.start':
                if b.get('identify_start_error'):
                    err = b['identify_start_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                if b.get('identify_start_result') is not None:
                    return copy.deepcopy(b['identify_start_result'])
                return {
                    'job_id': 'solve-1', 'state': 'running', 'purpose': 'Annotation',
                    'sync_requested': False, 'mount_commands_issued': False,
                    'mapping_available': False, 'timeout_seconds': 60,
                    'elapsed_seconds': 0.0,
                }
            if command == 'annotation.identify.status':
                if b.get('identify_status_error'):
                    err = b['identify_status_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                handler = b.get('solve_status_handler')
                if handler is not None:
                    return copy.deepcopy(handler(params))
                poll_results = b.get('solve_poll_results')
                if poll_results:
                    status = poll_results[0] if len(poll_results) == 1 else poll_results.pop(0)
                    return copy.deepcopy(status)
                return {'job_id': params.get('job_id') or 'solve-1',
                        'state': 'succeeded', 'result': default_solve_result()}
            if command == 'mount.sync':
                if b.get('sync_error'):
                    err = b['sync_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                if not s['mount']['state'].get('tracking'):
                    raise GatewayError('tracking_required',
                                       'Mount tracking is False; Sync was refused')
                return {
                    'identity': copy.deepcopy(s['mount']['identity']),
                    'target': {'ra_hours': params.get('ra_hours'),
                               'dec_deg': params.get('dec_deg'),
                               'epoch': params.get('epoch')},
                    'before': copy.deepcopy(s['mount']['state']),
                    'after': copy.deepcopy(s['mount']['state']),
                }
            if command == 'sharpcap.annotation.start':
                if b.get('annotation_start_error'):
                    err = b['annotation_start_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                mode = params.get('mode')
                if mode not in ('nearby', 'global'):
                    raise GatewayError('invalid_params', 'mode must be nearby or global')
                status = copy.deepcopy(s['sharpcap'])
                status['active'] = bool(b.get('annotation_start_active', True))
                if isinstance(b.get('annotation_start_status'), dict):
                    status.update(copy.deepcopy(b['annotation_start_status']))
                s['sharpcap'] = status
                return {'started': True, 'mode': mode, 'status': copy.deepcopy(status)}
            if command == 'sharpcap.annotation.stop':
                if b.get('annotation_stop_error'):
                    err = b['annotation_stop_error']
                    raise GatewayError(err if isinstance(err, str) else err[0],
                                       err if isinstance(err, str) else err[1])
                if b.get('annotation_stop_closed') is False:
                    return {'closed': False, 'status': copy.deepcopy(s['sharpcap'])}
                s['sharpcap']['active'] = False
                if isinstance(b.get('annotation_stop_status'), dict):
                    s['sharpcap'].update(copy.deepcopy(b['annotation_stop_status']))
                return {'closed': True, 'status': copy.deepcopy(s['sharpcap'])}
            raise GatewayError('unknown_command', 'unknown command %s' % command)


class HelperTests(unittest.TestCase):
    def test_translation_tables_have_full_key_and_placeholder_parity(self):
        self.assertEqual(set(ZH_CN), set(EN))
        self.assertEqual(set(ZH_TW), set(EN))
        placeholder = re.compile(r'\{([a-zA-Z_][a-zA-Z0-9_]*)\}')
        for key in EN:
            self.assertTrue(EN[key])
            self.assertTrue(ZH_CN[key])
            self.assertTrue(ZH_TW[key])
            expected = set(placeholder.findall(EN[key]))
            self.assertEqual(set(placeholder.findall(ZH_CN[key])), expected, key)
            self.assertEqual(set(placeholder.findall(ZH_TW[key])), expected, key)
        self.assertEqual(set(NATIVE_I18N), {'en', 'zh-CN', 'zh-TW'})

    def test_themes_are_complete_and_dark_is_not_light(self):
        keys = set(THEMES['light'])
        for name in THEMES:
            self.assertEqual(set(THEMES[name]), keys)
            for key, value in THEMES[name].items():
                self.assertRegex(value, r'^#[0-9a-fA-F]{6}$', '%s.%s' % (name, key))
        self.assertNotEqual(THEMES['dark']['bg'], THEMES['light']['bg'])
        self.assertNotEqual(THEMES['deep-red']['bg'], THEMES['light']['bg'])

    def test_ellipsis_and_camera_short_name_helpers(self):
        self.assertEqual(nc.ellipsis_text('short', 10), 'short')
        self.assertEqual(nc.ellipsis_text('abcdefghij', 5), 'abcd…')
        self.assertEqual(nc.short_camera_name('ZWO ASI Cameras::ZWO ASI585MC'), 'ZWO ASI585MC')
        self.assertEqual(nc.short_camera_name('Plain Camera'), 'Plain Camera')

    def test_format_helpers(self):
        self.assertEqual(format_exposure(0.1), '0.10 ms')
        self.assertEqual(format_exposure(100), '100 ms')
        self.assertEqual(format_exposure(1000), '1.00 s')
        self.assertEqual(format_exposure(10000), '10.0 s')
        self.assertEqual(format_exposure(None), '—')
        self.assertEqual(still_format_kind('PNG file (*.png)'), 'PNG')
        self.assertEqual(still_format_kind('FITS file (*.fits)'), 'FITS')
        self.assertEqual(still_format_kind('AVI file (*.avi)'), '')
        self.assertEqual(capture_format_info('PNG file (*.png)'),
                         {'raw': 'PNG file (*.png)', 'kind': 'still', 'format': 'PNG'})
        self.assertEqual(capture_format_info('FITS file (*.fits)')['format'], 'FITS')
        self.assertEqual(capture_format_info('AVI file (*.avi)')['kind'], 'video')
        self.assertEqual(capture_format_info('SER file (*.ser)')['format'], 'SER')
        self.assertEqual(capture_format_info('RAW custom')['kind'], '')
        self.assertEqual(format_option_label('PNG file (*.png)'), 'PNG (*.png)')
        self.assertEqual(format_option_label('SER file (*.ser)'), 'SER (*.ser)')
        self.assertEqual(short_format_label('AVI file (*.avi)'), 'AVI')
        self.assertEqual(nc.format_celsius(21.54), '21.5 °C')
        self.assertEqual(nc.format_celsius(None), '—')

    def test_solve_coordinates_validates_result_and_normalizes_epoch(self):
        coords = solve_coordinates(default_solve_result('JNOW'))
        self.assertEqual(coords, {'ra_hours': 5.5881, 'dec_deg': -5.391, 'epoch': 'JNOW'})
        coords = solve_coordinates(default_solve_result('j2000'))
        self.assertEqual(coords['epoch'], 'J2000')
        coords = solve_coordinates(default_solve_result('JNOW (current)'))
        self.assertEqual(coords['epoch'], 'JNOW')
        self.assertIsNone(solve_coordinates(None))
        failed = default_solve_result()
        failed['success'] = False
        self.assertIsNone(solve_coordinates(failed))
        missing = default_solve_result()
        missing['position'] = None
        self.assertIsNone(solve_coordinates(missing))
        bad = default_solve_result()
        bad['position']['right_ascension_raw'] = float('nan')
        self.assertIsNone(solve_coordinates(bad))
        bad = default_solve_result()
        bad['position']['declination_raw'] = None
        self.assertIsNone(solve_coordinates(bad))

    def test_stop_verdicts_require_matching_identity_and_clear_state(self):
        identity = default_state()['mount']['identity']
        key = mount_identity_key(identity)
        self.assertTrue(key)
        self.assertEqual(mount_identity_key(None), '')
        good = {'state': 'cancelled', 'stopped': True,
                'mount': {'selected': True, 'identity': identity,
                          'state': {'slewing': False}},
                'identity': identity}
        self.assertTrue(evaluate_mount_stop_result(good, key)[0])
        self.assertFalse(evaluate_mount_stop_result(dict(good, stopped=False), key)[0])
        other = dict(identity, mount_name='Other Mount')
        self.assertFalse(evaluate_mount_stop_result(dict(good, identity=other), key)[0])
        self.assertFalse(evaluate_mount_stop_result(good, '') [0])
        moving = copy.deepcopy(good)
        moving['mount']['state']['slewing'] = True
        self.assertFalse(evaluate_mount_stop_result(moving, key)[0])
        self.assertFalse(evaluate_mount_stop_result(dict(good, state='stopping'), key)[0])
        self.assertTrue(evaluate_jog_stop_result(
            {'state': 'idle', 'stopped': True, 'identity': identity}, key))
        self.assertFalse(evaluate_jog_stop_result(
            {'state': 'idle', 'stopped': True, 'identity': other}, key))
        status = {'state': 'idle', 'mount': {'selected': True, 'identity': identity,
                                            'state': {'slewing': False}},
                  'jog': {'state': 'idle'}}
        self.assertTrue(evaluate_stop_status(status, key)[0])
        self.assertFalse(evaluate_stop_status(dict(status, jog={'state': 'moving'}), key)[0])
        self.assertFalse(evaluate_stop_status(dict(status, jog=None), key)[0])
        self.assertFalse(evaluate_stop_status(
            dict(status, mount={'selected': True, 'identity': identity,
                                'state': {'slewing': True}}), key)[0])
        self.assertFalse(evaluate_stop_status(
            dict(status, mount={'selected': False, 'identity': identity,
                                'state': {'slewing': False}}), key)[0])


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.gateway = FakeGateway()
        self.addCleanup(self.gateway.close)

    def test_client_is_loopback_only_and_sends_token_only_in_body(self):
        client = GatewayClient(port=self.gateway.port, token=TOKEN)
        self.assertEqual(client.base_url, 'http://127.0.0.1:%d' % self.gateway.port)
        self.assertNotIn(TOKEN, repr(client))
        result = client.call('camera.get', {})
        self.assertEqual(result['camera'], 'Test Camera')
        self.assertTrue(self.gateway.requests)
        for request in self.gateway.requests:
            self.assertEqual(request['path'], '/api/command')
        self.assertTrue(self.gateway.requests[-1]['token_in_body'])
        with self.assertRaises(ValueError):
            GatewayClient(port=0, token=TOKEN)
        with self.assertRaises(ValueError):
            GatewayClient(port=70000, token=TOKEN)

    def test_client_sanitizes_unauthorized_and_backend_errors(self):
        client = GatewayClient(port=self.gateway.port, token='wrong-token-0123456789')
        with self.assertRaises(GatewayError) as caught:
            client.call('camera.get', {})
        self.assertEqual(caught.exception.code, 'unauthorized')
        self.assertNotIn('wrong-token', caught.exception.message)
        client = GatewayClient(port=self.gateway.port, token=TOKEN)
        with self.assertRaises(GatewayError) as caught:
            client.call('does.not.exist', {})
        self.assertEqual(caught.exception.code, 'unknown_command')

    def test_client_reports_unreachable_gateway(self):
        import socket
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        client = GatewayClient(port=port, token=TOKEN, timeout=1.0)
        with self.assertRaises(GatewayError) as caught:
            client.call('camera.get', {})
        self.assertEqual(caught.exception.code, 'gateway_unreachable')
        self.assertNotIn(TOKEN, caught.exception.message)


class NativeConsoleUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls._tk_root = shared_tk_root()
        except Exception as error:
            raise unittest.SkipTest('Tk unavailable: %s' % error)

    @classmethod
    def tearDownClass(cls):
        try:
            for child in list(cls._tk_root.winfo_children()):
                child.destroy()
        except Exception:
            pass

    def setUp(self):
        self.gateway = FakeGateway()
        self.addCleanup(self.gateway.close)
        self.poll_patch = mock.patch.object(NativeConsoleApp, 'POLL_INTERVAL', 0.05)
        self.poll_patch.start()
        self.addCleanup(self.poll_patch.stop)
        self.poll_patch2 = mock.patch.object(NativeConsoleApp, 'SOLVE_POLL_INTERVAL', 0.01)
        self.poll_patch2.start()
        self.addCleanup(self.poll_patch2.stop)
        self.poll_patch3 = mock.patch.object(NativeConsoleApp, 'ANNOTATION_POLL_INTERVAL', 0.01)
        self.poll_patch3.start()
        self.addCleanup(self.poll_patch3.stop)
        self.root = self._tk_root
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            try:
                app.on_close(destroy_root=False)
            except Exception:
                pass
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass

    def make_app(self, language='zh-CN', theme='dark', token=TOKEN, port=None):
        client = GatewayClient(port=port or self.gateway.port, token=token)
        app = NativeConsoleApp(self.root, client, language=language, theme=theme)
        app.confirm_calls = []

        def confirm(*args, **kwargs):
            app.confirm_calls.append((args, kwargs))
            return getattr(app, 'confirm_answer', True)
        app.confirm = confirm
        self.apps.append(app)
        return app

    def pump(self, predicate, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        self.root.update()
        return bool(predicate())

    def spinner_drained(self):
        return True

    def test_default_and_minimum_size_match_launcher(self):
        from scripts import launcher_theme as lt
        geometry_calls = []
        minsize_calls = []
        real_geometry = self.root.geometry
        real_minsize = self.root.minsize

        def record_geometry(value=None):
            if value is not None:
                geometry_calls.append(value)
            return real_geometry(value)

        def record_minsize(width, height):
            minsize_calls.append((width, height))
            return real_minsize(width, height)

        with mock.patch.object(self.root, 'geometry', side_effect=record_geometry), \
                mock.patch.object(self.root, 'minsize', side_effect=record_minsize):
            app = self.make_app()
        avail_w = max(app.px(320), self.root.winfo_screenwidth() - app.px(40))
        avail_h = max(app.px(360), self.root.winfo_screenheight() - app.px(110))
        self.assertIn('%dx%d' % (min(app.px(lt.WINDOW_WIDTH), avail_w),
                                 min(app.px(lt.WINDOW_HEIGHT), avail_h)),
                      geometry_calls)
        self.assertIn((min(app.px(lt.WINDOW_MIN_WIDTH), avail_w),
                       min(app.px(lt.WINDOW_MIN_HEIGHT), avail_h)), minsize_calls)

    def test_compact_layout_reflows_at_launcher_width_and_restores_wide(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app._apply_responsive_layout(app.px(340))
        self.assertTrue(app._compact)
        self.assertEqual(app._cards, [
            app.camera_card, app.mount_card, app.solve_card,
            app.catalog_card, app.capture_card, app.focuser_card])
        self.assertEqual(app._preset_columns, 3)
        cols = [int(btn.grid_info()['column'])
                for btn in app._exposure_preset_buttons.values()]
        self.assertTrue(cols)
        self.assertLessEqual(max(cols), 2)
        gain_cols = [int(btn.grid_info()['column'])
                     for btn in app._gain_preset_buttons.values()]
        self.assertTrue(gain_cols)
        self.assertLessEqual(max(gain_cols), 2)
        for btn in list(app._exposure_preset_buttons.values()) + list(
                app._gain_preset_buttons.values()):
            self.assertEqual(str(btn.grid_info().get('sticky')), 'ew')
        expected_wrap = max(app.px(120), app.px(340) - app.px(26) - 2 * app.px(10) - 2 * app.px(12))
        self.assertEqual(int(str(app.mount_info_label.cget('wraplength'))), expected_wrap)
        self.assertEqual(int(app.camera_menu.cget('width')), 16)
        self.assertEqual(len(app.kind_buttons), 5)
        self.assertEqual(app.kind_bar.pack_info()['side'], 'top')
        self.assertEqual(app.kind_bar.pack_info()['fill'], 'x')
        self.assertEqual(app.search_btn.pack_info()['side'], 'left')
        app.kind_bar.update_idletasks()
        self.assertLessEqual(app.kind_bar.winfo_reqwidth(), expected_wrap)
        self.assertEqual([int(btn.grid_info()['row'])
                          for btn in app.kind_buttons], [0, 0, 0, 1, 1])
        self.assertEqual(app.stop_btn.pack_info()['side'], 'left')
        self.assertEqual(app.stop_btn.pack_info()['fill'], 'x')
        self.assertEqual(app.theme_menu.pack_info()['side'], 'right')
        self.assertEqual(app.exposure_apply_btn.pack_info()['side'], 'top')
        self.assertEqual(app.exposure_presets.pack_info()['side'], 'top')
        self.assertEqual(app.gain_apply_btn.pack_info()['side'], 'top')
        self.assertEqual(app.gain_presets.pack_info()['side'], 'top')
        self.assertEqual(app.camera_switch_btn.pack_info()['side'], 'top')
        self.assertEqual(app.tracking_btn.pack_info()['side'], 'top')
        self.assertEqual(app.annotate_btn.pack_info()['side'], 'top')
        self.assertEqual(app.annotate_btn.pack_info()['fill'], 'x')
        self.assertEqual(app.solve_sync_btn.pack_info()['side'], 'left')
        self.assertEqual(app.solve_btn.pack_info()['side'], 'left')
        self.assertEqual(int(str(app.sharpcap_status_label.cget('wraplength'))), expected_wrap)
        for pill in (app.conn_pill, app.camera_pill, app.mount_pill):
            self.assertEqual(pill.winfo_manager(), 'pack')
            self.assertEqual(pill.pack_info()['side'], 'left')
        app._pills_frame.update_idletasks()
        self.assertLessEqual(app._pills_frame.winfo_reqwidth(), app.px(340))
        self.assertEqual(str(app.gain_apply_btn.pack_info()['fill']), 'x')
        # Empty notice row stays hidden in compact mode to save header height.
        self.assertEqual(app.notice_label.winfo_manager(), '')
        app.notice('测试提示', 'ok')
        self.assertEqual(app.notice_label.pack_info()['side'], 'top')
        app.notice('', 'muted')
        self.assertEqual(app.notice_label.winfo_manager(), '')

        app._apply_responsive_layout(app.px(1000))
        self.assertFalse(app._compact)
        self.assertEqual(app._preset_columns, 5)
        cols = [int(btn.grid_info()['column'])
                for btn in app._exposure_preset_buttons.values()]
        self.assertLessEqual(max(cols), 4)
        gain_cols = [int(btn.grid_info()['column'])
                     for btn in app._gain_preset_buttons.values()]
        self.assertLessEqual(max(gain_cols), 4)
        for btn in list(app._exposure_preset_buttons.values()) + list(
                app._gain_preset_buttons.values()):
            self.assertEqual(str(btn.grid_info().get('sticky')), 'ew')
        self.assertEqual(int(str(app.mount_info_label.cget('wraplength'))), 0)
        self.assertEqual(int(app.camera_menu.cget('width')), 0)
        self.assertEqual(app.kind_bar.pack_info()['side'], 'top')
        self.assertEqual(app.search_btn.pack_info()['side'], 'left')
        self.assertEqual([int(btn.grid_info()['row'])
                          for btn in app.kind_buttons], [0, 0, 0, 0, 0])
        self.assertEqual(app.stop_btn.pack_info()['side'], 'right')
        self.assertEqual(app.theme_menu.pack_info()['side'], 'right')
        self.assertEqual(app.exposure_apply_btn.pack_info()['side'], 'left')
        self.assertEqual(app.exposure_presets.pack_info()['side'], 'left')
        self.assertEqual(app.gain_apply_btn.pack_info()['side'], 'left')
        self.assertEqual(app.gain_presets.pack_info()['side'], 'left')
        self.assertEqual(app.camera_switch_btn.pack_info()['side'], 'left')
        self.assertEqual(app.tracking_btn.pack_info()['side'], 'left')
        self.assertEqual(app.annotate_btn.pack_info()['side'], 'left')
        self.assertEqual(app.solve_sync_btn.pack_info()['side'], 'left')
        self.assertEqual(int(str(app.sharpcap_status_label.cget('wraplength'))), 0)
        self.assertEqual(app.notice_label.pack_info()['side'], 'left')
        self.assertEqual(app.notice_label.winfo_manager(), 'pack')
        for pill in (app.conn_pill, app.camera_pill, app.mount_pill):
            self.assertEqual(pill.winfo_manager(), 'pack')
            self.assertEqual(pill.pack_info()['side'], 'left')

        # Theme rebuilds keep the narrow layout instead of widening again.
        app._apply_responsive_layout(app.px(340))
        app.set_theme('deep-red')
        self.assertTrue(app._compact)
        self.assertEqual(app._preset_columns, 3)
        self.assertEqual(app.stop_btn.pack_info()['side'], 'left')
        self.assertEqual(app.theme_menu.pack_info()['side'], 'right')

    def test_compact_startup_guard_restores_launcher_sized_window(self):
        app = self.make_app()
        calls = []
        with mock.patch.object(self.root, 'state', return_value='zoomed'), \
                mock.patch.object(self.root, 'winfo_width',
                                  return_value=app._initial_width + 600), \
                mock.patch.object(self.root, 'winfo_height',
                                  return_value=app._initial_height + 200), \
                mock.patch.object(self.root, 'geometry',
                                  side_effect=lambda value=None: calls.append(value)), \
                mock.patch.object(app, '_win32_window_frame', return_value=0):
            app._apply_compact_startup_window()
        self.assertIn('%dx%d' % (app._initial_width, app._initial_height), calls)

    def test_mousewheel_scrolls_page_from_child_widgets(self):
        app = self.make_app()
        self.assertIn('.', app.body.bindtags())
        self.assertTrue(app.root.bind('<MouseWheel>'))

        class WheelEvent(object):
            delta = 120
            widget = app.body

        calls = []
        with mock.patch.object(app.canvas, 'yview_scroll',
                               side_effect=lambda *a: calls.append(a)):
            self.assertEqual(app._on_mousewheel(WheelEvent()), 'break')
            app._on_mousewheel_up()
            app._on_mousewheel_down()
        self.assertEqual(calls[0], (-1, 'units'))
        self.assertIn((-3, 'units'), calls)
        self.assertIn((3, 'units'), calls)

        list_calls = []
        with mock.patch.object(app.catalog_list, 'yview_scroll',
                               side_effect=lambda *a: list_calls.append(a)):
            class ListEvent(object):
                delta = -120
            self.assertEqual(app._on_list_mousewheel(ListEvent()), 'break')
            self.assertEqual(app._on_list_wheel_legacy(1), 'break')
        self.assertEqual(list_calls, [(1, 'units'), (1, 'units')])

    def test_header_status_pills_and_compact_action_buttons(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None and
                                  app.mount is not None))
        self.assertEqual(app.conn_pill.cget('text'), 'UI ✓')
        self.assertEqual(app.camera_pill.cget('text'), '相机 ✓')
        self.assertEqual(app.mount_pill.cget('text'), '底座 ✓')
        self.assertEqual(str(app.conn_pill.cget('font')), str(app._font('small_bold')))
        self.assertEqual(str(app.camera_pill.cget('font')), str(app._font('small_bold')))
        self.assertEqual(str(app.mount_pill.cget('font')), str(app._font('small_bold')))
        self.assertFalse(hasattr(app, 'title_box'))
        self.assertEqual(set(app.title_row.winfo_children()),
                         {app.theme_menu, app.stop_btn})
        self.assertNotIn('Test Camera', app.camera_pill.cget('text'))
        self.assertNotIn('Sim Mount', app.mount_pill.cget('text'))
        self.assertEqual(app.camera_choice_var.get(), 'Test Camera')
        self.assertIn('Sim Mount', app.mount_name_label.cget('text'))
        self.assertEqual(str(app.save_btn.cget('font')), str(app._font('button')))
        self.assertEqual(str(app.raw_btn.cget('font')), str(app._font('button')))
        self.assertLessEqual(int(str(app.save_btn.cget('pady'))), app.px(7))
        self.assertLessEqual(int(str(app.raw_btn.cget('pady'))), app.px(7))

        self.gateway.state['camera']['device_open'] = False
        self.assertTrue(self.pump(
            lambda: app.camera and app.camera.get('device_open') is False))
        self.assertEqual(app.camera_pill.cget('text'), '相机 ×')
        self.assertNotIn('Test Camera', app.camera_pill.cget('text'))
        self.gateway.state['camera']['connected'] = False
        self.assertTrue(self.pump(
            lambda: app.camera and app.camera.get('connected') is False))
        self.assertEqual(app.camera_pill.cget('text'), '相机 ×')
        self.gateway.state['mount']['identity']['allowed'] = False
        self.assertTrue(self.pump(
            lambda: app.mount and app.mount.get('identity', {}).get('allowed') is False))
        self.assertEqual(app.mount_pill.cget('text'), '底座 ×')
        self.assertNotIn('Sim Mount', app.mount_pill.cget('text'))

    def test_touch_drag_scrolls_page_from_labels_and_buttons(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        for widget in (app.header, app._pills_frame, app.body, app.canvas,
                       app.mount_card, app.exposure_value, app.save_btn,
                       app.raw_btn, app.conn_pill):
            self.assertIn(nc.PAN_SCROLL_TAG, widget.bindtags())
        for widget in (app.exposure_scale, app.gain_scale, app.search_entry,
                       app.camera_menu, app.scrollbar):
            self.assertNotIn(nc.PAN_SCROLL_TAG, widget.bindtags())
        self.assertNotIn(nc.PAN_SCROLL_TAG, app.catalog_list.bindtags())
        self.assertIn(nc.LIST_PAN_TAG, app.catalog_list.bindtags())

        class Ev(object):
            pass

        ev = Ev()
        ev.widget = app.save_btn
        ev.x_root = 100
        ev.y_root = 300
        moves = []
        with mock.patch.object(app.canvas, 'canvasy', return_value=120.0), \
                mock.patch.object(app.canvas, 'bbox', return_value=(0, 0, 340, 1000)), \
                mock.patch.object(app.canvas, 'winfo_height', return_value=500), \
                mock.patch.object(app.canvas, 'yview_moveto',
                                  side_effect=moves.append):
            self.assertIsNone(app._on_pan_press(ev))
            app.save_btn.configure(state='active')
            ev.y_root = 298
            self.assertIsNone(app._on_pan_motion(ev))
            self.assertEqual(moves, [])
            ev.y_root = 280
            self.assertEqual(app._on_pan_motion(ev), 'break')
            self.assertEqual(str(app.save_btn.cget('state')), 'normal')
            self.assertEqual(len(moves), 1)
            self.assertAlmostEqual(moves[-1], 0.14)
            ev.y_root = 1300
            self.assertEqual(app._on_pan_motion(ev), 'break')
            app._flush_pan_scroll()
            self.assertAlmostEqual(moves[-1], 0.0)
            ev.y_root = -200
            self.assertEqual(app._on_pan_motion(ev), 'break')
            app._flush_pan_scroll()
            self.assertAlmostEqual(moves[-1], 0.5)
            self.assertEqual(app._on_pan_release(ev), 'break')
            self.assertIsNone(app._pan_state)

        # A tap (no drag) is not suppressed and leaves the button untouched.
        ev.x_root = 100
        ev.y_root = 300
        self.assertIsNone(app._on_pan_press(ev))
        ev.y_root = 303
        self.assertIsNone(app._on_pan_motion(ev))
        self.assertIsNone(app._on_pan_release(ev))
        self.assertIsNone(app._pan_state)

        # A missed release is cleaned up by the window-level release handler.
        self.assertIsNone(app._on_pan_press(ev))
        app.save_btn.configure(state='active')
        ev.y_root = 270
        self.assertEqual(app._on_pan_motion(ev), 'break')
        self.assertIsNone(app._on_global_pointer_release(ev))
        self.assertIsNone(app._pan_state)
        self.assertEqual(str(app.save_btn.cget('state')), 'normal')

    def test_unchanged_poll_snapshot_skips_redundant_render(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app._last_poll_signature = app._poll_state_signature()
        with mock.patch.object(app, '_render') as render:
            app._render_after_poll()
            render.assert_not_called()
            app.camera = dict(app.camera or {})
            app.camera['capturing'] = not bool(app.camera.get('capturing'))
            app._render_after_poll()
            render.assert_called_once_with()

    def test_touch_drag_scrolls_catalog_list_and_tap_selects(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        # A quick drag after tapping a row must not trigger the old Double-1
        # GoTo shortcut; GoTo stays on the explicit button.
        self.assertFalse(app.catalog_list.bind('<Double-Button-1>'))

        class Ev(object):
            pass

        ev = Ev()
        ev.widget = app.catalog_list
        ev.x_root = 200
        ev.y_root = 400
        ev.x = 10
        ev.y = 10
        calls = []
        with mock.patch.object(app.catalog_list, 'yview', return_value=(0.0, 0.5)), \
                mock.patch.object(app.catalog_list, 'yview_scroll',
                                  side_effect=lambda *a: calls.append(a)), \
                mock.patch.object(app, '_list_row_height', return_value=20.0):
            self.assertEqual(app._on_list_pan_press(ev), 'break')
            ev.y_root = 360
            self.assertEqual(app._on_list_pan_motion(ev), 'break')
            self.assertEqual(calls, [(1, 'units'), (1, 'units')])
            ev.y_root = 380
            self.assertEqual(app._on_list_pan_motion(ev), 'break')
            self.assertEqual(calls[-1], (-1, 'units'))
            with mock.patch.object(app.catalog_list, 'selection_set') as select_set:
                self.assertEqual(app._on_list_pan_release(ev), 'break')
                select_set.assert_not_called()

        ev.y_root = 400
        with mock.patch.object(app.catalog_list, 'yview', return_value=(0.0, 0.5)), \
                mock.patch.object(app.catalog_list, 'size', return_value=8), \
                mock.patch.object(app.catalog_list, 'nearest', return_value=4) as nearest, \
                mock.patch.object(app.catalog_list, 'selection_clear') as clear, \
                mock.patch.object(app.catalog_list, 'selection_set') as select_set, \
                mock.patch.object(app.catalog_list, 'activate') as activate, \
                mock.patch.object(app.catalog_list, 'focus_set') as focus_set:
            self.assertEqual(app._on_list_pan_press(ev), 'break')
            ev.y_root = 402
            app._on_list_pan_motion(ev)
            self.assertEqual(app._on_list_pan_release(ev), 'break')
            nearest.assert_called_once_with(10)
            clear.assert_called_once_with(0, 'end')
            select_set.assert_called_once_with(4)
            activate.assert_called_once_with(4)
            focus_set.assert_called_once_with()

        # When the catalog list fits without scrolling, dragging it pans the page.
        page_moves = []
        with mock.patch.object(app.catalog_list, 'yview', return_value=(0.0, 1.0)), \
                mock.patch.object(app.canvas, 'canvasy', return_value=100.0), \
                mock.patch.object(app.canvas, 'bbox', return_value=(0, 0, 340, 1000)), \
                mock.patch.object(app.canvas, 'winfo_height', return_value=500), \
                mock.patch.object(app.canvas, 'yview_moveto',
                                  side_effect=page_moves.append):
            ev.y_root = 400
            self.assertEqual(app._on_list_pan_press(ev), 'break')
            ev.y_root = 370
            self.assertEqual(app._on_list_pan_motion(ev), 'break')
            self.assertEqual(len(page_moves), 1)
            self.assertAlmostEqual(page_moves[0], 0.13)
            self.assertEqual(app._on_list_pan_release(ev), 'break')

    def test_native_console_has_no_manual_mount_movement_controls(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        for attribute in ('jog_buttons', 'jog_stop_btn', 'jog_state_label',
                          'rate_menu', 'rate_var', 'rate_label', 'rates'):
            self.assertFalse(hasattr(app, attribute), attribute)
        self.assertEqual([name for name, _ in self.gateway.calls
                          if name.startswith('mount.jog.')], [])
        # The header Stop mount button stays available and uses mount.stop.
        self.assertTrue(app.stop_btn.winfo_exists())
        app.stop_btn.invoke()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.stop') == 1))
        self.assertEqual([name for name, _ in self.gateway.calls
                          if name.startswith('mount.jog.')], [])

    def test_camera_switch_enabled_only_for_different_selection(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None
                                  and len(app.cameras) == 2))
        self.assertEqual(str(app.camera_switch_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.camera_menu.cget('state')), 'normal')
        app.camera_choice_var.set('Other Camera')
        self.assertEqual(str(app.camera_switch_btn.cget('state')), 'normal')
        app.camera_choice_var.set('Test Camera')
        self.assertEqual(str(app.camera_switch_btn.cget('state')), 'disabled')
        app.cameras = []
        app._populate_camera_menu()
        self.assertEqual(str(app.camera_menu.cget('state')), 'disabled')
        self.assertEqual(str(app.camera_switch_btn.cget('state')), 'disabled')
        app._apply_camera_list(copy.deepcopy(default_state()['cameras']))
        self.assertEqual(str(app.camera_menu.cget('state')), 'normal')
        self.assertEqual(app.camera_menu.cget('bg'), app.colors['button'])

    def test_active_exposure_preset_is_highlighted(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertEqual(app._exposure_preset_buttons[100.0].cget('bg'),
                         app.colors['select'])
        self.assertNotEqual(app._exposure_preset_buttons[50.0].cget('bg'),
                            app.colors['select'])
        app._dirty['Exposure'] = True
        app._pending['Exposure'] = 50.0
        app._render_camera()
        self.assertEqual(app._exposure_preset_buttons[50.0].cget('bg'),
                         app.colors['select'])
        self.assertNotEqual(app._exposure_preset_buttons[100.0].cget('bg'),
                            app.colors['select'])
        self.assertEqual(str(app._exposure_preset_buttons[50.0].cget('highlightbackground')),
                         app.colors['accent'])
        app._reset_camera_edits()
        app._render_camera()
        self.assertEqual(app._exposure_preset_buttons[100.0].cget('bg'),
                         app.colors['select'])

    def test_active_gain_preset_is_highlighted_and_applies(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertEqual(len(app._gain_preset_buttons), 9)
        self.assertEqual(app._gain_preset_buttons[200.0].cget('text'), '200')
        self.assertEqual(app._gain_preset_buttons[0.0].cget('text'), '0')
        for btn in app._gain_preset_buttons.values():
            self.assertEqual(str(btn.grid_info().get('sticky')), 'ew')
            self.assertNotEqual(btn.cget('bg'), app.colors['select'])
        app.camera['controls']['Gain']['value'] = 100.0
        app._render_camera()
        self.assertEqual(app._gain_preset_buttons[100.0].cget('bg'),
                         app.colors['select'])
        app._dirty['Gain'] = True
        app._pending['Gain'] = 25.0
        app._render_camera()
        self.assertEqual(app._gain_preset_buttons[25.0].cget('bg'),
                         app.colors['select'])
        self.assertNotEqual(app._gain_preset_buttons[100.0].cget('bg'),
                            app.colors['select'])
        self.assertEqual(str(app._gain_preset_buttons[25.0].cget('highlightbackground')),
                         app.colors['accent'])
        app._reset_camera_edits()
        app._render_camera()
        app._gain_preset_buttons[200.0].invoke()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.set') >= 1))
        self.assertEqual(self.gateway.calls_for('camera.set')[-1],
                         {'name': 'Gain', 'value': 200.0})
        self.assertTrue(self.pump(
            lambda: self.gateway.state['camera']['controls']['Gain']['value'] == 200.0))
        self.assertTrue(self.pump(lambda: '200.00' in app.gain_value.cget('text')))
        self.assertTrue(self.pump(
            lambda: app._gain_preset_buttons[200.0].cget('bg') == app.colors['select']))

    def test_initial_poll_populates_camera_mount_and_rates(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertTrue(self.pump(lambda: app.mount is not None))
        self.assertEqual(app.camera_choice_var.get(), 'Test Camera')
        self.assertIn('100 ms', app.exposure_value.cget('text'))
        self.assertIn('10.00', app.gain_value.cget('text'))
        self.assertFalse(hasattr(app, 'rate_var'))
        self.assertIn('Sim Mount', app.mount_name_label.cget('text'))
        self.assertEqual(app.conn_pill.cget('text'), 'UI ✓')
        self.assertEqual(app.camera_pill.cget('text'), '相机 ✓')
        self.assertEqual(app.mount_pill.cget('text'), '底座 ✓')
        self.assertEqual(str(app.stop_btn.cget('state')), 'normal')
        self.assertEqual(str(app.save_btn.cget('state')), 'normal')
        self.assertEqual(str(app.raw_btn.cget('state')), 'normal')
        self.assertEqual(app.background_poll_errors if hasattr(app, 'background_poll_errors') else 0, 0)

    def test_exposure_and_gain_writes_update_state_and_clear_dirty(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertFalse(app._dirty['Exposure'])
        self.assertFalse(app._dirty['Gain'])
        # A polled value sync must not look like a user edit.
        synced = str(app.exposure_scale.get())
        app._on_exposure_scale(synced)
        self.assertFalse(app._dirty['Exposure'])
        app._on_exposure_scale('700')
        self.assertTrue(app._dirty['Exposure'])
        pending = app._pending['Exposure']
        self.assertIsNotNone(pending)
        self.assertIn('待应用', app.exposure_value.cget('text'))
        app.apply_pending('Exposure')
        self.assertTrue(self.pump(
            lambda: self.gateway.state['camera']['controls']['Exposure']['value'] == pending))
        self.assertTrue(self.pump(lambda: not app._dirty['Exposure']))
        self.assertEqual(app._pending['Exposure'], None)
        self.assertIn('设置', app.notice_label.cget('text'))
        app.apply_parameter('Gain', 25.0)
        self.assertTrue(self.pump(
            lambda: self.gateway.state['camera']['controls']['Gain']['value'] == 25.0))
        self.assertTrue(self.pump(lambda: '25.00' in app.gain_value.cget('text')))
        params = self.gateway.calls_for('camera.set')
        self.assertIn({'name': 'Exposure', 'value': pending}, params)
        self.assertIn({'name': 'Gain', 'value': 25.0}, params)

    def test_unavailable_camera_controls_disable_sliders_and_buttons(self):
        self.gateway.state['camera']['controls']['Exposure'] = {
            'available': False, 'connected': False}
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertIn('不可用', app.exposure_value.cget('text'))
        self.assertEqual(str(app.exposure_scale.cget('state')), 'disabled')
        self.assertEqual(str(app.exposure_apply_btn.cget('state')), 'disabled')
        app.apply_pending('Exposure')
        self.assertEqual(self.gateway.count('camera.set'), 0)

    def test_save_view_and_raw_capture_auto_switch_to_still_format(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.save_view()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.save_viewed') == 1))
        self.assertTrue(self.pump(lambda: not app._busy['save']))
        calls = [name for name, _ in self.gateway.calls]
        fmt_index = calls.index('camera.output_format.set')
        save_index = calls.index('camera.save_viewed')
        self.assertLess(fmt_index, save_index)
        fmt_params = self.gateway.calls_for('camera.output_format.set')[-1]
        self.assertEqual(fmt_params['value'], 'PNG file (*.png)')
        self.assertIn('已保存显示画面', app.notice_label.cget('text'))
        self.assertTrue(self.pump(lambda: 'PNG' in (app.camera or {}).get(
            'controls', {}).get('OutputFormat', {}).get('value', '')))

        # Set format back to video; raw capture must also switch first.
        self.gateway.state['camera']['controls']['OutputFormat']['value'] = 'AVI file (*.avi)'
        self.assertTrue(self.pump(lambda: 'AVI' in (app.camera or {}).get(
            'controls', {}).get('OutputFormat', {}).get('value', '')))
        before = len(self.gateway.calls)
        app.start_raw_capture()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.capture.still') == 1))
        self.assertTrue(self.pump(lambda: not app._busy['raw']))
        recent = [name for name, _ in self.gateway.calls[before:]]
        self.assertLess(recent.index('camera.output_format.set'),
                        recent.index('camera.capture.still'))
        self.assertEqual(self.gateway.state['camera']['controls']['OutputFormat']['value'],
                         'PNG file (*.png)')
        self.assertTrue(self.pump(lambda: '/tmp/raw.png' in app.notice_label.cget('text')))

    def test_no_still_format_refuses_capture_without_sending_action(self):
        output = self.gateway.state['camera']['controls']['OutputFormat']
        output['value'] = 'AVI file (*.avi)'
        output['available_values'] = ['AVI file (*.avi)']
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.save_view()
        self.assertTrue(self.pump(lambda: not app._busy['save'] and
                                  self.gateway.count('camera.save_viewed') == 0))
        self.assertTrue(self.pump(lambda: '格式' in app.notice_label.cget('text')))
        self.assertEqual(self.gateway.count('camera.output_format.set'), 0)
        self.assertEqual(str(app.save_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.raw_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.still_capture_btn.cget('state')), 'disabled')
        app.start_raw_capture()
        self.assertTrue(self.pump(lambda: not app._busy['raw']))
        self.assertEqual(self.gateway.count('camera.capture.still'), 0)

    def test_camera_switch_requires_confirmation_and_reports_result(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.camera_choice_var.set('Other Camera')
        app.confirm_answer = False
        app.switch_camera()
        self.assertEqual(self.gateway.count('camera.select'), 0)
        self.assertEqual(app.confirm_calls[-1][0][0], '切换相机？')
        app.confirm_answer = True
        app.switch_camera()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.select') == 1))
        self.assertEqual(self.gateway.calls_for('camera.select')[0],
                         {'index': 1, 'device_name': 'Other Camera'})
        self.assertTrue(self.pump(lambda: (app.camera or {}).get('camera') == 'Other Camera'))
        self.assertIn('Other Camera', app.notice_label.cget('text'))
        self.assertTrue(self.pump(lambda: not app._busy['camera']))
        self.gateway.behavior['camera_select_gate'] = threading.Event()
        app.camera_choice_var.set('Test Camera')
        app.switch_camera()
        self.assertTrue(self.pump(lambda: app._busy['camera']))
        self.assertEqual(str(app.camera_switch_btn.cget('state')), 'disabled')
        self.gateway.behavior['camera_select_gate'].set()
        self.assertTrue(self.pump(lambda: not app._busy['camera']))
        self.gateway.behavior.pop('camera_select_gate', None)

    def test_tracking_requires_explicit_confirmation_and_never_toggles_automatically(self):
        self.gateway.state['mount']['state']['tracking'] = False
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.mount is not None))
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertIn('开启 Tracking', app.tracking_btn.cget('text'))
        app.confirm_answer = False
        app.toggle_tracking()
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertEqual(app.confirm_calls[-1][0][0], '开启 Tracking？')
        app.confirm_answer = True
        app.toggle_tracking()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.tracking.set') == 1))
        self.assertEqual(self.gateway.calls_for('mount.tracking.set')[-1], {'tracking': True})
        self.assertTrue(self.pump(lambda: 'Tracking 已开启' in app.notice_label.cget('text')))
        self.assertTrue(self.pump(lambda: 'Tracking 开启' == app.mount_state_label.cget('text')))
        app.toggle_tracking()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.tracking.set') == 2))
        self.assertEqual(self.gateway.calls_for('mount.tracking.set')[-1], {'tracking': False})
        self.assertEqual(self.gateway.count('mount.tracking.set'), 2)

    def test_tracking_refused_while_mount_moving(self):
        self.gateway.state['mount']['state']['slewing'] = True
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.mount is not None and app.mount['state']['slewing']))
        self.assertEqual(str(app.tracking_btn.cget('state')), 'disabled')
        app.toggle_tracking()
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertIn('底座正在移动', app.notice_label.cget('text'))
        self.assertEqual(app.confirm_calls, [])

    def test_stop_confirmation_requires_backend_evidence_and_identity(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        self.gateway.behavior['mount_stop_result'] = {
            'state': 'cancelled', 'stopped': True,
            'identity': dict(default_state()['mount']['identity'], driver_key='changed'),
        }
        self.gateway.behavior['mount_status_slewing'] = True
        app.stop_motion()
        self.assertTrue(self.pump(lambda: '停止未确认' in app.notice_label.cget('text'), timeout=4.0))
        self.assertNotIn('已确认停止', app.notice_label.cget('text'))

    def test_stop_falls_back_to_status_poll_when_mount_reports_idle(self):
        identity = default_state()['mount']['identity']
        self.gateway.behavior['mount_stop_error'] = 'idle'
        self.gateway.behavior['mount_status_slewing'] = False
        self.gateway.behavior['status_jog'] = {'state': 'idle'}
        self.gateway.behavior['status_identity'] = identity
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        app.stop_motion()
        self.assertTrue(self.pump(lambda: app.notice_label.cget('text') == '已确认停止', timeout=4.0))

    def test_stop_invalidates_pending_goto_and_sends_late_stop(self):
        gate = threading.Event()
        self.gateway.behavior['goto_gate'] = gate
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        self.gateway.state['catalog']['targets'] = [{
            'id': 'm42', 'name': 'M 42', 'type': 'Nebula', 'kind': 'deep-sky',
            'ra_deg': 83.8, 'dec_deg': -5.4,
        }]
        app.search_var.set('M42')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: app.catalog_visible and app.catalog_list.size() == 1))
        app.catalog_list.selection_set(0)
        app.goto_selected()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.goto') == 1))
        self.assertTrue(app._goto_starting)
        app.stop_motion()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.stop') >= 1))
        gate.set()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.stop') >= 2))
        self.assertTrue(self.pump(lambda: not app._goto_starting and app._goto_job_id is None))
        job_polls = [p for p in self.gateway.calls_for('mount.status') if p.get('job_id')]
        self.assertEqual(job_polls, [])  # no job polling after invalidation
        self.gateway.behavior.pop('goto_gate', None)

    def test_goto_requires_tracking_and_altitude_and_refreshes_dynamic_targets(self):
        target = {
            'id': 'sun', 'name': 'Sun', 'type': 'Star', 'kind': 'solar-system',
            'ra_deg': 15.0, 'dec_deg': 0.0, 'dynamic': True,
        }
        self.gateway.state['catalog']['targets'] = [target]
        fresh_holder = {}

        def catalog_handler(params):
            if params.get('id') == 'sun':
                return {'targets': [dict(target, ra_deg=30.0, dec_deg=5.0)],
                        'position_time_utc': '2026-12-20T00:00:00Z'}
            return copy.deepcopy(self.gateway.state['catalog'])

        self.gateway.behavior['catalog_handler'] = catalog_handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        app.search_var.set('Sun')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: len(app.catalog_visible) == 1))
        app.catalog_list.selection_set(0)
        # Tracking off: refused before confirmation and before any GoTo.
        self.gateway.state['mount']['state']['tracking'] = False
        self.assertTrue(self.pump(lambda: app.mount and not app.mount['state']['tracking']))
        app.goto_selected()
        self.assertEqual(self.gateway.count('mount.goto'), 0)
        self.assertEqual(app.confirm_calls, [])
        # Tracking on but target below the altitude limit: refused client-side.
        self.gateway.state['mount']['state']['tracking'] = True
        app.catalog_visible[0]['above_min_altitude'] = False
        self.assertTrue(self.pump(lambda: app.mount and app.mount['state']['tracking']))
        app.goto_selected()
        self.assertEqual(self.gateway.count('mount.goto'), 0)
        self.assertIn('30°', app.notice_label.cget('text'))
        app.catalog_visible[0]['above_min_altitude'] = True
        app.confirm_answer = True
        app.goto_selected()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.goto') == 1))
        refresh = self.gateway.calls_for('catalog.query')[-1]
        self.assertEqual(refresh, {'id': 'sun', 'kinds': ['solar-system'], 'limit': 1})
        got = self.gateway.calls_for('mount.goto')[-1]
        self.assertAlmostEqual(got['ra_hours'], 2.0, places=6)
        self.assertEqual(got['dec_deg'], 5.0)
        self.assertEqual(got['epoch'], 'J2000')
        self.assertEqual(got['timeout_seconds'], 120)
        self.assertTrue(self.pump(lambda: app.notice_label.cget('text') == 'GoTo 完成'))
        self.assertTrue(self.pump(lambda: app._goto_job_id is None))

    def test_goto_backend_gate_errors_are_localized(self):
        self.gateway.behavior['goto_error'] = ('below_horizon', 'below 30 degrees')
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        app.search_var.set('M42')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: app.catalog_visible))
        app.catalog_list.selection_set(0)
        app.confirm_answer = True
        app.goto_selected()
        self.assertTrue(self.pump(lambda: 'GoTo 失败' in app.notice_label.cget('text')))
        self.assertIn('30°', app.notice_label.cget('text'))
        self.assertTrue(self.pump(lambda: not app._goto_starting))

    def test_direct_messier_kind_autoloads_altitude_list_without_coordinates(self):
        targets = [
            {'id': 'm1', 'name': 'M 1', 'type': 'Supernova remnant',
             'kind': 'messier', 'designation': 'M 1', 'ra_deg': 83.633,
             'dec_deg': 22.014, 'altitude_deg': 55.0,
             'minimum_altitude_deg': 30.0, 'above_min_altitude': True},
            {'id': 'm2', 'name': 'M 2', 'type': 'Globular cluster',
             'kind': 'messier', 'designation': 'M 2', 'ra_deg': 323.36,
             'dec_deg': -0.823, 'altitude_deg': 12.5,
             'minimum_altitude_deg': 30.0, 'above_min_altitude': False},
        ]
        queries = []

        def handler(params):
            queries.append(copy.deepcopy(params))
            return {'targets': copy.deepcopy(targets),
                    'visibility': {'available': True, 'minimum_altitude_deg': 30.0}}

        self.gateway.behavior['catalog_handler'] = handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.kind_buttons[1].invoke()  # Messier auto-loads directly
        self.assertEqual(app.kind_var.get(), app.kind_display[1])
        self.assertEqual(str(app.kind_buttons[1].cget('bg')), app.colors['accent'])
        self.assertEqual(str(app.kind_buttons[0].cget('bg')), app.colors['button'])
        self.assertTrue(self.pump(lambda: len(app.catalog_visible) == 2 and
                                  not app._busy['catalog']))
        self.assertEqual(queries[-1], {'limit': 200, 'kinds': ['messier'],
                                       'with_altitude': True})
        self.assertEqual(str(app.search_entry.cget('state')), 'disabled')
        self.assertEqual(app.search_btn.cget('text'), '刷新列表')
        self.assertEqual(app.catalog_visibility_label.cget('text'),
                         '低于 30° 不可选')
        row_up = app.catalog_list.get(0)
        row_down = app.catalog_list.get(1)
        self.assertIn('M 1', row_up)
        self.assertIn('高度 55.0°', row_up)
        self.assertNotIn('RA', row_up)
        self.assertNotIn('Dec', row_up)
        self.assertIn('高度 12.5° · 低于 30°', row_down)

        # Direct lists use the same limits as the browser console.
        app.kind_var.set(app.kind_display[2])  # Deep sky
        self.assertTrue(self.pump(lambda: len(queries) >= 2 and
                                  not app._busy['catalog']))
        self.assertEqual(queries[-1], {'q': '', 'limit': 20000,
                                       'kinds': ['deep-sky'],
                                       'with_altitude': True})
        app.kind_var.set(app.kind_display[4])  # Solar System
        self.assertTrue(self.pump(lambda: len(queries) >= 3 and
                                  not app._busy['catalog']))
        self.assertEqual(queries[-1], {'q': '', 'limit': 100,
                                       'kinds': ['solar-system'],
                                       'with_altitude': True})
        app.kind_var.set(app.kind_display[0])  # All
        self.assertEqual(str(app.search_entry.cget('state')), 'normal')
        self.assertEqual(app.search_btn.cget('text'), '搜索')
        self.assertEqual(app.catalog_list.get(0), '没有匹配的目标')

    def test_text_catalog_search_stays_lightweight_without_altitude(self):
        target = {
            'id': 'm42', 'name': 'M 42', 'type': 'Cluster + Nebula',
            'kind': 'deep-sky', 'designation': 'M 42', 'ra_deg': 83.8,
            'dec_deg': -5.4,
        }
        queries = []

        def handler(params):
            queries.append(copy.deepcopy(params))
            return {'targets': [copy.deepcopy(target)]}

        self.gateway.behavior['catalog_handler'] = handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.search_var.set('M42')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: len(app.catalog_visible) == 1 and
                                  not app._busy['catalog']))
        self.assertEqual(queries[-1], {'q': 'M42', 'limit': 40})
        row = app.catalog_list.get(0)
        self.assertIn('M 42', row)
        self.assertNotIn('RA', row)
        self.assertNotIn('Dec', row)
        self.assertNotIn('高度', row)
        self.assertEqual(app.catalog_visibility_label.cget('text'),
                         'GoTo 仍检查 30° 高度角。')

    def test_catalog_paging_shows_more_and_reflows_with_window_width(self):
        targets = [
            {'id': 'm%d' % index, 'name': 'M %d' % index, 'type': 'Object',
             'kind': 'messier', 'designation': 'M %d' % index,
             'ra_deg': 10.0 + index, 'dec_deg': -10.0 + index,
             'altitude_deg': 40.0 + index, 'minimum_altitude_deg': 30.0,
             'above_min_altitude': True}
            for index in range(1, 6)
        ]
        self.gateway.behavior['catalog_handler'] = lambda params: {
            'targets': copy.deepcopy(targets),
            'visibility': {'available': True, 'minimum_altitude_deg': 30.0}}
        app = self.make_app()
        app.CATALOG_PAGE_SIZE = 2
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app._apply_responsive_layout(app.px(1000))
        app.kind_var.set(app.kind_display[1])
        self.assertTrue(self.pump(lambda: len(app.catalog_visible) == 5 and
                                  app.catalog_list.size() == 2))
        self.assertEqual(app.catalog_more_btn.winfo_manager(), 'pack')
        self.assertEqual(app.catalog_more_btn.pack_info()['side'], 'left')
        self.assertEqual(app.catalog_more_btn.cget('text'), '显示更多（剩余 3）')
        app.catalog_more_btn.invoke()
        self.assertEqual(app.catalog_list.size(), 4)
        self.assertEqual(app.catalog_more_btn.cget('text'), '显示更多（剩余 1）')
        app.catalog_more_btn.invoke()
        self.assertEqual(app.catalog_list.size(), 5)
        self.assertEqual(app.catalog_more_btn.winfo_manager(), '')
        self.assertNotIn('RA', app.catalog_list.get(4))
        app._catalog_show_more()
        self.assertEqual(app.catalog_list.size(), 5)

        # Reload, then verify the Show more button follows compact/wide reflow.
        app.catalog_search()
        self.assertTrue(self.pump(lambda: app.catalog_list.size() == 2 and
                                  not app._busy['catalog']))
        app._apply_responsive_layout(app.px(340))
        self.assertTrue(app._compact)
        self.assertEqual(app.catalog_more_btn.winfo_manager(), 'pack')
        self.assertEqual(app.catalog_more_btn.pack_info()['side'], 'top')
        self.assertEqual(app.catalog_more_btn.pack_info()['fill'], 'x')
        app._apply_responsive_layout(app.px(1000))
        self.assertEqual(app.catalog_more_btn.pack_info()['side'], 'left')

    def test_newer_catalog_request_supersedes_slower_response(self):
        first_gate = threading.Event()
        self.gateway.behavior['catalog_gate_queue'] = [first_gate, None]
        self.gateway.state['catalog']['targets'] = [
            {'id': 'm1', 'name': 'M 1', 'type': 'Remnant', 'kind': 'messier',
             'ra_deg': 83.6, 'dec_deg': 22.0},
            {'id': 'm2', 'name': 'M 2', 'type': 'Cluster', 'kind': 'messier',
             'ra_deg': 323.3, 'dec_deg': -0.8},
        ]

        def handler(params):
            item = self.gateway.state['catalog']['targets'][0 if params.get('q') == 'M1' else 1]
            return {'targets': [copy.deepcopy(item)]}

        self.gateway.behavior['catalog_handler'] = handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.search_var.set('M1')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: self.gateway.count('catalog.query') == 1))
        app.search_var.set('M2')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: app.catalog_visible and
                                  app.catalog_visible[0]['id'] == 'm2' and
                                  not app._busy['catalog']))
        first_gate.set()
        time.sleep(0.15)
        self.root.update()
        self.assertTrue(app.catalog_visible)
        self.assertEqual(app.catalog_visible[0]['id'], 'm2')
        self.assertEqual(app.catalog_list.size(), 1)
        self.assertIn('M 2', app.catalog_list.get(0))
        self.assertFalse(app._busy['catalog'])

    def test_solve_populates_coordinates_without_syncing_or_moving_mount(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        self.assertEqual(app.annotate_btn.cget('text'), '深空标注')
        self.assertIn('待解析', app.sharpcap_state_label.cget('text'))
        app.run_solve()
        self.assertTrue(self.pump(lambda: app.solve_result is not None and
                                  app.solve_job is None, timeout=3.0))
        self.assertEqual(self.gateway.calls_for('annotation.identify.start'), [{}])
        statuses = self.gateway.calls_for('annotation.identify.status')
        self.assertTrue(statuses)
        self.assertEqual(statuses[-1], {'job_id': 'solve-1'})
        note = app.solve_note_label.cget('text')
        self.assertIn('RA 5.5881h', note)
        self.assertIn('-5.391', note)
        self.assertIn('123 星', note)
        self.assertEqual(app.notice_label.cget('text'), '解析成功')
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertEqual(self.gateway.count('mount.goto'), 0)
        self.assertEqual(self.gateway.count('mount.stop'), 0)

    def test_solve_failure_is_reported_and_never_issues_mount_commands(self):
        self.gateway.behavior['solve_poll_results'] = [{
            'job_id': 'solve-1', 'state': 'failed',
            'result': {'success': False, 'error_message': 'No stars detected'},
            'error': 'No stars detected',
        }]
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.run_solve()
        self.assertTrue(self.pump(lambda: app.solve_job is None and
                                  '未解析' in app.notice_label.cget('text')))
        self.assertIn('No stars detected', app.solve_note_label.cget('text'))
        self.assertIn('No stars detected', app.notice_label.cget('text'))
        self.assertIsNone(app.solve_result)
        for command in ('mount.sync', 'mount.tracking.set', 'mount.goto', 'mount.stop'):
            self.assertEqual(self.gateway.count(command), 0)

    def test_solve_controls_disable_while_running_and_reenable(self):
        done = {'complete': False}

        def handler(params):
            if done['complete']:
                return {'job_id': 'solve-1', 'state': 'succeeded',
                        'result': default_solve_result()}
            return {'job_id': 'solve-1', 'state': 'running', 'elapsed_seconds': 1.2}

        self.gateway.behavior['solve_status_handler'] = handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.run_solve()
        self.assertTrue(self.pump(lambda: app.solve_job is not None and
                                  '解析中' in app.solve_note_label.cget('text')))
        self.assertEqual(str(app.solve_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'disabled')
        # A second click while solving sends nothing.
        before = self.gateway.count('annotation.identify.start')
        app.run_solve()
        self.assertEqual(self.gateway.count('annotation.identify.start'), before)
        done['complete'] = True
        self.assertTrue(self.pump(lambda: app.solve_job is None and
                                  app.solve_result is not None))
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'normal')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'normal')

    def test_solve_timeout_clears_busy_state_without_mount_action(self):
        self.gateway.behavior['solve_status_handler'] = lambda params: {
            'job_id': 'solve-1', 'state': 'running', 'elapsed_seconds': 2.0}
        app = self.make_app()
        app.SOLVE_TIMEOUT_SECONDS = 0.06
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.run_solve()
        self.assertTrue(self.pump(lambda: app.solve_job is None and
                                  '解析超时' in app.notice_label.cget('text')))
        self.assertEqual(app.solve_note_label.cget('text'), '解析超时')
        self.assertIsNone(app.solve_result)
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        self.assertEqual(self.gateway.count('mount.sync'), 0)

    def test_solve_and_sync_confirms_epoch_coordinates_and_never_changes_tracking(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.confirm_answer = False
        app.solve_and_sync()
        self.assertTrue(self.pump(lambda: app.solve_job is None and
                                  app.solve_result is not None))
        self.assertEqual(len(app.confirm_calls), 1)
        self.assertEqual(app.confirm_calls[0][0][0], '用本次解析坐标同步底座？')
        confirm_text = app.confirm_calls[0][0][1]
        self.assertIn('RA 5.5881h', confirm_text)
        self.assertIn('JNOW', confirm_text)
        self.assertIn('Tracking', confirm_text)
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

        app.confirm_answer = True
        app.solve_and_sync()
        self.assertTrue(self.pump(lambda: self.gateway.count('mount.sync') == 1))
        self.assertTrue(self.pump(lambda: not app._busy['sync'] and app.solve_job is None))
        self.assertEqual(self.gateway.calls_for('mount.sync')[-1], {
            'ra_hours': 5.5881, 'dec_deg': -5.391, 'epoch': 'JNOW'})
        self.assertTrue(self.pump(lambda: app.notice_label.cget('text') ==
                                  '解析并同步完成'))
        self.assertIn('已同步：RA 5.5881h', app.solve_note_label.cget('text'))
        self.assertIn('JNOW', app.solve_note_label.cget('text'))
        self.assertTrue(self.gateway.state['mount']['state']['tracking'])
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertEqual(self.gateway.count('mount.goto'), 0)
        self.assertEqual(self.gateway.count('mount.stop'), 0)

        # A backend tracking guard is localized and still never toggles Tracking.
        self.gateway.behavior['sync_error'] = ('tracking_required', 'refused')
        app.solve_and_sync()
        self.assertTrue(self.pump(lambda: app.solve_job is None and
                                  not app._busy['sync'] and
                                  '同步失败' in app.notice_label.cget('text')))
        self.assertIn('请先开启 Tracking 再同步', app.notice_label.cget('text'))
        self.gateway.behavior.pop('sync_error', None)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

    def test_solve_and_sync_refuses_without_tracking_before_solving(self):
        self.gateway.state['mount']['state']['tracking'] = False
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None and
                                  not app.mount['state']['tracking']))
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'normal')
        app.solve_and_sync()
        self.assertEqual(app.notice_label.cget('text'), '请先开启 Tracking 再同步')
        self.assertEqual(self.gateway.count('annotation.identify.start'), 0)
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertEqual(app.confirm_calls, [])

    def test_stop_during_solve_invalidates_pending_sync(self):
        done = {'complete': False}

        def handler(params):
            if done['complete']:
                return {'job_id': 'solve-1', 'state': 'succeeded',
                        'result': default_solve_result()}
            return {'job_id': 'solve-1', 'state': 'running', 'elapsed_seconds': 0.4}

        self.gateway.behavior['solve_status_handler'] = handler
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.solve_and_sync()
        self.assertTrue(self.pump(lambda: app.solve_job is not None))
        app.stop_motion()
        done['complete'] = True
        self.assertTrue(self.pump(lambda: app.solve_job is None, timeout=3.0))
        self.assertTrue(self.pump(lambda: True))
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(app.confirm_calls, [])
        self.assertIn('RA 5.5881h', app.solve_note_label.cget('text'))
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

    def test_annotation_toggle_solves_first_starts_polls_and_stops(self):
        app = self.make_app()
        app.ANNOTATION_WAIT_SECONDS = 2.0
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        self.assertEqual(str(app.annotate_btn.cget('state')), 'normal')
        app.toggle_annotation()
        self.assertTrue(self.pump(lambda: self.gateway.count('sharpcap.annotation.start') == 1,
                                  timeout=4.0))
        self.assertEqual(self.gateway.calls_for('sharpcap.annotation.start')[-1],
                         {'mode': 'nearby'})
        names = [name for name, _ in self.gateway.calls]
        self.assertLess(names.index('annotation.identify.start'),
                        names.index('sharpcap.annotation.start'))
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertTrue(self.pump(
            lambda: app.annotate_btn.cget('text') == '关闭深空标注', timeout=4.0))
        self.gateway.state['sharpcap'].update({
            'has_plate_solve_info': True, 'describe': 'M 42 · 12 objects'})
        self.assertTrue(self.pump(
            lambda: '已解析 · 标注已打开' in app.solve_note_label.cget('text'), timeout=4.0))
        self.assertIn('M 42 · 12 objects', app.solve_note_label.cget('text'))
        self.assertIn('已解析', app.sharpcap_state_label.cget('text'))
        self.assertTrue(self.pump(lambda: app._busy['annotation'] is False))

        app.toggle_annotation()
        self.assertTrue(self.pump(lambda: self.gateway.count('sharpcap.annotation.stop') == 1))
        self.assertTrue(self.pump(lambda: not app._busy['annotation'] and
                                  app.annotate_btn.cget('text') == '深空标注'))
        self.assertEqual(app.solve_note_label.cget('text'), '深空标注已关闭')
        self.assertEqual(app.notice_label.cget('text'), '已关闭 SharpCap 深空标注')
        self.assertFalse(self.gateway.state['sharpcap']['active'])
        self.assertEqual(self.gateway.count('mount.sync'), 0)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

    def test_annotation_unavailable_and_start_failure_are_reported(self):
        self.gateway.state['sharpcap'] = {
            'available': False, 'active': False, 'has_plate_solve_info': False,
            'describe': None, 'failure': None, 'can_map_pixel': False, 'can_goto': False}
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        self.assertEqual(str(app.annotate_btn.cget('state')), 'disabled')
        self.assertIn('不可用', app.sharpcap_state_label.cget('text'))
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        app.toggle_annotation()
        self.assertEqual(self.gateway.count('annotation.identify.start'), 0)
        self.assertEqual(self.gateway.count('sharpcap.annotation.start'), 0)
        self.assertIn('深空标注不可用', app.notice_label.cget('text'))

        # Make annotation available again, then fail the start request.
        self.gateway.state['sharpcap'] = copy.deepcopy(default_state()['sharpcap'])
        self.assertTrue(self.pump(lambda: app._sharpcap_available()))
        self.gateway.behavior['annotation_start_error'] = (
            'annotation_start_failed', 'driver boom')
        app.toggle_annotation()
        self.assertTrue(self.pump(
            lambda: '深空标注失败：driver boom' in app.notice_label.cget('text'),
            timeout=4.0))
        self.assertIn('深空标注失败：driver boom', app.solve_note_label.cget('text'))
        self.assertEqual(app.annotate_btn.cget('text'), '深空标注')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'normal')

    def test_annotation_waits_for_mapping_and_localizes_failure_hint(self):
        self.gateway.state['sharpcap'].update({
            'failure': 'Target too far from mount position'})
        app = self.make_app()
        app.ANNOTATION_WAIT_SECONDS = 0.8
        app.ANNOTATION_FAILURE_HINT_DELAY = 0.0
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        app.toggle_annotation()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('sharpcap.annotation.start') == 1, timeout=4.0))
        self.assertTrue(self.pump(
            lambda: '指向偏差过大，请先解析并同步' in app.solve_note_label.cget('text'),
            timeout=4.0))
        self.assertIn('指向偏差过大', app.sharpcap_status_label.cget('text'))

    def test_solve_annotation_controls_follow_camera_mount_and_active_state(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.sharpcap is not None))
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'normal')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'normal')
        self.gateway.state['mount']['state']['slewing'] = True
        self.assertTrue(self.pump(lambda: app.mount and app.mount['state']['slewing']))
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        self.gateway.state['mount']['state']['slewing'] = False
        self.gateway.state['mount']['selected'] = False
        self.assertTrue(self.pump(lambda: app.mount and not app.mount['selected']))
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.solve_btn.cget('state')), 'normal')
        self.gateway.state['camera']['connected'] = False
        self.gateway.state['camera']['device_open'] = False
        self.assertTrue(self.pump(lambda: app.camera and
                                  not app.camera['device_open']))
        self.assertEqual(str(app.solve_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.solve_sync_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'disabled')
        # A running annotation window can still be closed with no camera open.
        self.gateway.state['sharpcap'].update({'active': True})
        self.assertTrue(self.pump(lambda: app.sharpcap and
                                  app.sharpcap.get('active') is True))
        self.assertEqual(app.annotate_btn.cget('text'), '关闭深空标注')
        self.assertEqual(str(app.annotate_btn.cget('state')), 'normal')
        self.assertEqual(str(app.solve_btn.cget('state')), 'disabled')

    def test_focuser_status_move_step_and_stop_flow(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.focuser is not None))
        self.assertIn('Sim Focuser', app.focuser_name_label.cget('text'))
        self.assertIn('位置 1000', app.focuser_state_label.cget('text'))
        info = app.focuser_info_label.cget('text')
        self.assertIn('1000', info)
        self.assertIn('21.5 °C', info)
        self.assertIn('0 ~ 30000', info)
        self.assertEqual(app.focuser_target_var.get(), '1000')
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'normal')
        self.assertEqual(str(app.focuser_minus_btn.cget('state')), 'normal')
        self.assertEqual(str(app.focuser_plus_btn.cget('state')), 'normal')
        self.assertEqual(str(app.focuser_stop_btn.cget('state')), 'normal')
        self.assertEqual(app.focuser_note_label.cget('text'), '')

        app.focuser_target_var.set('1200')
        self.assertTrue(app._focuser_target_dirty)
        app.move_focuser_from_entry()
        self.assertTrue(self.pump(lambda: self.gateway.count('focuser.move') == 1))
        self.assertEqual(self.gateway.calls_for('focuser.move')[-1], {'position': 1200})
        self.assertTrue(self.pump(lambda: not app._focuser_busy))
        self.assertIn('调焦器已到达：1200', app.notice_label.cget('text'))
        self.assertEqual(app.focuser_target_var.get(), '1200')
        self.assertFalse(app._focuser_target_dirty)

        app.focuser_step_var.set('50')
        app.step_focuser(1)
        self.assertTrue(self.pump(lambda: self.gateway.count('focuser.move') == 2))
        self.assertEqual(self.gateway.calls_for('focuser.move')[-1], {'position': 1250})
        self.assertTrue(self.pump(lambda: not app._focuser_busy))
        self.assertTrue(self.pump(lambda: (app.focuser or {}).get('position') == 1250))

        self.gateway.state['focuser'].update({
            'is_moving': True, 'move_pending': True, 'target_position': 1300})
        self.assertTrue(self.pump(
            lambda: '移动中 → 1300' in app.focuser_state_label.cget('text')))
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.focuser_minus_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.focuser_plus_btn.cget('state')), 'disabled')
        app.stop_focuser()
        self.assertTrue(self.pump(lambda: self.gateway.count('focuser.stop') == 1))
        self.assertTrue(self.pump(lambda: not app._focuser_stop_busy))
        self.assertIn('调焦已停止', app.notice_label.cget('text'))
        self.assertFalse(app._focuser_stop_unconfirmed)
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)
        self.assertEqual(self.gateway.count('mount.stop'), 0)
        self.assertEqual(self.gateway.count('mount.goto'), 0)

    def test_focuser_guards_refuse_unsafe_or_blocked_moves(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.focuser is not None))

        app.focuser_target_var.set('12.5')
        app.move_focuser_from_entry()
        self.assertIn('目标位置必须是整数步进值', app.notice_label.cget('text'))
        app.focuser_target_var.set('-1')
        app.move_focuser_from_entry()
        self.assertIn('目标位置超出调焦器范围', app.notice_label.cget('text'))
        app.focuser_target_var.set('1000')
        app.focuser_step_var.set('0')
        app.step_focuser(1)
        self.assertIn('调焦步进必须是正整数', app.notice_label.cget('text'))
        self.assertEqual(self.gateway.count('focuser.move'), 0)

        # Capture, solve, annotation or mount motion blocks a focuser move.
        self.gateway.state['mount']['state']['slewing'] = True
        self.assertTrue(self.pump(lambda: app.mount and app.mount['state']['slewing']))
        self.assertTrue(self.pump(
            lambda: str(app.focuser_move_btn.cget('state')) == 'disabled'))
        app.move_focuser_to(1100)
        self.assertIn('当前有其他操作进行中', app.notice_label.cget('text'))
        self.assertEqual(self.gateway.count('focuser.move'), 0)
        self.gateway.state['mount']['state']['slewing'] = False
        self.assertTrue(self.pump(lambda: app.mount and not app.mount['state']['slewing']))

        self.gateway.state['focuser'].update({
            'connected': False, 'can_move': False, 'can_stop': False,
            'move_reason': 'disconnected'})
        self.assertTrue(self.pump(
            lambda: app.focuser and app.focuser.get('connected') is False))
        self.assertIn('未连接', app.focuser_state_label.cget('text'))
        self.assertIn('调焦器未连接', app.focuser_note_label.cget('text'))
        self.assertEqual(str(app.focuser_stop_btn.cget('state')), 'disabled')
        app.move_focuser_to(1100)
        self.assertIn('调焦器未连接', app.notice_label.cget('text'))

        self.gateway.state['focuser'].update({
            'connected': True, 'can_move': False, 'can_stop': True,
            'move_reason': 'relative_only'})
        self.assertTrue(self.pump(
            lambda: app.focuser and app.focuser.get('move_reason') == 'relative_only'))
        self.assertIn('不支持绝对位置移动', app.focuser_note_label.cget('text'))
        self.assertIn('不支持移动', app.focuser_state_label.cget('text'))
        app.move_focuser_to(1100)
        self.assertIn('不支持绝对位置移动', app.notice_label.cget('text'))

        self.gateway.state['focuser'].update({
            'available': False, 'reason': 'no_focuser', 'name': None})
        self.assertTrue(self.pump(
            lambda: app.focuser and app.focuser.get('available') is False))
        self.assertIn('未选择', app.focuser_state_label.cget('text'))
        self.assertIn('未在 SharpCap 中选择调焦器', app.focuser_note_label.cget('text'))
        self.assertEqual(str(app.focuser_target_entry.cget('state')), 'disabled')
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.focuser_stop_btn.cget('state')), 'disabled')
        app.step_focuser(1)
        self.assertIn('未选择电动调焦器', app.notice_label.cget('text'))
        self.assertEqual(self.gateway.count('focuser.move'), 0)

    def test_focuser_slow_warning_and_unconfirmed_stop(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.focuser is not None))
        gate = threading.Event()
        self.gateway.behavior['focuser_move_gate'] = gate
        app.FOCUSER_SLOW_WARNING_MS = 20
        app.move_focuser_to(1400)
        self.assertTrue(self.pump(lambda: self.gateway.count('focuser.move') == 1))
        self.assertTrue(self.pump(lambda: app._focuser_slow_warning, timeout=2.0))
        self.assertIn('调焦移动仍在等待 SharpCap 响应',
                      app.focuser_note_label.cget('text'))
        self.assertIn('调焦命令仍在等待 SharpCap 响应',
                      app.notice_label.cget('text'))
        gate.set()
        self.assertTrue(self.pump(lambda: not app._focuser_busy, timeout=3.0))
        self.assertFalse(app._focuser_slow_warning)
        self.assertIn('调焦器已到达：1400', app.notice_label.cget('text'))

        self.gateway.state['focuser'].update({
            'is_moving': True, 'raw_is_moving': True, 'move_pending': True,
            'target_position': 1500})
        self.assertTrue(self.pump(
            lambda: app.focuser and app.focuser.get('is_moving') is True))
        self.gateway.behavior['focuser_stop_unconfirmed'] = True
        app.stop_focuser()
        self.assertTrue(self.pump(
            lambda: not app._focuser_stop_busy and
            self.gateway.count('focuser.stop') == 1))
        self.assertTrue(app._focuser_stop_unconfirmed)
        self.assertIn('停止调焦未确认', app.notice_label.cget('text'))
        self.assertIn('停止调焦未确认', app.focuser_note_label.cget('text'))
        self.assertNotIn('调焦已停止', app.notice_label.cget('text'))

        self.gateway.behavior['focuser_stop_unconfirmed'] = False
        app.stop_focuser()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('focuser.stop') == 2 and
            not app._focuser_stop_busy))
        self.assertFalse(app._focuser_stop_unconfirmed)
        self.assertIn('调焦已停止：1400', app.notice_label.cget('text'))

        self.gateway.state['focuser'].update({'is_moving': True, 'move_pending': True})
        self.assertTrue(self.pump(
            lambda: app.focuser and app.focuser.get('is_moving') is True))
        self.gateway.behavior['focuser_stop_error'] = (
            'focuser_stop_failed', 'driver stop exploded')
        app.stop_focuser()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('focuser.stop') == 3 and
            not app._focuser_stop_busy))
        self.assertTrue(app._focuser_stop_unconfirmed)
        self.assertIn('设备报告停止失败', app.notice_label.cget('text'))

    def test_focuser_status_error_and_missing_stop_are_reported(self):
        self.gateway.behavior['focuser_status_error'] = (
            'focuser_unavailable', 'read exploded')
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app._focuser_error))
        self.assertIsNone(app.focuser)
        self.assertIn('读取调焦状态失败', app.focuser_note_label.cget('text'))
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.focuser_stop_btn.cget('state')), 'disabled')

        self.gateway.behavior.pop('focuser_status_error', None)
        self.gateway.state['focuser'].update({'can_stop': False})
        self.assertTrue(self.pump(
            lambda: app.focuser is not None and app.focuser.get('can_stop') is False))
        self.assertEqual(str(app.focuser_stop_btn.cget('state')), 'disabled')
        self.assertIn('当前驱动未提供停止接口', app.focuser_note_label.cget('text'))
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'normal')

    def test_camera_format_controls_apply_binning_colour_and_output(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertEqual(app.binning_label.cget('text'), 'Binning: 1')
        self.assertEqual(app.colour_label.cget('text'), '位深 / 色彩空间: RAW16')
        self.assertEqual(app.output_label.cget('text'), '保存格式: AVI')
        self.assertIn('RAW16 · AVI', app.format_summary_label.cget('text'))
        for widget in (app.binning_menu, app.binning_apply_btn, app.colour_menu,
                       app.colour_apply_btn, app.output_menu, app.output_apply_btn):
            self.assertEqual(str(widget.cget('state')), 'normal')

        self.gateway.behavior['binning_capture_area'] = '1936 x 1096'
        app._on_format_menu_choice(app.binning_var, '3')
        self.assertEqual(str(app.binning_apply_btn.cget('state')), 'normal')
        app._apply_binning()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.set') == 1 and
            not app._busy['format'] and
            app.binning_label.cget('text') == 'Binning: 3'))
        self.assertEqual(self.gateway.calls_for('camera.set')[-1],
                         {'name': 'Binning', 'value': 3})
        self.assertIn('Binning 已改变；SharpCap 采集区域 1936 x 1096',
                      app.notice_label.cget('text'))
        self.assertEqual(app.binning_label.cget('text'), 'Binning: 3')

        app._on_format_menu_choice(app.colour_space_var, 'RAW8')
        app._apply_colour_space()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.format.set') == 1 and
            not app._busy['format'] and
            'RAW8' in app.format_summary_label.cget('text')))
        self.assertEqual(self.gateway.calls_for('camera.format.set')[-1],
                         {'value': 'RAW8'})
        self.assertIn('位深已设置：RAW8', app.notice_label.cget('text'))
        self.assertIn('RAW8 · AVI', app.format_summary_label.cget('text'))

        ser_label = format_option_label('SER file (*.ser)')
        app._on_format_menu_choice(app.output_format_var, ser_label)
        app._apply_output_format()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.output_format.set') == 1 and
            not app._busy['format'] and
            'SER' in app.format_summary_label.cget('text')))
        self.assertEqual(self.gateway.calls_for('camera.output_format.set')[-1],
                         {'value': 'SER file (*.ser)'})
        self.assertIn('保存格式已设置：SER', app.notice_label.cget('text'))
        self.assertEqual(app.output_label.cget('text'), '保存格式: SER')
        self.assertIn('RAW8 · SER', app.format_summary_label.cget('text'))

        self.gateway.behavior['camera_set_error'] = (
            'out_of_range', 'simulated refusal')
        app._on_format_menu_choice(app.binning_var, '2')
        app._apply_binning()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.set') == 2 and
            not app._busy['format']))
        self.assertIn('Binning 设置失败：simulated refusal', app.notice_label.cget('text'))
        self.assertEqual(str(app.binning_apply_btn.cget('state')), 'normal')
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

    def test_format_controls_follow_camera_state_and_unsupported_output(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.gateway.state['camera']['device_open'] = False
        self.assertTrue(self.pump(
            lambda: app.camera and app.camera.get('device_open') is False))
        for widget in (app.binning_menu, app.binning_apply_btn, app.colour_menu,
                       app.colour_apply_btn, app.output_menu, app.output_apply_btn):
            self.assertEqual(str(widget.cget('state')), 'disabled')
        for button in list(app._exposure_preset_buttons.values()) + list(
                app._gain_preset_buttons.values()):
            self.assertEqual(str(button.cget('state')), 'disabled')
        app._apply_binning()
        app._apply_colour_space()
        app._apply_output_format()
        self.assertEqual(self.gateway.count('camera.set'), 0)
        self.assertEqual(self.gateway.count('camera.format.set'), 0)
        self.assertEqual(self.gateway.count('camera.output_format.set'), 0)

        self.gateway.state['camera']['device_open'] = True
        self.gateway.state['camera']['controls']['ColourSpace']['read_only'] = True
        self.gateway.state['camera']['controls']['OutputFormat'].update({
            'value': 'RAW custom', 'available_values': ['RAW custom']})
        self.assertTrue(self.pump(
            lambda: app.camera and app.camera.get('device_open') is True))
        self.assertEqual(str(app.colour_menu.cget('state')), 'disabled')
        self.assertEqual(str(app.output_apply_btn.cget('state')), 'disabled')
        self.assertIn('格式不受支持', app.capture_format_note_label.cget('text'))
        self.assertIn('请选择 PNG 或 FITS 输出格式后再进行原始拍摄',
                      app.still_reason_label.cget('text'))
        self.assertEqual(app.still_reason_label.winfo_manager(), 'pack')
        self.assertIn('视频录制需要 AVI 或 SER 输出格式',
                      app.record_reason_label.cget('text'))
        self.assertEqual(str(app.still_capture_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')

        self.gateway.state['camera']['controls']['OutputFormat'].update({
            'value': 'PNG file (*.png)',
            'available_values': ['PNG file (*.png)', 'AVI file (*.avi)']})
        self.gateway.state['camera']['controls']['ColourSpace']['read_only'] = False
        self.assertTrue(self.pump(
            lambda: '格式不受支持' not in
            app.capture_format_note_label.cget('text')))
        app._busy['format'] = True
        app._render()
        self.assertEqual(str(app.output_apply_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.still_capture_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.raw_btn.cget('state')), 'disabled')
        app._busy['format'] = False
        app._render()

    def test_recording_auto_switches_video_format_reports_status_and_stops(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.gateway.behavior['require_video_format'] = True
        app.start_recording()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.recording.start') == 1))
        self.assertEqual(self.gateway.calls_for('camera.recording.start')[-1],
                         {'duration_seconds': 60})
        self.assertEqual(self.gateway.count('camera.output_format.set'), 0)
        self.assertTrue(self.pump(lambda: not app._busy['recording']))
        self.assertIn('录制已开始', app.notice_label.cget('text'))
        self.assertIn('录制中 · 剩余 60s · 帧数 0', app.record_info_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'normal')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.record_duration_entry.cget('state')), 'disabled')

        app.stop_recording()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.recording.stop') == 1 and
            not app._busy['recording']))
        self.assertIn('录制已停止', app.notice_label.cget('text'))
        self.assertIn('录制已停止 · 文件：/tmp/capture.ser',
                      app.record_info_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'disabled')

        self.gateway.state['capture'] = copy.deepcopy(default_state()['capture'])
        self.gateway.state['camera']['controls']['OutputFormat']['value'] = 'PNG file (*.png)'
        self.assertTrue(self.pump(
            lambda: not app._capture_job_active() and app.camera and
            app.camera['controls']['OutputFormat']['value'] == 'PNG file (*.png)'))
        before = len(self.gateway.calls)
        app.start_recording()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.recording.start') == 2))
        self.assertTrue(self.pump(lambda: not app._busy['recording']))
        recent = [name for name, _ in self.gateway.calls[before:]]
        self.assertLess(recent.index('camera.output_format.set'),
                        recent.index('camera.recording.start'))
        self.assertEqual(self.gateway.calls_for('camera.output_format.set')[-1],
                         {'value': 'SER file (*.ser)'})
        self.assertEqual(self.gateway.state['camera']['controls']['OutputFormat']['value'],
                         'SER file (*.ser)')
        self.assertEqual(self.gateway.count('mount.tracking.set'), 0)

    def test_recording_duration_and_capture_card_guard_reasons(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.record_duration_var.set('0')
        self.assertTrue(self.pump(
            lambda: str(app.record_start_btn.cget('state')) == 'disabled'))
        self.assertIn('请输入 1 到 3600 秒的录制时长',
                      app.record_reason_label.cget('text'))
        app.start_recording()
        self.assertEqual(self.gateway.count('camera.recording.start'), 0)
        self.assertIn('请输入 1 到 3600 秒的录制时长', app.notice_label.cget('text'))
        app.record_duration_var.set('3601')
        app._render_capture_controls()
        self.assertIn('请输入 1 到 3600 秒的录制时长',
                      app.record_reason_label.cget('text'))
        app.record_duration_var.set('90')
        app._render_capture_controls()
        self.assertEqual(app.record_reason_label.winfo_manager(), '')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'normal')

        self.gateway.state['mount']['state']['slewing'] = True
        self.assertTrue(self.pump(lambda: app.mount and app.mount['state']['slewing']))
        self.assertTrue(self.pump(
            lambda: str(app.record_start_btn.cget('state')) == 'disabled'))
        self.assertEqual(str(app.still_capture_btn.cget('state')), 'disabled')
        self.assertIn('底座正在移动；请先停止', app.record_reason_label.cget('text'))
        self.assertIn('底座正在移动；请先停止', app.still_reason_label.cget('text'))
        self.assertEqual(str(app.focuser_move_btn.cget('state')), 'disabled')
        app.start_raw_capture()
        self.assertIn('底座移动中', app.notice_label.cget('text'))
        self.assertEqual(self.gateway.count('camera.capture.still'), 0)
        self.gateway.state['mount']['state']['slewing'] = False
        self.assertTrue(self.pump(lambda: app.mount and not app.mount['state']['slewing']))

        app.start_recording()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.recording.start') == 1))
        self.assertTrue(self.pump(lambda: not app._busy['recording']))
        self.assertEqual(str(app.still_capture_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.record_duration_entry.cget('state')), 'disabled')
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'normal')
        app.start_raw_capture()
        self.assertEqual(self.gateway.count('camera.capture.still'), 0)

    def test_raw_cancel_recording_unconfirmed_stop_and_external_recording(self):
        self.gateway.behavior['still_result'] = {
            'capture_id': 'cap-1', 'state': 'capturing', 'path': '/tmp/raw.fits',
            'format': 'FITS', 'file_size': None, 'error': None}
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        app.start_raw_capture()
        self.assertTrue(self.pump(lambda: self.gateway.count('camera.capture.still') == 1))
        self.assertTrue(self.pump(
            lambda: not app._busy['raw'] and
            app._capture_parts()['still'].get('state') == 'capturing'))
        self.assertEqual(str(app.still_cancel_btn.cget('state')), 'normal')
        self.assertIn('正在采集原始帧', app.still_info_label.cget('text'))
        app.cancel_raw_still()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.capture.cancel') == 1 and
            not app._busy['raw']))
        self.assertEqual(self.gateway.calls_for('camera.capture.cancel')[-1],
                         {'capture_id': 'cap-1'})
        self.assertIn('正在取消原始拍摄', app.notice_label.cget('text'))
        self.assertTrue(self.pump(
            lambda: app._capture_parts()['still'].get('state') == 'cancelling'))
        self.assertEqual(str(app.still_cancel_btn.cget('state')), 'disabled')

        self.gateway.state['capture'] = {
            'still': {'state': 'idle'},
            'recording': {'state': 'idle', 'active': False, 'external': True,
                          'capturing': True, 'frame_count': 12,
                          'stop_confirmed': None},
            'native': {'capturing': True},
        }
        self.gateway.state['camera']['capturing'] = True
        self.assertTrue(self.pump(
            lambda: app._capture_parts()['native_capturing'] and
            app._capture_parts()['recording'].get('external') is True))
        self.assertIn('SharpCap 正在采集（由 SharpCap 启动）',
                      app.record_info_label.cget('text'))
        self.assertIn('帧数 12', app.record_info_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'normal')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')
        app.stop_recording()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.recording.stop') == 1 and
            not app._busy['recording']))
        self.assertIn('已停止 SharpCap 录制', app.record_info_label.cget('text'))
        self.assertTrue(app._capture_parts()['native_capturing'] is False)

        self.gateway.state['camera']['capturing'] = False
        self.gateway.state['capture'] = copy.deepcopy(default_state()['capture'])
        unconfirmed = {
            'still': {'state': 'idle'},
            'recording': {'capture_id': 'rec-u', 'state': 'start_unconfirmed',
                          'active': True, 'external': False, 'confirmed': False,
                          'capturing': False, 'format': 'AVI',
                          'duration_seconds': 30, 'remaining_seconds': 30,
                          'overdue': False, 'frame_count': 0,
                          'stop_confirmed': None},
            'native': {'capturing': False},
        }
        self.gateway.behavior['recording_start_result'] = unconfirmed
        self.assertTrue(self.pump(lambda: not app._capture_job_active()))
        app.record_duration_var.set('30')
        app._render_capture_controls()
        app.start_recording()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.recording.start') == 1 and
            not app._busy['recording']))
        self.assertIn('录制请求已发送，等待 SharpCap 确认', app.notice_label.cget('text'))
        self.assertIn('录制启动未确认', app.record_info_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'normal')
        self.assertEqual(str(app.record_start_btn.cget('state')), 'disabled')

        stopping = copy.deepcopy(unconfirmed)
        stopping['recording'].update({
            'state': 'stopping', 'active': True, 'stop_requested': True,
            'stop_confirmed': False})
        self.gateway.behavior['recording_stop_result'] = stopping
        app.stop_recording()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.recording.stop') == 2 and
            not app._busy['recording']))
        self.assertIn('停止请求已发送，等待 SharpCap 确认', app.notice_label.cget('text'))
        self.assertTrue(self.pump(
            lambda: '停止请求已发送，等待 SharpCap 确认' in
            app.record_info_label.cget('text')))
        self.assertNotIn('录制已停止', app.notice_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'normal')

        self.gateway.behavior.pop('recording_stop_result', None)
        app.stop_recording()
        self.assertTrue(self.pump(
            lambda: self.gateway.count('camera.recording.stop') == 3 and
            not app._busy['recording']))
        self.assertIn('录制已停止', app.notice_label.cget('text'))
        self.assertEqual(str(app.record_stop_btn.cget('state')), 'disabled')

    def test_new_cards_compact_reflow_and_theme_preserve_inputs(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.focuser is not None))
        app._apply_responsive_layout(app.px(340))
        self.assertTrue(app._compact)
        expected_wrap = max(
            app.px(120), app.px(340) - app.px(26) - 2 * app.px(10) - 2 * app.px(12))
        self.assertEqual(int(str(app.format_summary_label.cget('wraplength'))), expected_wrap)
        self.assertEqual(int(str(app.focuser_note_label.cget('wraplength'))), expected_wrap)
        self.assertEqual(int(str(app.record_info_label.cget('wraplength'))), expected_wrap)
        self.assertEqual(int(app.binning_menu.cget('width')), 14)
        self.assertEqual(app.format_rows[0][1].pack_info()['side'], 'top')
        self.assertEqual(app.focuser_stop_btn.pack_info()['side'], 'top')
        self.assertEqual(app.focuser_stop_btn.pack_info()['fill'], 'x')
        self.assertEqual(app.record_start_btn.pack_info()['side'], 'left')
        self.assertEqual(str(app.record_start_btn.pack_info().get('fill')), 'x')
        self.assertEqual(app.still_capture_btn.pack_info()['side'], 'left')

        app.focuser_step_var.set('75')
        app.record_duration_var.set('90')
        app.focuser_target_var.set('1234')
        self.assertTrue(app._focuser_target_dirty)
        app.set_theme('deep-red')
        self.assertTrue(app._compact)
        self.assertEqual(app.focuser_step_var.get(), '75')
        self.assertEqual(app.record_duration_var.get(), '90')
        self.assertEqual(app.focuser_target_var.get(), '1234')
        self.assertIn('Sim Focuser', app.focuser_name_label.cget('text'))
        self.assertIn('位置 1000', app.focuser_state_label.cget('text'))

        app._apply_responsive_layout(app.px(1000))
        self.assertFalse(app._compact)
        self.assertEqual(app.format_rows[0][1].pack_info()['side'], 'left')
        self.assertEqual(app.focuser_stop_btn.pack_info()['side'], 'left')
        self.assertEqual(int(app.binning_menu.cget('width')), 0)
        self.assertEqual(int(str(app.format_summary_label.cget('wraplength'))), 0)

    def test_english_and_traditional_chinese_new_labels(self):
        for language, state_text, still_text, idle_text in (
                ('en', 'Position 1000', 'Capture still', 'Idle'),
                ('zh-TW', '位置 1000', '拍攝單幀', '空閒')):
            app = self.make_app(language=language)
            self.assertTrue(self.pump(
                lambda app=app: app.connected and app.focuser is not None))
            self.assertIn(state_text, app.focuser_state_label.cget('text'))
            self.assertEqual(app.still_capture_btn.cget('text'), still_text)
            self.assertEqual(app.record_state_label.cget('text'), idle_text)
            self.assertEqual(app.still_state_label.cget('text'), idle_text)
            app.on_close(destroy_root=False)
            for child in list(self.root.winfo_children()):
                try:
                    child.destroy()
                except Exception:
                    pass

    def test_unauthorized_gateway_disables_ui_without_echoing_token(self):
        bad = 'wrong-secret-token-0123456789'
        app = self.make_app(token=bad)
        self.assertTrue(self.pump(lambda: '认证失败' in app.notice_label.cget('text')))
        self.assertFalse(app.connected)
        self.assertEqual(str(app.save_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.raw_btn.cget('state')), 'disabled')
        self.assertNotIn(bad, app.notice_label.cget('text'))
        for widget in [app.notice_label, app.conn_pill, app.camera_pill, app.mount_pill]:
            self.assertNotIn(bad, str(widget.cget('text')))

    def test_close_is_idle_silent_and_stops_mount_when_slewing(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None))
        app.on_close(destroy_root=False)
        self.assertEqual(self.gateway.count('mount.stop'), 0)
        self.assertEqual([name for name, _ in self.gateway.calls
                          if name.startswith('mount.jog.')], [])
        for child in list(self.root.winfo_children()):
            child.destroy()
        self.gateway.calls.clear()
        app = self.make_app()
        self.gateway.state['mount']['state']['slewing'] = True
        self.assertTrue(self.pump(lambda: app.connected and app.mount is not None and
                                  app.mount['state']['slewing'] is True))
        app.on_close(destroy_root=False)
        self.assertGreaterEqual(self.gateway.count('mount.stop'), 1)
        self.assertEqual([name for name, _ in self.gateway.calls
                          if name.startswith('mount.jog.')], [])

    def test_theme_switch_rebuilds_ui_and_preserves_state(self):
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertTrue(self.pump(lambda: app.mount is not None))
        app.search_var.set('M42')
        app.catalog_search()
        self.assertTrue(self.pump(lambda: app.catalog_visible))
        app.set_theme('deep-red')
        self.assertEqual(app.theme_name, 'deep-red')
        self.assertEqual(app.colors['bg'], THEMES['deep-red']['bg'])
        self.assertTrue(app.connected)
        self.assertIn('100 ms', app.exposure_value.cget('text'))
        self.assertIn('Sim Mount', app.mount_name_label.cget('text'))
        self.assertEqual(app.catalog_list.size(), 1)
        app.set_theme('light')
        self.assertEqual(app.colors['bg'], THEMES['light']['bg'])
        app.set_theme('red')
        self.assertEqual(app.theme_name, 'red')
        self.assertFalse(app._apply_dark_titlebar() if os.name != 'nt' else False)

    def test_configurable_camera_without_controls_shows_unavailable(self):
        self.gateway.state['camera'] = {
            'camera': None, 'connected': False, 'device_open': False, 'controls': {}}
        app = self.make_app()
        self.assertTrue(self.pump(lambda: app.connected and app.camera is not None))
        self.assertEqual(app.camera_pill.cget('text'), '相机 ×')
        self.assertNotIn('Test Camera', app.camera_pill.cget('text'))
        self.assertIn('未连接', app.camera_state_label.cget('text'))
        self.assertIn('不可用', app.exposure_value.cget('text'))
        self.assertEqual(str(app.save_btn.cget('state')), 'disabled')
        self.assertEqual(str(app.raw_btn.cget('state')), 'disabled')
        app.save_view()
        self.assertEqual(self.gateway.count('camera.save_viewed'), 0)

    def test_english_and_traditional_chinese_labels(self):
        for language, open_text, closed_text, cam_pill, mount_pill, cam_cross in (
                ('en', 'Open', 'Disconnected', 'Camera ✓', 'Mount ✓', 'Camera ×'),
                ('zh-TW', '已開啟', '未連線', '相機 ✓', '底座 ✓', '相機 ×')):
            self.gateway.state['camera']['connected'] = True
            self.gateway.state['camera']['device_open'] = True
            app = self.make_app(language=language)
            self.assertTrue(self.pump(lambda app=app: app.connected and app.camera is not None))
            self.assertEqual(app.camera_state_label.cget('text'), open_text)
            self.assertEqual(app.camera_pill.cget('text'), cam_pill)
            self.assertEqual(app.mount_pill.cget('text'), mount_pill)
            self.assertNotIn('Test Camera', app.camera_pill.cget('text'))
            self.assertNotIn('Sim Mount', app.mount_pill.cget('text'))
            self.gateway.state['camera']['connected'] = False
            self.assertTrue(self.pump(
                lambda app=app: app.camera_state_label.cget('text') == closed_text))
            self.assertEqual(app.camera_pill.cget('text'), cam_cross)
            app.on_close(destroy_root=False)
            for child in list(self.root.winfo_children()):
                child.destroy()


class LauncherNativeEntryTests(unittest.TestCase):
    def test_backend_command_is_local_loopback_and_never_contains_token(self):
        from scripts import windows_launcher as launcher
        temp = __import__('tempfile').TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'scripts').mkdir()
        (root / 'scripts' / 'native_console.py').write_text('# stub\n', encoding='utf-8')
        calls = []

        class Spawned(object):
            pid = 7654

        def spawn(command, **kwargs):
            calls.append((list(command), dict(kwargs)))
            return Spawned()

        backend = launcher.LauncherBackend(
            root=root, host='127.0.0.1', port=18080, token=TOKEN,
            expected_build='test-build', language='en', spawn_factory=spawn,
            tcp_probe=lambda *a: False, bridge_probe_fn=lambda *a: False)
        command = backend.native_console_command()
        self.assertIn(str(root / 'scripts' / 'native_console.py'), command)
        self.assertIn('--port', command)
        self.assertIn('18080', command)
        self.assertNotIn(TOKEN, ' '.join(command))
        result = backend.open_native_console()
        self.assertTrue(result['ok'])
        self.assertEqual(result['pid'], 7654)
        self.assertEqual(len(calls), 1)
        invoked, kwargs = calls[0]
        self.assertEqual(invoked, command)
        self.assertEqual(kwargs.get('cwd'), str(root))
        self.assertNotIn(TOKEN, ' '.join(invoked))
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_backend_reports_missing_script_and_spawn_failure(self):
        from scripts import windows_launcher as launcher
        temp = __import__('tempfile').TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        backend = launcher.LauncherBackend(
            root=root, token=TOKEN, expected_build='test-build', language='en',
            tcp_probe=lambda *a: False, bridge_probe_fn=lambda *a: False)
        missing = backend.open_native_console()
        self.assertFalse(missing['ok'])
        self.assertEqual(missing['action'], 'native_missing')
        (root / 'scripts').mkdir()
        (root / 'scripts' / 'native_console.py').write_text('# stub\n', encoding='utf-8')

        def bad_spawn(*args, **kwargs):
            raise OSError('spawn failed')

        backend.spawn_factory = bad_spawn
        failed = backend.open_native_console()
        self.assertFalse(failed['ok'])
        self.assertEqual(failed['action'], 'native_spawn_failed')
        self.assertIn('OSError', failed['message'])
        self.assertNotIn(TOKEN, json.dumps(failed))


if __name__ == '__main__':
    unittest.main()
