#!/usr/bin/env python3
"""Phase 15F reproducible L1 simulation acceptance entry.

Runs only isolated, in-process simulation on this machine:
- actual firmware STOP/Sync C logic compiled from firmware/main to host binaries;
- real bridge UsbLinkRelay + loopback fakes + recording FakeMount through the
  Phase 15 test fixtures (no serial port, no existing 8080/8765 service);
- production main-axis resolver and fake SharpCap adapter in simulation binding.

No flash, monitor, real camera/mount, Surface/remote operation, daily service,
real credential/profile/NVS/log or Git write is used. Output JSON contains only
synthetic fixture data and evidence paths.
"""
import argparse
import copy
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / 'tests'
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import bridge.main_axis as main_axis
import bridge.control_api as control_api
import bridge.usb_link as usb_link
from bridge import finder_stop as finder_stop_module
from bridge import finder_sim as finder_sim_module
from bridge import finder_sync as finder_sync_module

import test_finder_ui_phase15d as p15d
import test_finder_ui_phase15e as p15e
import test_finder_ui_phase15c as p15c

FW = ROOT / 'firmware'
MAIN = FW / 'main'
FORBIDDEN_NEW_COMMANDS = (
    'finder.stop',
    'finder.sync.prepare',
    'finder.sync.confirm',
    'finder.sync.cancel',
    'finder.sync.status',
)


class CleanupHarness(object):
    """Minimal addCleanup-compatible harness for existing L1 fixtures."""

    def __init__(self):
        self._callbacks = []
        self._closed = False

    def subTest(self, *args, **kwargs):
        class _Noop(object):
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *exc):
                return False
        return _Noop()

    def fail(self, message=None):
        raise AssertionError(message)

    def assertTrue(self, value, message='assertTrue failed'):
        if not value:
            raise AssertionError(message)

    def assertFalse(self, value, message='assertFalse failed'):
        if value:
            raise AssertionError(message)

    def assertIsNotNone(self, value, message=None):
        if value is None:
            raise AssertionError(message or 'unexpected None')

    def assertIsNone(self, value, message=None):
        if value is not None:
            raise AssertionError('%s (got %r)' % (message, value))

    def assertEqual(self, first, second, message=None):
        if first != second:
            raise AssertionError('%s: %r != %r' % (message, first, second))

    def addCleanup(self, callback, *args, **kwargs):
        self._callbacks.append((callback, args, kwargs))

    def close(self):
        if self._closed:
            return
        self._closed = True
        errors = []
        while self._callbacks:
            callback, args, kwargs = self._callbacks.pop()
            try:
                callback(*args, **kwargs)
            except Exception as error:  # keep closing the rest
                errors.append('%s: %s' % (type(error).__name__, error))
        if errors:
            raise RuntimeError('cleanup failed: ' + '; '.join(errors))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def require(condition, message, detail=None):
    if not condition:
        if detail is None:
            raise AssertionError(message)
        raise AssertionError('%s: %r' % (message, detail))


def compiler():
    # 15R4B-7: shared host compiler lookup (Windows: MSYS2 UCRT64 MinGW-w64
    # on PATH, else the known MinGW/cc directories); returns the cc path.
    cc = list(p15c.compiler_prefix() or [])
    if not cc:
        found = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
        cc = [found] if found else []
    require(cc, 'host C compiler unavailable')
    return cc[0]


def _now_s():
    """15R4B-7: one high-resolution host clock in seconds for the acceptance
    stop-chain stamps (Windows time.monotonic() ticks at 15.625 ms)."""
    if sys.platform == 'win32':
        return time.perf_counter_ns() / 1e9
    return time.monotonic()


def run_host_c_tests():
    cc = compiler()
    out = {}
    for name, std, sources, expected, libs in (
        ('finder_stop', '-std=c11',
         [str(MAIN / 'finder_stop.c'), str(FW / 'host_tests' / 'test_finder_stop.c')],
         'finder_stop: all checks passed', []),
        ('finder_sync_ui', '-std=c99',
         [str(MAIN / 'finder_sync_ui.c'), str(FW / 'host_tests' / 'test_finder_sync_ui.c')],
         'finder_sync_ui: all checks passed (130)', ['-lm']),
    ):
        with tempfile.TemporaryDirectory(prefix='phase15f-c-') as td:
            exe = os.path.join(td, 'test_' + name)
            compile_cmd = [cc, std, '-Wall', '-Wextra', '-Werror',
                           '-I', str(MAIN)] + sources + ['-o', exe] + libs
            started = time.monotonic()
            build = subprocess.run(compile_cmd, capture_output=True, text=True,
                                   timeout=60)
            require(build.returncode == 0, '%s host C compile failed' % name,
                    build.stdout + build.stderr)
            run = subprocess.run([exe], capture_output=True, text=True,
                                 timeout=60)
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 3)
            require(run.returncode == 0, '%s host C test failed' % name,
                    run.stdout + run.stderr)
            require(expected in run.stdout, '%s missing expected output' % name,
                    run.stdout)
            out[name] = {
                'status': 'PASS',
                'compile_command': compile_cmd,
                'run_exit_code': run.returncode,
                'output': run.stdout.strip(),
                'elapsed_ms': elapsed_ms,
                'production_sources': sources[0].replace(str(ROOT) + os.sep, ''),
            }
    out['status'] = 'PASS'
    return out


def nearest_rank(values, percent):
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, min(len(ordered) - 1,
                       int(math.ceil(percent / 100.0 * len(ordered))) - 1))
    return round(ordered[index], 3)


def stop_chain_samples(count):
    samples = []
    for index in range(count):
        sample_harness = CleanupHarness()
        try:
            chain = p15c.StopChain(sample_harness)
            gateway = chain.gateway
            mount = chain.mount
            ordinary_seq = 50
            stop_seq = 51
            preview_seq = 52
            gateway.hold('camera.get')
            try:
                chain.transport.feed(chain.ordinary_request(
                    ordinary_seq, 'camera.get'))
                require(gateway.wait_entered('camera.get', 1),
                        'ordinary request did not enter Gateway barrier')
                ordinary_entered_at = _now_s()
                require(gateway.reply_count('camera.get') == 0,
                        'ordinary reply escaped barrier')
                started = chain.start_stop(stop_seq, link_generation=1)
                deadline = _now_s() + 3.0
                while mount.stop_calls == 0 and _now_s() < deadline:
                    time.sleep(0.001)
                require(mount.stop_calls == 1, 'STOP did not reach native Stop',
                        {'sample_index': index, 'stop_calls': mount.stop_calls})
                native_enter_at = mount.stop_enter_at[0]
                native_return_at = mount.stop_return_at[0]
                require(gateway.inside('camera.get') == 1,
                        'ordinary barrier left before native Stop returned')
                require(gateway.reply_count('camera.get') == 0,
                        'ordinary reply completed before STOP')
                stop_frame, applied, trace = chain.finish_stop(started)
                stop_reply_at = stop_frame['observed_at']
                ui_confirm_at = chain.last_stop_confirm_at
                result = stop_frame['body']['body']['result']
                require(applied['final_label'] == 'Slew stopped',
                        'STOP UI label not stopped', applied)
                require(result.get('accepted') is True and
                        result.get('stopped') is True and
                        result.get('state') == 'stopped',
                        'STOP result not confirmed stopped', result)
                require(result.get('stop_id') == started['stop_id'],
                        'STOP id mismatch')
                tracking_kept = mount._tracking is True and not mount.tracking_writes
                require(tracking_kept, 'STOP did not preserve Tracking')
                release_at = _now_s()
                require(native_enter_at < release_at,
                        'native Stop not before ordinary barrier release')
                require(stop_reply_at < release_at,
                        'STOP reply not before ordinary barrier release')
                gateway.release('camera.get')
                ordinary_frame = chain.transport.wait_seq(ordinary_seq, timeout=3.0)
                require(ordinary_frame is not None, 'ordinary reply missing')
                require(ordinary_frame['body']['status'] == 200,
                        'ordinary reply not 200', ordinary_frame)
                chain.transport.feed(chain.preview_request(preview_seq))
                preview_frame = chain.transport.wait_seq(preview_seq, timeout=3.0)
                require(preview_frame is not None and
                        preview_frame['type'] == usb_link.FRAME_BIN,
                        'preview BIN recovery missing', preview_frame)
                require(preview_frame['payload'] ==
                        b'\xff\xd8phase15c-preview\xff\xd9',
                        'preview payload mismatch')
                elapsed_ms = round((release_at - native_enter_at) * 1000.0, 3)
                samples.append({
                    'sample': index + 1,
                    'ordinary_seq': ordinary_seq,
                    'stop_seq': stop_seq,
                    'preview_seq': preview_seq,
                    'stop_id': started['stop_id'],
                    'result_state': result.get('state'),
                    'result_label': applied['final_label'],
                    'stop_calls': mount.stop_calls,
                    'native_before_ordinary_release': True,
                    'stop_reply_before_ordinary_release': True,
                    'preview_recovered': True,
                    'tracking_preserved': tracking_kept,
                    'touch_to_native_enter_ms': round(
                        (native_enter_at - started['touch_down_at']) * 1000.0, 3),
                    'touch_to_ui_confirm_ms': round(
                        (ui_confirm_at - started['touch_down_at']) * 1000.0, 3),
                    'native_enter_to_ordinary_release_ms': elapsed_ms,
                    'ordinary_entered_before_stop': bool(
                        ordinary_entered_at < native_enter_at),
                })
            finally:
                gateway.release('camera.get')
        finally:
            sample_harness.close()
    require(len(samples) == count, 'sample count mismatch')
    touch_native = [item['touch_to_native_enter_ms'] for item in samples]
    touch_confirm = [item['touch_to_ui_confirm_ms'] for item in samples]
    return {
        'status': 'PASS',
        'mode': 'L1 in-process simulation only (no LCD/physical touch timing)',
        'samples': len(samples),
        'failure_count': 0,
        'native_before_release_count': len(samples),
        'stop_reply_before_release_count': len(samples),
        'preview_recovery_count': len(samples),
        'tracking_preserved_count': len(samples),
        # Phase 15R4A-3 relabel (values unchanged): 15C StopChain with the
        # fake TimingGateway; the two deltas are old simulated chain times,
        # not UI feedback or native-entry acceptance (the 15R4A-3 formal
        # chain measures them; see tests/test_finder_ui_phase15r4a3.py).
        'latency_ms': {
            'label': 'legacy_simulated_chain_ms',
            'note': 'not UI feedback; not native-entry acceptance',
            'clock': 'time.monotonic (POSIX) / time.perf_counter (Windows) single process',
            'touch_to_native_enter': {
                'p50': nearest_rank(touch_native, 50),
                'p95': nearest_rank(touch_native, 95),
                'max': round(max(touch_native), 3),
            },
            'touch_to_ui_confirm': {
                'p50': nearest_rank(touch_confirm, 50),
                'p95': nearest_rank(touch_confirm, 95),
                'max': round(max(touch_confirm), 3),
            },
        },
        'uninterruptible_region_separate': (
            '15C S06 dispatcher-blocked/timeout cases are separate and never '
            'included in these preemptible samples; see 15F regression log.'),
        'sample_details': samples,
    }


def stop_unconfirmed_sample():
    with CleanupHarness() as harness:
        mount = p15c.TimingFakeMount(tracking=True, slewing=True)
        mount.stop_leaves_slewing = True
        chain = p15c.StopChain(harness, mount=mount)
        started = chain.start_stop(900, link_generation=1)
        frame, applied, _trace = chain.finish_stop(started, timeout=5.0)
        result = frame['body']['body']['result']
        require(result.get('accepted') is True, 'unconfirmed STOP not accepted',
                result)
        require(result.get('stopped') is False and
                result.get('unconfirmed') is True and
                result.get('state') == 'unconfirmed',
                'unconfirmed STOP falsely reported stopped', result)
        require(result.get('reason') == 'still_slewing',
                'unexpected unconfirmed reason', result)
        require(applied['final_label'] == 'Stop unconfirmed',
                'UI not Stop unconfirmed', applied)
        require(mount.stop_calls == 1, 'unconfirmed STOP native count not 1')
        return {
            'status': 'PASS',
            'case': 'slewing_remains_true_after_native_stop',
            'stop_result': {
                'accepted': result.get('accepted'),
                'stopped': result.get('stopped'),
                'unconfirmed': result.get('unconfirmed'),
                'state': result.get('state'),
                'reason': result.get('reason'),
            },
            'final_label': applied['final_label'],
            'native_stop_calls': mount.stop_calls,
            'falsely_stopped': False,
        }


def reference_g0_g3_and_display():
    cases = []
    spec = [
        ('G0', (499.5, 399.5), (120.0, 30.0)),
        ('G1', (549.5, 379.5), (120.0, 30.0)),
        ('G2', (459.5, 429.5), (359.9, 75.0)),
        ('G3', (549.5, 379.5), (0.2, -68.0)),
    ]
    for name, active, crval in spec:
        with CleanupHarness() as harness:
            fixture = p15d.Fixture(harness, active=active, crval=crval)
            result = main_axis.resolve_main_axis_j2000(fixture.inputs())
            require(result.get('ok') is True, 'resolver rejected %s' % name,
                    result)
            vector_ra_deg, vector_dec_deg = p15d.independent_tan_pixel_to_world(
                p15d.make_header(crval), active[0], active[1])
            error_arcsec = p15d.independent_angle_arcsec(
                result['ra_deg'], result['dec_deg'], vector_ra_deg,
                vector_dec_deg)
            require(error_arcsec <= 0.1, '%s angular error too large' % name,
                    error_arcsec)
            cases.append({
                'case': name,
                'active_point_px': list(active),
                'crval_deg': list(crval),
                'ra_hours': result['ra_hours'],
                'dec_deg': result['dec_deg'],
                'epoch': result['epoch'],
                'angular_error_vs_independent_vector_arcsec': error_arcsec,
            })

    display_variants = [
        {'zoom': 2.0, 'pan_x': 140, 'pan_y': -60, 'jpeg_quality': 720},
        {'zoom': 4.0, 'pan_x': -300, 'pan_y': 200, 'jpeg_quality': 960},
        {'rotation_deg': 90, 'mirror': True, 'angular_ring_deg': 4.0,
         'screen_x': 123, 'screen_y': 456, 'ret_X': 1, 'ret_Y': 2},
    ]
    invariant = []
    with CleanupHarness() as harness:
        fixture = p15d.Fixture(harness, active=(549.5, 379.5),
                               crval=(120.0, 30.0))
        base_inputs = fixture.inputs()
        base = main_axis.resolve_main_axis_j2000(base_inputs)
        require(base.get('ok') is True, 'display baseline rejected', base)
        for variant in display_variants:
            inputs = copy.deepcopy(base_inputs)
            inputs['display'] = variant
            mount = p15d.FakeMount()
            inputs['mount'] = mount
            result = main_axis.resolve_main_axis_j2000(inputs)
            require(result.get('ok') is True, 'display variant rejected', result)
            require(result['ra_hours'] == base['ra_hours'] and
                    result['dec_deg'] == base['dec_deg'] and
                    result['epoch'] == 'J2000' and
                    result['active_point'] == base['active_point'],
                    'display transform changed main-axis result', variant)
            require(mount.sync_to_calls == 0,
                    'pure resolver called mount during display test')
            invariant.append(variant)
        require('SyncTo' not in (ROOT / 'bridge' / 'main_axis.py').read_text(
            encoding='utf-8'), 'main_axis source unexpectedly references SyncTo')
    return {
        'status': 'PASS',
        'g0_g3': cases,
        'display_invariance': {
            'status': 'PASS',
            'variants': invariant,
            'driver_calls': 0,
        },
    }


def relay_sync_g1_and_boundaries():
    with CleanupHarness() as harness:
        fixture = p15e.Phase15EFixture(harness)
        relay, transport, logs = p15e.start_sim_relay(harness, fixture)
        # Phase 15R2: bind the explicit simulation channel first (signed
        # capability challenge); every Sync request carries the binding.
        capability = p15e.bind_channel_over_relay(
            harness, relay, transport, fixture.env.channel, seq=5)
        require(capability.get('stop') is True and
                capability.get('sync') is True,
                'capability not declared', capability)
        ch = fixture.env.channel
        bad = dict(p15e.sync_params(ch, solution_id=p15e.SOLUTION_ID,
                                    operation_id=p15e.OP_ID), ra_hours=7.95)
        transport.feed(p15e.request_frame(73, 'finder.sync.prepare', bad))
        bad_reply = p15e.wait_for_seq(harness, transport, 73)
        require(bad_reply['body']['status'] == 403,
                'extra field prepare not rejected', bad_reply)
        require(fixture.mount.sync_calls == [],
                'rejected prepare wrote to mount')
        transport.feed(p15e.request_frame(
            74, 'finder.sync.prepare',
            p15e.sync_params(ch, solution_id=p15e.SOLUTION_ID,
                             operation_id=p15e.OP_ID)))
        prep_reply = p15e.wait_for_seq(harness, transport, 74)
        require(prep_reply['body']['status'] == 200,
                'prepare HTTP not 200', prep_reply)
        prepared = prep_reply['body']['body']['result']
        require(prepared.get('ready') is True, 'prepare not ready', prepared)
        transport.feed(p15e.request_frame(
            75, 'finder.sync.confirm',
            p15e.sync_params(ch, intent_id=prepared['intent_id'],
                             operation_id=p15e.OP_ID)))
        conf_reply = p15e.wait_for_seq(harness, transport, 75)
        require(conf_reply['body']['status'] == 200, 'confirm HTTP not 200')
        confirmed = conf_reply['body']['body']['result']
        require(confirmed.get('accepted') is True, 'confirm not accepted',
                confirmed)
        require(confirmed.get('sync_to_calls') == 1,
                'confirm did not report one SyncTo', confirmed)
        transport.feed(p15e.request_frame(
            76, 'finder.sync.confirm',
            p15e.sync_params(ch, intent_id=prepared['intent_id'],
                             operation_id=p15e.OP_ID)))
        replay = p15e.wait_for_seq(harness, transport, 76)
        replay_result = replay['body']['body']['result']
        require(replay_result.get('sync_to_calls') == 1,
                'replay changed sync_to_calls', replay_result)
        require(len(fixture.mount.sync_calls) == 1,
                'replay caused a second mount SyncTo')
        args = fixture.sync_args()
        require(len(args) == 1 and args[0][2] == 'J2000',
                'unexpected driver args', args)
        require(abs(args[0][0] - p15e.G1_RA_HOURS) < 1e-12 and
                abs(args[0][1] - p15e.G1_DEC_DEG) < 1e-12,
                'driver args are not G1 main-axis center', args)
        require(len(p15e._AxesPosition.adjust_calls) == 0,
                'J2000 write performed unexpected epoch conversion')
        four = fixture.four_values(args)
        values = [
            four['camera_solve_center']['ra_hours'],
            four['locked_target']['ra_hours'],
            four['mount_reported_position']['ra_hours'],
            four['actual_sync_main_axis_center']['ra_hours'],
        ]
        require(len(set(round(v, 12) for v in values)) == 4,
                'G1 four values are not distinct', four)
        g1 = {
            'status': 'PASS',
            'bad_extra_field_status': bad_reply['body']['status'],
            'prepare_ready': prepared['ready'],
            'prepare_label': prepared.get('preview', {}).get('label'),
            'confirm_accepted': confirmed.get('accepted'),
            'confirm_message': confirmed.get('message'),
            'confirm_sync_to_calls': confirmed.get('sync_to_calls'),
            'replay_sync_to_calls': replay_result.get('sync_to_calls'),
            'mount_sync_calls': len(fixture.mount.sync_calls),
            'driver_arguments': [
                {'ra_hours': item[0], 'dec_deg': item[1], 'epoch': item[2]}
                for item in args],
            'driver_epoch_conversion_count': len(
                p15e._AxesPosition.adjust_calls),
            'four_values': four,
        }
    return g1


def g2_g3_and_epoch_checks():
    cases = []
    for name, crval, point, expected_ra, expected_dec in (
        ('G2_north_wrap', (359.9, 75.0), (459.5, 429.5),
         p15e.G2_RA_HOURS, p15e.G2_DEC_DEG),
        ('G3_south_wrap', (0.2, -68.0), (549.5, 379.5),
         p15e.G3_RA_HOURS, p15e.G3_DEC_DEG),
    ):
        with CleanupHarness() as harness:
            fixture = p15e.Phase15EFixture(
                harness, header=p15e.make_axis_header(crval=crval),
                axis_point=point, mount_epoch='J2000')
            prepared = fixture.prepare()
            require(prepared.get('ready') is True, name + ' prepare failed',
                    prepared)
            confirmed = fixture.confirm(prepared['intent_id'])
            require(confirmed.get('accepted') is True,
                    name + ' confirm failed', confirmed)
            args = fixture.sync_args()
            require(len(args) == 1 and args[0][2] == 'J2000',
                    name + ' driver args invalid', args)
            require(abs(args[0][0] - expected_ra) < 1e-6 and
                    abs(args[0][1] - expected_dec) < 1e-6,
                    name + ' driver coordinates outside boundary expectation',
                    args)
            require(0.0 <= args[0][0] < 24.0, name + ' RA not wrapped')
            cases.append({
                'case': name,
                'driver_arguments': [
                    {'ra_hours': args[0][0], 'dec_deg': args[0][1],
                     'epoch': args[0][2]}
                ],
                'conversion_count': len(p15e._AxesPosition.adjust_calls),
            })

    with CleanupHarness() as harness:
        jnow = p15e.Phase15EFixture(harness, mount_epoch='JNOW')
        prepared = jnow.prepare()
        require(prepared.get('ready') is True, 'JNOW prepare failed', prepared)
        confirmed = jnow.confirm(prepared['intent_id'])
        require(confirmed.get('accepted') is True, 'JNOW confirm failed',
                confirmed)
        adjustments = list(p15e._AxesPosition.adjust_calls)
        args = jnow.sync_args()
        require(len(adjustments) == 1, 'JNOW conversion count not 1',
                adjustments)
        require(args[0][2] == 'JNOW' and
                abs(args[0][0] - (p15e.G1_RA_HOURS + 0.5)) < 1e-12 and
                abs(args[0][1] - (p15e.G1_DEC_DEG + 0.5)) < 1e-12,
                'JNOW driver args incorrect', args)
        jnow_record = {
            'status': 'PASS',
            'conversion_count': len(adjustments),
            'adjust_calls': adjustments,
            'driver_arguments': [
                {'ra_hours': args[0][0], 'dec_deg': args[0][1],
                 'epoch': args[0][2]}
            ],
        }

    with CleanupHarness() as harness:
        unknown = p15e.Phase15EFixture(
            harness, mount=p15e.p15a.Phase15FakeMount(),
            mount_epoch='UNKNOWN')
        unknown.mount.Epoch = p15e._AxesEpochValue('UNKNOWN')
        prepared = unknown.prepare()
        require(prepared.get('ready') is False and
                prepared.get('reason') == 'mount_epoch_unknown',
                'UNKNOWN epoch not rejected', prepared)
        require(unknown.mount.sync_calls == [],
                'UNKNOWN epoch wrote to mount')
        unknown_record = {
            'status': 'PASS',
            'prepare_ready': prepared.get('ready'),
            'reason': prepared.get('reason'),
            'sync_to_calls': len(unknown.mount.sync_calls),
            'conversion_count': len(p15e._AxesPosition.adjust_calls),
        }
    return {'status': 'PASS', 'g2_g3': cases, 'jnow': jnow_record,
            'epoch_unknown': unknown_record}


def relay_stop_overtakes_blocked_confirm():
    with CleanupHarness() as harness:
        fixture = p15e.Phase15EFixture(harness)
        prepared = fixture.prepare()
        require(prepared.get('ready') is True, 'blocked-confirm prepare failed',
                prepared)

        class BlockingConfirmChannel(
                finder_stop_module.FinderStopSimulationChannel):
            def __init__(self, inner, gate, entered):
                finder_stop_module.FinderStopSimulationChannel.__init__(
                    self, inner.token, inner.host, inner.port,
                    {'device_id': inner.device_id,
                     'session_id': inner.session_id}, enable_sync=True)
                self.gate = gate
                self.entered = entered

            def forward_sync(self, command, params, timeout=None):
                if command == finder_sync_module.FINDER_SYNC_CONFIRM_COMMAND:
                    self.entered.set()
                    if not self.gate.wait(5.0):
                        raise AssertionError('confirm gate timeout')
                return finder_stop_module.FinderStopSimulationChannel.forward_sync(
                    self, command, params, timeout=timeout)

        gate = threading.Event()
        entered = threading.Event()
        channel = BlockingConfirmChannel(fixture.env.channel, gate, entered)
        fixture.adapter._finder_sim_channel_ref = channel
        relay, transport, logs = p15e.start_sim_relay(
            harness, fixture=None, channel=channel)
        capability = p15e.bind_channel_over_relay(
            harness, relay, transport, channel, seq=5)
        require(capability.get('stop') is True and
                capability.get('sync') is True,
                'capability not declared', capability)
        transport.feed(p15e.request_frame(
            81, 'finder.sync.confirm',
            p15e.sync_params(channel, intent_id=prepared['intent_id'],
                             operation_id=p15e.OP_ID)))
        require(entered.wait(3.0), 'confirm did not reach blocked worker')
        require(fixture.mount.sync_calls == [],
                'blocked confirm wrote before STOP')
        transport.feed(p15e.request_frame(
            82, 'finder.stop',
            p15e.stop_params(stop_id='b2' * 16, link_generation=4,
                             request_key=channel.bound_request_key())))
        stop_reply = p15e.wait_for_seq(harness, transport, 82)
        require(stop_reply['body']['status'] == 200, 'STOP relay HTTP not 200')
        stop_result = stop_reply['body']['body']['result']
        require(stop_result.get('accepted') is True and
                stop_result.get('stopped') is True,
                'STOP not confirmed stopped', stop_result)
        require(stop_result.get('pending_sync_cancelled') is True and
                stop_result.get('cancelled_sync_intents') == 1,
                'STOP did not cancel pending sync', stop_result)
        require(fixture.mount.sync_calls == [],
                'STOP did not prevent native SyncTo')
        gate.set()
        conf_reply = p15e.wait_for_seq(harness, transport, 81)
        require(conf_reply['body']['status'] == 200,
                'late confirm HTTP not 200')
        result = conf_reply['body']['body']['result']
        require(result.get('accepted') is False and
                result.get('state') == 'cancelled' and
                result.get('sync_to_calls') == 0,
                'late confirm was not cancelled with zero writes', result)
        require(fixture.mount.sync_calls == [],
                'late confirm wrote after STOP')
        return {
            'status': 'PASS',
            'stop_result': {
                key: stop_result.get(key) for key in
                ('accepted', 'stopped', 'pending_sync_cancelled',
                 'cancelled_sync_intents', 'write_generation')},
            'late_confirm_result': {
                key: result.get(key) for key in
                ('accepted', 'state', 'reason', 'sync_to_calls')},
            'mount_sync_calls': len(fixture.mount.sync_calls),
        }


def default_closed_surfaces():
    with CleanupHarness() as harness:
        fixture = p15e.Phase15EFixture(harness)
        plain = fixture.module.SharpCapControlAdapter(
            fixture.app, fixture.temp.name)
        harness.addCleanup(plain.close)
        require(plain.finder_stop_simulation_binding() is None,
                'default adapter exposed stop binding')
        require(plain.finder_sync_simulation_binding() is None,
                'default adapter exposed sync binding')
        require(plain.finder_write_generation == 0,
                'default adapter write generation not zero')
        for command in FORBIDDEN_NEW_COMMANDS:
            require(command not in plain.command_handlers,
                    'default adapter registered ' + command)
            require(command not in fixture.module.SharpCapControlAdapter.allowed_commands,
                    'default adapter allowed ' + command)
        require('mount.sync' in plain.command_handlers,
                'desktop mount.sync compatibility lost')
        for command in FORBIDDEN_NEW_COMMANDS:
            require(command not in control_api.CONTROL_ALLOWED_COMMANDS,
                    'Control allowlist exposed ' + command)
            require(command not in usb_link.DEVICE_ALLOWED_COMMANDS,
                    'USB device allowlist exposed ' + command)

        stop_only = finder_sim_module.FinderStopSimulationEnvironment(
            p15e.TOKEN, fixture.adapter, fixture.binding, allowed_commands=None)
        harness.addCleanup(stop_only.close)
        require(stop_only.channel.supports_sync is False,
                'default simulation channel supports sync')
        require(stop_only.allowed_commands == frozenset(('finder.stop',)),
                'default simulation allowed commands changed',
                stop_only.allowed_commands)
        try:
            stop_only.channel.forward_sync(
                finder_sync_module.FINDER_SYNC_PREPARE_COMMAND,
                {'solution_id': p15e.SOLUTION_ID,
                 'operation_id': p15e.OP_ID})
            rejected = False
        except finder_sync_module.FinderSyncProtocolError:
            rejected = True
        require(rejected, 'default simulation channel accepted sync')
        relay, transport, logs = p15e.start_sim_relay(
            harness, fixture=None, channel=stop_only.channel)
        transport.feed(p15e.request_frame(
            121, 'finder.sync.prepare',
            {'solution_id': p15e.SOLUTION_ID, 'operation_id': p15e.OP_ID}))
        reply = p15e.wait_for_seq(harness, transport, 121)
        require(reply['body']['status'] == 403,
                'default relay did not reject sync with 403', reply)
        require(reply['body']['body'] == {'error': 'finder sync path disabled'},
                'unexpected default relay body', reply)
        require(fixture.mount.sync_calls == [],
                'default closed path wrote to mount')
        require('forward_sync' not in repr(logs),
                'default relay logs leaked sync path details')

        usb_h = (MAIN / 'usb_link.h').read_text(encoding='utf-8')
        require('#define LINK_RESPONSE_SLOTS 17' in usb_h,
                '14R6-C response slot count changed')
        require('#define LINK_RESP_BODY_MAX 16384' in usb_h,
                '14R6-C 16 KiB response cap changed')
        return {
            'status': 'PASS',
            'default_adapter_stop_binding': None,
            'default_adapter_sync_binding': None,
            'default_adapter_write_generation': 0,
            'default_sync_handlers_registered': 0,
            'desktop_mount_sync_compatible': True,
            'control_and_device_allowlists_closed': True,
            'default_simulation_allowed_commands': sorted(
                stop_only.allowed_commands),
            'default_simulation_supports_sync': False,
            'default_relay_sync_status': reply['body']['status'],
            'default_relay_sync_body': reply['body']['body'],
            'sync_to_calls': len(fixture.mount.sync_calls),
            'response_slots': 17,
            'response_body_max': 16384,
        }


def run_all(sample_count=5):
    started = time.monotonic()
    checks = {}
    checks['host_c_stop_and_sync_ui'] = run_host_c_tests()
    checks['stop_preemption'] = stop_chain_samples(sample_count)
    checks['stop_unconfirmed'] = stop_unconfirmed_sample()
    checks['main_axis_g0_g3_display'] = reference_g0_g3_and_display()
    checks['sync_g1_relay'] = relay_sync_g1_and_boundaries()
    checks['g2_g3_epochs'] = g2_g3_and_epoch_checks()
    checks['stop_overtakes_blocked_confirm'] = \
        relay_stop_overtakes_blocked_confirm()
    checks['default_closed_surfaces'] = default_closed_surfaces()

    all_pass = all(item.get('status') == 'PASS' for item in checks.values())
    f2 = [
        {
            'item': 'STOP 可调度性',
            'status': 'PASS' if checks['stop_preemption']['status'] == 'PASS'
            else 'FAIL',
            'script_evidence': 'stop_preemption',
            'note': ('原生 Stop 在全部可抢占样本中早于普通栅栏释放；'
                     '不可中断 S06 单独记录。'),
        },
        {
            'item': 'STOP 可信度',
            'status': 'PASS' if (checks['stop_unconfirmed']['status'] == 'PASS' and
                                 checks['host_c_stop_and_sync_ui']['finder_stop']['status'] == 'PASS')
            else 'FAIL',
            'script_evidence': ['stop_unconfirmed', 'host_c_stop_and_sync_ui'],
            'note': '未确认停止不误报；完整读取失败/替换矩阵见 15F 回归日志。',
        },
        {
            'item': '主镜坐标',
            'status': 'PASS' if (checks['main_axis_g0_g3_display']['status'] == 'PASS' and
                                 checks['sync_g1_relay']['status'] == 'PASS' and
                                 checks['g2_g3_epochs']['status'] == 'PASS')
            else 'FAIL',
            'script_evidence': ['main_axis_g0_g3_display', 'sync_g1_relay',
                                'g2_g3_epochs'],
            'note': 'G0–G3、显示不变、J2000/JNOW/UNKNOWN 与驱动入参。',
        },
        {
            'item': '同步授权',
            'status': 'PASS' if (checks['sync_g1_relay']['status'] == 'PASS' and
                                 checks['stop_overtakes_blocked_confirm']['status'] == 'PASS')
            else 'FAIL',
            'script_evidence': ['sync_g1_relay',
                                'stop_overtakes_blocked_confirm'],
            'note': '单次确认至多一次写入；STOP 先撤销时零写入。',
        },
        {
            'item': '目视体验',
            'status': 'PASS' if checks['host_c_stop_and_sync_ui']['finder_sync_ui']['status'] == 'PASS'
            else 'FAIL',
            'script_evidence': ['host_c_stop_and_sync_ui'],
            'note': 'SIM UI 纯 C 标签/确认/STOP 状态机；物理屏幕与夜间观感未测。',
        },
        {
            'item': '兼容与回归',
            'status': 'PASS' if checks['default_closed_surfaces']['status'] == 'PASS'
            else 'FAIL',
            'script_evidence': ['default_closed_surfaces'],
            'note': '默认写入口关闭、桌面 mount.sync 保留、14R6-C 17 槽/16 KiB；全量回归另行记录。',
        },
        {
            'item': '证据边界',
            'status': 'PASS' if all_pass else 'FAIL',
            'script_evidence': list(checks.keys()),
            'note': '仅 L1 模拟与离线编译；L2 NOT_RUN，真实硬件/物理触摸/真实运动 NOT_RUN，无发布。',
        },
    ]
    return {
        'phase': '15F',
        'mode': 'L1_SIM_ONLY',
        'started_at_epoch': started,
        'elapsed_seconds': round(time.monotonic() - started, 3),
        'all_pass': all_pass,
        'safety_boundary': {
            'serial_ports_opened': False,
            'existing_services_touched': False,
            'hardware_used': False,
            'loopback_host': '127.0.0.1',
            'ports': 'ephemeral/random only',
            'git_writes': False,
            'credentials': 'synthetic test constants only',
        },
        'checks': checks,
        'f2_table': f2,
        'not_run': {
            'L2': 'NOT_RUN (no proven isolated local Windows SharpCap/Test Camera/OmniSim environment)',
            'real_hardware': 'NOT_RUN (no flash, real touch/USB/camera/mount)',
            'physical_timing': 'NOT_MEASURED',
            'real_servo_or_sky_accuracy': 'NOT_MEASURED',
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default=None,
                        help='directory to write acceptance.json + report.txt')
    parser.add_argument('--samples', type=int, default=5,
                        help='preemptible STOP chain samples (default 5)')
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error('--samples must be >= 1')
    result = run_all(args.samples)
    payload = json.dumps(result, indent=2, sort_keys=True) + '\n'
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / 'acceptance.json').write_text(payload, encoding='utf-8')
        lines = [
            'Phase 15F L1 simulation acceptance',
            'mode: %s' % result['mode'],
            'all_pass: %s' % result['all_pass'],
            'elapsed_seconds: %s' % result['elapsed_seconds'],
            '',
            'F2 table:',
        ]
        for row in result['f2_table']:
            lines.append('- [%s] %s: %s' % (
                row['status'], row['item'], row['note']))
        lines += ['', 'not_run: %s' % json.dumps(result['not_run'],
                                                  ensure_ascii=False,
                                                  sort_keys=True), '']
        (out_dir / 'report.txt').write_text('\n'.join(lines),
                                            encoding='utf-8')
    sys.stdout.write(payload)
    return 0 if result['all_pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
