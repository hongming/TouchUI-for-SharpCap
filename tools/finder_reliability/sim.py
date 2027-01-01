"""Deterministic Level 1 simulated Finder world for reliability tests.

Everything in this module is synthetic and in-process.  It never opens a
serial port, never binds a TCP port, never launches SharpCap/Gateway and
never reads a real token file or environment variable.  The synthetic
token below is deliberately not a credential.
"""
from __future__ import annotations

import copy
import json
import math
import random
import threading
import time
from collections import defaultdict

from bridge import annotation, sky_overlay
from bridge.control_preview import validate_live_params
from bridge.core import BridgeError
from bridge.frame_identity import classify_source
from bridge.solve_assist import (SolveAssistController, STATE_COMPLETED,
                                 STATE_FAILED, STATE_RESTORE_UNCONFIRMED,
                                 STATE_CANCELLED)
from bridge.solve_validity import (SolveValidityTracker, binding_from_frame,
                                   solution_geometry_key)
from bridge.target_lock import build_target_resolve_response, parse_resolve_params

from tools.finder_reliability.metrics import ResourceSampler

SYNTHETIC_TOKEN = 'sim-reliability-token-not-a-real-credential-0123456789'
SYNTHETIC_DEVICE_ID = 'sim-esp32-p4-0001'
FORBIDDEN_MOTION_COMMANDS = frozenset((
    'mount.goto', 'mount.sync', 'mount.jog', 'mount.jog.start', 'mount.move',
    'mount.tracking.set', 'mount.unpark', 'mount.stop', 'focuser.move',
))

WCS = {
    'CD1_1': -5.9823665651492774e-05, 'CD1_2': 0.0011843660613521934,
    'CD2_1': -0.0012083053588867188, 'CD2_2': -5.9747697378043085e-05,
    'CRPIX1': 640.0, 'CRPIX2': 480.0,
    'CRVAL1': 83.83635443316305, 'CRVAL2': -5.3098125477893285,
    'NAXIS1': 1280, 'NAXIS2': 960,
}


class SystemClock(object):
    def now(self):
        return time.monotonic()

    def wall(self):
        return time.time()

    def sleep(self, seconds):
        time.sleep(max(0.0, float(seconds)))


class ManualClock(object):
    """Simulated monotonic clock used by deterministic fault scenarios."""

    def __init__(self, start=100.0, wall_start=1790000000.0):
        self.value = float(start)
        self.wall_start = float(wall_start)

    def now(self):
        return self.value

    def wall(self):
        return self.wall_start + (self.value - 100.0)

    def sleep(self, seconds):
        self.value += max(0.0, float(seconds))

    def advance(self, seconds):
        self.value += float(seconds)
        return self.value


class SimulatedUsb(object):
    """Serial/USB transport + pairing/revocation state machine."""

    def __init__(self, device_id=SYNTHETIC_DEVICE_ID):
        self.device_id = device_id
        self.paired = {device_id}
        self.revoked = set()
        self.state = 'disconnected'
        self.port = 'SIM-COM4'
        self.epoch = 0
        self.seq = 0
        self.auto_approved = 0
        self.counters = defaultdict(int)
        self.open_failures = 0

    def connect(self, device_id=None, open_fail=False, port_change=False):
        target = device_id or self.device_id
        if target in self.revoked:
            self.state = 'revoked'
            self.counters['revoked_connect_attempts'] += 1
            return {'ok': False, 'error': 'revoked', 'auto_approved': False}
        if target not in self.paired:
            # Unknown/new device IDs are never auto-approved by the host.
            self.state = 'unpaired'
            self.counters['unpaired_connect_attempts'] += 1
            return {'ok': False, 'error': 'unpaired', 'auto_approved': False}
        if open_fail:
            self.open_failures += 1
            self.counters['reopen_failures'] += 1
            self.state = 'reopen_failed'
            return {'ok': False, 'error': 'serial_open_failed'}
        self.state = 'connected'
        self.epoch += 1
        self.seq = 0
        self.counters['connect_success'] += 1
        if port_change:
            suffix = int(self.port.rsplit('COM', 1)[-1]) + 1
            self.port = 'SIM-COM%d' % suffix
            self.counters['port_changes'] += 1
        return {'ok': True, 'state': self.state, 'port': self.port,
                'epoch': self.epoch, 'device_id': target}

    def disconnect(self):
        if self.state == 'connected':
            self.counters['disconnects'] += 1
        self.state = 'disconnected'
        return {'ok': True, 'state': self.state}

    def restart_device(self):
        self.counters['device_restarts'] += 1
        self.state = 'restarting'
        return self.connect()

    def revoke(self, device_id=None):
        target = device_id or self.device_id
        self.paired.discard(target)
        self.revoked.add(target)
        self.state = 'revoked'
        self.counters['revocations'] += 1
        return {'ok': True, 'state': self.state, 'device_id': target}

    def try_reconnect_revoked(self):
        target = self.device_id
        result = self.connect(target)
        self.counters['revoked_reconnect_rejected'] += 1
        return result

    def request(self, command, params=None, session_epoch=None, timeout=False,
                incomplete=False, unauthorized=False, simulated_latency_ms=None):
        """Run one synthetic transport request; never touches a real port."""
        self.counters['transport_requests'] += 1
        if self.state != 'connected':
            self.counters['transport_unavailable'] += 1
            return {'ok': False, 'error': {'code': 'transport_unavailable'},
                    'expected_fault': True}
        if session_epoch is not None and int(session_epoch) != self.epoch:
            self.counters['stale_late_responses'] += 1
            return {'ok': False, 'error': {'code': 'stale_session'},
                    'expected_fault': True, 'stale': True}
        self.seq += 1
        if unauthorized:
            self.counters['auth_failures'] += 1
            return {'ok': False, 'error': {'code': 'unauthorized'},
                    'expected_fault': True, 'seq': self.seq,
                    'epoch': self.epoch}
        if timeout:
            self.counters['timeouts'] += 1
            return {'ok': False, 'error': {'code': 'timeout'},
                    'expected_fault': True, 'seq': self.seq,
                    'epoch': self.epoch}
        if incomplete:
            self.counters['incomplete_responses'] += 1
            return {'ok': False, 'error': {'code': 'incomplete_response'},
                    'expected_fault': True, 'seq': self.seq,
                    'epoch': self.epoch}
        return {'ok': True, 'command': command, 'params': dict(params or {}),
                'seq': self.seq, 'epoch': self.epoch,
                'simulated_latency_ms': simulated_latency_ms}

    def begin_delayed_request(self, command):
        return {'command': command, 'epoch': self.epoch,
                'seq': self.seq + 1, 'state': self.state}

    def deliver_late(self, handle):
        self.counters['late_deliveries'] += 1
        if handle.get('epoch') != self.epoch or self.state != 'connected':
            self.counters['stale_late_responses'] += 1
            return {'ok': False, 'error': {'code': 'stale_session'},
                    'stale': True, 'expected_fault': True}
        self.seq += 1
        return {'ok': True, 'command': handle.get('command'), 'seq': self.seq,
                'epoch': self.epoch}


class SimulatedCamera(object):
    def __init__(self, device_id='sim-cam-0001', name='Sim Test Camera 1'):
        self.device_id = device_id
        self.name = name
        self.generation = 0
        self.connected = True
        self.controls_unavailable = False
        self.exposure_delayed = False
        self.frame_index = 0
        self.geometry = {
            'width': 1280, 'height': 960, 'bit_depth': 8,
            'colour_space': 'RGB24', 'binning': None,
            'crop': [0, 0, 1280, 960],
        }
        self.controls = {
            'Exposure': {'available': True, 'connected': True,
                         'read_only': False, 'automatic': False,
                         'manual_available': True, 'value': 200.0,
                         'min': 0.1, 'max': 10000.0, 'resolution': 0.1,
                         'unit': 'ms'},
            'Gain': {'available': True, 'connected': True,
                     'read_only': False, 'automatic': False,
                     'manual_available': True, 'value': 100.0,
                     'min': 0.0, 'max': 600.0, 'resolution': 0.1,
                     'unit': None},
        }
        self.writes = []
        self.external_exposure_changes = 0
        self.counters = defaultdict(int)

    def identity_key(self):
        return (self.device_id, self.name, self.generation)

    def camera_get(self):
        self.counters['camera_get'] += 1
        if self.controls_unavailable:
            controls = {'Exposure': {'available': False},
                        'Gain': {'available': False}}
        else:
            controls = copy.deepcopy(self.controls)
        if self.exposure_delayed:
            controls['Exposure']['value'] = None
            controls['Exposure']['pending'] = True
        return {
            'connected': bool(self.connected),
            'camera': self.name if self.connected else None,
            'device_open': bool(self.connected),
            'video_device_id': self.device_id if self.connected else None,
            'generation': self.generation,
            'controls': controls,
        }

    def set_exposure(self, value, actor='internal'):
        self.counters['exposure_writes'] += 1
        self.writes.append({'control': 'Exposure', 'value': float(value),
                            'actor': actor})
        if actor != 'internal':
            self.counters['unauthorized_writes'] += 1
        if not self.connected:
            return {'ok': False, 'error': 'camera_disconnected'}
        if self.controls_unavailable:
            return {'ok': False, 'error': 'control_unavailable'}
        control = self.controls['Exposure']
        if control['read_only'] or not control['manual_available']:
            return {'ok': False, 'error': 'read_only'}
        value = float(value)
        if not control['min'] <= value <= control['max']:
            return {'ok': False, 'error': 'out_of_range'}
        control['value'] = value
        return {'ok': True, 'value': value}

    def set_external_exposure(self, value):
        self.external_exposure_changes += 1
        self.controls['Exposure']['value'] = float(value)
        return value

    def set_gain(self, value, actor='internal'):
        if actor != 'internal':
            self.counters['unauthorized_writes'] += 1
        if not self.connected:
            return {'ok': False, 'error': 'camera_disconnected'}
        self.controls['Gain']['value'] = float(value)
        self.writes.append({'control': 'Gain', 'value': float(value),
                            'actor': actor})
        return {'ok': True, 'value': float(value)}

    def disconnect(self):
        self.connected = False
        self.counters['disconnects'] += 1

    def reconnect(self):
        self.connected = True
        self.generation += 1
        self.counters['reconnects'] += 1

    def replace(self, device_id='sim-cam-0002', name='Sim Test Camera 2'):
        old = (self.device_id, self.name, self.generation)
        self.device_id = device_id
        self.name = name
        self.generation += 1
        self.connected = True
        self.counters['replacements'] += 1
        return old, self.identity_key()

    def _timestamp(self, index):
        seconds = index % 86400
        return '2026-12-25T%02d:%02d:%02d.000000Z' % (
            seconds // 3600, (seconds % 3600) // 60, seconds % 60)

    def frame_metadata(self):
        geometry = self.geometry
        frame = {
            'camera': self.name,
            'frame_index': self.frame_index,
            'frame_end_utc': self._timestamp(self.frame_index),
            'width': int(geometry['width']),
            'height': int(geometry['height']),
            'bit_depth': int(geometry['bit_depth']),
            'colour_space': geometry['colour_space'],
            'binning': geometry['binning'],
            'crop': list(geometry['crop']),
            'exposure_ms': float(self.controls['Exposure']['value'] or 0.0),
            'frame_id': 'sim-frame-%d-%d' % (self.frame_index, self.generation),
        }
        return frame

    def next_frame(self):
        self.frame_index += 1
        self.counters['frames'] += 1
        return self.frame_metadata()

    def change_geometry(self, width=None, height=None, binning=None, crop=None):
        if width is not None:
            self.geometry['width'] = int(width)
        if height is not None:
            self.geometry['height'] = int(height)
        if binning is not None:
            self.geometry['binning'] = binning
        if crop is not None:
            self.geometry['crop'] = list(crop)
        else:
            self.geometry['crop'] = [0, 0, self.geometry['width'],
                                     self.geometry['height']]
        self.counters['geometry_changes'] += 1
        return self.frame_metadata()


class SimulatedPreview(object):
    """Bounded read-only preview session simulation with fault knobs."""

    def __init__(self, camera, ttl_s=30.0, clock=None):
        self.camera = camera
        self.ttl_s = float(ttl_s)
        self.clock = clock
        self.state = 'idle'
        self.session_id = None
        self.started_at = None
        self.renewed_at = None
        self.session_counter = 0
        self.frames_served = 0
        self.renewals = 0
        self.starts = 0
        self.stops = 0
        self.expiries = 0
        self.invalidations = 0
        self.session_restarts = 0
        self.decode_errors = 0
        self.duplicates = 0
        self.frozen_events = 0
        self.geometry_changes = 0
        self.start_failures = 0
        self.injected_recovery_failures = 0
        self.last_frame = None
        self.last_frame_time = None
        self.last_renewed_ts = None
        self.counters = defaultdict(int)

    def start(self, now, params=None, fail=False):
        try:
            clean = validate_live_params(params or {})
        except BridgeError as error:
            return {'ok': False, 'error': {'code': error.code}}
        if fail:
            self.start_failures += 1
            self.counters['start_failures'] += 1
            self.state = 'error'
            self.session_id = None
            return {'ok': False, 'error': {'code': 'preview_start_failed'},
                    'expected_fault': True}
        self.session_counter += 1
        if self.starts > 0:
            self.session_restarts += 1
        self.starts += 1
        self.state = 'active'
        self.session_id = 'sim-preview-%d' % self.session_counter
        self.started_at = float(now)
        self.renewed_at = float(now)
        self.last_renewed_ts = float(now)
        self.counters['starts'] += 1
        return {'ok': True, 'session_id': self.session_id, 'state': self.state,
                'params': clean}

    def renew(self, now, session_id=None):
        if self.state != 'active' or (
                session_id is not None and session_id != self.session_id):
            return {'ok': False, 'error': {'code': 'preview_session_invalid'}}
        self.renewed_at = float(now)
        self.renewals += 1
        self.counters['renewals'] += 1
        return {'ok': True, 'session_id': self.session_id,
                'renewals': self.renewals}

    def status(self, now):
        if self.state == 'active' and now - (self.renewed_at or now) > self.ttl_s:
            self.state = 'idle'
            self.expiries += 1
            self.last_session_expired = self.session_id
            self.session_id = None
            self.counters['expiries'] += 1
        return {'state': self.state, 'session_id': self.session_id,
                'renewals': self.renewals}

    def invalidate(self, now):
        if self.state == 'active':
            self.invalidations += 1
            self.counters['invalidations'] += 1
        self.state = 'idle'
        self.session_id = None
        return {'ok': True, 'state': self.state}

    def stop(self, now, session_id=None):
        if self.state == 'active' and session_id is not None and \
                session_id != self.session_id:
            return {'ok': False, 'error': {'code': 'preview_session_invalid'}}
        self.state = 'idle'
        self.session_id = None
        self.stops += 1
        self.counters['stops'] += 1
        return {'ok': True, 'state': self.state}

    def frame(self, now, session_id=None, fault=None, exposure_ms=None):
        self.counters['frame_requests'] += 1
        if self.state != 'active' or self.session_id is None:
            self.counters['session_invalid'] += 1
            return {'ok': False, 'error': {'code': 'preview_session_invalid'},
                    'expected_fault': True}
        if session_id is not None and session_id != self.session_id:
            self.counters['session_invalid'] += 1
            return {'ok': False, 'error': {'code': 'preview_session_invalid'},
                    'expected_fault': True}
        if now - (self.renewed_at or now) > self.ttl_s:
            self.status(now)
            return {'ok': False, 'error': {'code': 'preview_session_invalid'},
                    'expected_fault': True}
        if fault == 'decode_fail':
            self.decode_errors += 1
            self.counters['decode_errors'] += 1
            return {'ok': False, 'error': {'code': 'jpeg_decode_failed'},
                    'expected_fault': True}
        if fault == 'delay':
            self.counters['delayed_frames'] += 1
            frame = copy.deepcopy(self.last_frame or self.camera.frame_metadata())
            exp = float(exposure_ms or 1000.0)
            age_ms = max(exp + 100.0, 750.0)
            classification = classify_source('duplicate', age_ms / 1000.0,
                                             exp, 0.1)
            return {'ok': True, 'session_id': self.session_id,
                    'frame': frame, 'jpeg_bytes': 1024,
                    'state': classification['state'],
                    'quality': 'duplicate', 'frame_age_ms': age_ms,
                    'delayed_ms': 750.0, 'expected_fault': True,
                    'delayed': True}
        if fault == 'dimensions':
            self.geometry_changes += 1
            self.counters['geometry_changes'] += 1
            width = 960 if self.camera.geometry['width'] != 960 else 1280
            height = 720 if width == 960 else 960
            self.camera.change_geometry(width=width, height=height)
            frame = self.camera.next_frame()
        elif fault == 'frozen':
            self.frozen_events += 1
            self.counters['frozen_events'] += 1
            # Reuse the previous frame identity and report a large age so a
            # stalled source is never presented as a fresh frame.
            frame = copy.deepcopy(self.last_frame or self.camera.frame_metadata())
            age_ms = max(10000.0, (float(exposure_ms or 200.0) * 2.0) + 1000.0)
            classification = classify_source('duplicate', age_ms / 1000.0,
                                             exposure_ms or 200.0, 0.1)
            self.last_frame = frame
            return {'ok': True, 'session_id': self.session_id,
                    'frame': frame, 'jpeg_bytes': 1024, 'state': classification['state'],
                    'quality': 'duplicate', 'frame_age_ms': age_ms,
                    'expected_fault': True, 'frozen': True}
        elif fault == 'duplicate':
            self.duplicates += 1
            self.counters['duplicates'] += 1
            frame = copy.deepcopy(self.last_frame or self.camera.frame_metadata())
            exp = float(exposure_ms or self.camera.controls['Exposure']['value'] or 200.0)
            # A duplicate identity means no new frame arrived; the age since
            # the last new frame must exceed the expected interval.
            age_ms = max(exp + 200.0, 400.0)
            classification = classify_source('duplicate', age_ms / 1000.0,
                                             exp, 0.1)
            self.last_frame = frame
            return {'ok': True, 'session_id': self.session_id,
                    'frame': frame, 'jpeg_bytes': 1024, 'state': classification['state'],
                    'quality': 'duplicate', 'frame_age_ms': age_ms}
        elif fault == 'long_exposure':
            exposure_ms = float(exposure_ms or 5000.0)
            self.camera.controls['Exposure']['value'] = exposure_ms
            frame = copy.deepcopy(self.last_frame or self.camera.frame_metadata())
            frame['exposure_ms'] = exposure_ms
            age_ms = exposure_ms + 500.0
            classification = classify_source('duplicate', age_ms / 1000.0,
                                             exposure_ms, 0.1)
            self.last_frame = frame
            return {'ok': True, 'session_id': self.session_id,
                    'frame': frame, 'jpeg_bytes': 1024, 'state': classification['state'],
                    'quality': 'duplicate', 'frame_age_ms': age_ms}
        else:
            frame = self.camera.next_frame()
        if exposure_ms is not None:
            frame['exposure_ms'] = float(exposure_ms)
        self.frames_served += 1
        self.last_frame = copy.deepcopy(frame)
        self.last_frame_time = float(now)
        self.counters['frames_served'] += 1
        jpeg_size = 1024 + (int(frame.get('frame_index') or 0) % 17) * 64
        return {'ok': True, 'session_id': self.session_id, 'frame': frame,
                'jpeg_bytes': jpeg_size, 'state': 'live',
                'quality': 'timestamp', 'frame_age_ms': 0.0}


class SimulatedSolveHost(object):
    """Deterministic SharpCap boundary for SolveAssistController.

    Mirrors the production controller's required host methods so the real
    ``bridge.solve_assist.SolveAssistController`` runs unchanged in tests.
    """

    def __init__(self, camera=None):
        self.camera = camera
        self.ref = object()
        self.identity = {
            'name': camera.name if camera else 'Sim Test Camera 1',
            'video_device_id': camera.device_id if camera else 'sim-cam-0001',
            'device_name': camera.name if camera else 'Sim Test Camera 1',
            'is_test_camera': True,
        }
        self.generation = camera.generation if camera else 0
        self.connected = True
        self.camera_present = True
        self.exposure = {
            'available': True, 'connected': True, 'read_only': False,
            'automatic': False, 'manual_available': True,
            'value': 200.0, 'min': 0.1, 'max': 10000.0, 'resolution': 0.1,
            'unit': 'ms',
        }
        self.original_exposure = 200.0
        self.counter = 0
        self.frame = self.make_frame(0, 200.0)
        self.pending_new_frame = False
        self.block_new_frame = False
        self.queued_on_apply = []
        self.queued_frames = []
        self.applied = []
        self.gain_writes = 0
        self.apply_error = None
        self.apply_error_once = False
        self.write_mismatch_once = None
        self.read_context_error = None
        self.solve_mode = 'success'
        self.solve_ticks = 1
        self.ignore_cancel_ticks = 0
        self.solve_cancel_requested = False
        self.solve_result = {'success': True,
                             'position': {'right_ascension_raw': 1.0}}
        self.solve_calls = []
        self.cancel_calls = []
        self.recorded_binding = None
        self.start_error = None
        self.identify_started = 0
        self.status_calls = 0
        self.capture_busy = False
        self.capturing = False
        self.capturing_single_frame = False
        self.livestack_active = False
        self.identify_active = False
        self.solve_active = False
        self.mount_active = False
        self.other_conflict = None
        self.read_error_after_apply = False

    def make_frame(self, idx, exposure_ms):
        return {
            'camera': self.identity['name'], 'frame_index': idx,
            'frame_end_utc': '2026-12-25T00:00:%02d.0000000Z' % (idx % 60),
            'width': 1280, 'height': 960, 'bit_depth': 8,
            'colour_space': 'RAW8', 'binning': '1',
            'crop': [0, 0, 1280, 960],
            'exposure_ms': float(exposure_ms),
            'frame_id': 'frame-%d-%s' % (idx, exposure_ms),
        }

    def advance_frame(self, exposure_ms=None):
        self.counter += 1
        exposure = (self.exposure['value'] if exposure_ms is None
                    else exposure_ms)
        self.frame = self.make_frame(self.counter, exposure)
        return self.frame

    def queue_inflight(self, exposure_ms):
        self.counter += 1
        self.queued_frames.append(self.make_frame(self.counter, exposure_ms))

    def read_context(self):
        if self.read_error_after_apply and self.applied:
            raise BridgeError('camera_disconnected', 'Camera disconnected')
        if self.read_context_error:
            raise self.read_context_error
        if self.queued_frames:
            self.frame = self.queued_frames.pop(0)
        elif self.pending_new_frame and not self.block_new_frame:
            self.advance_frame(self.exposure['value'])
            self.pending_new_frame = False
        return {
            'camera_present': self.camera_present,
            'camera_ref': self.ref,
            'identity': copy.deepcopy(self.identity),
            'device_generation': self.generation,
            'connected': self.connected,
            'exposure': copy.deepcopy(self.exposure),
            'frame': copy.deepcopy(self.frame),
            'capturing': self.capturing,
            'capturing_single_frame': self.capturing_single_frame,
            'capture_busy': self.capture_busy,
            'livestack_active': self.livestack_active,
            'identify_active': self.identify_active,
            'solve_active': self.solve_active,
            'mount_active': self.mount_active,
            'other_conflict': self.other_conflict,
        }

    def apply_exposure(self, value_ms, guard=None):
        # Simulated guard: the reliability harness uses stable fake cameras.
        if guard is not None:
            expected_ref = guard.get('camera_ref')
            if expected_ref is not None and self.ref is not expected_ref:
                error = BridgeError('camera_changed', 'Camera changed before write')
                error.write_attempted = False
                raise error
        if self.apply_error is not None:
            error = self.apply_error
            if self.apply_error_once:
                self.apply_error = None
            raise error
        self.applied.append(float(value_ms))
        actual = float(value_ms)
        if self.write_mismatch_once is not None:
            target, actual = self.write_mismatch_once
            if abs(float(value_ms) - target) < 0.001:
                self.write_mismatch_once = None
        self.exposure['value'] = actual
        if self.camera is not None:
            self.camera.controls['Exposure']['value'] = actual
        if abs(actual - self.original_exposure) > 0.001:
            self.pending_new_frame = True
            for frame in self.queued_on_apply:
                self.queued_frames.append(copy.deepcopy(frame))
            self.queued_on_apply = []
        return {'exposure': copy.deepcopy(self.exposure)}

    def start_identify(self, binding):
        if self.start_error is not None:
            raise self.start_error
        self.identify_started += 1
        self.recorded_binding = copy.deepcopy(binding)
        self.solve_cancel_requested = False
        self.solve_ticks_left = max(1, int(self.solve_ticks))
        self.ignore_left = int(self.ignore_cancel_ticks)
        self.solve_calls.append('start')
        return {'job_id': 'solve-1', 'state': 'running'}

    def identify_status(self):
        self.status_calls += 1
        self.identify_active = True
        if self.solve_cancel_requested:
            if self.ignore_left > 0:
                self.ignore_left -= 1
                return {'state': 'cancelling', 'result': None,
                        'validity': {'state': 'SOLVING'}}
            if self.solve_mode in ('success', 'cancel_wait_success'):
                self.identify_active = False
                if self.solve_mode == 'cancel_wait_success':
                    return {'state': 'succeeded',
                            'result': self.solve_result,
                            'validity': {'state': 'FRESH',
                                         'solution_id': 'solve-1'}}
            self.identify_active = False
            return {'state': 'cancelled', 'result': None,
                    'validity': {'state': 'FAILED', 'solution_id': None}}
        if self.solve_mode == 'hold':
            return {'state': 'running', 'result': None,
                    'validity': {'state': 'SOLVING'}}
        self.solve_ticks_left -= 1
        if self.solve_ticks_left > 0:
            return {'state': 'running', 'result': None,
                    'validity': {'state': 'SOLVING'}}
        self.identify_active = False
        if self.solve_mode in ('success', 'cancel_wait_success'):
            return {'state': 'succeeded', 'result': self.solve_result,
                    'validity': {'state': 'FRESH', 'solution_id': 'solve-1'}}
        if self.solve_mode == 'failed':
            return {'state': 'failed', 'result': {'success': False},
                    'validity': {'state': 'FAILED', 'solution_id': None}}
        return {'state': 'cancelled', 'result': None,
                'validity': {'state': 'FAILED', 'solution_id': None}}

    def cancel_identify(self, job_id):
        self.cancel_calls.append(job_id)
        self.solve_cancel_requested = True
        return {'state': 'cancelling', 'job_id': job_id}


class _OverlayProvider(object):
    def __init__(self, header=None, can_map=True, failure=''):
        self.header = dict(WCS if header is None else header)
        self.can_map = can_map
        self.FailureMessage = failure
        self.Orientation_UpDegreesEastOfNorth = 0.0

    def CanMapPixel(self):
        return self.can_map


class _OverlayApplication(object):
    def __init__(self, provider):
        self.PixelPositionProvider = provider


class SimulatedWorld(object):
    """One in-process simulated host stack used by all Level 1 scenarios."""

    TARGETS = {
        'M42': {'id': 'M42', 'name': 'M42 / Orion Nebula',
                'designation': 'M42', 'type': 'Bright Nebula',
                'kind': 'deep-sky', 'mag': 4.0,
                'ra_deg': 83.836354, 'dec_deg': -5.309813, 'epoch': 'J2000'},
        'M43': {'id': 'M43', 'name': 'M43 / De Mairan Nebula',
                'designation': 'M43', 'type': 'Bright Nebula',
                'kind': 'deep-sky', 'mag': 9.0,
                'ra_deg': 83.8800, 'dec_deg': -5.2700, 'epoch': 'J2000'},
        'NGC1976': {'id': 'NGC1976', 'name': 'NGC 1976 / Orion Nebula',
                    'designation': 'NGC1976', 'type': 'Bright Nebula',
                    'kind': 'deep-sky', 'mag': 4.0,
                    'ra_deg': 83.8360, 'dec_deg': -5.3100, 'epoch': 'J2000'},
        'NGC1982': {'id': 'NGC1982', 'name': 'NGC 1982 / M43',
                    'designation': 'NGC1982', 'type': 'Bright Nebula',
                    'kind': 'deep-sky', 'mag': 9.0,
                    'ra_deg': 83.8800, 'dec_deg': -5.2700, 'epoch': 'J2000'},
        'IC434': {'id': 'IC434', 'name': 'IC 434 / Horsehead',
                  'designation': 'IC434', 'type': 'Bright Nebula',
                  'kind': 'deep-sky', 'mag': 7.3,
                  'ra_deg': 85.2500, 'dec_deg': -2.4500, 'epoch': 'J2000'},
    }

    def __init__(self, seed=1, clock=None, preview_ttl_s=30.0):
        self.seed = int(seed)
        self.rng = random.Random(self.seed)
        self.clock = clock or SystemClock()
        self.store = None
        self.sampler = ResourceSampler(clock=self.clock.now)
        self.usb = SimulatedUsb()
        self.camera = SimulatedCamera()
        self.preview = SimulatedPreview(self.camera, ttl_s=preview_ttl_s,
                                        clock=self.clock)
        self.validity = SolveValidityTracker(
            ttl_seconds=90.0, clock=self.clock.now,
            wall_clock=getattr(self.clock, 'wall', time.time))
        self.solve_host = SimulatedSolveHost(self.camera)
        self.solve_assist = SolveAssistController(
            self.solve_host, clock=self.clock.now,
            wall_clock=getattr(self.clock, 'wall', time.time),
            auto_thread=False, frame_wait_fn=lambda a, b: 12.0,
            max_solve_wait_s=90.0)
        self.overlay_enabled = False
        self.overlay_toggles = 0
        self.overlay_refreshes = 0
        self.overlay_stale = 0
        self.target_id = 'M42'
        self.target_resolves = 0
        self.target_switches = 0
        self.solve_attempts = 0
        self.solve_success = 0
        self.solve_failed = 0
        self.solve_timeouts = 0
        self.solution_counter = 0
        self.request_counter = 0
        self.request_latest_applied = 0
        self.out_of_order_rejected = 0
        self.forbidden_commands = []
        self.command_log = []
        self.expected_faults = defaultdict(int)
        self.unexpected_errors = []
        self.counters = defaultdict(int)
        self.last_solve = None
        self.profile_entry = {
            'id': 'sim-scope-1', 'name': 'Sim Scope', 'state': 'calibrated',
            'reason': '', 'active_point': {'x': 640.0, 'y': 480.0},
        }
        self._frame = self.camera.frame_metadata()

    # -- plumbing ---------------------------------------------------------
    def attach_store(self, store):
        self.store = store

    def _inc(self, key, amount=1):
        self.counters[key] += int(amount)

    def record_expected_fault(self, layer, kind, count=1):
        self.expected_faults['%s.%s' % (layer, kind)] += int(count)
        self._inc('expected_faults', count)

    def _current_frame(self):
        self._frame = self.camera.frame_metadata()
        return self._frame

    def geometry(self):
        frame = self._current_frame()
        return {
            'geometry_key': solution_geometry_key(frame),
            'image_width': frame['width'],
            'image_height': frame['height'],
        }

    # -- preview ----------------------------------------------------------
    def preview_start(self, params=None, fail=False):
        result = self.preview.start(self.clock.now(), params=params, fail=fail)
        if fail:
            self._inc('preview_start_failures')
        return result

    def preview_frame(self, session_id=None, fault=None, exposure_ms=None,
                      latency_sim_ms=None):
        result = self.preview.frame(self.clock.now(), session_id=session_id,
                                    fault=fault, exposure_ms=exposure_ms)
        if fault:
            self._inc('preview_faults')
        return result

    def preview_renew(self, session_id=None):
        return self.preview.renew(self.clock.now(), session_id=session_id)

    def preview_status(self):
        return self.preview.status(self.clock.now())

    def preview_stop(self, session_id=None):
        return self.preview.stop(self.clock.now(), session_id)

    def preview_invalidate(self):
        return self.preview.invalidate(self.clock.now())

    # -- solve / validity / overlay / target ------------------------------
    def solve_ordinary(self, outcome='success', geometry_change=False,
                       target_id=None, validity_invalidate=None):
        self.solve_attempts += 1
        if geometry_change:
            frame = self.camera.change_geometry(width=960, height=720)
        else:
            frame = self._current_frame()
        binding = binding_from_frame(frame)
        self.solution_counter += 1
        solution_id = 'sim-sol-%d' % self.solution_counter
        self.validity.solve_started(binding, solution_id)
        if validity_invalidate:
            self.validity.invalidate(validity_invalidate)
        if outcome == 'success':
            ok = self.validity.solve_succeeded(
                solution_id, 'provider_wcs',
                '2026-12-25T00:00:00Z', self.clock.now())
            if validity_invalidate:
                snapshot = self.validity.snapshot()
                self.solve_failed += 1
                self._inc('solve_interrupted_by_invalidation')
                self.last_solve = {'success': False, 'solution_id': solution_id,
                                   'validity': snapshot,
                                   'expected_fault': True}
                return self.last_solve
            snapshot = self.validity.snapshot()
            if ok and snapshot['state'] == 'FRESH':
                self.solve_success += 1
                self.last_solve = {'success': True, 'solution_id': solution_id,
                                   'validity': snapshot}
                return self.last_solve
            self.solve_failed += 1
            self.last_solve = {'success': False, 'solution_id': solution_id,
                               'validity': snapshot,
                               'error': 'validity_not_fresh'}
            return self.last_solve
        if outcome == 'failed':
            self.validity.solve_failed('solve_failed')
            self.solve_failed += 1
            self.last_solve = {'success': False, 'solution_id': solution_id,
                               'validity': self.validity.snapshot(),
                               'error': 'solve_failed'}
            return self.last_solve
        if outcome == 'timeout':
            # A timed-out solve is terminally failed, never reported as a
            # success and never allowed to revive an older solution.
            self.validity.solve_failed('solve_timeout')
            self.solve_timeouts += 1
            self._inc('solve_timeouts')
            self.last_solve = {'success': False, 'solution_id': solution_id,
                               'validity': self.validity.snapshot(),
                               'error': 'solve_timeout', 'expected_fault': True}
            return self.last_solve
        raise ValueError('unknown solve outcome: %r' % (outcome,))

    def current_validity(self, check=True):
        frame = self._current_frame()
        key = solution_geometry_key(frame)
        if check:
            return self.validity.check(geometry_key=key)
        return self.validity.snapshot()

    def overlay_toggle(self):
        self.overlay_enabled = not self.overlay_enabled
        self.overlay_toggles += 1
        return {'enabled': self.overlay_enabled,
                'toggles': self.overlay_toggles}

    def overlay_refresh(self, params=None, fault=None):
        self.overlay_refreshes += 1
        frame = self._current_frame()
        identity = [frame.get('camera'), frame.get('frame_index'),
                    frame.get('frame_end_utc'), frame.get('width'),
                    frame.get('height'), frame.get('bit_depth'),
                    frame.get('colour_space'), frame.get('binning')]
        payload = {'frame': frame,
                   'frame_id': json.dumps(identity, separators=(',', ':'),
                                          sort_keys=True)}
        provider = _OverlayProvider(
            can_map=(fault != 'provider_unavailable'),
            header=({} if fault == 'missing_header' else None),
            failure=('not solved' if fault == 'provider_unavailable' else ''))
        app = _OverlayApplication(provider)

        def read_frame():
            return payload

        def read_header(prov):
            return dict(prov.header)

        def map_point(prov, ra_deg, dec_deg):
            return annotation.tan_world_to_pixel(WCS, ra_deg, dec_deg)

        result = sky_overlay.annotation_targets(
            app, read_frame, params or {'limit': 30},
            read_header=read_header, map_point=map_point)
        if result.get('stale'):
            self.overlay_stale += 1
            self._inc('overlay_stale')
        return result

    def switch_target(self, target_id=None):
        if target_id is None:
            ids = [k for k in sorted(self.TARGETS) if k != self.target_id]
            target_id = ids[self.target_switches % len(ids)] if ids else 'M42'
        if target_id not in self.TARGETS:
            raise KeyError('unknown simulated target: %s' % target_id)
        if target_id != self.target_id:
            self.target_id = target_id
            self.target_switches += 1
        return self.target_id

    def target_resolve(self, target_id=None, wcs_override=None, stale=False):
        target_id = parse_resolve_params({'target_id': target_id}) \
            if target_id is not None else self.target_id
        if target_id not in self.TARGETS:
            raise BridgeError('not_found', 'Unknown target')
        target = self.TARGETS[target_id]
        frame = self._current_frame()
        geometry = self.geometry()
        validity = self.current_validity(check=True)
        fresh = validity.get('state') == 'FRESH' and not stale
        wcs = None if stale else (wcs_override if wcs_override is not None else WCS)
        result = build_target_resolve_response(
            target, self.profile_entry, geometry, frame,
            wcs=(wcs if fresh else None), validity=dict(validity, state=('STALE' if stale else validity.get('state'))),
            wcs_reason=('validity_timeout' if stale else None))
        self.target_resolves += 1
        return result

    # -- solve assist -----------------------------------------------------
    def solve_assist_start(self, exposure_ms=2000):
        return self.solve_assist.start({'exposure_ms': exposure_ms})

    def solve_assist_tick(self):
        self.solve_assist.tick_once()
        return self.solve_assist.status()

    def solve_assist_run_to_terminal(self, limit=300):
        for _ in range(limit):
            self.solve_assist.tick_once()
            status = self.solve_assist.status()
            if status.get('terminal'):
                return status
        raise RuntimeError('solve assist did not reach a terminal state')

    def solve_assist_close(self):
        self.solve_assist.close()

    # -- generic command interface ---------------------------------------
    def command(self, name, params=None, token=None, session_epoch=None,
                fault=None):
        """Simulate one authenticated gateway command.

        Returns ``{ok, result|error, request_id, ...}``.  Faults are
        explicit inputs and are marked ``expected_fault``.
        """
        self.request_counter += 1
        request_id = self.request_counter
        self.command_log.append(name)
        if name in FORBIDDEN_MOTION_COMMANDS:
            self.forbidden_commands.append(name)
            self._inc('safety_violations')
            return {'ok': False, 'request_id': request_id,
                    'error': {'code': 'safety_blocked',
                              'message': 'motion command must never be automatic'},
                    'safety_violation': True}
        if token is not None and token != SYNTHETIC_TOKEN:
            self._inc('gateway_auth_failures')
            self.record_expected_fault('gateway', 'unauthorized')
            if self.store:
                self.store.increment('requests_total')
                self.store.increment('requests_failed')
            return {'ok': False, 'request_id': request_id,
                    'error': {'code': 'unauthorized'},
                    'expected_fault': True}
        if self.store:
            self.store.increment('requests_total')
        if fault:
            kind = fault.get('kind')
            if kind == 'gateway_unavailable':
                self.record_expected_fault('gateway', 'unavailable')
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': 'gateway_unavailable'},
                        'expected_fault': True}
            if kind == 'timeout':
                self.record_expected_fault('gateway', 'timeout')
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': 'timeout'}, 'expected_fault': True}
            if kind == 'busy':
                self.record_expected_fault('gateway', 'busy')
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': 'busy'}, 'expected_fault': True}
            if kind == 'http':
                status = int(fault.get('status', 410))
                self.record_expected_fault('gateway', 'http_%d' % status)
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'http_status': status,
                        'error': {'code': ('not_found' if status == 404
                                           else 'preview_session_invalid')},
                        'expected_fault': True}
            if kind == 'incomplete':
                self.record_expected_fault('gateway', 'incomplete')
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': 'incomplete_response'},
                        'expected_fault': True}
            if kind == 'delayed':
                fault = {'kind': 'delayed',
                         'latency_ms': fault.get('latency_ms', 250.0)}
                self.record_expected_fault('gateway', 'delayed')
        if session_epoch is not None and session_epoch != self.usb.epoch:
            self.record_expected_fault('usb', 'stale_session')
            if self.store:
                self.store.increment('requests_failed')
            return {'ok': False, 'request_id': request_id,
                    'error': {'code': 'stale_session'},
                    'expected_fault': True}

        def ok(result):
            if self.store:
                self.store.increment('requests_success')
            response = {'ok': True, 'request_id': request_id,
                        'result': result}
            if fault and fault.get('kind') == 'delayed':
                response['simulated_latency_ms'] = fault.get('latency_ms')
                response['expected_fault'] = True
            return response

        if name == 'ping':
            return ok({'protocol': '0.2', 'backend': 'simulated',
                       'adapter_commands': ['camera.get', 'live_preview.start',
                                            'solve.start', 'sky.target.resolve']})
        if name == 'camera.get':
            return ok(self.camera.camera_get())
        if name == 'camera.set':
            params = params or {}
            control = params.get('name')
            if control == 'Exposure':
                res = self.camera.set_exposure(params.get('value'))
            elif control == 'Gain':
                res = self.camera.set_gain(params.get('value'))
            else:
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': 'invalid_params'}}
            if not res.get('ok'):
                if self.store:
                    self.store.increment('requests_failed')
                return {'ok': False, 'request_id': request_id,
                        'error': {'code': res.get('error', 'camera_error')}}
            return ok(res)
        if name == 'live_preview.start':
            res = self.preview_start(params)
        elif name == 'live_preview.status':
            res = self.preview_status()
        elif name == 'live_preview.renew':
            res = self.preview_renew((params or {}).get('session_id'))
        elif name == 'live_preview.frame':
            params = params or {}
            res = self.preview_frame(session_id=params.get('session_id'),
                                     fault=params.get('fault'),
                                     exposure_ms=params.get('exposure_ms'))
        elif name == 'live_preview.stop':
            res = self.preview_stop((params or {}).get('session_id'))
        elif name == 'solve.start':
            params = params or {}
            res = self.solve_ordinary(outcome=params.get('outcome', 'success'),
                                      geometry_change=bool(params.get('geometry_change')),
                                      target_id=params.get('target_id'))
            res = dict(res)
            res['ok'] = bool(res.get('success'))
            return {'ok': bool(res.get('success')), 'request_id': request_id,
                    'result': res,
                    'error': (None if res.get('success') else
                              {'code': res.get('error', 'solve_failed')})}
        elif name == 'sky.overlay.toggle':
            res = self.overlay_toggle()
        elif name == 'sky.overlay.refresh':
            res = self.overlay_refresh(params, fault=(fault or {}).get('overlay_fault'))
        elif name == 'sky.target.resolve':
            res = self.target_resolve((params or {}).get('target_id'))
        elif name == 'solve.assist.start':
            res = self.solve_assist_start((params or {}).get('exposure_ms', 2000))
            return ok(res)
        elif name == 'solve.assist.status':
            res = self.solve_assist.status(params or {})
        elif name == 'solve.assist.cancel':
            res = self.solve_assist.cancel(params or {})
        else:
            if self.store:
                self.store.increment('requests_failed')
            return {'ok': False, 'request_id': request_id,
                    'error': {'code': 'unknown_command'}}
        if isinstance(res, dict) and res.get('ok') is False:
            if self.store:
                self.store.increment('requests_failed')
            err = res.get('error') or {'code': 'command_failed'}
            if isinstance(err, str):
                err = {'code': err}
            response = {'ok': False, 'request_id': request_id, 'error': err}
            if res.get('expected_fault'):
                response['expected_fault'] = True
            return response
        return ok(res)

    def apply_response(self, response):
        """Reject older out-of-order responses; return True if applied."""
        request_id = int(response.get('request_id') or 0)
        if request_id and request_id < self.request_latest_applied:
            self.out_of_order_rejected += 1
            self.record_expected_fault('gateway', 'out_of_order_response')
            return False
        if request_id:
            self.request_latest_applied = request_id
        return True

    def shutdown(self):
        """Safe exit: stop preview, cancel/close assist, disconnect USB."""
        try:
            if self.preview.state == 'active':
                self.preview_stop(self.preview.session_id)
        except Exception:
            pass
        try:
            self.solve_assist_close()
        except Exception:
            pass
        try:
            self.usb.disconnect()
        except Exception:
            pass

    def counters_snapshot(self):
        data = dict(self.counters)
        data.update({
            'preview_starts': self.preview.starts,
            'preview_renewals': self.preview.renewals,
            'preview_expiries': self.preview.expiries,
            'preview_invalidations': self.preview.invalidations,
            'preview_restarts': self.preview.session_restarts,
            'preview_decode_errors': self.preview.decode_errors,
            'preview_duplicates': self.preview.duplicates,
            'preview_frozen_events': self.preview.frozen_events,
            'preview_geometry_changes': self.preview.geometry_changes,
            'solve_attempts': self.solve_attempts,
            'solve_success': self.solve_success,
            'solve_failed': self.solve_failed,
            'solve_timeouts': self.solve_timeouts,
            'overlay_toggles': self.overlay_toggles,
            'overlay_refreshes': self.overlay_refreshes,
            'overlay_stale': self.overlay_stale,
            'target_switches': self.target_switches,
            'target_resolves': self.target_resolves,
            'camera_writes_total': len(self.camera.writes),
            'camera_external_exposure_changes': self.camera.external_exposure_changes,
            'camera_unauthorized_writes': self.camera.counters.get('unauthorized_writes', 0),
            'usb_reconnects': self.usb.counters.get('connect_success', 0),
            'usb_disconnects': self.usb.counters.get('disconnects', 0),
            'usb_reopen_failures': self.usb.counters.get('reopen_failures', 0),
            'usb_port_changes': self.usb.counters.get('port_changes', 0),
            'usb_device_restarts': self.usb.counters.get('device_restarts', 0),
            'usb_revocations': self.usb.counters.get('revocations', 0),
            'usb_revoked_reconnect_rejected':
                self.usb.counters.get('revoked_reconnect_attempts', 0),
            'usb_unpaired_attempts': self.usb.counters.get('unpaired_connect_attempts', 0),
            'usb_stale_responses_rejected':
                self.usb.counters.get('stale_late_responses', 0),
            'usb_auto_approved': self.usb.auto_approved,
            'usb_open_failures': self.usb.open_failures,
            'solve_assist_completed': self.solve_assist_completed,
            'solve_assist_failed': self.solve_assist_failed,
            'solve_assist_restore_unconfirmed': self.solve_assist_unconfirmed,
            'solve_assist_cancelled': self.solve_assist_cancelled,
            'out_of_order_rejected': self.out_of_order_rejected,
            'forbidden_commands': len(self.forbidden_commands),
        })
        return data

    solve_assist_completed = 0
    solve_assist_failed = 0
    solve_assist_unconfirmed = 0
    solve_assist_cancelled = 0

    # Snapshot helper for report/redaction tests
    def state_summary(self):
        return {
            'usb_state': self.usb.state, 'usb_port': self.usb.port,
            'camera': self.camera.name, 'camera_connected': self.camera.connected,
            'preview_state': self.preview.state,
            'validity_state': self.validity.snapshot().get('state'),
            'overlay_enabled': self.overlay_enabled,
            'target_id': self.target_id,
        }


def reset_solve_assist_counters(world):
    world.solve_assist_completed = 0
    world.solve_assist_failed = 0
    world.solve_assist_unconfirmed = 0
    world.solve_assist_cancelled = 0


def record_assist_outcome(world, final):
    state = final.get('state')
    if state == STATE_COMPLETED:
        world.solve_assist_completed += 1
    elif state == STATE_FAILED:
        world.solve_assist_failed += 1
    elif state == STATE_RESTORE_UNCONFIRMED:
        world.solve_assist_unconfirmed += 1
    elif state == STATE_CANCELLED:
        world.solve_assist_cancelled += 1
    return state
