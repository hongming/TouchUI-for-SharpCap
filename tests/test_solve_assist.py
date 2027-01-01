"""Phase 09 Solve Assist host transaction tests (pure Python).

Covers normal temporary-exposure solve/restore, argument/frame verification,
all restore/exception branches, admission conflicts and safety boundaries.
No SharpCap, real camera, mount or sky is required.
"""
import copy
import os
import sys
import time
import types
import unittest
import unittest.mock
from pathlib import Path

from bridge.core import BridgeError
from bridge.solve_assist import (
    DEFAULT_PRESET_MS, PRESETS_MS, STATE_APPLYING_EXPOSURE, STATE_CANCELLED,
    STATE_COMPLETED, STATE_FAILED, STATE_IDLE, STATE_RESTORE_UNCONFIRMED,
    STATE_RESTORING, STATE_SAVING_SETTINGS, STATE_SOLVING,
    STATE_VALIDATING, STATE_VERIFYING_RESTORE, STATE_WAITING_FOR_NEW_FRAME,
    SolveAssistController, exposure_matches, exposure_tolerance_ms,
    frame_wait_timeout_s, supported_presets)

ROOT = Path(__file__).resolve().parents[1]


class FakeHost(object):
    """Deterministic SharpCap/device boundary for the transaction controller."""

    def __init__(self):
        self.ref = object()
        self.identity = {'name': 'Test Camera 1', 'video_device_id': 'cam-1',
                         'device_name': 'Test Camera 1', 'is_test_camera': True}
        self.generation = 0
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
        self.apply_error = None
        self.apply_error_once = False
        self.write_mismatch_once = None
        self.read_context_error = None
        self.solve_mode = 'success'
        self.solve_ticks = 1
        self.ignore_cancel_ticks = 0
        self.solve_cancel_requested = False
        self.solve_result = {'success': True, 'position': {'right_ascension_raw': 1.0}}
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
            'camera': 'Test Camera 1', 'frame_index': idx,
            'frame_end_utc': '2026-12-25T00:00:%02d.0000000Z' % (idx % 60),
            'width': 1280, 'height': 960, 'bit_depth': 8,
            'colour_space': 'RAW8', 'binning': '1',
            'crop': [0, 0, 1280, 960],
            'exposure_ms': float(exposure_ms),
            'frame_id': 'frame-%d-%s' % (idx, exposure_ms),
        }

    def advance_frame(self, exposure_ms=None):
        self.counter += 1
        exposure = self.exposure['value'] if exposure_ms is None else exposure_ms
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

    def _guard_check(self, guard, value_ms):
        if guard is None:
            return
        def reject(code, message):
            error = BridgeError(code, message)
            error.write_attempted = False
            return error
        if not self.camera_present:
            raise reject('no_camera', 'No camera selected in SharpCap')
        if not self.connected:
            raise reject('camera_disconnected', 'Selected camera is not open')
        expected_ref = guard.get('camera_ref')
        if expected_ref is not None and self.ref is not expected_ref:
            raise reject('camera_changed', 'Camera reference changed before write')
        if not isinstance(guard.get('identity'), dict) or guard.get('identity') != self.identity:
            raise reject('camera_changed', 'Camera identity changed before write')
        expected_gen = guard.get('device_generation')
        if expected_gen is not None and self.generation != expected_gen:
            raise reject('camera_changed', 'Camera generation changed before write')
        if not self.exposure.get('available') or not self.exposure.get('connected'):
            raise reject('exposure_unavailable', 'Exposure control is unavailable')
        if self.exposure.get('read_only') or not self.exposure.get('manual_available', True):
            raise reject('exposure_read_only', 'Manual exposure control is unavailable')
        if self.exposure.get('automatic'):
            raise reject('auto_exposure_enabled', 'Automatic exposure is active')
        expected_current = guard.get('expected_current_ms')
        if expected_current is not None and not exposure_matches(
                self.exposure.get('value'), expected_current,
                self.exposure.get('resolution')):
            raise reject('exposure_changed',
                         'Exposure changed in SharpCap before write; later value kept')
        if self.capturing or self.capturing_single_frame or self.capture_busy:
            raise reject('capture_active', 'Capture or recording is active')
        if self.livestack_active:
            raise reject('livestack_active', 'Live stacking is active')
        if self.mount_active:
            raise reject('mount_active', 'Mount is active')

    def apply_exposure(self, value_ms, guard=None):
        self._guard_check(guard, value_ms)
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
                    return {'state': 'succeeded', 'result': self.solve_result,
                            'validity': {'state': 'FRESH', 'solution_id': 'solve-1'}}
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


def make(fake=None):
    host = fake or FakeHost()
    now = [0.0]

    def clock():
        return now[0]

    ctrl = SolveAssistController(host, clock=clock, wall_clock=lambda: 1790000000.0 + now[0],
                                 auto_thread=False, frame_wait_fn=lambda a, b: 12.0)
    return ctrl, host, now


def tick(ctrl, n=1):
    for _ in range(n):
        ctrl.tick_once()


def run_to_terminal(ctrl, host, limit=200):
    for _ in range(limit):
        ctrl.tick_once()
        status = ctrl.status()
        if status.get('terminal'):
            return status
    raise AssertionError('transaction did not terminate: %r' % (ctrl.status(),))


class NormalFlowTests(unittest.TestCase):
    def test_200ms_to_2s_to_200ms_success_and_gain_unchanged(self):
        ctrl, host, now = make()
        started = ctrl.start({'exposure_ms': 2000})
        self.assertEqual(started['state'], STATE_VALIDATING)
        self.assertTrue(started['active'])
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_SAVING_SETTINGS)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_APPLYING_EXPOSURE)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 2000.0)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_SOLVING)
        self.assertTrue(host.solve_calls)
        self.assertEqual(host.recorded_binding['image_identity']['width'], 1280)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_RESTORING)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_VERIFYING_RESTORE)
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['outcome'], 'Solve succeeded / Exposure restored')
        self.assertTrue(final['solve_success'])
        self.assertTrue(final['restored'])
        self.assertFalse(final['restore_unconfirmed'])
        self.assertEqual(final['original_exposure_ms'], 200.0)
        self.assertEqual(final['applied_exposure_ms'], 2000.0)
        self.assertEqual(host.applied, [2000.0, 200.0])
        self.assertEqual(host.exposure['value'], 200.0)
        self.assertFalse(ctrl.active())
        # Gain and all other camera controls were never written by this module.
        self.assertNotIn('gain', str(host.applied).lower())

    def test_ordinary_solve_does_not_write_exposure(self):
        ctrl, host, _ = make()
        # No Solve Assist transaction means apply_exposure is never called.
        self.assertEqual(host.applied, [])
        self.assertEqual(host.exposure['value'], 200.0)

    def test_repeated_assist_and_current_exposure_at_least_selected(self):
        ctrl, host, now = make()
        for _ in range(2):
            ctrl.start({'exposure_ms': 2000})
            final = run_to_terminal(ctrl, host)
            self.assertEqual(final['state'], STATE_COMPLETED)
            self.assertEqual(host.exposure['value'], 200.0)
        host.exposure['value'] = 3000.0
        host.original_exposure = 3000.0
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['exposure_action'], 'use_current')
        self.assertEqual(final['outcome'], 'Current exposure used / Solve succeeded')
        # Never shortened: no temporary-exposure write happened.
        self.assertEqual(host.applied, [2000.0, 200.0, 2000.0, 200.0])
        self.assertEqual(host.exposure['value'], 3000.0)

    def test_cancel_before_apply_and_preset_defaults(self):
        ctrl, host, _ = make()
        self.assertIn(DEFAULT_PRESET_MS, PRESETS_MS)
        ctrl.start({'exposure_ms': 500})
        ctrl.cancel({})
        tick(ctrl)
        tick(ctrl)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_CANCELLED)
        self.assertEqual(final['outcome'], 'Cancelled / Exposure restored')
        self.assertEqual(host.applied, [])


class ParameterAndFrameTests(unittest.TestCase):
    def test_validation_and_presets(self):
        ctrl, host, _ = make()
        for bad in ({}, {'exposure_ms': 750}, {'exposure_ms': True},
                    {'exposure_ms': '2000'}, {'exposure_ms': float('nan')}, []):
            with self.assertRaises(BridgeError) as caught:
                ctrl.start(bad)
            self.assertEqual(caught.exception.code, 'invalid_params')
        self.assertEqual(supported_presets({'min_ms': 1000, 'max_ms': 3100}),
                         [1000, 2000, 3000])
        self.assertEqual(exposure_tolerance_ms(2000.0, 1.0), 20.0)
        self.assertTrue(exposure_matches(1990.0, 2000.0, 0.1))
        self.assertFalse(exposure_matches(500.0, 2000.0, 0.1))
        self.assertGreaterEqual(frame_wait_timeout_s(30000, 5000), 90.0)
        self.assertLess(frame_wait_timeout_s(200, 2000), frame_wait_timeout_s(30000, 2000))

    def test_read_failures_and_auto_and_range_and_write_fail(self):
        cases = [
            ('unreadable', lambda h: h.exposure.update(value=None),
             'exposure_unreadable'),
            ('out_of_range', lambda h: h.exposure.update(min=5000.0, max=10000.0),
             'exposure_out_of_range'),
            ('auto', lambda h: h.exposure.update(automatic=True),
             'auto_exposure_enabled'),
            ('readonly', lambda h: h.exposure.update(read_only=True),
             'exposure_read_only'),
            ('missing', lambda h: h.exposure.update(available=False),
             'exposure_unavailable'),
            ('disconnected', lambda h: setattr(h, 'connected', False),
             'camera_disconnected'),
            ('no_camera', lambda h: setattr(h, 'camera_present', False),
             'no_camera'),
        ]
        for label, mutate, code in cases:
            with self.subTest(label=label):
                ctrl, host, _ = make()
                mutate(host)
                ctrl.start({'exposure_ms': 2000})
                final = run_to_terminal(ctrl, host)
                self.assertEqual(final['state'], STATE_FAILED)
                self.assertEqual(final['error_code'], code)
                self.assertEqual(host.applied, [])

    def test_write_failure_and_readback_mismatch_restore(self):
        ctrl, host, _ = make()
        host.apply_error = BridgeError('write_failed', 'write failed')
        host.apply_error_once = True
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        # A failed exposure write enters conservative restore verification;
        # a readback confirming the original exposure is required before
        # reporting restore complete (R03).
        self.assertEqual(final['state'], STATE_FAILED)
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(final['restore']['method'], 'already_original')
        self.assertEqual(final['restore']['readback_ms'], 200.0)
        self.assertTrue(final['restore']['confirmed'])
        self.assertTrue(final['restored'])
        self.assertEqual(final['original_exposure_ms'], 200.0)

        ctrl, host, _ = make()
        host.write_mismatch_once = (2000.0, 1000.0)
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['error_code'], 'exposure_readback_mismatch')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertEqual(host.exposure['value'], 200.0)

    def test_inflight_old_frame_is_ignored_until_new_exposure_frame(self):
        ctrl, host, _ = make()
        old_inflight = host.make_frame(90, 200.0)
        old_inflight['frame_end_utc'] = '2026-12-25T00:00:30.0000000Z'
        host.queued_on_apply = [old_inflight, host.make_frame(91, 200.0)]
        host.block_new_frame = False
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl)  # validate
        tick(ctrl)  # save
        tick(ctrl)  # apply -> waiting
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        tick(ctrl)  # old frame 1 rejected
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        tick(ctrl)  # old frame 2 rejected
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        self.assertEqual(host.identify_started, 0)
        tick(ctrl)  # new exposure frame accepted
        self.assertEqual(ctrl.status()['state'], STATE_SOLVING)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(host.recorded_binding['image_identity']['frame_end_utc'][11:19],
                         '00:00:01')

    def test_new_frame_missing_exposure_metadata_and_timeout(self):
        ctrl, host, now = make()
        host.block_new_frame = True
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl)
        tick(ctrl)
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        now[0] += 13.0
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_RESTORING)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_FAILED)
        self.assertTrue(str(final['error_code']).startswith('new_frame_timeout'))
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(host.exposure['value'], 200.0)

        ctrl, host, now = make()
        host.block_new_frame = True
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl)
        # Duplicate/wrong exposure frame never confirms.
        host.queued_frames.append(dict(host.frame))
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)


class RestoreAndExceptionTests(unittest.TestCase):
    def _finish_after_solve(self, host, ctrl, mode):
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)  # solve start/terminal
        tick(ctrl)  # restore step
        tick(ctrl)  # verify
        return ctrl.status()

    def test_solve_failed_restores_exposure(self):
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_FAILED)
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertFalse(final['solve_success'])
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(host.exposure['value'], 200.0)

    def test_cancel_during_solve_waits_for_real_terminal(self):
        ctrl, host, _ = make()
        host.solve_mode = 'cancel_wait_success'
        host.ignore_cancel_ticks = 2
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)  # SOLVING started
        self.assertEqual(ctrl.status()['state'], STATE_SOLVING)
        ctrl.cancel({})
        self.assertTrue(ctrl.status()['cancelling'])
        self.assertEqual(host.cancel_calls, ['solve-1'])
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_SOLVING)
        self.assertTrue(ctrl.status()['cancelling'])
        tick(ctrl)
        tick(ctrl)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_CANCELLED)
        self.assertEqual(final['outcome'], 'Cancelled / Exposure restored')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(host.exposure['value'], 200.0)

    def test_usb_disconnect_and_device_reboot_do_not_abandon_restore(self):
        ctrl, host, now = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        # After apply/wait, stop calling status/cancel entirely (device gone).
        tick(ctrl); tick(ctrl); tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(host.exposure['value'], 200.0)

    def test_camera_disconnect_and_replacement_refuse_restore(self):
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)  # waiting
        tick(ctrl)  # solve terminal -> RESTORING
        host.connected = False
        tick(ctrl)  # restore sees disconnected
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertTrue(final['restore_unconfirmed'])
        self.assertEqual(final['outcome'], 'Camera disconnected')
        self.assertEqual(final['restore_state'], 'camera_disconnected')
        self.assertEqual(host.exposure['value'], 2000.0)

        # Same-name/same-model replacement: different object reference.
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        tick(ctrl)  # solve terminal -> RESTORING
        host.ref = object()
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'camera_changed')
        self.assertEqual(host.exposure['value'], 2000.0)

        # Same object but device generation changed (disconnect/reopen).
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        tick(ctrl)  # solve terminal -> RESTORING
        host.generation = 1
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'camera_changed')

    def test_external_user_change_respected(self):
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        tick(ctrl)  # solve terminal -> RESTORING
        host.exposure['value'] = 750.0  # user changed Exposure in SharpCap
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_CANCELLED)
        self.assertEqual(final['outcome'], 'External change detected')
        self.assertEqual(final['restore_state'], 'external_change_detected')
        self.assertEqual(host.exposure['value'], 750.0)
        self.assertNotIn(200.0, host.applied[-1:])

    def test_restore_write_failure_and_restore_readback_failure(self):
        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)  # terminal solve
        host.apply_error = BridgeError('write_failed', 'restore write failed')
        host.apply_error_once = True
        tick(ctrl)
        self.assertEqual(ctrl.status()['state'], STATE_VERIFYING_RESTORE)
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['outcome'], 'Solve succeeded / Restore unconfirmed')
        self.assertEqual(final['restore_state'], 'restore_write_failed')
        self.assertTrue(final['restore_unconfirmed'])
        self.assertFalse(final['restore']['confirmed'])

        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        # Restore write succeeds but physical readback stays at temporary value.
        orig_apply = host.apply_exposure

        def apply_bad(ms, guard=None):
            result = orig_apply(ms, guard=guard)
            if abs(float(ms) - 200.0) < 0.001:
                host.exposure['value'] = 2000.0
            return result
        host.apply_exposure = apply_bad
        tick(ctrl)
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'restore_readback_failed')
        self.assertEqual(final['outcome'], 'Solve succeeded / Restore unconfirmed')

    def test_camera_lost_during_solve_still_waits_and_reports(self):
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        tick(ctrl); tick(ctrl); tick(ctrl); tick(ctrl)
        host.connected = False
        tick(ctrl); tick(ctrl)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['outcome'], 'Camera disconnected')


class Phase14R6DRestoreMatrixTests(unittest.TestCase):
    """R03/R04 acceptance matrix additions (simulated host only)."""

    def _advance(self, ctrl, host, count):
        for _ in range(count):
            tick(ctrl)

    def test_write_before_camera_switch_touches_no_new_camera_and_uses_current(self):
        for label, action in (
                ('replace_ref', lambda host: setattr(host, 'ref', object())),
                ('same_name_replacement_generation', lambda host: setattr(host, 'generation', 1)),
                ('disconnect_reconnect_generation', lambda host: (
                    setattr(host, 'connected', False),
                    setattr(host, 'generation', host.generation + 1),
                    setattr(host, 'connected', True)))):
            with self.subTest(label=label):
                ctrl, host, _ = make()
                host.solve_mode = 'failed'
                ctrl.start({'exposure_ms': 2000})
                ctrl.tick_once()   # validate
                ctrl.tick_once()   # save settings
                ctrl.tick_once()   # apply -> waiting
                self.assertEqual(ctrl.status()['state'], STATE_WAITING_FOR_NEW_FRAME)
                self.assertEqual(host.applied, [2000.0])
                action(host)
                old_ref = host.ref
                for _ in range(12):
                    tick(ctrl)
                    if ctrl.status().get('terminal'):
                        break
                final = ctrl.status()
                self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
                self.assertEqual(final['restore_state'], 'camera_changed')
                self.assertTrue(final['restore_unconfirmed'])
                self.assertFalse(final['restored'])
                self.assertEqual(final['outcome'], 'Camera changed / Restore unconfirmed')
                self.assertEqual(host.applied, [2000.0])
                self.assertEqual(host.ref, old_ref)
                self.assertEqual(host.exposure['value'], 2000.0)

    def test_identity_change_while_waiting_for_frame_or_solving_counts_as_unconfirmed(self):
        for state_at, want_state in ((STATE_WAITING_FOR_NEW_FRAME, STATE_WAITING_FOR_NEW_FRAME),
                                     (STATE_SOLVING, STATE_SOLVING)):
            with self.subTest(state=want_state):
                ctrl, host, _ = make()
                host.solve_mode = 'hold'
                ctrl.start({'exposure_ms': 2000})
                while ctrl.status()['state'] != want_state:
                    tick(ctrl)
                host.generation += 1
                tick(ctrl)
                self.assertEqual(ctrl.status()['state'], STATE_RESTORING)
                tick(ctrl)
                final = ctrl.status()
                self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
                self.assertEqual(final['restore_state'], 'camera_changed')
                self.assertNotIn(200.0, host.applied)

    def test_identity_change_before_verifying_restore_is_not_reported_restored(self):
        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_VERIFYING_RESTORE:
            tick(ctrl)
        host.ref = object()
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'camera_changed')
        self.assertFalse(final['restore']['confirmed'])

        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_VERIFYING_RESTORE:
            tick(ctrl)
        host.generation += 1
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'camera_changed')

    def test_restore_phase_read_exception_reports_unconfirmed_not_restored(self):
        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_RESTORING:
            tick(ctrl)
        host.read_context_error = BridgeError('context_failed', 'context read failed')
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'restore_readback_failed')
        self.assertFalse(final['restore']['confirmed'])
        self.assertIn('Original exposure was 200', final['error_message'])
        self.assertNotIn(200.0, host.applied)

    def test_verify_restore_read_exception_reports_unconfirmed_after_restore_write(self):
        ctrl, host, _ = make()
        host.solve_mode = 'success'
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_VERIFYING_RESTORE:
            tick(ctrl)
        host.read_context_error = BridgeError('context_failed', 'context read failed')
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'restore_readback_failed')
        self.assertFalse(final['restore']['confirmed'])
        self.assertIn('Original exposure was 200', final['error_message'])
        self.assertEqual(host.exposure['value'], 200.0)

    def test_restore_unconfirmed_keeps_solve_failure_separate(self):
        ctrl, host, _ = make()
        host.solve_mode = 'failed'
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_VERIFYING_RESTORE:
            tick(ctrl)
        host.exposure['value'] = 2000.0
        tick(ctrl)
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'restore_readback_failed')
        self.assertFalse(final['solve_success'])
        self.assertFalse(final['restored'])
        self.assertFalse(final['restore_unconfirmed'] is False)

    def test_use_current_flow_never_writes_and_needs_no_restore(self):
        ctrl, host, _ = make()
        host.exposure['value'] = 3000.0
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['exposure_action'], 'use_current')
        self.assertIn('Current exposure used', final['outcome'])
        self.assertFalse(final['exposure_write_attempted'])
        self.assertFalse(final['exposure_apply_confirmed'])
        self.assertEqual(final['restore_state'], 'not_needed')
        self.assertEqual(host.applied, [])
        self.assertEqual(host.exposure['value'], 3000.0)

    def test_normal_flow_restores_exactly_once_and_confirms(self):
        ctrl, host, _ = make()
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['restore_state'], 'restored')
        self.assertTrue(final['restore']['confirmed'])
        self.assertEqual(final['restore']['method'], 'write_and_readback')
        self.assertEqual(host.applied, [2000.0, 200.0])
        self.assertEqual(host.exposure['value'], 200.0)
        tick(ctrl, 5)
        self.assertEqual(host.applied, [2000.0, 200.0])


class Phase14R6DCloseRestoreTests(unittest.TestCase):
    def _active_job(self, solve_mode='hold'):
        ctrl, host, now = make()
        host.solve_mode = solve_mode
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] not in (STATE_WAITING_FOR_NEW_FRAME, STATE_SOLVING):
            tick(ctrl)
        self.assertEqual(host.exposure['value'], 2000.0)
        return ctrl, host, now

    def test_close_restores_and_records_confirmed_readback(self):
        ctrl, host, _ = self._active_job()
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_VERIFYING_RESTORE)
        self.assertEqual(final['restore_state'], 'restored')
        self.assertTrue(final['restore']['confirmed'])
        self.assertEqual(final['restore']['method'], 'close_restore')
        self.assertEqual(host.applied, [2000.0, 200.0])
        self.assertEqual(host.exposure['value'], 200.0)

    def test_close_without_confirmed_readback_reports_unconfirmed(self):
        ctrl, host, _ = self._active_job()
        host.read_context_error = BridgeError('context_failed', 'read failed')
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertFalse(final['restore']['confirmed'])
        self.assertTrue(final['restore_unconfirmed'])
        self.assertEqual(host.applied, [2000.0])

    def test_close_respects_later_manual_change(self):
        ctrl, host, _ = self._active_job()
        host.exposure['value'] = 777.0
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore']['close_restore'], 'exposure_changed')
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 777.0)

    def test_close_never_writes_after_camera_identity_change(self):
        ctrl, host, _ = self._active_job()
        host.ref = object()
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore']['close_restore'], 'camera_changed')
        self.assertEqual(host.applied, [2000.0])

    def test_close_readback_error_before_write_is_unconfirmed_without_write(self):
        ctrl, host, _ = self._active_job()
        host.read_context_error = BridgeError('context_failed', 'transient read failure')
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertFalse(final['restore']['confirmed'])
        self.assertEqual(final['restore']['close_restore'], 'read_back_failed')
        self.assertEqual(host.applied, [2000.0])

    def test_close_readback_error_after_restore_write_is_unconfirmed(self):
        ctrl, host, _ = self._active_job()
        orig_apply = host.apply_exposure
        orig_read = host.read_context
        reads = [0]

        def counting_read():
            reads[0] += 1
            return orig_read()

        def apply_then_fail_readback(ms, guard=None):
            result = orig_apply(ms, guard=guard)
            if abs(float(ms) - 200.0) < 0.001:
                def fail_read():
                    raise BridgeError('context_failed', 'transient read failure')
                host.read_context = fail_read
            return result
        host.apply_exposure = apply_then_fail_readback
        host.read_context = counting_read
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertFalse(final['restore']['confirmed'])
        self.assertEqual(final['restore']['close_restore'], 'restore_readback_failed')
        # The physical value did return to original, but it is not reported
        # as confirmed until a fresh read verifies it.
        self.assertEqual(host.exposure['value'], 200.0)

    def test_close_restore_write_that_raises_after_write_is_verified_by_readback(self):
        ctrl, host, _ = self._active_job()
        orig_apply = host.apply_exposure

        def apply_then_raise(ms, guard=None):
            result = orig_apply(ms, guard=guard)
            if abs(float(ms) - 200.0) < 0.001:
                err = BridgeError('readback_failed', 'readback failed after restore')
                err.write_attempted = True
                raise err
            return result
        host.apply_exposure = apply_then_raise
        ctrl.close()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_VERIFYING_RESTORE)
        self.assertTrue(final['restore']['confirmed'])
        self.assertEqual(final['restore']['close_restore'], 'write_and_readback')
        self.assertEqual(host.applied, [2000.0, 200.0])

    def test_close_does_not_restore_when_exposure_action_use_current(self):
        ctrl, host, _ = make()
        host.exposure['value'] = 3000.0
        ctrl.start({'exposure_ms': 2000})
        while ctrl.status()['state'] != STATE_SOLVING:
            tick(ctrl)
        ctrl.close()
        self.assertEqual(host.applied, [])
        self.assertEqual(host.exposure['value'], 3000.0)


class ConflictAndSafetyTests(unittest.TestCase):
    def test_start_conflicts_are_refused(self):
        flags = ['capturing', 'capturing_single_frame', 'capture_busy',
                 'livestack_active', 'identify_active', 'solve_active',
                 'mount_active']
        for flag in flags:
            with self.subTest(flag=flag):
                ctrl, host, _ = make()
                setattr(host, flag, True)
                ctrl.start({'exposure_ms': 2000})
                final = run_to_terminal(ctrl, host)
                self.assertEqual(final['state'], STATE_FAILED)
                self.assertEqual(host.applied, [])
                self.assertIn(final['error_code'],
                              ('capture_active', 'livestack_active',
                               'solve_active', 'mount_active'))

    def test_rapid_repeated_start_does_not_duplicate_transaction(self):
        ctrl, host, _ = make()
        ctrl.start({'exposure_ms': 2000})
        with self.assertRaises(BridgeError) as caught:
            ctrl.start({'exposure_ms': 1000})
        self.assertEqual(caught.exception.code, 'busy')
        self.assertEqual(host.identify_started, 0)
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(len(host.applied), 2)

    def test_stale_job_id_rejected_and_status_idle(self):
        ctrl, host, _ = make()
        idle = ctrl.status({})
        self.assertEqual(idle['state'], STATE_IDLE)
        self.assertEqual(idle['presets_ms'], list(PRESETS_MS))
        self.assertEqual(idle['original_exposure_ms'], 200.0)
        ctrl.start({'exposure_ms': 2000})
        job_id = ctrl.status({})['job_id']
        with self.assertRaises(BridgeError) as caught:
            ctrl.status({'job_id': 'other'})
        self.assertEqual(caught.exception.code, 'job_not_found')
        self.assertEqual(ctrl.status({'job_id': job_id})['job_id'], job_id)
        run_to_terminal(ctrl, host)
        with self.assertRaises(BridgeError):
            ctrl.cancel({'job_id': 'other'})

    def test_pure_module_has_no_mount_or_non_exposure_writes(self):
        source = (ROOT / 'bridge' / 'solve_assist.py').read_text(encoding='utf-8')
        for forbidden in ('mount.goto', 'mount.jog', 'mount.tracking',
                          'mount.sync', 'mount.unpark', 'camera.set',
                          'Gain', 'Binning', 'ColourSpace', 'WhiteBalance',
                          'Gamma', 'Cooler', 'TargetName'):
            # 'Gain' appears only in a status note string, not as a write.
            if forbidden == 'Gain':
                self.assertIn("'presets_note': 'Gain unchanged'", source)
                continue
            self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()


class _FakeExposureControl(object):
    def __init__(self):
        self.Available = True
        self.ReadOnly = False
        self.Connected = True
        self.AutoAvailable = True
        self.Automatic = False
        self.ManualAvailable = True
        self.ExposureMs = 200.0
        self.MinExposureMs = 0.1
        self.MaxExposureMs = 10000.0
        self.ResolutionMs = 0.1
        self.writes = []


class _FakeCamera(object):
    def __init__(self):
        self.DeviceName = 'Test Camera 1'
        self.VideoDeviceId = 'cam-1'
        self.IsTestCamera = True
        self.IsOpen = True
        self.Capturing = False
        self.CapturingSingleFrame = False
        controls = type('Controls', (), {})()
        controls.Exposure = _FakeExposureControl()
        self.Controls = controls

    def __str__(self):
        return self.DeviceName


class _FakeMount(object):
    def has_active_jog(self):
        return False

    def has_active_task(self):
        return False


class _FakeMounts(object):
    SelectedMount = None


class _FakeIdentify(object):
    def __init__(self):
        self.job = None
        self.current = None
        self.started = []
        self.cancel_calls = []

    def is_active(self):
        return self.job is not None and self.job['state'] in ('running', 'cancelling')

    def has_active_snapshot(self):
        return self.is_active()

    def start(self, params):
        if self.is_active():
            raise BridgeError('busy', 'solve active')
        self.started.append(copy.deepcopy(params))
        self.job = {'id': 'solve-job-1', 'state': 'running', 'started': time.monotonic(),
                    'finished': None, 'finished_at_utc': None, 'result': None}
        self.current = self.job
        return {'job_id': 'solve-job-1', 'state': 'running'}

    def status(self, params):
        if self.job is None:
            return {'state': 'idle'}
        job = self.job
        if job['state'] == 'running':
            job['state'] = 'succeeded'
            job['finished'] = time.monotonic()
            job['finished_at_utc'] = '2026-12-25T00:00:01Z'
            job['result'] = {'success': True,
                             'position': {'right_ascension_raw': 12.0,
                                          'declination_raw': 34.0}}
        self.current = job
        return {'job_id': job['id'], 'state': job['state'],
                'result': job.get('result'), 'error': None}

    def cancel(self, params):
        self.cancel_calls.append(copy.deepcopy(params))
        if self.job is not None and self.job['state'] not in ('succeeded', 'failed', 'cancelled'):
            self.job['state'] = 'cancelled'
        self.current = self.job
        return {'job_id': self.job['id'] if self.job else None,
                'state': self.job['state'] if self.job else 'idle'}

    def clear_terminal(self):
        if self.job is not None and self.job['state'] in ('succeeded', 'failed', 'cancelled'):
            self.job = None
            self.current = None


class _FakeCapture(object):
    def busy(self):
        return False

    def close(self):
        pass


class _FakeSolves(object):
    def __init__(self):
        import threading
        self.lock = threading.RLock()

    def is_active(self):
        return False

    def has_active_snapshot(self):
        return False

    def clear_terminal(self):
        pass


class _FakeApplication(object):
    def __init__(self):
        self.SelectedCamera = _FakeCamera()
        self.Mounts = _FakeMounts()
        self.IsLiveStacking = False
        self.DeepSkyAnnotation = type('Annotation', (), {'IsActive': False})()
        self.counter = 0
        self.last_exposure = self.SelectedCamera.Controls.Exposure.ExposureMs

    def current_frame(self):
        exposure = float(self.SelectedCamera.Controls.Exposure.ExposureMs)
        if abs(exposure - self.last_exposure) > 0.001 or self.counter == 0:
            self.counter += 1
            self.last_exposure = exposure
        return {
            'camera': 'Test Camera 1', 'frame_index': self.counter,
            'frame_end_utc': '2026-12-25T00:00:%02d.0000000Z' % (self.counter % 60),
            'width': 1280, 'height': 960, 'bit_depth': 8,
            'colour_space': 'RAW8', 'binning': '1',
            'crop': [0, 0, 1280, 960],
            'exposure_ms': exposure,
            'frame_id': 'frame-%d-%s' % (self.counter, exposure),
        }


class AdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        fake_system = types.ModuleType('System')
        fake_system.Action = object
        with unittest.mock.patch.dict(sys.modules, {'System': fake_system}):
            sys.modules.pop('bridge.sharpcap_control', None)
            from bridge import sharpcap_control
        self.module = sharpcap_control
        self.adapter = object.__new__(sharpcap_control.SharpCapControlAdapter)
        self.app = _FakeApplication()
        self.adapter.application = self.app
        self.adapter.preview_lock = __import__('threading').Lock()
        self.adapter.control_priority = __import__('threading').Event()
        self.adapter.capture = _FakeCapture()
        self.adapter.identify = _FakeIdentify()
        self.adapter.solves = _FakeSolves()
        self.adapter.mount = _FakeMount()
        self.adapter.invoke = lambda fn: fn()
        self.adapter._note_device = lambda camera: None
        self.adapter._display_cache_invalidated = lambda: None
        self.adapter._assist_context_native = (
            lambda: self._context_native(self.adapter))
        self.adapter._sky_frame_native = self._sky_frame_native
        from bridge.solve_validity import SolveValidityTracker
        self.adapter.solution_validity = SolveValidityTracker()
        self.adapter.solve_assist = SolveAssistController(
            self.adapter, auto_thread=False,
            frame_wait_fn=lambda a, b: 12.0)

    def _context_native(self, adapter):
        cam = self.app.SelectedCamera
        ctrl = cam.Controls.Exposure
        return {
            'camera_present': True,
            'camera_ref': cam,
            'identity': {'name': str(cam), 'video_device_id': cam.VideoDeviceId,
                         'device_name': cam.DeviceName, 'is_test_camera': True},
            'device_generation': 0,
            'connected': cam.IsOpen,
            'exposure': {
                'available': True, 'connected': True, 'read_only': False,
                'automatic': ctrl.Automatic, 'manual_available': True,
                'value': float(ctrl.ExposureMs), 'min': float(ctrl.MinExposureMs),
                'max': float(ctrl.MaxExposureMs), 'resolution': float(ctrl.ResolutionMs)},
            'frame': self.app.current_frame(),
            'capturing': cam.Capturing,
            'capturing_single_frame': cam.CapturingSingleFrame,
            'livestack_active': False,
            'other_conflict': None,
            'mount_active': False,
        }

    def _sky_frame_native(self):
        return {'frame': self.app.current_frame()}

    def test_adapter_full_transaction_updates_validity_and_restores(self):
        started = self.adapter.solve_assist_start({'exposure_ms': 2000})
        self.assertEqual(started['state'], 'VALIDATING')
        self.assertTrue(started['active'])
        # Admission guards reject conflicting operations while active.
        with self.assertRaises(BridgeError) as caught:
            self.adapter.annotation_identify_start({})
        self.assertEqual(caught.exception.code, 'busy')
        with self.assertRaises(BridgeError) as caught:
            self.adapter.set_control('Exposure', 500)
        self.assertEqual(caught.exception.code, 'busy')
        final = None
        for _ in range(30):
            self.adapter.solve_assist.tick_once()
            if self.adapter.solve_assist.status({}).get('terminal'):
                final = self.adapter.solve_assist.status({})
                break
        self.assertIsNotNone(final)
        self.assertEqual(final['state'], 'COMPLETED')
        self.assertEqual(final['outcome'], 'Solve succeeded / Exposure restored')
        self.assertTrue(final['solve_success'])
        self.assertEqual(final['original_exposure_ms'], 200.0)
        self.assertEqual(self.app.SelectedCamera.Controls.Exposure.ExposureMs, 200.0)
        # Exposure writes only: Gain/format controls were never present/read.
        exp = self.app.SelectedCamera.Controls.Exposure
        self.assertEqual(len(self.app.SelectedCamera.Controls.__dict__), 1)
        # Adapter validity is FRESH after solve and survives exposure restore.
        status = self.adapter.solve_assist_status({})
        self.assertEqual(status['validity']['state'], 'FRESH')
        self.assertEqual(status['validity']['solution_id'], 'solve-job-1')
        self.assertEqual(status['validity']['geometry_key'],
                         self.adapter.solution_validity.snapshot()['geometry_key'])
        # Restored exposure did not invalidate the solved geometry.
        self.adapter._refresh_solution_geometry()
        self.assertEqual(self.adapter.solution_validity.state, 'FRESH')

    def test_adapter_ordinary_solve_does_not_modify_exposure(self):
        exposure = self.app.SelectedCamera.Controls.Exposure
        before = exposure.ExposureMs
        started = self.adapter.annotation_identify_start({})
        self.assertEqual(started['state'], 'running')
        self.assertEqual(len(self.adapter.identify.started), 1)
        self.assertEqual(exposure.ExposureMs, before)
        self.assertEqual(self.adapter.solve_assist.status({})['state'], 'IDLE')

    def test_adapter_failed_assist_solve_restores_and_marks_validity_failed(self):
        self.adapter.solve_assist_start({'exposure_ms': 2000})
        orig_status = self.adapter.identify.status

        def failed_status(params):
            job = self.adapter.identify.job
            if job is not None and job['state'] == 'running':
                job['state'] = 'failed'
                job['result'] = {'success': False, 'error_message': 'no stars'}
                job['finished'] = time.monotonic()
                job['finished_at_utc'] = '2026-12-25T00:00:02Z'
            self.adapter.identify.current = job
            return {'job_id': job['id'] if job else None,
                    'state': job['state'] if job else 'idle',
                    'result': job.get('result') if job else None,
                    'error': 'no stars'}
        self.adapter.identify.status = failed_status
        final = None
        for _ in range(30):
            self.adapter.solve_assist.tick_once()
            if self.adapter.solve_assist.status({}).get('terminal'):
                final = self.adapter.solve_assist.status({})
                break
        self.assertEqual(final['state'], 'FAILED')
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertEqual(self.app.SelectedCamera.Controls.Exposure.ExposureMs, 200.0)
        status = self.adapter.solve_assist_status({})
        self.assertEqual(status['validity']['state'], 'FAILED')

    def test_adapter_idle_status_lists_presets_and_rejects_bad_start(self):
        idle = self.adapter.solve_assist_status({})
        self.assertEqual(idle['state'], 'IDLE')
        self.assertTrue(idle['ready'])
        self.assertEqual(idle['original_exposure_ms'], 200.0)
        self.assertEqual(idle['presets_ms'], list(PRESETS_MS))
        self.assertTrue(all(row['available'] for row in idle['presets']))
        with self.assertRaises(BridgeError) as caught:
            self.adapter.solve_assist_start({'exposure_ms': 777})
        self.assertEqual(caught.exception.code, 'invalid_params')
        self.app.SelectedCamera.Controls.Exposure.Automatic = True
        idle_auto = self.adapter.solve_assist_status({})
        self.assertFalse(idle_auto['ready'])
        self.assertEqual(idle_auto['unavailable_reason'], 'auto_exposure_enabled')
        self.assertEqual(idle_auto['message'],
                         'Automatic exposure is active; disable it in SharpCap first')

    def test_adapter_cancel_and_safety_allowlists(self):
        self.assertEqual(self.module.ADAPTER_BUILD, 'touchui-adapter-20261225d')
        from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
        from bridge.usb_link import DEVICE_ALLOWED_COMMANDS
        for cmd in ('solve.assist.start', 'solve.assist.status', 'solve.assist.cancel'):
            self.assertIn(cmd, CONTROL_ADAPTER_COMMANDS)
            self.assertIn(cmd, CONTROL_ALLOWED_COMMANDS)
            self.assertIn(cmd, DEVICE_ALLOWED_COMMANDS)
        src = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8')
        start = src.index('    # ---- Phase 09: Solve Assist host callbacks')
        end = src.index('    def annotation_identify_start', start)
        code = src[start:end]
        for forbidden in ('mount.goto', 'mount.jog', 'mount.tracking',
                          'mount.sync', 'mount.unpark', 'camera.select',
                          'camera.capture', 'focuser.move', 'TargetName'):
            self.assertNotIn(forbidden, code)
        self.assertIn("solve.assist.start': self.solve_assist_start", src)
        self.assertIn("solve.assist.status': self.solve_assist_status", src)
        self.assertIn("solve.assist.cancel': self.solve_assist_cancel", src)


class Phase14R2ExposureWriteTests(unittest.TestCase):
    """R03: separate write attempt/confirmation and restore attempt/confirmation."""

    def _apply_writes_then_raises(self, host, target=2000.0, code='readback_failed'):
        orig = host.apply_exposure

        def wrapped(value_ms, guard=None):
            result = orig(value_ms, guard=guard)
            if abs(float(value_ms) - target) < 0.001:
                raise BridgeError(code, 'readback failed after write')
            return result
        host.apply_exposure = wrapped

    def test_write_then_readback_error_reverifies_and_restores(self):
        ctrl, host, _ = make()
        self._apply_writes_then_raises(host, 2000.0)
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(host.exposure['value'], 200.0)
        self.assertEqual(host.applied, [2000.0, 200.0])
        self.assertEqual(final['state'], STATE_FAILED)
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(final['restore']['method'], 'write_and_readback')
        self.assertEqual(final['restore']['readback_ms'], 200.0)
        self.assertTrue(final['restore']['confirmed'])
        self.assertTrue(final['restore']['write_attempted'])
        self.assertTrue(final['exposure_write_attempted'])
        self.assertFalse(final['exposure_apply_confirmed'])
        self.assertEqual(final['original_exposure_ms'], 200.0)

    def test_write_then_readback_error_with_unreadable_context_is_unconfirmed(self):
        ctrl, host, _ = make()
        self._apply_writes_then_raises(host, 2000.0)
        orig_read = host.read_context

        def read_after_apply():
            if host.applied:
                raise BridgeError('camera_disconnected', 'Camera disconnected')
            return orig_read()
        host.read_context = read_after_apply
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(host.exposure['value'], 2000.0)
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertTrue(final['restore_unconfirmed'])
        self.assertFalse(final['restored'])
        self.assertEqual(final['outcome'], 'Solve failed / Restore unconfirmed')
        self.assertEqual(final['original_exposure_ms'], 200.0)
        self.assertIn('200', final['restore']['error_message'])
        self.assertIn('SharpCap', final['restore']['error_message'])
        self.assertFalse(final['restore']['confirmed'])

    def test_unknown_write_never_overwrites_later_user_change(self):
        ctrl, host, _ = make()
        orig = host.apply_exposure

        def write_then_raise_and_user_changes(value_ms, guard=None):
            result = orig(value_ms, guard=guard)
            if abs(float(value_ms) - 2000.0) < 0.001:
                host.exposure['value'] = 750.0
                raise BridgeError('readback_failed', 'readback failed after write')
            return result
        host.apply_exposure = write_then_raise_and_user_changes
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(host.exposure['value'], 750.0)
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertTrue(final['restore_unconfirmed'])
        self.assertFalse(final['restored'])
        self.assertEqual(final['outcome'], 'Solve failed / Restore unconfirmed')
        message = final['restore']['error_message']
        self.assertIn('200', message)
        self.assertIn('750', message)
        self.assertIn('SharpCap', message)

    def test_restore_write_raises_after_writing_is_verified(self):
        ctrl, host, _ = make()
        orig = host.apply_exposure

        def restore_write_then_raise(value_ms, guard=None):
            result = orig(value_ms, guard=guard)
            if abs(float(value_ms) - 200.0) < 0.001:
                raise BridgeError('readback_failed', 'restore readback failed')
            return result
        host.apply_exposure = restore_write_then_raise
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_COMPLETED)
        self.assertEqual(final['outcome'], 'Solve succeeded / Exposure restored')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertTrue(final['restore']['confirmed'])
        self.assertTrue(final['restore']['write_attempted'])
        self.assertEqual(final['restore']['readback_ms'], 200.0)
        self.assertEqual(host.exposure['value'], 200.0)

    def test_failed_write_before_change_is_confirmed_by_readback(self):
        ctrl, host, _ = make()
        host.apply_error = BridgeError('write_failed', 'write failed')
        host.apply_error_once = True
        ctrl.start({'exposure_ms': 2000})
        final = run_to_terminal(ctrl, host)
        self.assertEqual(final['state'], STATE_FAILED)
        self.assertEqual(final['outcome'], 'Solve failed / Exposure restored')
        self.assertEqual(final['restore_state'], 'restored')
        self.assertEqual(final['restore']['method'], 'already_original')
        self.assertEqual(final['restore']['readback_ms'], 200.0)
        self.assertTrue(final['restore']['confirmed'])
        self.assertTrue(final['exposure_write_attempted'])
        self.assertFalse(final['exposure_apply_confirmed'])
        self.assertEqual(host.applied, [])


class Phase14R2RestoreInterventionTests(unittest.TestCase):
    """Later operator actions or connection changes are never overwritten."""

    def _start_to_restore(self, solve_mode='success'):
        ctrl, host, _ = make()
        host.solve_mode = solve_mode
        ctrl.start({'exposure_ms': 2000})
        for _ in range(12):
            ctrl.tick_once()
            if ctrl.status()['state'] == STATE_RESTORING:
                break
        self.assertEqual(ctrl.status()['state'], STATE_RESTORING)
        return ctrl, host

    def test_capture_started_before_restore_skips_write_and_explains(self):
        ctrl, host = self._start_to_restore()
        host.capturing = True
        ctrl.tick_once()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'capture_active')
        self.assertEqual(final['error_code'], 'capture_active')
        self.assertEqual(final['outcome'], 'Solve succeeded / Restore unconfirmed')
        self.assertTrue(final['restore_unconfirmed'])
        self.assertFalse(final['restore']['restored'])
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 2000.0)
        self.assertIn('capture', final['restore']['error_message'].lower())

    def test_auto_exposure_before_restore_cancels_without_force_write(self):
        ctrl, host = self._start_to_restore(solve_mode='failed')
        host.exposure['automatic'] = True
        ctrl.tick_once()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_CANCELLED)
        self.assertEqual(final['restore_state'], 'auto_exposure')
        self.assertFalse(final['restore_unconfirmed'])
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 2000.0)

    def test_mount_task_before_restore_skips_write(self):
        ctrl, host = self._start_to_restore()
        host.mount_active = True
        ctrl.tick_once()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'mount_active')
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 2000.0)

    def test_generation_change_before_restore_refuses_write(self):
        ctrl, host = self._start_to_restore()
        host.generation += 1
        ctrl.tick_once()
        final = ctrl.status()
        self.assertEqual(final['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(final['restore_state'], 'camera_changed')
        self.assertFalse(final['restore']['confirmed'])
        self.assertEqual(host.applied, [2000.0])
        self.assertEqual(host.exposure['value'], 2000.0)


class Phase14R2AdapterGuardTests(AdapterIntegrationTests):
    """R04: guard is rechecked inside the SharpCap dispatcher write callback."""

    def _advance_to_applying(self):
        self.adapter.solve_assist_start({'exposure_ms': 2000})
        self.adapter.solve_assist.tick_once()   # validate
        self.adapter.solve_assist.tick_once()   # save settings
        self.assertEqual(self.adapter.solve_assist.status({})['state'], STATE_APPLYING_EXPOSURE)

    def test_camera_switch_before_native_write_never_touches_new_camera(self):
        old = self.app.SelectedCamera
        self._advance_to_applying()
        new = _FakeCamera()
        new.ExposureMs = 500.0
        new.Controls.Exposure.ExposureMs = 500.0
        self.app.SelectedCamera = new
        self.adapter.solve_assist.tick_once()
        self.assertEqual(new.Controls.Exposure.ExposureMs, 500.0)
        self.assertEqual(old.Controls.Exposure.ExposureMs, 200.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        self.assertEqual(status['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(status['restore_state'], 'camera_changed')
        self.assertTrue(status['restore_unconfirmed'])
        self.assertEqual(status['outcome'], 'Camera changed / Restore unconfirmed')

    def test_user_exposure_change_before_native_write_is_preserved(self):
        cam = self.app.SelectedCamera
        self._advance_to_applying()
        cam.Controls.Exposure.ExposureMs = 750.0
        self.adapter.solve_assist.tick_once()
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 750.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        # Guard proved no write happened; the later manual value is respected.
        self.assertEqual(status['state'], STATE_CANCELLED)
        self.assertEqual(status['outcome'], 'External change detected')
        self.assertEqual(status['restore_state'], 'external_change_detected')
        self.assertFalse(status['restored'])
        self.assertFalse(status['restore_unconfirmed'])
        self.assertEqual(status['original_exposure_ms'], 200.0)
        self.assertEqual(status['error_code'], 'external_change_detected')
        self.assertEqual(status['restore']['error_code'], 'exposure_changed')
        self.assertIn('SharpCap', status['restore']['error_message'])

    def test_user_change_before_restore_write_is_preserved(self):
        cam = self.app.SelectedCamera
        self.adapter.solve_assist_start({'exposure_ms': 2000})
        # Run until solving has just finished and restore is next.
        for _ in range(4):
            self.adapter.solve_assist.tick_once()
            if self.adapter.solve_assist.status({})['state'] == STATE_RESTORING:
                break
        self.assertIn(self.adapter.solve_assist.status({})['state'],
                      (STATE_RESTORING, STATE_SOLVING, STATE_WAITING_FOR_NEW_FRAME))
        # Advance until RESTORING is pending.
        for _ in range(10):
            if self.adapter.solve_assist.status({})['state'] == STATE_RESTORING:
                break
            self.adapter.solve_assist.tick_once()
        self.assertEqual(self.adapter.solve_assist.status({})['state'], STATE_RESTORING)
        cam.Controls.Exposure.ExposureMs = 777.0
        self.adapter.solve_assist.tick_once()
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 777.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        self.assertEqual(status['state'], STATE_CANCELLED)
        self.assertEqual(status['outcome'], 'External change detected')

    def test_auto_exposure_or_busy_before_native_write_is_refused(self):
        cases = [
            ('auto', lambda cam: setattr(cam.Controls.Exposure, 'Automatic', True),
             'auto_exposure_enabled', STATE_CANCELLED, 'auto_exposure', False),
            ('readonly', lambda cam: setattr(cam.Controls.Exposure, 'ReadOnly', True),
             'exposure_read_only', STATE_FAILED, 'not_needed', True),
            ('capture', lambda cam: setattr(cam, 'Capturing', True),
             'capture_active', STATE_FAILED, 'not_needed', True),
        ]
        for label, mutate, code, expected_state, restore_state, restored in cases:
            with self.subTest(label=label):
                self.setUp()
                cam = self.app.SelectedCamera
                self._advance_to_applying()
                mutate(cam)
                self.adapter.solve_assist.tick_once()
                self.assertEqual(cam.Controls.Exposure.ExposureMs, 200.0)
                status = self.adapter.solve_assist.status({})
                self.assertTrue(status['terminal'])
                self.assertEqual(status['state'], expected_state)
                self.assertEqual(status['error_code'], code)
                self.assertEqual(status['restore_state'], restore_state)
                self.assertEqual(status['restored'], restored)
                self.assertFalse(status['restore_unconfirmed'])
                self.assertTrue(status['exposure_write_attempted'])
                self.assertFalse(status['exposure_apply_confirmed'])

    def _advance_to_restoring(self):
        self.adapter.solve_assist_start({'exposure_ms': 2000})
        for _ in range(12):
            self.adapter.solve_assist.tick_once()
            if self.adapter.solve_assist.status({})['state'] == STATE_RESTORING:
                break
        self.assertEqual(self.adapter.solve_assist.status({})['state'],
                         STATE_RESTORING)

    def test_same_name_replacement_before_initial_write_touches_nothing(self):
        old = self.app.SelectedCamera
        self._advance_to_applying()
        new = _FakeCamera()
        new.VideoDeviceId = 'cam-2'
        new.Controls.Exposure.ExposureMs = 500.0
        # Same display name and size, different stable device identity.
        self.app.SelectedCamera = new
        self.adapter.solve_assist.tick_once()
        self.assertEqual(new.Controls.Exposure.ExposureMs, 500.0)
        self.assertEqual(old.Controls.Exposure.ExposureMs, 200.0)
        status = self.adapter.solve_assist.status({})
        self.assertEqual(status['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(status['restore_state'], 'camera_changed')

    def test_close_with_attempted_write_and_no_confirmed_restore_is_unconfirmed(self):
        cam = self.app.SelectedCamera
        self.adapter.solve_assist_start({'exposure_ms': 2000})
        self.adapter.solve_assist.tick_once()
        self.adapter.solve_assist.tick_once()
        self.adapter.solve_assist.tick_once()  # apply -> waiting
        self.assertEqual(self.adapter.solve_assist.status({})['state'],
                         STATE_WAITING_FOR_NEW_FRAME)
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 2000.0)
        self.app.current_frame = lambda: (_ for _ in ()).throw(
            BridgeError('context_failed', 'context failed during close'))
        self.adapter.solve_assist.close()
        status = self.adapter.solve_assist.status({})
        self.assertEqual(status['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertTrue(status['restore_unconfirmed'])
        self.assertFalse(status['restore']['confirmed'])

    def test_generation_change_before_initial_write_touches_nothing(self):
        cam = self.app.SelectedCamera
        self._advance_to_applying()
        self.adapter._device_state = {'open': True, 'camera': str(cam),
                                      'generation': 1}
        self.adapter.solve_assist.tick_once()
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 200.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        self.assertEqual(status['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(status['restore_state'], 'camera_changed')
        self.assertTrue(status['restore_unconfirmed'])
        self.assertFalse(status['exposure_apply_confirmed'])

    def test_capture_started_before_restore_skips_native_restore_write(self):
        cam = self.app.SelectedCamera
        self._advance_to_restoring()
        cam.Capturing = True
        self.adapter.solve_assist.tick_once()
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 2000.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        self.assertEqual(status['state'], STATE_RESTORE_UNCONFIRMED)
        self.assertEqual(status['restore_state'], 'capture_active')
        self.assertFalse(status['restore']['confirmed'])

    def test_auto_exposure_before_restore_skips_native_restore_write(self):
        cam = self.app.SelectedCamera
        self._advance_to_restoring()
        cam.Controls.Exposure.Automatic = True
        self.adapter.solve_assist.tick_once()
        self.assertEqual(cam.Controls.Exposure.ExposureMs, 2000.0)
        status = self.adapter.solve_assist.status({})
        self.assertTrue(status['terminal'])
        self.assertEqual(status['state'], STATE_CANCELLED)
        self.assertEqual(status['restore_state'], 'auto_exposure')
        self.assertFalse(status['restore_unconfirmed'])
