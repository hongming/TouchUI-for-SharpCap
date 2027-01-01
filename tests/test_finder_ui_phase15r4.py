"""Phase 15R4 — SIM-only observability, isolated test tool and build gates.

L1 offline only (in-process fake devices, temporary loopback, host-compiled
real firmware C code).  No serial port, no board, no SharpCap, no Git write.
"""
import ctypes
import json
import os
import re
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
import test_finder_ui_phase15c as p15c
import test_finder_ui_phase15r0 as r0
import test_finder_ui_phase15r2 as r2
import test_finder_ui_phase15r3 as r3
import bridge.finder_stop as finder_stop
import bridge.usb_link as usb_link


def _percentile_nearest_rank(samples, fraction):
    values = sorted(samples)
    if not values:
        return None
    rank = max(1, int(-( -fraction * len(values) // 1)))  # ceil(fraction*N)
    rank = int(fraction * len(values))
    if fraction * len(values) > rank:
        rank += 1
    rank = min(max(rank, 1), len(values))
    return values[rank - 1]


class R4StructuresAndGatesTests(unittest.TestCase):
    def read(self, rel):
        return (ROOT / rel).read_text(encoding='utf-8')

    def test_default_build_has_no_observability_or_stop_entries(self):
        cfg = self.read('firmware/main/finder_config.h')
        self.assertIn('#ifdef CONFIG_TOUCHUI_FINDER_SIM_STOP', cfg)
        self.assertIn('#define FINDER_SIM_STOP_ENABLED 0', cfg)
        # 15R4B-6: the generated firmware/sdkconfig is not committed; the
        # committed default configuration is sdkconfig.defaults (the SIM
        # option is default-off in Kconfig and never enabled there).  If a
        # local generated sdkconfig exists it must not enable SIM either.
        defaults = self.read('firmware/sdkconfig.defaults')
        self.assertNotIn('CONFIG_TOUCHUI_FINDER_SIM_STOP', defaults)
        local = ROOT / 'firmware' / 'sdkconfig'
        if local.is_file():
            sdkconfig = local.read_text(encoding='utf-8')
            self.assertNotIn('CONFIG_TOUCHUI_FINDER_SIM_STOP=y', sdkconfig)
            self.assertIn('# CONFIG_TOUCHUI_FINDER_SIM_STOP is not set', sdkconfig)
        cmake = self.read('firmware/main/CMakeLists.txt')
        block = cmake[cmake.index('if(CONFIG_TOUCHUI_FINDER_SIM_STOP)'):
                      cmake.index('endif()', cmake.index('if(CONFIG_TOUCHUI_FINDER_SIM_STOP)'))]
        for name in ('finder_stop.c', 'finder_sync_ui.c', 'finder_obs.c'):
            self.assertIn(name, block)
        # finder_obs has empty stubs for the default build; it is only
        # compiled when the SIM gate is enabled.
        self.assertNotIn('"finder_obs.c"', cmake[:cmake.index('if(CONFIG_TOUCHUI_FINDER_SIM_STOP)')])
        main_c = self.read('firmware/main/main.c')
        for token in ('finder_obs_init(', 'finder_obs_note_touch_sample(',
                      'finder_obs_note_ui_render(', 'finder_obs_note_ui_commit(',
                      'bsp_touch_diag_snapshot('):
            # every reference sits inside an #if FINDER_SIM_STOP_ENABLED block
            idx = main_c.index(token)
            before = main_c[:idx]
            self.assertGreater(before.rfind('#if FINDER_SIM_STOP_ENABLED'),
                               before.rfind('#else'), token)
        # main.c never calls finder_obs outside SIM guards: count occurrences
        # and assert each has a SIM guard before it after the last #else/#endif
        # (approximation: ensure an #if FINDER_SIM_STOP_ENABLED appears in the
        # preceding 4000 chars).
        for token in ('finder_obs_init(', 'finder_obs_note_touch_sample('):
            idx = main_c.index(token)
            self.assertIn('#if FINDER_SIM_STOP_ENABLED', main_c[max(0, idx - 4000):idx])
        # usb_link.c obs hooks are inside the SIM block
        usb_c = self.read('firmware/main/usb_link.c')
        sim_block = usb_c[usb_c.index('/* ---- Phase 15B: SIM-only Finder STOP path'):
                          usb_c.index('#else /* !FINDER_SIM_STOP_ENABLED */')]
        for token in ('finder_obs_note_stop_press(', 'finder_obs_note_stop_sent(',
                      'finder_obs_note_stop_final('):
            self.assertIn(token, sim_block)
        # no NVS usage in finder_obs.c
        obs_c = self.read('firmware/main/finder_obs.c')
        self.assertNotIn('nvs_', obs_c)
        self.assertNotIn('malloc', obs_c)
        self.assertNotIn('heap_caps', obs_c)
        # BSP counters are SIM-gated
        bsp = self.read('firmware/components/esp32_p4_wifi6_touch_lcd_4b/esp32_p4_wifi6_touch_lcd_4b.c')
        self.assertIn('#if defined(CONFIG_TOUCHUI_FINDER_SIM_STOP)', bsp)
        self.assertIn('bsp_touch_diag_snapshot', bsp)
        cap_fn = bsp[bsp.index('static esp_err_t bsp_touch_read_capture'):]
        cap_fn = cap_fn[:cap_fn.index('\n}\n')]
        self.assertIn('s_touch_diag_samples++', cap_fn)
        self.assertIn('CONFIG_TOUCHUI_FINDER_SIM_STOP', cap_fn)

    def test_finder_obs_host_test_passes(self):
        temp = tempfile.TemporaryDirectory(prefix='phase15r4-obs-')
        self.addCleanup(temp.cleanup)
        shim = Path(temp.name)
        (shim / 'sdkconfig.h').write_text('#pragma once\n#define CONFIG_TOUCHUI_FINDER_SIM_STOP 1\n')
        cc = os.environ.get('CC', 'cc')
        exe = shim / 'test_finder_obs'
        r = subprocess.run([cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                            '-I', str(shim), '-I', str(ROOT / 'firmware/main'),
                            str(ROOT / 'firmware/host_tests/test_finder_obs.c'),
                            str(ROOT / 'firmware/main/finder_obs.c'), '-o', str(exe)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('finder_obs: all checks passed', run.stdout)

    def test_capture_tool_simulated_end_to_end_and_real_mode_refused(self):
        temp = tempfile.TemporaryDirectory(prefix='phase15r4-cap-')
        self.addCleanup(temp.cleanup)
        session = Path(temp.name) / 'session'
        tool = [sys.executable, str(ROOT / 'tools/phase15r_capture.py')]

        def run(*args, expect=0):
            r = subprocess.run(tool + list(args), capture_output=True, text=True,
                               cwd=str(ROOT))
            self.assertEqual(r.returncode, expect, (args, r.stdout, r.stderr))
            return r

        pre = run('preflight', '--session-dir', str(session))
        self.assertIn('"ok": true', pre.stdout)
        self.assertIn('"serial_opened": false', pre.stdout)
        run('start', '--session-dir', str(session))
        for trial in (1, 2, 3, 4, 5):
            out = run('ready', '--session-dir', str(session), '--trial', str(trial))
            data = json.loads(out.stdout)
            self.assertEqual(data['trial'], trial)
            if trial == 1:
                self.assertEqual(data['status'], 200)
                self.assertIn('finder.stop', data['host_commands'])
            if trial == 2:
                self.assertTrue(data['preempted'])
            if trial == 3:
                self.assertEqual(data['status'], 403)
                self.assertEqual(data['host_commands'], [])
            if trial == 4:
                self.assertEqual(data['label'], 'Stop unconfirmed')
                self.assertEqual(data['applied'], 0)
                self.assertFalse(data['promoted'])
            if trial == 5:
                self.assertEqual(data['status'], 403)
                self.assertEqual(data['host_commands'], [])
        counts = json.loads(run('counts', '--session-dir', str(session)).stdout)
        self.assertGreater(counts['events'], 5)
        export_path = Path(temp.name) / 't1.jsonl'
        run('export', '--session-dir', str(session), '--trial', '1',
            '--out', str(export_path))
        lines = export_path.read_text(encoding='utf-8').splitlines()
        self.assertTrue(lines)
        events = [json.loads(line) for line in lines]
        for ev in events:
            self.assertEqual(set(ev.keys()), {'run_id', 'trial', 'source',
                                              'op_alias', 'side', 'event',
                                              'monotonic_ms', 'result', 'reason'})
            self.assertEqual(ev['trial'], 1)
        # No redaction leaks in the event file: no 32+ hex runs, no secrets
        raw = export_path.read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'[0-9a-fA-F]{24,}', raw))
        self.assertNotIn(p15b.DEVICE_ID, raw)
        run('stop', '--session-dir', str(session))
        run('cleanup', '--session-dir', str(session))
        self.assertFalse(json.loads((session / 'session.json').read_text())['running'])
        # real mode refused unless authorized (no serial code exists)
        real = run('preflight', '--session-dir', str(Path(temp.name) / 'real'),
                   '--mode', 'real', '--board', 'x', '--port', '/dev/null',
                   '--host', 'h', '--authorize-stage', '15R5', expect=2)
        self.assertIn('not available', real.stderr)
        src = (ROOT / 'tools/phase15r_capture.py').read_text(encoding='utf-8')
        self.assertNotIn('serial.Serial', src)
        self.assertNotIn('import serial', src)
        # start before preflight fails cleanly
        bad = run('start', '--session-dir', str(Path(temp.name) / 'nopre'), expect=1)
        self.assertIn('preflight', bad.stderr)


class _ReplyHelper(object):
    _all_command_replies = staticmethod(r2.R2RelayAndFirmwareTests._all_command_replies)
    _feed_harness_with_tx = staticmethod(r2.R2RelayAndFirmwareTests._feed_harness_with_tx)
    _relay_reply_frame = r2.R2RelayAndFirmwareTests._relay_reply_frame
    _reply_for = r2.R2RelayAndFirmwareTests._reply_for


class R4HarnessAndLatencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='phase15r4-')
        self.addCleanup(self.temp.cleanup)
        self.store = usb_link.DeviceStore(os.path.join(self.temp.name,
                                                       'usb_devices.json'))
        self.store.add(p15b.DEVICE_ID, 'phase15r4 relay', p15b.SECRET)

    def _start(self):
        fake_host = p15a.BlockingGateway(blocked=('camera.select',))
        self.addCleanup(fake_host.close)
        channel = finder_stop.FinderStopSimulationChannel(
            p15b.TOKEN, '127.0.0.1', fake_host.port,
            {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
            enable_sync=False)
        channel.token = p15a.TOKEN
        forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1',
                                              fake_host.port, timeout=8.0)
        transport = p15a.ScriptedSerialTransport('phase15r4-relay')
        self.addCleanup(transport.close)
        logs = []
        relay = usb_link.UsbLinkRelay(transport, forwarder, self.store,
                                      finder_stop_channel=channel,
                                      log=lambda name, **kw: logs.append((name, dict(kw))))
        self.addCleanup(relay.stop)
        relay.start()
        harness = r2.UsbHarness()
        self.addCleanup(harness.close)
        harness.set_time(1000)
        transport.feed(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1,
            json.dumps({'device_id': p15b.DEVICE_ID, 'fw': 'phase15r4'}).encode()))
        hello = _ReplyHelper._relay_reply_frame(_ReplyHelper(), transport, 1)
        self.assertIsNotNone(hello)
        harness.hello(hello['body'])
        challenge, _ = harness.negotiate()
        _ReplyHelper._feed_harness_with_tx(relay, transport, harness,
                                                     challenge['seq'])
        frame = _ReplyHelper._reply_for(_ReplyHelper(), transport, challenge['seq'])
        self.assertIsNotNone(frame)
        harness.resp(challenge['seq'], frame['body'])
        self.assertEqual(harness.cap()['stop'], '1')
        return relay, transport, fake_host, channel, harness

    def test_harness_obs_commands_and_summary_redacted(self):
        relay, transport, fake_host, channel, harness = self._start()
        # The harness initialises the real finder_obs module with a build id.
        harness.send('OBSINIT test-build 7 1000')
        out = harness.press()
        self.assertEqual(out[0], 'press=1')
        ctx = harness._kv(harness.send('CTX'))
        harness.set_time(1000)
        stop_id = ctx['sid'] if 'sid' in ctx else json.loads(
            harness.send('STOP_TX').split(' json=', 1)[1])['body']['params']['stop_id']
        reply = {'status': 200, 'headers': {}, 'body': {'ok': True, 'result': {
            'accepted': True, 'stopped': True, 'state': 'stopped',
            'stop_id': stop_id, 'device_id': p15b.DEVICE_ID,
            'session_id': p15b.SESSION_ID,
            'link_generation': int(ctx.get('link_gen') or 1)}}}
        harness.resp(int(ctx['seq']), reply)
        harness.send('UIOBS %s' % ctx['gen'])
        summary_text = harness.send('OBS')
        self.assertTrue(summary_text.startswith('obs json='), summary_text[:80])
        summary = json.loads(summary_text[len('obs json='):])
        self.assertEqual(summary['build'], 'test-build')
        self.assertEqual(summary['boot_reason'], 7)
        c = summary['counters']
        self.assertGreaterEqual(c['press_accepted'], 1)
        # the worker task does not run in the harness, so no frame is sent;
        # the UI commit of the host-driven reply is still counted below
        self.assertEqual(c['stop_sent'], 0)
        names = [e['event'] for e in summary['events_tail']]
        self.assertIn('press', names)
        self.assertIn('resp_apply', names)
        results = dict((e['event'], e['result']) for e in summary['events_tail'])
        self.assertEqual(results['press'], 'started')
        self.assertEqual(results['resp_apply'], 'accepted')
        # redaction: no full device id / session / secret in the summary
        for forbidden in (p15b.DEVICE_ID, p15b.SESSION_ID, p15b.SECRET.hex(),
                          'request_key', 'finder_sim_request', 'mac'):
            self.assertNotIn(forbidden, summary_text)
        self.assertIsNone(re.search(r'[0-9a-f]{32,}', summary_text))

    def test_latency_stats_100_normal_and_100_preemptible_slow(self):
        """Real C state machine + real relay + fake host: 100 normal STOPs
        and 100 STOPs preempting a blocked ordinary request.  Measures host
        UI-feedback-to-reply (board-equivalent state commit is measured in the
        pure-C test) and press->FakeMount.Stop entry latency."""
        # Part 1: pure-C touch->commit latency (UI feedback): 100 normal
        lib = p15c.firmware_lib()
        normal_ui = []
        slow_ui = []
        for mode, bucket in (('normal', normal_ui), ('slow', slow_ui)):
            for i in range(100):
                ctx = p15c.CStopCtx()
                lib.finder_stop_init(ctypes.byref(ctx))
                t0 = time.perf_counter()
                ok = lib.finder_stop_begin(ctypes.byref(ctx), ('ab' * 16).encode(),
                                           r3.DEVICE_ID.encode(), r3.SESSION_ID.encode(),
                                           1, 1000 + i, 1000, 5000)
                self.assertTrue(ok)
                rx = r3._rx(seq=1000 + i, link_generation=1)
                applied = lib.finder_stop_apply_response(ctypes.byref(ctx), ctypes.byref(rx), 1500)
                t1 = time.perf_counter()
                self.assertEqual(applied, 1)
                bucket.append((t1 - t0) * 1000.0)
        # Part 2: real relay + real channel (adapter boundary) latency:
        # 100 normal STOPs and 100 STOPs while a slow ordinary request is
        # blocked (preemption).  host_enter->host_reply plus press->host entry.
        relay_stats = {'normal': [], 'slow': []}
        failures = 0
        fake_host = p15a.BlockingGateway(blocked=('camera.select',))
        self.addCleanup(fake_host.close)
        channel = finder_stop.FinderStopSimulationChannel(
            p15b.TOKEN, '127.0.0.1', fake_host.port,
            {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
            enable_sync=True)
        channel.token = p15a.TOKEN
        # Bind with a per-connection key derived from a temporary channel.
        forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1', fake_host.port,
                                              timeout=8.0)
        transport = p15a.ScriptedSerialTransport('phase15r4-lat')
        self.addCleanup(transport.close)
        relay = usb_link.UsbLinkRelay(transport, forwarder, self.store,
                                      finder_stop_channel=channel)
        self.addCleanup(relay.stop)
        relay.start()
        epoch = relay._transport_epoch
        key = channel.finder_sim_connection_key(epoch)
        challenge = {'version': 1, 'seq': 2, 'link_generation': 1,
                     'device_id': channel.device_id, 'session_id': channel.session_id,
                     'transport_epoch': epoch, 'nonce': 'ef' * 16, 'request_key': key}
        transport.feed(p15b.request_frame(2, 'host.diagnostics',
                                          {'finder_sim_challenge': challenge}))
        deadline = time.monotonic() + 3.0
        bound = None
        while time.monotonic() < deadline:
            for item in p15b.decode_responses(transport):
                body = item.get('body')
                if item['seq'] == 2 and isinstance(body, dict) and isinstance(body.get('body'), dict):
                    res = body['body'].get('result') or {}
                    if res.get('finder_sim'):
                        bound = res['finder_sim']
            if bound:
                break
            time.sleep(0.005)
        self.assertIsNotNone(bound)

        def wait_reply(seq, timeout=3.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                for item in p15b.decode_responses(transport):
                    body = item.get('body')
                    if (item['seq'] == seq and isinstance(body, dict) and
                            isinstance(body.get('body'), dict) and
                            isinstance(body['body'].get('result'), dict)):
                        return item
                time.sleep(0.001)
            return None

        seq = 100
        # Warm-up
        for i in range(3):
            seq += 1
            params = {'stop_id': '%032x' % (i + 1), 'device_id': p15b.DEVICE_ID,
                      'session_id': p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': key}
            t0 = time.monotonic()
            transport.feed(p15b.request_frame(seq, 'finder.stop', params))
            wait_reply(seq)
        for n in range(100):
            seq += 1
            params = {'stop_id': '%032x' % (0x1000 + n), 'device_id': p15b.DEVICE_ID,
                      'session_id': p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': key}
            t0 = time.monotonic()
            transport.feed(p15b.request_frame(seq, 'finder.stop', params))
            rep = wait_reply(seq)
            t1 = time.monotonic()
            if rep is None or rep['body']['status'] != 200:
                failures += 1
            else:
                relay_stats['normal'].append((t1 - t0) * 1000.0)
        for n in range(100):
            ord_seq = seq + 1
            transport.feed(p15b.request_frame(ord_seq, 'camera.select', {'camera': 1}))
            fake_host.wait_entered('camera.select', 3.0)
            seq += 2
            params = {'stop_id': '%032x' % (0x2000 + n), 'device_id': p15b.DEVICE_ID,
                      'session_id': p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': key}
            t0 = time.monotonic()
            transport.feed(p15b.request_frame(seq, 'finder.stop', params))
            rep = wait_reply(seq)
            t1 = time.monotonic()
            fake_host.release('camera.select')
            # wait the ordinary reply to drain before the next iteration
            wait_reply(ord_seq, timeout=3.0)
            if rep is None or rep['body']['status'] != 200:
                failures += 1
            else:
                relay_stats['slow'].append((t1 - t0) * 1000.0)
        # Phase 15R4A-3 relabel (values unchanged): the first block times one
        # finder_stop.c begin+apply + state-label call on the host, a state
        # machine microbenchmark, not UI feedback through the product UI path;
        # the second block is the old test's simulated relay forward time
        # (fake host answered 200, no adapter/native Stop), not a native-entry
        # measurement.  Neither is UI or native-entry acceptance (15R4A-3).
        stats = {
            'normal_100': {'n': len(relay_stats['normal']), 'failures': failures},
            'slow_100': {'n': len(relay_stats['slow'])},
            'legacy_not_ui_or_native_evidence': (
                'host C state-machine microbenchmark and old simulated '
                'forward time; kept for history only'),
            'host_c_state_machine_microbenchmark_ms': {
                'normal': {'p50': round(_percentile_nearest_rank(normal_ui, 0.5), 4),
                           'p95': round(_percentile_nearest_rank(normal_ui, 0.95), 4),
                           'max': round(max(normal_ui), 4)},
                'slow': {'p50': round(_percentile_nearest_rank(slow_ui, 0.5), 4),
                         'p95': round(_percentile_nearest_rank(slow_ui, 0.95), 4),
                         'max': round(max(slow_ui), 4)}},
            'legacy_simulated_forward_ms': {
                'normal_p50': round(_percentile_nearest_rank(relay_stats['normal'], 0.5), 3),
                'normal_p95': round(_percentile_nearest_rank(relay_stats['normal'], 0.95), 3),
                'normal_max': round(max(relay_stats['normal']), 3),
                'slow_p50': round(_percentile_nearest_rank(relay_stats['slow'], 0.5), 3),
                'slow_p95': round(_percentile_nearest_rank(relay_stats['slow'], 0.95), 3),
                'slow_max': round(max(relay_stats['slow']), 3)},
        }
        self.assertEqual(len(relay_stats['normal']), 100)
        self.assertEqual(len(relay_stats['slow']), 100)
        self.assertEqual(failures, 0)
        self.assertLessEqual(
            stats['host_c_state_machine_microbenchmark_ms']['normal']['p95'], 100.0)
        self.assertLessEqual(stats['legacy_simulated_forward_ms']['slow_p95'], 500.0)
        out_dir = os.environ.get('PHASE15R4_EVIDENCE_DIR')
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / 'latency_stats.json').write_text(
                json.dumps(stats, indent=1, sort_keys=True) + '\n', encoding='utf-8')


if __name__ == '__main__':
    unittest.main()
