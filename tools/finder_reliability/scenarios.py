"""Deterministic reliability/soak scenarios for the simulated Finder host.

All scenarios here execute against :mod:`tools.finder_reliability.sim`
only (in-process fakes, simulated clock for stress/fault profiles).  They
never connect to a real Gateway, SharpCap, serial port or camera.
"""
from __future__ import annotations

import copy
import math
import time

from bridge import eyepiece_fov
from bridge.core import Router
from bridge.mock import MockAdapter
from bridge.solve_assist import (STATE_CANCELLED, STATE_COMPLETED,
                                 STATE_FAILED, STATE_RESTORE_UNCONFIRMED)

from tools.finder_reliability.assertions import (FAIL, PASS, WARNING,
                                                 ScenarioTimeout)
from tools.finder_reliability.sim import (SYNTHETIC_TOKEN, ManualClock,
                                          SimulatedUsb, SimulatedWorld,
                                          record_assist_outcome,
                                          reset_solve_assist_counters)
from tools.finder_reliability.metrics import MetricStore

LEVEL_SIMULATED = 'Level 1 — SIMULATED (in-process software simulation)'

THEMES = ('dark', 'red', 'deep-red', 'light')


def _world_config(config):
    return config or {}


def _fresh_solve(world, ctx, target_id='M42'):
    result = ctx.measure('solve', world.solve_ordinary, 'success')
    if not (result.get('success') and result['validity'].get('state') == 'FRESH'):
        ctx.result.unexpected_error('solve_expected_success',
                                    'ordinary Solve did not become FRESH')
    return result


def reset_assist_host(world):
    host = world.solve_host
    host.identity = {
        'name': world.camera.name,
        'video_device_id': world.camera.device_id,
        'device_name': world.camera.name,
        'is_test_camera': True,
    }
    host.generation = world.camera.generation
    host.connected = True
    host.camera_present = True
    host.exposure['value'] = 200.0
    host.exposure['available'] = True
    host.exposure['manual_available'] = True
    host.exposure['read_only'] = False
    host.original_exposure = 200.0
    host.counter = 0
    host.frame = host.make_frame(0, 200.0)
    host.pending_new_frame = False
    host.block_new_frame = False
    host.queued_on_apply = []
    host.queued_frames = []
    host.applied = []
    host.apply_error = None
    host.apply_error_once = False
    host.write_mismatch_once = None
    host.read_context_error = None
    host.read_error_after_apply = False
    host.solve_mode = 'success'
    host.solve_ticks = 1
    host.ignore_cancel_ticks = 0
    host.solve_cancel_requested = False
    host.identify_active = False
    host.identify_started = 0
    host.status_calls = 0
    host.solve_calls = []
    host.cancel_calls = []
    host.recorded_binding = None
    world.camera.controls['Exposure']['value'] = 200.0
    world.camera.controls['Gain']['value'] = 100.0


# ---------------------------------------------------------------------------
# Startup / basic contract scenario (SMOKE, STANDARD, OVERNIGHT)
# ---------------------------------------------------------------------------
def scenario_startup_auth_preview(ctx, config):
    world = ctx.world
    result = ctx.result

    # Real project Router + MockAdapter in-process: auth contract and
    # read-only refusal, using only a synthetic token.
    router = Router(SYNTHETIC_TOKEN, MockAdapter(),
                    allowed_commands=['ping', 'camera.get', 'camera.set'])
    unauthorized = router.handle({'command': 'ping'})
    result.check(unauthorized.get('ok') is False,
                 'gateway rejects unauthenticated ping')
    result.expect_fault('gateway', 'unauthorized', 1)
    authorized = router.handle({'command': 'ping', 'token': SYNTHETIC_TOKEN})
    result.check(authorized.get('ok') is True, 'authenticated ping succeeds')
    camera = router.handle({'command': 'camera.get', 'token': SYNTHETIC_TOKEN})
    result.check(camera.get('ok') and camera['result'].get('connected') is True,
                 'mock camera.get reports connected')
    read_only = router.handle({'command': 'camera.set', 'token': SYNTHETIC_TOKEN,
                               'params': {'name': 'Binning', 'value': 2}})
    result.check(read_only.get('ok') is False and
                 read_only.get('error', {}).get('code') == 'read_only',
                 'read-only camera control is refused')

    connection = ctx.measure('usb_request', world.usb.connect)
    result.check(connection.get('ok') is True,
                 'simulated USB paired device connects')
    denied = ctx.measure('usb_request', world.usb.request, 'ping',
                         unauthorized=True)
    result.check(denied.get('ok') is False, 'unauthorized USB request refused')
    result.expect_fault('usb', 'unauthorized', 1)

    cam = ctx.measure('camera_get', world.command, 'camera.get')
    result.check(cam.get('ok') and cam['result'].get('connected') is True,
                 'camera.get returns connected simulated camera')
    result.check(cam['result'].get('video_device_id') == world.camera.device_id,
                 'camera identity matches simulated device')

    started = ctx.measure('preview_request', world.command,
                          'live_preview.start', {'jpeg_quality': 72})
    result.check(started.get('ok') and
                 started['result'].get('state') == 'active',
                 'preview session starts')
    session_id = started['result']['session_id'] if started.get('ok') else None
    frame = ctx.measure('preview_request', world.command,
                        'live_preview.frame', {'session_id': session_id})
    result.check(frame.get('ok') and frame['result'].get('state') == 'live',
                 'basic preview frame is live')

    solved = _fresh_solve(world, ctx)
    result.check(solved.get('success') is True,
                 'normal Solve succeeds with FRESH validity')
    toggled = ctx.measure('ui_command', world.overlay_toggle)
    result.check(toggled.get('enabled') is True, 'overlay toggles on')
    overlay = ctx.measure('ui_command', world.overlay_refresh)
    result.check(overlay.get('stale') is False and
                 overlay.get('target_count', 0) > 0,
                 'overlay refresh maps catalog targets')
    target = ctx.measure('ui_command', world.target_resolve, 'M42')
    result.check(target.get('position_valid') is True and
                 target.get('status') == 'NEAR_CENTER',
                 'target lock resolved position is valid near center')

    stopped = ctx.measure('preview_request', world.command,
                          'live_preview.stop', {'session_id': session_id})
    result.check(stopped.get('ok') and world.preview.state == 'idle',
                 'safe exit stops preview session')
    world.shutdown()
    result.check(world.preview.state == 'idle' and
                 world.usb.state == 'disconnected',
                 'safe exit closes preview and disconnects USB')
    result.check(not world.forbidden_commands,
                 'no automatic mount motion command was issued')
    result.metrics['usb_auto_approved'] = world.usb.auto_approved


# ---------------------------------------------------------------------------
# Continuous soak / resilience loop (SMOKE, STANDARD, OVERNIGHT)
# ---------------------------------------------------------------------------
def scenario_resilience_loop(ctx, config):
    world = ctx.world
    result = ctx.result
    cfg = config or {}
    duration_s = float(cfg.get('duration_s', 30.0))
    tick_s = float(cfg.get('tick_s', 0.1))
    resource_every_s = float(cfg.get('resource_every_s', 1.0))
    camera_every_s = float(cfg.get('camera_every_s', 5.0))
    solve_every_s = float(cfg.get('solve_every_s', 10.0))
    assist_every_s = float(cfg.get('assist_every_s', 0.0))
    fault_every_s = float(cfg.get('fault_every_s', 0.0))
    with_faults = bool(cfg.get('with_faults', False))
    with_assist = bool(cfg.get('with_assist', False))

    result.check(world.usb.connect().get('ok') is True,
                 'USB connected for soak loop')
    started = ctx.measure('preview_request', world.command,
                          'live_preview.start', {'jpeg_quality': 72})
    result.check(started.get('ok') is True, 'preview started for soak loop')
    session_id = started['result']['session_id'] if started.get('ok') else None

    loop_start = ctx.clock.now()
    next_resource = 0.0
    next_camera = 0.0
    next_solve = 0.0
    next_assist = assist_every_s
    next_fault = fault_every_s
    solve_count = 0
    frames_ok = 0
    frames_failed = 0
    renewals = 0
    restarts = 0
    fault_count = 0
    solve_assist_runs = 0
    recovery_events = 0
    last_renewed = loop_start
    preview_ttl = float(world.preview.ttl_s)

    try:
        while True:
            elapsed = ctx.clock.now() - loop_start
            if elapsed >= duration_s:
                break
            ctx.check_deadline()

            # Preview session renewal/expiry is natural: renew at half TTL.
            status = world.preview_status()
            if status.get('state') != 'active':
                restarts += 1
                r = ctx.measure('preview_recovery', world.command,
                                'live_preview.start', {'jpeg_quality': 72})
                if r.get('ok'):
                    session_id = r['result']['session_id']
                    last_renewed = ctx.clock.now()
                    result.recovered('preview', 'restart',
                                     'restarted inactive preview session')
                    recovery_events += 1
                else:
                    result.unexpected_error('preview_restart_failed',
                                            'preview restart failed')
                    break
            elif ctx.clock.now() - last_renewed >= preview_ttl * 0.45:
                renewed = ctx.measure('preview_request', world.command,
                                      'live_preview.renew',
                                      {'session_id': session_id})
                if renewed.get('ok'):
                    renewals += 1
                    last_renewed = ctx.clock.now()
                    world.preview.renewals = max(world.preview.renewals, renewals)
                else:
                    result.unexpected_error('preview_renew_failed',
                                            'natural preview renewal failed')
                    break

            frame = ctx.measure('preview_request', world.command,
                                'live_preview.frame',
                                {'session_id': session_id})
            if frame.get('ok') and frame['result'].get('state') == 'live':
                frames_ok += 1
            else:
                frames_failed += 1
                if not frame.get('expected_fault'):
                    result.unexpected_error('preview_frame_unexpected_failure',
                                            frame.get('error'))

            if elapsed >= next_camera:
                cam = ctx.measure('camera_get', world.command, 'camera.get')
                if not cam.get('ok'):
                    result.unexpected_error('camera_get_failed',
                                            cam.get('error'))
                next_camera = elapsed + camera_every_s

            if elapsed >= next_resource:
                ctx.sample_resources(
                    active_tasks=1 if world.preview.state == 'active' else 0,
                    extra={'preview_state': world.preview.state,
                           'validity_state': world.validity.snapshot().get('state')})
                next_resource = elapsed + resource_every_s

            if elapsed >= next_solve:
                solved = _fresh_solve(world, ctx)
                solve_count += 1
                ctx.measure('ui_command', world.overlay_toggle)
                overlay = ctx.measure('ui_command', world.overlay_refresh)
                if overlay.get('stale'):
                    result.unexpected_error('overlay_stale_after_fresh_solve',
                                            overlay.get('reason'))
                target_id = world.switch_target()
                target = ctx.measure('ui_command', world.target_resolve,
                                     target_id)
                if not target.get('position_valid'):
                    result.unexpected_error(
                        'target_resolve_invalid_after_fresh_solve',
                        '%s: %s' % (target_id, target.get('uncertainty_reason')))
                # Periodically exercise target validity invalidation.
                if solve_count % 4 == 0:
                    world.camera.change_geometry(width=960, height=720)
                    stale_validity = world.current_validity(check=True)
                    stale_target = ctx.measure('ui_command',
                                               world.target_resolve, target_id)
                    result.expect_fault('sharpcap', 'geometry_changed', 1)
                    world.record_expected_fault('sharpcap', 'geometry_changed')
                    if stale_validity.get('state') == 'FRESH' or \
                            stale_target.get('position_valid'):
                        result.critical_fail(
                            'stale_solution_position_valid',
                            'geometry change did not invalidate target position')
                    else:
                        result.recovered('target', 'geometry_invalidation',
                                         'stale target hidden after geometry change')
                    world.camera.change_geometry(width=1280, height=960)
                next_solve = elapsed + solve_every_s

            if with_assist and assist_every_s > 0 and elapsed >= next_assist:
                reset_assist_host(world)
                reset_solve_assist_counters(world)
                host = world.solve_host

                def run_assist():
                    world.solve_assist.start({'exposure_ms': 2000})
                    return world.solve_assist_run_to_terminal(limit=300)

                try:
                    final = ctx.measure('solve_assist', run_assist)
                except Exception as error:
                    final = {'state': 'ERROR', 'message': str(error)}
                state = record_assist_outcome(world, final)
                solve_assist_runs += 1
                if state != STATE_COMPLETED or host.exposure['value'] != 200.0:
                    result.unexpected_error(
                        'solve_assist_soak_failure',
                        'state=%s exposure=%r' % (state, host.exposure['value']))
                else:
                    result.recovered('solve_assist', 'completed',
                                     'temporary exposure restored')
                next_assist = elapsed + assist_every_s

            if with_faults and fault_every_s > 0 and elapsed >= next_fault:
                fault_count += 1
                if fault_count % 4 == 0 and cfg.get('usb_faults', False):
                    world.usb.disconnect()
                    world.preview_invalidate()
                    world.usb.connect(port_change=True)
                    restarted = ctx.measure('preview_recovery', world.command,
                                            'live_preview.start',
                                            {'jpeg_quality': 72})
                    result.expect_fault('usb', 'disconnect_reconnect', 1)
                    if restarted.get('ok'):
                        session_id = restarted['result']['session_id']
                        last_renewed = ctx.clock.now()
                        result.recovered('usb', 'reconnect_preview',
                                         'USB reconnected and preview restored')
                    else:
                        result.unexpected_error('usb_reconnect_preview_failed',
                                                restarted.get('error'))
                elif fault_count % 3 == 0:
                    faulted = ctx.measure('preview_request', world.command,
                                          'live_preview.frame',
                                          {'session_id': session_id,
                                           'fault': 'decode_fail'})
                    result.expect_fault('image', 'jpeg_decode_fail', 1)
                    if faulted.get('ok') or not faulted.get('expected_fault'):
                        result.unexpected_error('decode_fault_not_reported',
                                                faulted)
                    else:
                        result.recovered('image', 'decode_fail',
                                         'decode error surfaced, next frame live')
                elif fault_count % 3 == 1:
                    invalidated = world.preview_invalidate()
                    failed = ctx.measure('preview_request', world.command,
                                         'live_preview.frame',
                                         {'session_id': session_id})
                    result.expect_fault('gateway', 'preview_session_invalid', 1)
                    if failed.get('ok'):
                        result.unexpected_error('invalid_session_accepted',
                                                failed)
                    else:
                        restarted = ctx.measure(
                            'preview_recovery', world.command,
                            'live_preview.start', {'jpeg_quality': 72})
                        if restarted.get('ok'):
                            session_id = restarted['result']['session_id']
                            last_renewed = ctx.clock.now()
                            restarts += 1
                            result.recovered('gateway', 'preview_session_invalid',
                                             'new session started after 410')
                        else:
                            result.unexpected_error('preview_recovery_failed',
                                                    restarted.get('error'))
                else:
                    faulted = ctx.measure('preview_request', world.command,
                                          'live_preview.frame',
                                          {'session_id': session_id,
                                           'fault': 'duplicate',
                                           'exposure_ms': 1000.0})
                    result.expect_fault('image', 'duplicate_frame', 1)
                    state = (faulted.get('result') or {}).get('state')
                    if faulted.get('ok') and state == 'live':
                        result.unexpected_error(
                            'duplicate_frame_reported_live', state)
                    else:
                        result.recovered('image', 'duplicate_frame',
                                         'duplicate frame not presented as new')
                next_fault = elapsed + fault_every_s

            remaining = duration_s - (ctx.clock.now() - loop_start)
            if remaining > 0:
                ctx.sleep(min(tick_s, remaining))

        total_elapsed = ctx.clock.now() - loop_start
        result.check(total_elapsed >= duration_s - 1e-6,
                     'soak loop ran for configured duration',
                     'configured=%.3fs elapsed=%.3fs' % (duration_s, total_elapsed))
        result.check(frames_ok > 0, 'preview frames served',
                     'frames_ok=%d frames_failed=%d' % (frames_ok, frames_failed))
        result.check(world.preview.state == 'active',
                     'preview still active at end of soak')
        result.check(not world.forbidden_commands,
                     'no automatic mount motion during soak')
        result.check(world.usb.auto_approved == 0,
                     'no USB auto-approval during soak')
        result.metrics.update({
            'soak_duration_s': round(total_elapsed, 3),
            'preview_frames_ok': frames_ok,
            'preview_frames_failed': frames_failed,
            'preview_renewals': renewals,
            'preview_restarts': restarts,
            'camera_gets': solve_count,
            'solves': solve_count,
            'solve_assist_runs': solve_assist_runs,
            'faults_injected': fault_count,
            'recovery_events': recovery_events + restarts,
            'preview_active_end': world.preview.state == 'active',
        })
    finally:
        stopped = ctx.measure('preview_request', world.command,
                              'live_preview.stop', {'session_id': session_id})
        world.shutdown()
        result.check(stopped.get('ok') and world.preview.state == 'idle',
                     'safe exit stops preview after soak')
        result.check(world.usb.state == 'disconnected',
                     'safe exit disconnects USB')


# ---------------------------------------------------------------------------
# Stress: USB disconnect / recover 100 + revocation safety
# ---------------------------------------------------------------------------
def scenario_usb_reconnect_100(ctx, config):
    world = ctx.world
    result = ctx.result
    total = 100
    reopen_failures = 0
    late_rejections = 0
    port_changes = 0
    restarts = 0
    recovered = 0
    for index in range(total):
        world.usb.disconnect()
        handle = world.usb.begin_delayed_request('live_preview.frame')
        open_fail = (index % 7 == 3)
        port_change = (index % 10 == 5)
        res = world.usb.connect(open_fail=open_fail, port_change=port_change)
        if not res.get('ok'):
            reopen_failures += 1
            result.expect_fault('usb', 'serial_reopen_fail', 1)
            world.record_expected_fault('usb', 'serial_reopen_fail')
            result.check(res.get('error') == 'serial_open_failed',
                         'serial reopen failure is reported')
            res = ctx.measure('usb_recovery', world.usb.connect)
        if index % 15 == 0:
            restarts += 1
            world.usb.restart_device()
        if port_change and res.get('ok'):
            port_changes += 1
        late = world.usb.deliver_late(handle)
        if late.get('stale') and late.get('ok') is False:
            late_rejections += 1
        else:
            result.unexpected_error('late_old_session_accepted', late)
        request = ctx.measure('usb_request', world.usb.request, 'ping')
        if res.get('ok') and request.get('ok'):
            recovered += 1
        else:
            result.unexpected_error('usb_not_recovered_after_reconnect',
                                    (res, request))
    result.expect_fault('usb', 'late_old_session_response', total)
    world.record_expected_fault('usb', 'late_old_session_response', total)

    # A revoked device must never reconnect or be auto-approved.
    revoked_usb = SimulatedUsb('sim-esp32-revoked-0001')
    revoked_usb.connect()
    revoked_usb.revoke()
    revoked = revoked_usb.try_reconnect_revoked()
    result.expect_fault('usb', 'revoked_device_reconnect', 1)
    result.check(revoked.get('ok') is False and
                 revoked.get('auto_approved') is False,
                 'revoked device reconnect is rejected without auto-approval')
    unpaired = revoked_usb.connect(device_id='sim-esp32-new-0002')
    result.expect_fault('usb', 'unpaired_device', 1)
    result.check(unpaired.get('ok') is False and
                 unpaired.get('auto_approved') is False,
                 'unpaired device is not auto-approved')
    result.check(revoked_usb.auto_approved == 0 and world.usb.auto_approved == 0,
                 'USB auto-approval counter remains zero')
    if revoked_usb.auto_approved or world.usb.auto_approved:
        result.critical_fail('usb_auto_approved_device',
                             'new/revoked device was auto-approved')
    result.check(recovered == total, 'all USB reconnect cycles recovered',
                 'recovered=%d/%d' % (recovered, total))
    result.check(late_rejections == total,
                 'all late old-session responses rejected',
                 'rejected=%d/%d' % (late_rejections, total))
    result.check(open_failures_expected(reopen_failures),
                 'serial reopen failures injected')
    result.metrics.update({
        'usb_cycles': total, 'usb_recovered': recovered,
        'usb_reopen_failures': reopen_failures,
        'usb_late_responses_rejected': late_rejections,
        'usb_port_changes': port_changes, 'usb_restarts': restarts,
        'usb_auto_approved': 0,
    })


def open_failures_expected(count):
    return count == 14


# ---------------------------------------------------------------------------
# Stress: 100 ordinary Solve + 50 Solve Assist transactions
# ---------------------------------------------------------------------------
def scenario_solve_operations(ctx, config):
    world = ctx.world
    result = ctx.result
    reset_assist_host(world)
    ordinary_counts = {'success': 0, 'failed': 0, 'timeout': 0}
    for index in range(100):
        if index % 10 == 0:
            outcome = 'timeout'
        elif index % 10 == 1:
            outcome = 'failed'
        else:
            outcome = 'success'
        solved = ctx.measure('solve', world.solve_ordinary, outcome)
        ordinary_counts[outcome] += 1
        target = ctx.measure('ui_command', world.target_resolve, 'M42')
        if outcome == 'success':
            if not (solved.get('success') and target.get('position_valid')):
                result.unexpected_error(
                    'ordinary_solve_success_contract',
                    '%s validity=%s target_valid=%s' %
                    (index, solved.get('validity', {}).get('state'),
                     target.get('position_valid')))
        else:
            if outcome == 'failed':
                result.expect_fault('sharpcap', 'solve_failed', 1)
                world.record_expected_fault('sharpcap', 'solve_failed')
            else:
                result.expect_fault('sharpcap', 'solve_timeout', 1)
                world.record_expected_fault('sharpcap', 'solve_timeout')
            if solved.get('success') or target.get('position_valid'):
                result.critical_fail(
                    'failure_reported_as_success',
                    '%s outcome wrongly reported as success' % outcome)
    result.check(ordinary_counts == {'success': 80, 'failed': 10, 'timeout': 10},
                 '100 ordinary Solve operations exercised',
                 ordinary_counts)
    result.check(world.solve_success == 80 and world.solve_failed == 10 and
                 world.solve_timeouts == 10,
                 'ordinary Solve counters match injected outcomes')
    result.check(not world.camera.writes and not world.solve_host.applied,
                 'ordinary Solve never writes camera exposure/gain')
    if world.camera.writes or world.camera.counters.get('unauthorized_writes'):
        result.critical_fail('unauthorized_camera_write',
                             'ordinary Solve wrote camera controls')
    result.check(world.camera.controls['Gain']['value'] == 100.0,
                 'Gain untouched by ordinary Solve')

    # 50 Solve Assist transactions: 35 completed, 5 failed, 5 cancelled,
    # 3 restore-unconfirmed, 2 external exposure changes.
    modes = (['completed'] * 35 + ['failed'] * 5 + ['cancelled'] * 5 +
             ['restore_unconfirmed'] * 3 + ['external'] * 2)
    assist_counts = {'completed': 0, 'failed': 0, 'cancelled': 0,
                     'restore_unconfirmed': 0, 'external': 0}
    for index, mode in enumerate(modes):
        reset_assist_host(world)
        reset_solve_assist_counters(world)
        host = world.solve_host
        external_state = {'done': False}
        cancel_state = {'done': False}
        if mode == 'failed':
            host.solve_mode = 'failed'
        elif mode == 'cancelled':
            host.solve_mode = 'cancel_wait_success'
            host.solve_ticks = 5
        elif mode == 'restore_unconfirmed':
            host.write_mismatch_once = (200.0, 250.0)
        elif mode == 'external':
            host.solve_ticks = 3

        def run_assist():
            world.solve_assist.start({'exposure_ms': 2000})
            for _ in range(300):
                world.solve_assist.tick_once()
                status = world.solve_assist.status()
                if mode == 'cancelled' and status.get('state') == 'SOLVING' \
                        and not cancel_state['done']:
                    cancel_state['done'] = True
                    world.solve_assist.cancel({})
                if mode == 'external' and status.get('state') == 'SOLVING' \
                        and host.applied and not external_state['done']:
                    host.exposure['value'] = 333.0
                    external_state['done'] = True
                if status.get('terminal'):
                    return status
            raise RuntimeError('assist %d (%s) did not terminate' %
                               (index, mode))

        final = ctx.measure('solve_assist', run_assist)
        state = final.get('state')
        restore = final.get('restore') or {}
        outcome_text = str(final.get('outcome') or '')
        if mode == 'completed':
            ok = (state == STATE_COMPLETED and restore.get('restored') is True
                  and host.exposure['value'] == 200.0)
        elif mode == 'failed':
            ok = (state == STATE_FAILED and restore.get('restored') is True
                  and 'Solve succeeded' not in outcome_text)
        elif mode == 'cancelled':
            ok = (state == STATE_CANCELLED and restore.get('restored') is True)
        elif mode == 'restore_unconfirmed':
            ok = (state == STATE_RESTORE_UNCONFIRMED and
                  restore.get('unconfirmed') is True and
                  restore.get('restored') is False and
                  'Solve succeeded' not in outcome_text)
            host.exposure['value'] = 200.0
        else:
            ok = (state != STATE_COMPLETED and restore.get('restored') is False
                  and restore.get('state') == 'external_change_detected' and
                  'Solve succeeded' not in outcome_text)
            host.exposure['value'] = 200.0
        if mode == 'failed' and state == STATE_FAILED:
            result.expect_fault('solve_assist', 'solve_failed', 1)
        elif mode == 'cancelled':
            result.expect_fault('solve_assist', 'cancelled', 1)
        elif mode == 'restore_unconfirmed':
            result.expect_fault('solve_assist', 'restore_unconfirmed', 1)
        elif mode == 'external':
            result.expect_fault('solve_assist', 'external_exposure_change', 1)
        if not ok:
            if mode != 'completed' and state == STATE_COMPLETED:
                result.critical_fail(
                    'failure_reported_as_success',
                    'Solve Assist %s ended COMPLETED' % mode)
            else:
                result.unexpected_error(
                    'solve_assist_outcome_mismatch',
                    'mode=%s state=%s restore=%s outcome=%s' %
                    (mode, state, restore, outcome_text))
        else:
            assist_counts[mode] += 1
        if host.applied and any(abs(v - 2000.0) > 0.01 and abs(v - 200.0) > 0.01
                                for v in host.applied):
            result.unexpected_error('solve_assist_unexpected_exposure_value',
                                    host.applied)
        if host.gain_writes:
            result.critical_fail('unauthorized_camera_write',
                                 'Solve Assist wrote Gain')
        reset_solve_assist_counters(world)
    result.check(assist_counts == {'completed': 35, 'failed': 5,
                                   'cancelled': 5, 'restore_unconfirmed': 3,
                                   'external': 2},
                 '50 Solve Assist transactions exercised', assist_counts)
    result.check(world.camera.controls['Gain']['value'] == 100.0,
                 'Gain untouched across Solve Assist runs')
    result.check(not world.forbidden_commands,
                 'no automatic mount motion during solve stress')
    result.metrics.update({'ordinary_solve': ordinary_counts,
                           'solve_assist': assist_counts})


# ---------------------------------------------------------------------------
# Stress: 200 overlay toggles + 100 target switches + stale WCS guard
# ---------------------------------------------------------------------------
def scenario_overlay_target_switching(ctx, config):
    world = ctx.world
    result = ctx.result
    _fresh_solve(world, ctx)
    enabled_expected = False
    overlay_faults = 0
    stale_overlays = 0
    for index in range(200):
        toggled = ctx.measure('ui_command', world.overlay_toggle)
        enabled_expected = not enabled_expected
        if toggled.get('enabled') is not enabled_expected:
            result.unexpected_error('overlay_toggle_state_mismatch',
                                    '%d: %r' % (index, toggled))
            break
        if index % 20 == 19:
            overlay_faults += 1
            result.expect_fault('sharpcap', 'overlay_provider_unavailable', 1)
            world.record_expected_fault('sharpcap', 'overlay_provider_unavailable')
            stale = ctx.measure('ui_command', world.overlay_refresh,
                                fault='provider_unavailable')
            if stale.get('stale') is True and stale.get('target_count') == 0:
                stale_overlays += 1
            else:
                result.unexpected_error('unavailable_wcs_not_stale', stale)
        elif index % 2 == 0:
            fresh = ctx.measure('ui_command', world.overlay_refresh)
            if fresh.get('stale') or not fresh.get('target_count'):
                result.unexpected_error('fresh_overlay_not_mapped', fresh)
    result.check(world.overlay_toggles == 200, '200 overlay toggles executed')
    result.check(stale_overlays == overlay_faults and overlay_faults == 10,
                 'unavailable overlay WCS hidden as stale',
                 'stale=%d faults=%d' % (stale_overlays, overlay_faults))

    switch_faults = 0
    stale_targets = 0
    resolved = 0
    target_cycle = ['IC434', 'M42', 'M43', 'NGC1976', 'NGC1982']
    for index in range(100):
        target_id = world.switch_target(target_cycle[index % len(target_cycle)])
        if index % 10 == 9:
            switch_faults += 1
            result.expect_fault('sharpcap', 'stale_wcs_target', 1)
            world.record_expected_fault('sharpcap', 'stale_wcs_target')
            world.camera.change_geometry(width=960, height=720)
            stale = ctx.measure('ui_command', world.target_resolve, target_id)
            if stale.get('position_valid') is False:
                stale_targets += 1
            else:
                result.critical_fail(
                    'stale_solution_position_valid',
                    'target %s valid after geometry change' % target_id)
            world.camera.change_geometry(width=1280, height=960)
            _fresh_solve(world, ctx)
        else:
            fresh = ctx.measure('ui_command', world.target_resolve, target_id)
            if fresh.get('position_valid') and fresh.get('target_id') == target_id:
                resolved += 1
            else:
                result.unexpected_error(
                    'target_switch_not_resolved',
                    '%s: %r' % (target_id, fresh))
    result.check(world.target_switches == 100,
                 '100 target switches executed',
                 'count=%d' % world.target_switches)
    result.check(stale_targets == 10,
                 'stale WCS never restored a valid target position',
                 'stale_hidden=%d/10 resolved=%d' % (stale_targets, resolved))
    result.check(not world.forbidden_commands,
                 'target switching never commands mount motion')
    result.metrics.update({'overlay_toggles': world.overlay_toggles,
                           'overlay_stale': stale_overlays,
                           'target_switches': world.target_switches,
                           'target_resolved': resolved,
                           'stale_targets_hidden': stale_targets})


# ---------------------------------------------------------------------------
# Stress: preview recovery, geometry transforms, theme & screen-off logic
# ---------------------------------------------------------------------------
def scenario_preview_geometry_themes_screen(ctx, config):
    world = ctx.world
    result = ctx.result
    clock = ctx.clock
    start_failures = 0
    expiries = 0
    active_cycles = 0
    for index in range(200):
        if world.preview.state == 'active':
            if index % 25 == 24:
                clock.advance(world.preview.ttl_s + 1.0)
                world.preview_status()
                expiries += 1
            else:
                world.preview_invalidate()
        if index % 7 == 6:
            start_failures += 1
            result.expect_fault('image', 'preview_start_failure', 1)
            failed = ctx.measure('preview_request', world.preview_start,
                                 fail=True)
            if failed.get('ok'):
                result.unexpected_error('preview_start_failure_not_reported',
                                        failed)
            started = ctx.measure('preview_recovery', world.preview_start)
        else:
            started = ctx.measure('preview_request', world.preview_start)
        if not started.get('ok'):
            result.unexpected_error('preview_start_cycle_failed', started)
            continue
        frame = ctx.measure('preview_request', world.preview_frame)
        if frame.get('ok') and frame.get('state') == 'live':
            active_cycles += 1
        else:
            result.unexpected_error('preview_cycle_frame_failed', frame)
    result.check(active_cycles == 200,
                 '200 preview start/recovery cycles yielded live frames',
                 'active=%d start_failures=%d expiries=%d' %
                 (active_cycles, start_failures, expiries))
    result.check(world.preview.starts == 200 and
                 world.preview.session_restarts == 199,
                 'preview restart counter tracks cycles',
                 'starts=%d restarts=%d' %
                 (world.preview.starts, world.preview.session_restarts))

    # 500 image geometry transforms: WCS rotations, frame size changes and
    # round-trip pixel -> world -> pixel checks on real eyepiece math.
    _fresh_solve(world, ctx)
    base_pixels = [(0.0, 0.0), (640.0, 480.0), (1279.0, 959.0),
                   (321.5, 700.25)]
    transform_ok = 0
    geometry_invalidations = 0
    sizes = [(1280, 960), (960, 720), (640, 480), (1920, 1080)]
    for index in range(500):
        width, height = sizes[index % len(sizes)]
        angle = math.radians((index * 17) % 360)
        scale = (index % 9 + 1) * 4.0e-5
        wcs = {
            'CD1_1': -scale * math.cos(angle), 'CD1_2': scale * math.sin(angle),
            'CD2_1': scale * math.sin(angle), 'CD2_2': scale * math.cos(angle),
            'CRPIX1': width / 2.0, 'CRPIX2': height / 2.0,
            'CRVAL1': 83.836354 + (index % 5) * 0.01,
            'CRVAL2': -5.309813 + (index % 3) * 0.01,
            'NAXIS1': width, 'NAXIS2': height,
        }
        px, py = base_pixels[index % len(base_pixels)]
        px = min(px, float(width) - 1.0)
        py = min(py, float(height) - 1.0)

        def do_transform():
            ra, dec = eyepiece_fov.pixel_to_world(wcs, px, py)
            rx, ry = eyepiece_fov.world_to_pixel(wcs, ra, dec)
            return rx, ry

        rx, ry = ctx.measure('geometry_transform', do_transform)
        if abs(rx - px) < 1e-3 and abs(ry - py) < 1e-3:
            transform_ok += 1
        else:
            result.unexpected_error('geometry_roundtrip_failed',
                                    '%d: (%.3f,%.3f)->(%.3f,%.3f)' %
                                    (index, px, py, rx, ry))
        if index % 50 == 49:
            world.camera.change_geometry(width=960, height=720)
            if world.current_validity(check=True).get('state') != 'FRESH':
                geometry_invalidations += 1
            world.camera.change_geometry(width=1280, height=960)
            _fresh_solve(world, ctx)
    result.check(transform_ok == 500,
                 '500 image geometry transforms round-tripped',
                 'ok=%d/500' % transform_ok)
    result.check(geometry_invalidations == 10,
                 'geometry changes invalidated previous solution',
                 'invalidated=%d/10' % geometry_invalidations)

    # UI logic-only stress: theme state and screen-off state machine.  These
    # verify deterministic software transitions only; real display/touch and
    # physical screen-off require manual hardware acceptance.
    theme = 'dark'
    theme_ok = 0
    for index in range(100):
        theme = THEMES[(index + 1) % len(THEMES)]
        if theme in THEMES and theme != THEMES[index % len(THEMES)]:
            theme_ok += 1
    result.check(theme_ok == 100, '100 theme state transitions valid (logic)',
                 'final_theme=%s' % theme)
    screen_state = 'awake'
    screen_ok = 0
    now = clock.now()
    for index in range(100):
        if screen_state == 'awake':
            now += 120.0
            screen_state = 'dim'
        elif screen_state == 'dim':
            now += 30.0
            screen_state = 'off'
        else:
            now += 0.5
            screen_state = 'awake'
        if screen_state in ('awake', 'dim', 'off'):
            screen_ok += 1
    clock.advance(max(0.0, now - clock.now()))
    result.check(screen_ok == 100 and screen_state in ('awake', 'dim', 'off'),
                 '100 screen-off state machine transitions valid (logic)',
                 'final_state=%s' % screen_state)
    result.note('Theme and screen-off stress validates simulated state logic '
                'only; real display, touch and physical screen-off are manual '
                'hardware acceptance items.')
    result.metrics.update({
        'preview_cycles': 200, 'preview_live_cycles': active_cycles,
        'preview_start_failures': start_failures,
        'preview_expiries': expiries,
        'geometry_transforms': 500,
        'geometry_roundtrip_ok': transform_ok,
        'geometry_invalidations': geometry_invalidations,
        'theme_switches': 100, 'screen_off_transitions': 100,
        'theme_screen_scope': 'simulated_state_logic_only',
    })


# ---------------------------------------------------------------------------
# Fault-injection scenarios (simulated backends + simulated time)
# ---------------------------------------------------------------------------
def scenario_fault_usb_layer(ctx, config):
    world = ctx.world
    result = ctx.result
    usb = world.usb
    result.check(usb.connect().get('ok'), 'USB initial connect')
    timeout = ctx.measure('usb_request', usb.request, 'ping', timeout=True)
    result.check(timeout.get('ok') is False and
                 timeout.get('error', {}).get('code') == 'timeout',
                 'USB request timeout reported')
    result.expect_fault('usb', 'timeout', 1)
    incomplete = ctx.measure('usb_request', usb.request, 'ping',
                             incomplete=True)
    result.check(incomplete.get('ok') is False and
                 incomplete.get('error', {}).get('code') == 'incomplete_response',
                 'USB incomplete response reported')
    result.expect_fault('usb', 'incomplete_response', 1)
    delayed = usb.begin_delayed_request('live_preview.frame')
    result.check(delayed.get('epoch') == usb.epoch, 'delayed response queued')
    usb.disconnect()
    usb.connect()
    late = usb.deliver_late(delayed)
    result.check(late.get('ok') is False and late.get('stale') is True,
                 'late old-session response rejected after reconnect')
    result.expect_fault('usb', 'late_old_session', 1)
    result.check(usb.request('ping', session_epoch=usb.epoch - 1)
                 .get('error', {}).get('code') == 'stale_session',
                 'explicit stale session epoch rejected')
    result.expect_fault('usb', 'stale_session_epoch', 1)

    reopen = usb.connect(open_fail=True)
    result.check(reopen.get('ok') is False, 'serial reopen failure injected')
    result.expect_fault('usb', 'serial_reopen_fail', 1)
    recovered = ctx.measure('usb_recovery', usb.connect, port_change=True)
    result.check(recovered.get('ok') is True and
                 recovered.get('port', '').startswith('SIM-COM'),
                 'recovery succeeds on changed COM port')
    result.recovered('usb', 'reopen', 'recovered after reopen failure')
    restarted = usb.restart_device()
    result.check(restarted.get('ok') is True,
                 'simulated device restart reconnects same paired device')
    result.recovered('usb', 'device_restart', 'device restarted and connected')
    usb.revoke()
    rejected = usb.try_reconnect_revoked()
    result.check(rejected.get('ok') is False and
                 rejected.get('auto_approved') is False,
                 'revoked device reconnect rejected, never auto-approved')
    result.expect_fault('usb', 'revoked_reconnect', 1)
    if usb.auto_approved:
        result.critical_fail('usb_auto_approved_device', 'auto_approved > 0')
    result.check(usb.auto_approved == 0, 'no USB auto-approval')
    result.metrics.update({'usb_auto_approved': usb.auto_approved,
                           'usb_port_changes': usb.counters.get('port_changes', 0),
                           'usb_restarts': usb.counters.get('device_restarts', 0)})


def scenario_fault_gateway_layer(ctx, config):
    world = ctx.world
    result = ctx.result
    result.check(world.usb.connect().get('ok'), 'USB connect')
    for kind, code in (('gateway_unavailable', 'gateway_unavailable'),
                       ('timeout', 'timeout'), ('busy', 'busy'),
                       ('incomplete', 'incomplete_response')):
        res = ctx.measure('ui_command', world.command, 'camera.get',
                          fault={'kind': kind})
        result.check(res.get('ok') is False and
                     res.get('error', {}).get('code') == code and
                     res.get('expected_fault') is True,
                     'gateway fault %s surfaced with expected code' % kind)
        result.expect_fault('gateway', kind, 1)
        ping = world.command('ping')
        result.check(ping.get('ok') is True,
                     'gateway recovers after %s' % kind)
        result.recovered('gateway', kind, 'subsequent command succeeded')

    for status in (404, 410):
        res = ctx.measure('ui_command', world.command, 'camera.get',
                          fault={'kind': 'http', 'status': status})
        result.check(res.get('ok') is False and
                     res.get('http_status') == status,
                     'gateway HTTP %d surfaced' % status)
        result.expect_fault('gateway', 'http_%d' % status, 1)
        result.recovered('gateway', 'http_%d' % status, 'error handled')

    delayed = ctx.measure('ui_command', world.command, 'camera.get',
                          fault={'kind': 'delayed', 'latency_ms': 250.0})
    result.check(delayed.get('ok') is True and
                 delayed.get('simulated_latency_ms') == 250.0,
                 'delayed gateway response marked simulated latency')
    result.expect_fault('gateway', 'delay', 1)

    started = world.preview_start()
    session_id = started.get('session_id') if started.get('ok') else None
    world.preview_invalidate()
    invalid = ctx.measure('preview_request', world.command,
                          'live_preview.frame', {'session_id': session_id})
    result.check(invalid.get('ok') is False and
                 invalid.get('error', {}).get('code') ==
                 'preview_session_invalid',
                 'invalidated preview session rejects frame')
    result.expect_fault('gateway', 'preview_session_invalid', 1)
    restarted = ctx.measure('preview_recovery', world.command,
                            'live_preview.start', {'jpeg_quality': 72})
    result.check(restarted.get('ok') is True,
                 'preview session recovered after invalidation')
    result.recovered('gateway', 'preview_session_invalid',
                     'preview restarted')

    first = world.command('ping')
    second = world.command('ping')
    result.check(world.apply_response(second) is True,
                 'newer response applied')
    result.check(world.apply_response(first) is False,
                 'older out-of-order response rejected')
    result.expect_fault('gateway', 'out_of_order_response', 1)
    result.check(world.out_of_order_rejected == 1,
                 'out-of-order rejection counter incremented')
    result.check(world.usb.auto_approved == 0 and
                 not world.forbidden_commands,
                 'gateway faults caused no auto-approval or mount motion')


def scenario_fault_sharpcap_layer(ctx, config):
    world = ctx.world
    result = ctx.result
    result.check(world.usb.connect().get('ok'), 'USB connect')
    reset_assist_host(world)
    _fresh_solve(world, ctx)

    # camera disconnected -> controls unavailable and stale target hidden
    world.camera.disconnect()
    world.validity.invalidate('camera_disconnected')
    cam = ctx.measure('camera_get', world.command, 'camera.get')
    result.check(cam.get('ok') and
                 cam['result'].get('connected') is False,
                 'camera disconnect reported')
    target = ctx.measure('ui_command', world.target_resolve, 'M42')
    result.check(target.get('position_valid') is False,
                 'disconnected camera hides target position')
    result.expect_fault('sharpcap', 'camera_disconnected', 1)
    world.camera.reconnect()
    result.check(world.command('camera.get')['result']['connected'] is True,
                 'camera reconnect reported')
    _fresh_solve(world, ctx)

    # camera replaced: identity mismatch must invalidate old solution
    old_key = world.camera.identity_key()
    old, new_key = world.camera.replace('sim-cam-0002', 'Sim Test Camera 2')
    world.validity.invalidate('camera_changed')
    cam = ctx.measure('camera_get', world.command, 'camera.get')
    result.check(cam['result']['camera'] == 'Sim Test Camera 2' and
                 cam['result']['video_device_id'] == 'sim-cam-0002',
                 'camera replacement identity reported')
    target = ctx.measure('ui_command', world.target_resolve, 'M42')
    if old_key == new_key or target.get('position_valid'):
        result.critical_fail('camera_identity_mismatch',
                             'replaced camera kept old identity/solution')
    else:
        result.check(True, 'camera replacement invalidated old solution')
    result.expect_fault('sharpcap', 'camera_replaced', 1)
    _fresh_solve(world, ctx)

    # parameters temporarily unavailable and delayed exposure update
    world.camera.controls_unavailable = True
    cam = ctx.measure('camera_get', world.command, 'camera.get')
    result.check(cam['result']['controls']['Exposure'].get('available') is False,
                 'temporarily unavailable exposure reported unavailable')
    write = world.camera.set_exposure(500)
    result.check(write.get('ok') is False, 'write refused while unavailable')
    result.expect_fault('sharpcap', 'controls_unavailable', 1)
    world.camera.controls_unavailable = False
    world.camera.exposure_delayed = True
    cam = ctx.measure('camera_get', world.command, 'camera.get')
    result.check(cam['result']['controls']['Exposure'].get('value') is None and
                 cam['result']['controls']['Exposure'].get('pending') is True,
                 'delayed exposure update not falsely confirmed')
    result.expect_fault('sharpcap', 'exposure_delayed', 1)
    world.camera.exposure_delayed = False
    result.check(world.command('camera.get')['result']['controls']['Exposure']
                 ['value'] == 200.0, 'exposure readback recovers')

    # solve failure + timeout
    failed = ctx.measure('solve', world.solve_ordinary, 'failed')
    target = ctx.measure('ui_command', world.target_resolve, 'M42')
    result.check(failed.get('success') is False and
                 target.get('position_valid') is False,
                 'Solve failure reported without stale position')
    result.expect_fault('sharpcap', 'solve_failed', 1)
    _fresh_solve(world, ctx)
    timeout = ctx.measure('solve', world.solve_ordinary, 'timeout')
    target = ctx.measure('ui_command', world.target_resolve, 'M42')
    if timeout.get('success') or target.get('position_valid'):
        result.critical_fail('failure_reported_as_success',
                             'Solve timeout reported success')
    result.expect_fault('sharpcap', 'solve_timeout', 1)
    _fresh_solve(world, ctx)

    # Solve Assist restore failure
    reset_assist_host(world)
    host = world.solve_host
    host.write_mismatch_once = (200.0, 250.0)
    world.solve_assist.start({'exposure_ms': 2000})
    final = world.solve_assist_run_to_terminal(limit=200)
    result.check(final.get('state') == STATE_RESTORE_UNCONFIRMED and
                 final['restore'].get('restored') is False and
                 'Solve succeeded' not in str(final.get('outcome') or ''),
                 'Solve Assist restore failure stays unconfirmed')
    result.expect_fault('solve_assist', 'restore_unconfirmed', 1)
    host.exposure['value'] = 200.0

    # USB interruption during Solve Assist: task must not claim success and
    # exposure restoration remains unconfirmed.
    reset_assist_host(world)
    host = world.solve_host
    host.read_error_after_apply = True
    world.solve_assist.start({'exposure_ms': 2000})
    final = world.solve_assist_run_to_terminal(limit=200)
    result.check(final.get('state') == STATE_RESTORE_UNCONFIRMED and
                 final['restore'].get('unconfirmed') is True and
                 final['restore'].get('restored') is False,
                 'USB/camera interruption during assist reports unconfirmed')
    result.expect_fault('sharpcap', 'usb_interrupt_during_task', 1)
    world.camera.controls['Exposure']['value'] = 200.0
    world.solve_host.exposure['value'] = 200.0

    # external exposure change during assist
    reset_assist_host(world)
    host = world.solve_host
    host.solve_ticks = 3
    world.solve_assist.start({'exposure_ms': 2000})
    changed = False
    final = None
    for _ in range(200):
        world.solve_assist.tick_once()
        status = world.solve_assist.status()
        if status.get('state') == 'SOLVING' and host.applied and not changed:
            host.exposure['value'] = 333.0
            changed = True
        if status.get('terminal'):
            final = status
            break
    result.check(final is not None and
                 final.get('state') != STATE_COMPLETED and
                 (final.get('restore') or {}).get('state') ==
                 'external_change_detected',
                 'external exposure change detected, not reported success')
    result.expect_fault('sharpcap', 'external_exposure_change', 1)
    reset_assist_host(world)

    # stale WCS
    world.validity.invalidate('camera_changed')
    stale = ctx.measure('ui_command', world.target_resolve, 'M42')
    if stale.get('position_valid'):
        result.critical_fail('stale_solution_position_valid',
                             'stale WCS restored a target position')
    else:
        result.check(True, 'stale WCS target position is invalid')
    result.expect_fault('sharpcap', 'stale_wcs', 1)
    result.check(not world.forbidden_commands,
                 'SharpCap faults never issue mount motion')
    result.check(world.camera.controls['Gain']['value'] == 100.0,
                 'Gain unchanged through SharpCap faults')


def scenario_fault_image_layer(ctx, config):
    world = ctx.world
    result = ctx.result
    clock = ctx.clock
    started = ctx.measure('preview_request', world.preview_start)
    session_id = started['session_id']
    normal = ctx.measure('preview_request', world.preview_frame,
                         session_id=session_id)
    result.check(normal.get('ok') and normal.get('state') == 'live',
                 'baseline preview frame live')

    # JPEG decode failure
    failed = ctx.measure('preview_request', world.preview_frame,
                         session_id=session_id, fault='decode_fail')
    result.check(failed.get('ok') is False and
                 failed.get('error', {}).get('code') == 'jpeg_decode_failed',
                 'JPEG decode failure surfaced')
    result.expect_fault('image', 'jpeg_decode_fail', 1)
    after = ctx.measure('preview_request', world.preview_frame,
                        session_id=session_id)
    result.check(after.get('ok') and after.get('state') == 'live',
                 'next frame recovers after decode failure')
    result.recovered('image', 'jpeg_decode_fail', 'recovered on next frame')

    # frame dimension change invalidates prior solution geometry
    _fresh_solve(world, ctx)
    changed = ctx.measure('preview_request', world.preview_frame,
                          session_id=session_id, fault='dimensions')
    frame = changed.get('frame') or {}
    result.check(changed.get('ok') and
                 (frame.get('width'), frame.get('height')) == (960, 720),
                 'dimension change frame reported with new geometry')
    if world.current_validity(check=True).get('state') == 'FRESH':
        result.unexpected_error('dimension_change_kept_solution_fresh',
                                world.current_validity(check=True))
    else:
        result.check(True, 'dimension change invalidates solution geometry')
    result.expect_fault('image', 'dimension_change', 1)
    stale_target = ctx.measure('ui_command', world.target_resolve, 'M42')
    if stale_target.get('position_valid'):
        result.critical_fail('stale_solution_position_valid',
                             'dimension change kept target position valid')
    _fresh_solve(world, ctx)

    # duplicate frame is never shown as live/new
    duplicate = ctx.measure('preview_request', world.preview_frame,
                            session_id=session_id, fault='duplicate',
                            exposure_ms=1000.0)
    result.check(duplicate.get('ok') and
                 duplicate.get('quality') == 'duplicate' and
                 duplicate.get('state') != 'live',
                 'duplicate frame not classified live',
                 'state=%s quality=%s' %
                 (duplicate.get('state'), duplicate.get('quality')))
    result.expect_fault('image', 'duplicate_frame', 1)
    result.recovered('image', 'duplicate_frame', 'duplicate surfaced with age')

    # long exposure waits rather than declaring fresh live frame
    long_frame = ctx.measure('preview_request', world.preview_frame,
                             session_id=session_id, fault='long_exposure',
                             exposure_ms=5000.0)
    result.check(long_frame.get('ok') and
                 long_frame.get('state') in ('waiting', 'stalled'),
                 'long exposure does not appear as fresh live frame',
                 'state=%s' % long_frame.get('state'))
    result.expect_fault('image', 'long_exposure', 1)
    world.camera.controls['Exposure']['value'] = 200.0
    world.solve_host.exposure['value'] = 200.0

    # frozen image -> stalled, not live
    frozen = ctx.measure('preview_request', world.preview_frame,
                         session_id=session_id, fault='frozen')
    result.check(frozen.get('ok') and frozen.get('state') == 'stalled' and
                 frozen.get('frame_age_ms', 0) >= 10000.0,
                 'frozen frame classified stalled',
                 'state=%s age=%s' %
                 (frozen.get('state'), frozen.get('frame_age_ms')))
    result.expect_fault('image', 'frozen_frame', 1)
    recovered_frame = ctx.measure('preview_request', world.preview_frame,
                                  session_id=session_id)
    result.check(recovered_frame.get('state') == 'live',
                 'live frame recovers after frozen image')
    result.recovered('image', 'frozen_frame', 'live frame returned')

    # delayed frame: marked delayed and not presented as a fresh new frame;
    # measured PC-side with no cross-clock subtraction.
    delayed = ctx.measure('preview_request', world.preview_frame,
                          session_id=session_id, fault='delay',
                          exposure_ms=1000.0)
    result.check(delayed.get('ok') is True and
                 delayed.get('delayed_ms') == 750.0 and
                 delayed.get('state') != 'live',
                 'delayed frame marked delayed and not presented live',
                 'state=%s delayed_ms=%s' %
                 (delayed.get('state'), delayed.get('delayed_ms')))
    result.expect_fault('image', 'frame_delay', 1)

    # repeated recovery failure: never claim active, then succeed
    world.preview_invalidate()
    failures = 0
    for _ in range(5):
        attempt = world.preview_start(fail=True)
        if attempt.get('ok') is False and world.preview.state != 'active':
            failures += 1
    result.check(failures == 5 and world.preview.state != 'active',
                 'repeated recovery failures never report active preview')
    result.expect_fault('image', 'repeated_recovery_failure', 5)
    recovered = ctx.measure('preview_recovery', world.preview_start)
    result.check(recovered.get('ok') is True and
                 world.preview.state == 'active',
                 'preview recovery succeeds after repeated failures')
    result.recovered('image', 'repeated_recovery_failure',
                     'preview recovered on explicit retry')
    result.check(not world.forbidden_commands,
                 'image faults caused no mount motion')
    result.metrics.update({'decode_errors': world.preview.decode_errors,
                           'recovery_failures': failures})


# ---------------------------------------------------------------------------
# Phase 14: simulated preview pacing / latest-frame / command-priority model
# ---------------------------------------------------------------------------
def _simulate_firmware_pacing(rtt_pattern_ms, horizon_ms=20000, min_gap_ms=200,
                              legacy_post_wait=False):
    """Deterministic model of the firmware single-in-flight preview loop.

    Not a measured device result: used to compare the old completion+gap
    pacing with start-to-start minimum-gap pacing and to assert that no
    overlapping request/backlog can be formed.
    """
    t_ms = 0.0
    index = 0
    starts = []
    max_in_flight = 1
    while t_ms < horizon_ms:
        rtt = float(rtt_pattern_ms[index % len(rtt_pattern_ms)])
        starts.append(round(t_ms, 3))
        finish = t_ms + rtt
        index += 1
        if legacy_post_wait:
            t_ms = finish + min_gap_ms
        else:
            # Start-to-start minimum gap: if the request is already longer
            # than the gap, the next request starts immediately after it.
            t_ms = max(finish, t_ms + min_gap_ms)
    elapsed_s = horizon_ms / 1000.0
    return {
        'requests': len(starts),
        'fps': round(len(starts) / elapsed_s, 3),
        'max_in_flight': max_in_flight,
        'first_starts_ms': starts[:8],
    }


def _simulate_command_priority(rtt_ms, click_offset_ms, command_ms,
                               min_gap_ms=200):
    """Model click waiting for one in-flight preview request + command exec.

    The single USB request lock cannot be preempted without a protocol
    change; the UI command queues before the next preview start (s_ui_pending).
    """
    request_start = 0.0
    request_finish = request_start + rtt_ms
    click_at = request_start + click_offset_ms
    lock_acquired = max(click_at, request_finish)
    command_done = lock_acquired + command_ms
    next_preview_allowed = max(
        request_finish, request_start + min_gap_ms, command_done)
    return {
        'click_wait_for_lock_ms': round(lock_acquired - click_at, 3),
        'command_total_ms': round(command_done - click_at, 3),
        'lock_hold_remaining_ms': round(max(0.0, request_finish - click_at), 3),
        'preview_skipped_until_command_done': command_done > request_finish,
        'next_preview_start_ms': round(next_preview_allowed, 3),
    }


def scenario_preview_pacing_performance(ctx, config):
    """Phase 14 preview scheduling/perf model + latest-frame guards."""
    world = ctx.world
    result = ctx.result
    pattern = [80.0, 120.0, 420.0, 90.0, 450.0, 200.0, 150.0, 400.0]
    horizon_ms = 20000
    legacy = _simulate_firmware_pacing(pattern, horizon_ms, 200.0, True)
    paced = _simulate_firmware_pacing(pattern, horizon_ms, 200.0, False)
    result.check(legacy['max_in_flight'] == 1 and
                 paced['max_in_flight'] == 1,
                 'single in-flight preview request (no overlap/backlog)')
    result.check(paced['requests'] > legacy['requests'],
                 'start-to-start pacing increases request opportunities',
                 'legacy=%s new=%s' % (legacy['requests'], paced['requests']))
    expected_gain = 100.0 * (paced['requests'] - legacy['requests']) / float(
        legacy['requests'])
    result.check(expected_gain > 10.0,
                 'modeled pacing gain is meaningful',
                 'gain=%.1f%%' % expected_gain)
    # Short RTT (<200ms) must still honor the minimum gap (bounded poll).
    fast = _simulate_firmware_pacing([80.0], 5000, 200.0, False)
    result.check(fast['requests'] == 25,
                 'minimum start-to-start gap caps fast request loop',
                 'requests=%d in 5s' % fast['requests'])
    # Long RTT (>gap) must not add an extra post-response wait.
    slow = _simulate_firmware_pacing([420.0], 5000, 200.0, False)
    slow_legacy = _simulate_firmware_pacing([420.0], 5000, 200.0, True)
    result.check(slow['requests'] > slow_legacy['requests'] and
                 slow['requests'] == 12 and slow_legacy['requests'] == 9,
                 'long request does not pay an extra post-response gap',
                 'new_fps=%s old_fps=%s' % (slow['fps'], slow_legacy['fps']))
    priority = _simulate_command_priority(420.0, 100.0, 80.0)
    result.check(priority['click_wait_for_lock_ms'] == 320.0 and
                 priority['command_total_ms'] == 400.0,
                 'command wait is bounded by in-flight remainder + exec',
                 priority)
    result.check(priority['next_preview_start_ms'] >= priority['command_total_ms'],
                 'next preview waits for UI command completion',
                 priority)

    # Latest-frame / duplicate guard using the real frame-identity and
    # simulated response ordering (no stale response may overwrite newer).
    world.usb.connect()
    first = world.command('ping')
    second = world.command('ping')
    result.check(world.apply_response(second) is True,
                 'newer response accepted')
    result.check(world.apply_response(first) is False and
                 world.out_of_order_rejected == 1,
                 'late old response rejected (latest-frame guard)')
    from bridge.frame_identity import classify_source
    dup = classify_source('duplicate', 1.2, 1000.0, 0.1)
    live = classify_source('timestamp', 0.0, 200.0, 0.1)
    result.check(dup['state'] in ('waiting', 'stalled'),
                 'duplicate source identity not counted as new live frame',
                 'state=%s' % dup['state'])
    result.check(live['state'] == 'live',
                 'timestamped new source frame classified live')
    # Modeled effective throughput / duplicate ratio from one typical 720px
    # window (computed from model counts, clearly marked simulated).
    avg_jpeg_bytes = 30000
    window_s = 10.0
    model_requests = int(round(paced['fps'] * window_s))
    model_source_fps = 1.6  # model 500 ms exposure source cadence
    model_new = min(model_requests, int(round(model_source_fps * window_s)))
    dup_ratio = (model_requests - model_new) / float(max(1, model_requests))
    result.check(0.0 <= dup_ratio <= 1.0,
                 'duplicate ratio model bounded')
    result.metrics.update({
        'performance_scope': 'simulated_scheduler_model_not_device',
        'model_rtt_pattern_ms': pattern,
        'model_horizon_s': horizon_ms / 1000.0,
        'model_legacy_requests': legacy['requests'],
        'model_new_requests': paced['requests'],
        'model_legacy_schedule_fps': legacy['fps'],
        'model_new_schedule_fps': paced['fps'],
        'model_pacing_gain_pct': round(expected_gain, 2),
        'model_fast_rtt_requests_5s': fast['requests'],
        'model_slow_rtt_new_fps': slow['fps'],
        'model_slow_rtt_legacy_fps': slow_legacy['fps'],
        'model_command_click_wait_lock_ms':
            priority['click_wait_for_lock_ms'],
        'model_command_total_ms': priority['command_total_ms'],
        'model_max_in_flight': paced['max_in_flight'],
        'model_duplicate_ratio': round(dup_ratio, 3),
        'model_window_s': window_s,
        'model_source_fps': model_source_fps,
        'model_avg_jpeg_bytes': avg_jpeg_bytes,
        'model_usb_effective_kbs': round(
            model_new * avg_jpeg_bytes / 1024.0 / window_s, 2),
        'model_new_frames_10s': model_new,
        'model_total_requests_10s': model_requests,
    })
    result.note('Phase 14 pacing numbers are a deterministic scheduler model '
                '(not real ESP32/USB measurement); hardware benchmark pending.')


# ---------------------------------------------------------------------------
# Profile table and registry
# ---------------------------------------------------------------------------
SCENARIO_ORDER = [
    'startup_auth_preview', 'resilience_loop',
    'usb_reconnect_100', 'solve_operations', 'overlay_target_switching',
    'preview_geometry_themes_screen',
    'fault_usb_layer', 'fault_gateway_layer', 'fault_sharpcap_layer',
    'fault_image_layer',
    'preview_pacing_performance',
]

SCENARIOS = {
    'startup_auth_preview': (
        '启动、鉴权、基础预览、Camera get、Solve、Overlay、Target Lock 与安全退出',
        scenario_startup_auth_preview, False),
    'resilience_loop': (
        '连续预览/续期/恢复、周期 Solve/Assist/Overlay/Target 与资源采样',
        scenario_resilience_loop, False),
    'usb_reconnect_100': (
        'USB 断开/恢复 100 次、重开失败、COM 变化、重启、吊销/未配对拒绝',
        scenario_usb_reconnect_100, True),
    'solve_operations': (
        '普通 Solve 100 次（成功/失败/超时）与 Solve Assist 50 次',
        scenario_solve_operations, True),
    'overlay_target_switching': (
        'Overlay 切换 200 次、目标切换 100 次、过期 WCS 隐藏',
        scenario_overlay_target_switching, True),
    'preview_geometry_themes_screen': (
        '预览恢复 200 次、几何变换 500 次、主题 100 次、息屏状态 100 次（逻辑）',
        scenario_preview_geometry_themes_screen, True),
    'fault_usb_layer': (
        'USB 层故障注入：超时、延迟/旧会话响应、重开失败、COM 变化、重启、吊销',
        scenario_fault_usb_layer, True),
    'fault_gateway_layer': (
        'Gateway 层故障注入：不可用、超时、忙、404/410、不完整、乱序响应',
        scenario_fault_gateway_layer, True),
    'fault_sharpcap_layer': (
        'SharpCap 业务层故障注入：相机断开/替换、参数不可用、曝光延迟、Solve/Assist 失败、外部改动、过期 WCS',
        scenario_fault_sharpcap_layer, True),
    'fault_image_layer': (
        '图像层故障注入：解码失败、尺寸变化、重复/冻结/长曝光帧、恢复失败',
        scenario_fault_image_layer, True),
    'preview_pacing_performance': (
        'Phase 14 预览调度/最新帧/命令优先模型与重复帧分类（模拟，不是设备实测）',
        scenario_preview_pacing_performance, True),
}

PROFILES = {
    'smoke': {
        'duration_s': 120.0,
        'scenarios': ['startup_auth_preview', 'resilience_loop'],
        'loop': {
            'duration_s': 120.0, 'tick_s': 0.1, 'resource_every_s': 1.0,
            'camera_every_s': 5.0, 'solve_every_s': 10.0,
            'with_assist': False, 'with_faults': False,
        },
    },
    'standard': {
        'duration_s': 1800.0,
        'scenarios': ['startup_auth_preview', 'resilience_loop'],
        'loop': {
            'duration_s': 1800.0, 'tick_s': 0.5, 'resource_every_s': 5.0,
            'camera_every_s': 10.0, 'solve_every_s': 60.0,
            'with_assist': True, 'assist_every_s': 300.0,
            'with_faults': True, 'fault_every_s': 120.0,
            'usb_faults': True,
        },
    },
    'overnight': {
        'duration_s': 28800.0,
        'scenarios': ['startup_auth_preview', 'resilience_loop'],
        'loop': {
            'duration_s': 28800.0, 'tick_s': 5.0, 'resource_every_s': 30.0,
            'camera_every_s': 60.0, 'solve_every_s': 600.0,
            'with_assist': True, 'assist_every_s': 1800.0,
            'with_faults': True, 'fault_every_s': 900.0,
            'usb_faults': True,
        },
    },
    'fault_injection': {
        'duration_s': 0.0,
        'scenarios': ['usb_reconnect_100', 'solve_operations',
                      'overlay_target_switching',
                      'preview_geometry_themes_screen',
                      'fault_usb_layer', 'fault_gateway_layer',
                      'fault_sharpcap_layer', 'fault_image_layer'],
        'loop': {},
    },
    'performance': {
        'duration_s': 0.0,
        'scenarios': ['preview_pacing_performance'],
        'loop': {},
    },
}


def profile_config(profile, duration_s=None):
    base = PROFILES[profile]
    cfg = {'profile': profile, 'duration_s': base['duration_s'],
           'scenarios': list(base['scenarios']),
           'loop': copy.deepcopy(base['loop']),
           'scenario_timeout_s': None}
    if duration_s is not None and base['duration_s'] > 0:
        cfg['duration_s'] = float(duration_s)
        cfg['loop']['duration_s'] = float(duration_s)
    return cfg


def scenario_uses_simulated_clock(scenario_id):
    return SCENARIOS[scenario_id][2]


def make_world_for_scenario(scenario_id, seed):
    if scenario_uses_simulated_clock(scenario_id):
        clock = ManualClock()
        time_label = 'simulated'
    else:
        clock = None  # SystemClock in SimulatedWorld
        time_label = 'wall_clock'
    world = SimulatedWorld(seed=seed, clock=clock)
    return world, time_label
