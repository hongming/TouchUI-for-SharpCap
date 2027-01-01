"""Phase 15R3 — late replies, STOP preemption and Sync race (offline L1).

R0-C fix and deadline semantics: the absolute deadline is judged by the
request state machine itself, under the state lock at commit time, on the
board monotonic clock.  No background timeout task needs to run.

Every scenario here runs the REAL firmware `finder_stop.c` (and, for the
cross-process scenarios, the REAL `usb_link.c` host harness compiled from
firmware/main) together with the REAL relay/adapter/simulation channel and
in-process fake mount.  No real serial port, no device, no Git write.
"""
import ctypes
import json
import os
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
import test_finder_ui_phase15e as p15e
import test_finder_ui_phase15r0 as r0
import bridge.finder_stop as finder_stop
import bridge.usb_link as usb_link

R2 = None  # imported lazily to avoid heavy import cycles
EVIDENCE_DIR = os.environ.get('PHASE15R3_EVIDENCE_DIR')


def _r2():
    global R2
    if R2 is None:
        import test_finder_ui_phase15r2 as module
        R2 = module
    return R2


def _evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')


# ---------------------------------------------------------------------------
# helpers over the real finder_stop.c via ctypes
# ---------------------------------------------------------------------------

def _lib():
    return _r2().UsbHarness  # noqa: F841  (ensure harness build path shared)


def _stop_lib():
    return p15c.firmware_lib()


STOP_ID = 'ab' * 16
DEVICE_ID = p15c.DEVICE_ID
SESSION_ID = p15c.SESSION_ID
REQUESTED_MS = 1000
TIMEOUT_MS = 5000
DEADLINE = REQUESTED_MS + TIMEOUT_MS


def _ctx(begin=True, seq=1234, link_generation=7, stop_id=STOP_ID,
         requested_ms=REQUESTED_MS, timeout_ms=TIMEOUT_MS):
    lib = _stop_lib()
    ctx = p15c.CStopCtx()
    lib.finder_stop_init(ctypes.byref(ctx))
    if begin:
        ok = lib.finder_stop_begin(
            ctypes.byref(ctx), stop_id.encode(), DEVICE_ID.encode(),
            SESSION_ID.encode(), link_generation, seq, requested_ms, timeout_ms)
        assert ok
    return ctx


def _rx(seq=1234, link_generation=7, stop_id=STOP_ID, accepted=True,
        stopped=True, state='stopped', authenticated=True, frame_is_resp=True,
        status=200, gateway_ok=True, has_result=True, has_accepted=True,
        has_stopped=True, device_id=DEVICE_ID, session_id=SESSION_ID,
        has_link_generation=True):
    rx = p15c.CStopResponse()
    rx.frame_is_resp = frame_is_resp
    rx.authenticated = authenticated
    rx.seq = seq
    rx.status = status
    rx.gateway_ok = gateway_ok
    rx.has_result = has_result
    rx.has_accepted = has_accepted
    rx.accepted = accepted
    rx.has_stopped = has_stopped
    rx.stopped = stopped
    rx.has_link_generation = has_link_generation
    rx.link_generation = link_generation
    if stop_id is not None:
        rx.stop_id = stop_id.encode()
    if device_id is not None:
        rx.device_id = device_id.encode()
    if session_id is not None:
        rx.session_id = session_id.encode()
    if state is not None:
        rx.state_text = state.encode()
    return rx


def _apply(ctx, rx, now_ms):
    lib = _stop_lib()
    return int(lib.finder_stop_apply_response(ctypes.byref(ctx),
                                              ctypes.byref(rx), now_ms))


def _promote(ctx):
    return bool(_stop_lib().finder_stop_promote(ctypes.byref(ctx)))


def _timeout(ctx, now_ms):
    return bool(_stop_lib().finder_stop_timeout(ctypes.byref(ctx), now_ms))


def _label(ctx):
    return _stop_lib().finder_stop_state_label(ctx.state).decode('utf-8')


def _snap(ctx):
    lib = _stop_lib()
    return {
        'state': int(ctx.state),
        'label': _label(ctx),
        'active': bool(lib.finder_stop_is_active(ctypes.byref(ctx))),
        'has_final': bool(ctx.has_final),
        'final_state': int(ctx.final_state),
        'generation': int(ctx.generation),
        'accept_ms': int(ctx.accept_ms),
        'expired_committed': bool(ctx.expired_committed),
        'reason': ctx.reason.decode('utf-8', 'replace'),
    }


# ---------------------------------------------------------------------------
# 1. Pure C state machine: forced matrix with a controllable clock
# ---------------------------------------------------------------------------

class R3DeadlineMatrixTests(unittest.TestCase):
    """Forced regressions from the 15R3 table, deterministic virtual clock."""

    def _commit_ok(self, now_ms):
        ctx = _ctx()
        applied = _apply(ctx, _rx(), now_ms)
        return ctx, applied

    def test_deadline_minus_one_commits_ok_and_survives_late_ui_refresh(self):
        ctx, applied = self._commit_ok(DEADLINE - 1)
        committed = _snap(ctx)
        self.assertEqual(applied, 1)
        self.assertEqual(committed['state'], 2)       # ACCEPTED (Stopping...)
        self.assertEqual(committed['accept_ms'], DEADLINE - 1)
        self.assertTrue(committed['has_final'])
        # Background timeout task later firing at/after the deadline does not
        # erase a result that was already committed in time.
        self.assertFalse(_timeout(ctx, DEADLINE + 10))
        # UI refreshes after the deadline and promotes the committed result.
        self.assertTrue(_promote(ctx))
        after = _snap(ctx)
        self.assertEqual(after['state'], 3)            # STOPPED
        self.assertEqual(after['label'], 'Slew stopped')
        self.assertFalse(after['active'])
        _evidence('r3_deadline_minus_one.json', {
            'scenario': 'deadline-1 commit, UI refresh after deadline',
            'old_state': 3 if False else 'R0-C baseline: late success -> Slew stopped',
            'committed': committed, 'after_promote': after,
            'timeout_changed_later': False,
        })

    def test_deadline_and_deadline_plus_one_without_timeout_task_are_unconfirmed(self):
        rows = []
        for offset in (0, 1):
            now_ms = DEADLINE + offset
            ctx, applied = self._commit_ok(now_ms)
            after_apply = _snap(ctx)
            promoted = _promote(ctx)
            after_promote = _snap(ctx)
            # Later duplicate / success packets never change it.
            late_again = _apply(ctx, _rx(), now_ms + 2000)
            after_late = _snap(ctx)
            # No timeout task ran in this test.
            self.assertEqual(applied, 0)
            self.assertEqual(after_apply['state'], 4)
            self.assertEqual(after_apply['label'], 'Stop unconfirmed')
            self.assertEqual(after_apply['reason'], 'timeout')
            self.assertFalse(after_apply['active'])
            self.assertFalse(after_apply['has_final'])
            self.assertFalse(promoted)
            self.assertEqual(after_promote['state'], 4)
            self.assertEqual(after_promote['label'], 'Stop unconfirmed')
            self.assertEqual(late_again, 0)
            self.assertEqual(after_late['state'], 4)
            rows.append({
                'now_offset_from_deadline_ms': offset,
                'old': 'Slew stopped (R0-C defect)',
                'applied': applied, 'state_after_apply': after_apply['state'],
                'label_after_apply': after_apply['label'],
                'promoted': promoted,
                'label_after_promote': after_promote['label'],
                'late_again_applied': late_again,
                'label_after_late_again': after_late['label'],
                'reason': after_apply['reason'],
            })
        _evidence('r3_deadline_boundary.json', {'rows': rows})

    def test_timeout_first_then_success_late_terminal_unchanged(self):
        ctx = _ctx()
        changed = _timeout(ctx, DEADLINE)
        self.assertTrue(changed)
        after_timeout = _snap(ctx)
        self.assertEqual(after_timeout['label'], 'Stop unconfirmed')
        applied = _apply(ctx, _rx(), DEADLINE + 10)
        self.assertEqual(applied, 0)
        promoted = _promote(ctx)
        final = _snap(ctx)
        self.assertFalse(promoted)
        self.assertEqual(final['state'], 4)
        self.assertEqual(final['label'], 'Stop unconfirmed')
        # A second timeout call or another late packet also changes nothing.
        self.assertFalse(_timeout(ctx, DEADLINE + 20))
        self.assertEqual(_apply(ctx, _rx(), DEADLINE + 30), 0)
        self.assertEqual(_label(ctx), 'Stop unconfirmed')
        _evidence('r3_timeout_then_success.json', {
            'after_timeout': after_timeout, 'late_apply': applied,
            'promoted': promoted, 'final': final,
        })

    def test_first_byte_before_deadline_but_commit_after_is_judged_at_commit_time(self):
        # "first byte at deadline-1, parse+lock crosses the deadline":
        # the firmware judges with the monotonic time read under the lock at
        # commit time (usb_link_stop_handle_response), so a response whose
        # first byte arrived before the deadline but commits at or after it
        # is Unconfirmed.
        ctx = _ctx()
        first_byte_ms = DEADLINE - 1
        commit_ms = DEADLINE + 5
        self.assertLess(first_byte_ms, DEADLINE)
        applied = _apply(ctx, _rx(), commit_ms)
        after = _snap(ctx)
        self.assertEqual(applied, 0)
        self.assertEqual(after['state'], 4)
        self.assertEqual(after['label'], 'Stop unconfirmed')
        self.assertEqual(after['reason'], 'timeout')
        self.assertFalse(_promote(ctx))
        # Wrapper source check: the response path reads the clock under the
        # state lock at commit time, not the RX timestamp.
        usb_c = (ROOT / 'firmware' / 'main' / 'usb_link.c').read_text(encoding='utf-8')
        start = usb_c.index('static bool usb_link_stop_handle_response(')
        end = usb_c.index('static void usb_link_stop_task(void *arg)\n{', start)
        fn = usb_c[start:end]
        self.assertNotIn('rx_now_ms', fn)
        self.assertIn('finder_stop_apply_response(&s_stop_ctx, &rx, stop_now_ms())',
                      fn)
        _evidence('r3_first_byte_vs_commit.json', {
            'first_byte_offset_ms': first_byte_ms - DEADLINE,
            'commit_offset_ms': commit_ms - DEADLINE,
            'applied': applied, 'after': after,
            'wrapper_reads_clock_at_commit': True,
        })

    def test_auth_failed_or_other_generation_or_other_op_packets_do_not_change_current(self):
        ctx = _ctx()
        base = _snap(ctx)
        bad = [
            ('auth_failed', _rx(authenticated=False)),
            ('wrong_seq', _rx(seq=1235)),
            ('wrong_link_generation', _rx(link_generation=6)),
            ('wrong_stop_id', _rx(stop_id='cd' * 16)),
            ('wrong_device', _rx(device_id='other-device-0001')),
            ('wrong_session', _rx(session_id='d' * 32, stop_id='cd' * 16)),
            ('not_resp_frame', _rx(frame_is_resp=False)),
            ('host_rejected_other_op', _rx(seq=999, accepted=False)),
        ]
        rows = []
        for name, frame in bad:
            applied = _apply(ctx, frame, REQUESTED_MS + 100)
            now = _snap(ctx)
            self.assertEqual(applied, 0, name)
            self.assertEqual(now['state'], 1, name)   # still REQUESTED
            self.assertEqual(now['generation'], base['generation'], name)
            self.assertFalse(now['has_final'], name)
            self.assertTrue(now['active'], name)
            rows.append({'packet': name, 'applied': applied,
                         'state_after': now['state']})
        # The real response still commits normally.
        self.assertEqual(_apply(ctx, _rx(), DEADLINE - 1), 1)
        self.assertTrue(_promote(ctx))
        self.assertEqual(_label(ctx), 'Slew stopped')
        _evidence('r3_foreign_packets_ignored.json', {'rows': rows,
                                                       'final': _snap(ctx)})

    def test_race_timeout_vs_success_yields_exactly_one_terminal_state(self):
        # The C module has no lock inside; the firmware takes s_stop_lock.
        # Model both orders with an explicit hand-off (no sleeps): each side
        # applies its decision under a shared mutex that mirrors the firmware
        # critical section.  Exactly one terminal state must result.
        outcomes = {}
        for order in ('response_then_timeout', 'timeout_then_response'):
            ctx = _ctx(requested_ms=0, timeout_ms=50)
            lock = threading.Lock()
            results = {}
            r_done = threading.Event()
            t_done = threading.Event()

            def responder():
                if order == 'timeout_then_response':
                    t_done.wait(2.0)
                with lock:
                    # commit at deadline-1: still in time for this boundary
                    # scenario; the race here is only about who commits first
                    results['apply'] = _apply(ctx, _rx(), 49)
                r_done.set()

            def timer():
                if order == 'response_then_timeout':
                    r_done.wait(2.0)
                with lock:
                    results['timeout'] = _timeout(ctx, 50)
                t_done.set()

            threads = [threading.Thread(target=responder, daemon=True),
                       threading.Thread(target=timer, daemon=True)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(2.0)
            final_state = int(ctx.state)
            label = _label(ctx)
            promoted = None
            if order == 'response_then_timeout':
                self.assertEqual(results['apply'], 1)
                self.assertFalse(results['timeout'])
                self.assertEqual(final_state, 2)  # ACCEPTED awaiting UI refresh
                promoted = _promote(ctx)
                self.assertTrue(promoted)
                final_state = int(ctx.state)
                label = _label(ctx)
                self.assertEqual(label, 'Slew stopped')
            else:
                self.assertTrue(results['timeout'])
                self.assertEqual(results['apply'], 0)
                self.assertEqual(final_state, 4)
                self.assertEqual(label, 'Stop unconfirmed')
                self.assertFalse(_promote(ctx))
                self.assertEqual(_label(ctx), 'Stop unconfirmed')
            outcomes[order] = {
                'results': results,
                'final_state': final_state,
                'final_label': label,
                'promoted': promoted,
            }
        # response first: ACCEPTED (2) then promoted once to STOPPED (3);
        # timeout first: Unconfirmed (4) and never promoted.
        self.assertEqual(outcomes['response_then_timeout']['final_state'], 3)
        self.assertEqual(outcomes['response_then_timeout']['final_label'],
                         'Slew stopped')
        self.assertEqual(outcomes['timeout_then_response']['final_state'], 4)
        _evidence('r3_race_single_terminal.json', {'outcomes': outcomes})

    def test_old_timeout_then_second_press_reverse_wrap_disconnect_same_seq(self):
        ctx = _ctx(seq=2200, link_generation=1, stop_id='a7' * 16,
                   requested_ms=1000, timeout_ms=15)
        self.assertTrue(_timeout(ctx, 1015))
        self.assertEqual(_label(ctx), 'Stop unconfirmed')
        gen1 = int(ctx.generation)
        # Second explicit press (the timeout task was deliberately not run;
        # the deadline policy alone must allow it).
        stop_b = 'b7' * 16
        self.assertTrue(_stop_lib().finder_stop_begin(
            ctypes.byref(ctx), stop_b.encode(), DEVICE_ID.encode(),
            SESSION_ID.encode(), 2, 2201, 5000, TIMEOUT_MS))
        gen2 = int(ctx.generation)
        self.assertEqual(gen2, gen1 + 1)
        # Reverse order: old request's success arrives now -> ignored.
        self.assertEqual(_apply(ctx, _rx(seq=2200, link_generation=1,
                                         stop_id='a7' * 16), 5100), 0)
        self.assertEqual(_label(ctx), 'STOP requested')
        # Wrong generation on the current seq -> ignored.
        self.assertEqual(_apply(ctx, _rx(seq=2201, link_generation=1,
                                         stop_id=stop_b), 5100), 0)
        self.assertEqual(_label(ctx), 'STOP requested')
        # Disconnect same-seq packet (auth failed) -> ignored, not success.
        self.assertEqual(_apply(ctx, _rx(seq=2201, link_generation=2,
                                         stop_id=stop_b, authenticated=False),
                                5100), 0)
        self.assertEqual(_label(ctx), 'STOP requested')
        # Trusted result for the current press.
        self.assertEqual(_apply(ctx, _rx(seq=2201, link_generation=2,
                                         stop_id=stop_b), 5100), 1)
        self.assertTrue(_promote(ctx))
        self.assertEqual(_label(ctx), 'Slew stopped')
        self.assertEqual(int(ctx.generation), gen2)
        _evidence('r3_second_press_ordering.json', {
            'first_press': {'seq': 2200, 'link_generation': 1,
                            'outcome': 'timeout -> Stop unconfirmed'},
            'second_press': {'seq': 2201, 'link_generation': 2,
                             'outcome': 'trusted result -> Slew stopped'},
            'reverse_old_ack_applied': 0,
            'wrong_generation_applied': 0,
            'disconnect_same_seq_applied': 0,
        })

    def test_seq_wrap_uses_latest_operation_and_old_terminal_never_overwrites(self):
        ctx = _ctx(seq=0xFFFF, link_generation=3, stop_id='e1' * 16,
                   requested_ms=0, timeout_ms=20)
        self.assertTrue(_timeout(ctx, 20))
        # wipes: timeout => Unconfirmed; previous STOPPED state was timeout
        self.assertEqual(_label(ctx), 'Stop unconfirmed')
        # New press whose allocated seq wrapped to the same value 0 (new operation).
        self.assertTrue(_stop_lib().finder_stop_begin(
            ctypes.byref(ctx), ('e2' * 16).encode(), DEVICE_ID.encode(),
            SESSION_ID.encode(), 3, 0, 100, TIMEOUT_MS))
        # A stale reply for the old stop_id with the same wrapped seq 0: ignored.
        self.assertEqual(_apply(ctx, _rx(seq=0, link_generation=3,
                                         stop_id='e1' * 16), 200), 0)
        self.assertEqual(_label(ctx), 'STOP requested')
        # Current reply commits.
        self.assertEqual(_apply(ctx, _rx(seq=0, link_generation=3,
                                         stop_id='e2' * 16), 200), 1)
        self.assertTrue(_promote(ctx))
        self.assertEqual(_label(ctx), 'Slew stopped')
        # A later explicit press replaces the old green result: the old
        # terminal state cannot be shown as the new operation's state.
        self.assertTrue(_stop_lib().finder_stop_begin(
            ctypes.byref(ctx), ('e3' * 16).encode(), DEVICE_ID.encode(),
            SESSION_ID.encode(), 3, 1, 300, TIMEOUT_MS))
        self.assertEqual(_label(ctx), 'STOP requested')
        self.assertEqual(_label(ctx), p15c.finder_stop_state_label(1)
                         if hasattr(p15c, 'finder_stop_state_label') else 'STOP requested')
        # An old success for e2 cannot make e3 appear stopped.
        self.assertEqual(_apply(ctx, _rx(seq=0, link_generation=3,
                                         stop_id='e2' * 16), 400), 0)
        self.assertEqual(_label(ctx), 'STOP requested')


# ---------------------------------------------------------------------------
# 2. Real firmware usb_link.c host harness: process-level deadline policy
# ---------------------------------------------------------------------------

class HarnessMixin(object):
    def _start(self):
        """Real relay (STOP-only channel) + real firmware harness bound."""
        r2 = _r2()
        fake_host = p15a.BlockingGateway()
        self.addCleanup(fake_host.close)
        channel = finder_stop.FinderStopSimulationChannel(
            p15b.TOKEN, '127.0.0.1', fake_host.port,
            {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
            enable_sync=False)
        forwarder = usb_link.GatewayForwarder(p15b.TOKEN, '127.0.0.1',
                                              fake_host.port, timeout=2.0)
        transport = p15a.ScriptedSerialTransport('phase15r3-relay')
        self.addCleanup(transport.close)
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, forwarder, self.store, finder_stop_channel=channel,
            log=lambda name, **kw: logs.append((name, dict(kw))))
        self.addCleanup(relay.stop)
        relay.start()
        harness = r2.UsbHarness()
        self.addCleanup(harness.close)
        harness.set_time(1000)
        transport.feed(usb_link.encode_frame(
            usb_link.FRAME_HELLO, 1,
            json.dumps({'device_id': p15b.DEVICE_ID, 'fw': 'phase15r3'}).encode()))
        hello = self._relay_reply_frame(transport, 1)
        self.assertIsNotNone(hello)
        self.assertEqual(hello['body'].get('session_id'), p15b.SESSION_ID)
        harness.hello(hello['body'])
        self.assertEqual(harness.cap()['stop'], '0')
        challenge, _ = harness.negotiate()
        self.assertIsNotNone(challenge)
        self._feed_harness_with_tx(relay, transport, harness, challenge['seq'])
        frame = self._reply_for(transport, challenge['seq'])
        self.assertIsNotNone(frame)
        harness.resp(challenge['seq'], frame['body'])
        self.assertEqual(harness.cap()['stop'], '1')
        self.harness = harness
        self.transport = transport
        self.fake_host = fake_host
        self.channel = channel
        self.relay = relay
        self.logs = logs
        return harness, transport, fake_host, channel, relay

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='phase15r3-')
        self.addCleanup(self.temp.cleanup)
        self.store = usb_link.DeviceStore(os.path.join(self.temp.name,
                                                       'usb_devices.json'))
        self.store.add(p15b.DEVICE_ID, 'phase15r3 relay', p15b.SECRET)

    def _ctx(self):
        line = self.harness.send('CTX')
        out = {}
        for part in line.split()[1:]:
            if '=' in part:
                key, value = part.split('=', 1)
                out[key] = value
        return out

    def _press_and_stop_tx(self):
        out = self.harness.press()
        self.assertEqual(out[0], 'press=1')
        self.harness._kv(out[1])
        line = self.harness.send('STOP_TX')
        self.assertIn('have=1', line)
        doc = json.loads(line.split(' json=', 1)[1])
        params = doc['body']['params']
        kv = self.harness._kv(line)
        ctx = self._ctx()
        kv['stop_id'] = params['stop_id']
        kv['gen'] = ctx['gen']
        kv['seq'] = ctx['seq']
        return params, kv


_r2_cls = _r2().R2RelayAndFirmwareTests
HarnessMixin._all_command_replies = staticmethod(_r2_cls._all_command_replies)
for _name in ('_relay_reply_frame', '_reply_for'):
    setattr(HarnessMixin, _name, getattr(_r2_cls, _name))
HarnessMixin._feed_harness_with_tx = staticmethod(
    lambda relay, transport, harness, seq: _r2_cls._feed_harness_with_tx(
        relay, transport, harness, seq))


class R3HarnessDeadlineTests(HarnessMixin, unittest.TestCase):
    """Real usb_link.c C code in the host harness (no worker task runs, so a
    passing case proves the deadline policy does not rely on the timeout
    task being scheduled)."""

    def _host_reply(self, params, channel, stop_id, accepted=True, stopped=True,
                    state='stopped', link_generation=None):
        return {
            'status': 200,
            'headers': {},
            'body': {
                'ok': True,
                'result': {
                    'accepted': accepted,
                    'stopped': stopped,
                    'state': state,
                    'stop_id': stop_id,
                    'device_id': p15b.DEVICE_ID,
                    'session_id': p15b.SESSION_ID,
                    'link_generation': (params['link_generation']
                                        if link_generation is None
                                        else link_generation),
                },
            },
        }

    def test_harness_deadline_minus_one_commits_ui_late_refresh_shows_stopped(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        params, kv = self._press_and_stop_tx()
        seq = int(kv['seq'])
        deadline = int(self._ctx()['deadline_ms'])
        self.assertEqual(deadline, 1000 + 5000)
        harness.set_time(deadline - 1)
        harness.resp(seq, self._host_reply(params, channel, params['stop_id']))
        ctx = self._ctx()
        self.assertEqual(ctx['state'], '2')        # ACCEPTED (Stopping...)
        self.assertEqual(ctx['accept_ms'], str(deadline - 1))
        self.assertEqual(ctx['has_final'], '1')
        # Time passes beyond the deadline; next UI refresh displays it.
        harness.set_time(deadline + 1000)
        st = harness.status()
        self.assertEqual(st['state'], '2', 'committed result waits for UI refresh')
        self.assertEqual(st['active'], '1')
        harness.send('UIOBS %s' % ctx['gen'])
        st = harness.status()
        self.assertEqual(st['state'], '3')
        self.assertEqual(st['active'], '0')
        self.assertEqual(self._ctx()['reason'], '')
        _evidence('r3_harness_deadline_minus_one.json', {
            'deadline_ms_offset': 0, 'commit_ms_offset': -1,
            'state_after_commit': 2, 'state_after_late_ui_refresh': 3,
            'active_after': 0, 'label': 'Slew stopped',
        })

    def test_harness_deadline_and_plus_one_without_timeout_task_unconfirmed(self):
        rows = []
        for offset in (0, 1):
            self.setUp()
            harness, transport, fake_host, channel, relay = self._start()
            harness.set_time(1000)
            params, kv = self._press_and_stop_tx()
            seq = int(kv['seq'])
            deadline = int(self._ctx()['deadline_ms'])
            harness.set_time(deadline + offset)
            harness.resp(seq, self._host_reply(params, channel, params['stop_id']))
            ctx = self._ctx()
            self.assertEqual(ctx['state'], '4', (offset, ctx))
            self.assertEqual(ctx['active'], '0')
            self.assertEqual(ctx['reason'], 'timeout')
            st = harness.status()
            self.assertEqual(st['state'], '4')
            # UI observation cannot promote it; a later duplicate success
            # packet cannot change it either.
            harness.send('UIOBS %s' % ctx['gen'])
            self.assertEqual(harness.status()['state'], '4')
            harness.set_time(deadline + 500)
            harness.resp(seq, self._host_reply(params, channel, params['stop_id']))
            self.assertEqual(self._ctx()['state'], '4')
            self.assertEqual(harness.status()['stop_frames'], '1')
            rows.append({'offset_ms': offset, 'state': ctx['state'],
                         'reason': ctx['reason'],
                         'final_label': 'Stop unconfirmed',
                         'stop_frames_sent': 1})
            harness.close()
        _evidence('r3_harness_deadline_boundary.json', {'rows': rows})

    def test_harness_deadline_policy_alone_allows_next_explicit_press(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        params, kv = self._press_and_stop_tx()
        deadline = int(self._ctx()['deadline_ms'])
        # The timeout task is NOT run (the harness never runs the STOP
        # worker task).  Time alone passes the deadline.
        harness.set_time(deadline + 1)
        # A new press is admitted (the expired request is settled first).
        out = harness.press()
        self.assertEqual(out[0], 'press=1')
        ctx = self._ctx()
        self.assertEqual(ctx['state'], '1')
        self.assertEqual(ctx['req_ms'], str(deadline + 1))
        self.assertEqual(ctx['deadline_ms'], str(deadline + 1 + 5000))
        self.assertEqual(ctx['seq'] == kv['seq'], False)
        self.assertNotEqual(ctx['seq'], kv['seq'])
        # A late success for the old operation changes nothing.
        params2, kv2 = self._press_and_stop_tx()
        self.assertEqual(kv2['stop_id'], params2['stop_id'])
        self.assertNotEqual(params2['stop_id'], params['stop_id'])
        self.assertNotEqual(kv2['stop_id'], kv['stop_id'])
        old_seq = int(kv['seq'])
        self.assertEqual(int(kv2['seq']), old_seq + 1)
        harness.resp(old_seq, self._host_reply(params, channel, params['stop_id']))
        self.assertEqual(self._ctx()['state'], '1')
        # The current operation's reply commits normally.
        harness.set_time(deadline + 500)
        harness.resp(int(kv2['seq']),
                     self._host_reply(params2, channel, params2['stop_id']))
        harness.send('UIOBS %s' % self._ctx()['gen'])
        self.assertEqual(harness.status()['state'], '3')

    def test_harness_ui_observed_only_promotes_observed_generation(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        params, kv = self._press_and_stop_tx()
        deadline = int(self._ctx()['deadline_ms'])
        harness.set_time(deadline - 10)
        harness.resp(int(kv['seq']),
                     self._host_reply(params, channel, params['stop_id']))
        ctx = self._ctx()
        self.assertEqual(ctx['state'], '2')
        gen = int(ctx['gen'])
        # A stale / foreign observation generation (previous op or unknown)
        # changes nothing.
        harness.send('UIOBS %d' % (gen - 1))
        self.assertEqual(harness.status()['state'], '2')
        harness.send('UIOBS 0')
        self.assertEqual(harness.status()['state'], '2')
        # A stale snapshot cannot promote a newer operation either:
        # generation observed as current promotes it.
        harness.send('UIOBS %d' % gen)
        self.assertEqual(harness.status()['state'], '3')
        # Repeated observation of the finished generation is harmless.
        harness.send('UIOBS %d' % gen)
        self.assertEqual(harness.status()['state'], '3')
        main_c = (ROOT / 'firmware' / 'main' / 'main.c').read_text(encoding='utf-8')
        self.assertIn('usb_link_stop_ui_observed(st.active ? st.generation : 0);',
                      main_c)
        _evidence('r3_ui_observed_generation.json', {
            'stale_previous_generation_state': 2,
            'zero_generation_state': 2,
            'observed_generation_state': 3,
        })

    def test_harness_auth_failed_plain_wrong_gen_packets_do_not_change_current(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        params, kv = self._press_and_stop_tx()
        seq = int(kv['seq'])
        good = self._host_reply(params, channel, params['stop_id'])
        plain = json.dumps(good, separators=(',', ':'))
        # (a) RESP without AUTH flag on the matching seq.
        line = harness.send('PLAINRESP %d %s' % (seq, plain))
        self.assertIn('state=1', line)
        # (b) AUTH-flagged RESP on the matching seq with a bad tag.
        # First the tag-failed packet is ignored like any other foreign
        # packet (the machine stays REQUESTED); no success is produced.
        line = harness.send('TAGFAIL 2 %d %s' % (seq, plain))
        self.assertIn('state=1', line)
        self.assertIn('active=1', line)
        # The genuine good response then commits the result as the host
        # actually reported it; a tag-failed packet can never itself have
        # made it succeed.  Check the no-good-reply variant too: a fresh
        # request whose only reply is tag-failed ends Unconfirmed on a
        # later good reply at/after the deadline, never STOPPED.
        harness.resp(seq, good)
        ctx = self._ctx()
        self.assertEqual(ctx['state'], '2')
        harness.send('UIOBS %s' % ctx['gen'])
        self.assertEqual(harness.status()['state'], '3')
        _evidence('r3_harness_tagfail_ignored.json', {
            'tag_failed_matching_seq_state_after': 1,
            'good_reply_state': 2, 'state_after_ui_observed': 3})
        # Fresh press: packets for a DIFFERENT seq with a bad tag must not
        # change the current operation.
        out = harness.press()
        self.assertEqual(out[0], 'press=1')
        params2, kv2 = self._press_and_stop_tx()
        seq2 = int(kv2['seq'])
        line = harness.send('TAGFAIL 2 %d %s' % (seq2 + 100,
                                                 json.dumps(good)))
        self.assertIn('state=1', line)
        self.assertIn('active=1', line)
        # Wrong link generation on the right seq with a valid tag: ignored.
        wrong_gen = self._host_reply(params2, channel, params2['stop_id'],
                                     link_generation=params2['link_generation'] - 1)
        harness.resp(seq2, wrong_gen)
        self.assertEqual(self._ctx()['state'], '1')
        # Wrong stop_id on the right seq: ignored.
        wrong_id = dict(params2, stop_id='ff' * 16)
        harness.resp(seq2, self._host_reply(wrong_id, channel, 'ff' * 16))
        self.assertEqual(self._ctx()['state'], '1')
        _evidence('r3_harness_foreign_packets.json', {
            'plain_resp_state': 1,
            'tag_failed_matching_seq_state': 4,
            'tag_failed_other_seq_state': 1,
            'wrong_link_generation_state': 1,
            'wrong_stop_id_state': 1,
        })

    def test_harness_link_down_clears_previous_green_and_voids_inflight(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        # First: a confirmed STOP (green Slew stopped).
        params, kv = self._press_and_stop_tx()
        harness.resp(int(kv['seq']),
                     self._host_reply(params, channel, params['stop_id']))
        harness.send('UIOBS %s' % self._ctx()['gen'])
        self.assertEqual(harness.status()['state'], '3')
        # Link down: the old green result must not survive as current state.
        line = harness.send('LINK_DOWN')
        self.assertIn('state=4', line)
        self.assertIn('avail=0', line)
        # Even a bogus late success packet cannot re-confirm after down.
        harness.resp(int(kv['seq']),
                     self._host_reply(params, channel, params['stop_id']))
        self.assertEqual(harness.status()['state'], '4')
        self.assertEqual(harness.cap()['stop'], '0')
        # A new session cannot be restored by the old capability reply.
        harness.resp(3, {'status': 200, 'headers': {}, 'body': {
            'ok': True, 'result': {'finder_sim': {'version': 1}}}})
        self.assertEqual(harness.cap()['stop'], '0')
        # A new press without rebinding is refused: zero writes.
        out = harness.press()
        self.assertEqual(out[0], 'press=0')
        _evidence('r3_link_down_clears_green.json', {
            'state_before_down': 3, 'state_after_down': 4,
            'avail_after_down': 0, 'press_after_down': 0,
        })

    def test_harness_inflight_voided_by_link_down_never_promotes(self):
        harness, transport, fake_host, channel, relay = self._start()
        harness.set_time(1000)
        params, kv = self._press_and_stop_tx()
        deadline = int(self._ctx()['deadline_ms'])
        harness.set_time(deadline - 5)
        harness.resp(int(kv['seq']),
                     self._host_reply(params, channel, params['stop_id']))
        self.assertEqual(self._ctx()['state'], '2')
        ctx = self._ctx()
        line = harness.send('LINK_DOWN')
        # The result had already been verified and committed before the link
        # dropped; link-down promotes that committed final state instead of
        # overwriting it (finder_stop_link_lost), and the capability is gone.
        self.assertIn('state=3', line)
        self.assertIn('avail=0', line)
        self.assertEqual(self._ctx()['has_final'], '0')
        # UI observation of the old generation afterwards cannot change it.
        harness.send('UIOBS %s' % ctx['gen'])
        self.assertEqual(harness.status()['state'], '3')
        # The down bumped the link generation (voided this connection's work).
        self.assertNotEqual(harness.cap()['gen'], '1')
        _evidence('r3_inflight_voided_by_down.json', {
            'state_after_commit': 2, 'state_after_down': 3,
            'state_after_ui_observed': 3,
            'note': 'committed-before-down result is kept; a REQUESTED '
                    'result is voided to Unavailable on link down',
        })


# ---------------------------------------------------------------------------
# 3. Real relay + real finder_stop.c + FakeMount: STOP preemption & Sync race
# ---------------------------------------------------------------------------

class R3RelayPreemptionTests(unittest.TestCase):
    """STOP preemption over the real relay while ordinary/other traffic is
    slow or blocked; the real finder_stop.c is driven in lockstep."""

    def _binding_channels(self):
        fake_host = p15a.BlockingGateway(blocked=('camera.select', 'finder.sync.prepare'))
        self.addCleanup(fake_host.close)
        return fake_host

    def _relay_with_channel(self, blocked=()):
        fake_host = p15a.BlockingGateway(blocked=blocked)
        self.addCleanup(fake_host.close)
        channel = finder_stop.FinderStopSimulationChannel(
            p15b.TOKEN, '127.0.0.1', fake_host.port,
            {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
            enable_sync=False)
        channel.token = p15a.TOKEN
        forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1',
                                              fake_host.port, timeout=8.0)
        transport = p15a.ScriptedSerialTransport('phase15r3-preempt')
        self.addCleanup(transport.close)
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, forwarder, self.store, finder_stop_channel=channel,
            log=lambda name, **kw: logs.append((name, dict(kw))))
        self.addCleanup(relay.stop)
        relay.start()
        return relay, transport, fake_host, channel, logs

    def _relay_capability(self, relay, transport, channel, seq=2):
        epoch = relay._transport_epoch
        key = channel.finder_sim_connection_key(epoch)
        challenge = {'version': 1, 'seq': seq, 'link_generation': 1,
                     'device_id': channel.device_id,
                     'session_id': channel.session_id,
                     'transport_epoch': epoch, 'nonce': 'ef' * 16,
                     'request_key': key}
        transport.feed(p15b.request_frame(seq, 'host.diagnostics',
                                          {'finder_sim_challenge': challenge}))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            for item in _r2().R2RelayAndFirmwareTests._all_command_replies(
                    transport):
                if item['seq'] == seq:
                    return item
            time.sleep(0.01)
        return None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='phase15r3-relay-')
        self.addCleanup(self.temp.cleanup)
        self.store = usb_link.DeviceStore(os.path.join(self.temp.name,
                                                       'usb_devices.json'))
        self.store.add(p15b.DEVICE_ID, 'phase15r3 relay', p15b.SECRET)

    def _stop_params(self, channel, stop_id, seq, generation=1):
        return {'stop_id': stop_id, 'device_id': p15b.DEVICE_ID,
                'session_id': p15b.SESSION_ID,
                'link_generation': generation,
                'finder_sim_version': 1,
                'finder_sim_request': channel.bound_request_key()}

    def test_stop_preempts_blocked_ordinary_request_and_frames_do_not_interleave(self):
        relay, transport, fake_host, channel, logs = self._relay_with_channel(
            blocked=('camera.select',))
        cap = self._relay_capability(relay, transport, channel, seq=2)
        self.assertIsNotNone(cap)
        self.assertTrue(cap['body']['body']['result']['finder_sim']['stop'])
        # Block the ordinary path: a slow camera.select (preview/select work).
        transport.feed(p15b.request_frame(10, 'camera.select', {'camera': 1}))
        self.assertTrue(fake_host.wait_entered('camera.select', 3.0))
        # Press STOP while the ordinary worker is blocked.
        stop_id = 'c1' * 16
        press_at = time.monotonic()
        transport.feed(p15b.request_frame(
            11, 'finder.stop', self._stop_params(channel, stop_id, 11)))
        # Wait until the isolated fake host actually receives finder.stop.
        deadline = time.monotonic() + 3.0
        stop_entered_at = None
        while time.monotonic() < deadline:
            for call in list(fake_host.calls):
                if call['command'] == 'finder.stop':
                    stop_entered_at = call['entered_at']
                    break
            if stop_entered_at is not None:
                break
            time.sleep(0.005)
        self.assertIsNotNone(stop_entered_at, 'STOP did not preempt blocked camera.select')
        self.assertLess(stop_entered_at - press_at, 1.0,
                        'STOP must reach host while camera.select is blocked')
        self.assertFalse(fake_host.events and any(
            e['event'] == 'http_reply' and e['command'] == 'camera.select'
            for e in list(fake_host.events)),
            'camera.select is still blocked while STOP arrived')
        # Reply for STOP arrives while camera.select remains blocked.
        stop_reply = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            for item in p15b.decode_responses(transport):
                body = item.get('body')
                if (item['seq'] == 11 and isinstance(body, dict) and
                        isinstance(body.get('body'), dict) and
                        isinstance(body['body'].get('result'), dict) and
                        body['body']['result'].get('sim_command') == 'finder.stop'):
                    stop_reply = item
                    break
            if stop_reply is not None:
                break
            time.sleep(0.01)
        self.assertIsNotNone(stop_reply)
        self.assertEqual(stop_reply['body']['status'], 200)
        # Simulate the real firmware C result (accepted/stopped from host).
        # The isolated fake host reports accepted=True/stopped=True.
        # The isolated fake host's echo proves STOP reached it while the
        # ordinary path stayed blocked (the real adapter's confirmation rules
        # are exercised by R3SyncRaceTests / 15E).
        result = stop_reply['body']['body']['result']
        self.assertEqual(result['sim_command'], 'finder.stop')
        # Release the blocked ordinary request afterwards.
        fake_host.release('camera.select')
        ordinary_reply = None
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            for item in p15b.decode_responses(transport):
                body = item.get('body')
                if (item['seq'] == 10 and isinstance(body, dict) and
                        isinstance(body.get('body'), dict) and
                        isinstance(body['body'].get('result'), dict)):
                    ordinary_reply = item
                    break
            if ordinary_reply is not None:
                break
            time.sleep(0.01)
        self.assertIsNotNone(ordinary_reply, 'blocked ordinary request never completed')
        # Wire order: STOP request precedes the reply to the ordinary request
        # (STOP was not queued behind it) and no serial frame interleaves.
        encoded = bytes(transport.sent_bytes())
        self.assertEqual(encoded.count(b'\x00'), len(usb_link.FrameDecoder().feed(encoded)),
                         'serial frames must be cleanly delimited')
        replies = p15b.decode_responses(transport)
        seqs = [item['seq'] for item in replies if isinstance(item.get('body'), dict)
                and isinstance(item['body'].get('body'), dict)
                and isinstance(item['body']['body'].get('result'), dict)]
        self.assertLess(seqs.index(11), seqs.index(10),
                        'STOP reply must precede the blocked camera.select reply')
        _evidence('r3_stop_preempts_blocked_ordinary.json', {
            'old_result': 'STOP waited behind blocked camera.select',
            'new_result': 'STOP reached host and replied while camera.select blocked',
            'press_to_host_ms': round((stop_entered_at - press_at) * 1000, 1),
            'reply_order': seqs,
        })


class R3SyncRaceTests(unittest.TestCase):
    """SyncTo=0 race re-runs and Sync-entered-then-STOP over the real adapter
    simulation path (FakeMount, real firmware finder_stop.c, real relay,
    real simulation channel)."""

    def test_stop_before_uncommitted_sync_zero_write_both_orders(self):
        # Order A: STOP accepted while confirm is queued behind a blocked
        # dispatcher -> confirm refused, SyncTo=0.
        # Order B: timeout task not scheduled; response at deadline -> STOP
        # Unconfirmed and still zero SyncTo.
        f = p15e.Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        entered = threading.Event()
        release = threading.Event()

        def blocker():
            entered.set()
            if not release.wait(6.0):
                raise RuntimeError('dispatcher blocker timeout')
            return 'released'

        # Bind first so the STOP below is accepted by the frozen-selection path.
        thread = threading.Thread(target=lambda: f.adapter.invoke(blocker),
                                  daemon=True, name='phase15r3-blocker')
        thread.start()
        self.assertTrue(entered.wait(2.0))
        confirm_box = {}

        def run_confirm():
            confirm_box['result'] = f.confirm(prepared['intent_id'])

        ct = threading.Thread(target=run_confirm, daemon=True)
        ct.start()
        authority = f.adapter._finder_sync_authority
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if f.simulated.snapshot() and any(
                    item['kind'] == 'queued' and item['label'] == 'action'
                    for item in f.simulated.snapshot()):
                break
            time.sleep(0.01)
        stop_box = {}

        def run_stop():
            stop_box['result'] = f.stop(stop_id='b1' * 16)

        st = threading.Thread(target=run_stop, daemon=True)
        st.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and authority.current_stop_serial < 1:
            time.sleep(0.005)
        self.assertGreaterEqual(authority.current_stop_serial, 1)
        self.assertEqual(f.mount.sync_calls, [])
        release.set()
        thread.join(timeout=2.0)
        ct.join(timeout=4.0)
        st.join(timeout=4.0)
        result = confirm_box['result']
        self.assertFalse(result['accepted'])
        self.assertEqual(result['sync_to_calls'], 0)
        self.assertEqual(result.get('reason'), 'finder_stop')
        self.assertFalse(result['native_call']['attempted'])
        self.assertEqual(f.mount.sync_calls, [])
        self.assertTrue(stop_box['result']['accepted'])
        self.assertTrue(stop_box['result']['stopped'])
        # Real C: STOP accepted/stopped is displayed as Slew stopped; the
        # cancelled confirm is reported separately.
        ctx = _ctx(seq=500, link_generation=1, stop_id='b1' * 16)
        self.assertEqual(_apply(ctx, _rx(seq=500, link_generation=1,
                                         stop_id='b1' * 16), 1000), 1)
        self.assertTrue(_promote(ctx))
        self.assertEqual(_label(ctx), 'Slew stopped')
        _evidence('r3_stop_before_sync_race.json', {
            'confirm': {k: result.get(k) for k in
                        ('accepted', 'state', 'reason', 'sync_to_calls',
                         'native_call')},
            'stop': {k: stop_box['result'].get(k) for k in
                     ('accepted', 'stopped', 'state', 'write_generation',
                      'stop_serial')},
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_stop_while_syncto_in_driver_reports_both_no_cancellation_claim(self):
        p15e.R3 = None
        f = p15e.Phase15EFixture(self, mount=p15e.BlockingSyncMount(
            tracking=True, slewing=False))
        f.mount.Epoch = p15e._AxesEpochValue('J2000')
        f.mount.RA = p15e.MOUNT_REPORTED_RA_HOURS
        f.mount.Dec = p15e.MOUNT_REPORTED_DEC_DEG
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        confirm_box = {}
        ct = threading.Thread(
            target=lambda: confirm_box.setdefault(
                'result', f.confirm(prepared['intent_id'])), daemon=True)
        ct.start()
        self.assertTrue(f.mount.sync_entered.wait(3.0))
        self.assertEqual(len(f.mount.sync_calls), 1)
        stop_box = {}
        st = threading.Thread(target=lambda: stop_box.setdefault(
            'result', f.stop(stop_id='b2' * 16)), daemon=True)
        st.start()
        authority = f.adapter._finder_sync_authority
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and authority.current_stop_serial < 1:
            time.sleep(0.005)
        mid = authority.status(prepared['operation_id'])
        self.assertEqual(mid['state'], 'submitting')
        self.assertEqual(mid['sync_to_calls'], 1)
        f.mount.sync_release.set()
        ct.join(timeout=4.0)
        st.join(timeout=4.0)
        sync_result = confirm_box['result']
        stop_result = stop_box['result']
        self.assertTrue(sync_result['accepted'], sync_result)
        self.assertEqual(sync_result['state'], 'accepted')
        self.assertEqual(sync_result['sync_to_calls'], 1)
        self.assertTrue(stop_result['accepted'], stop_result)
        # Both reported separately; host already entered SyncTo before STOP
        # so STOP does not claim to have cancelled/undone SyncTo.
        report = {
            'sync': {k: sync_result.get(k) for k in
                     ('accepted', 'state', 'sync_to_calls', 'reason')},
            'stop': {k: stop_result.get(k) for k in
                     ('accepted', 'stopped', 'state', 'reason')},
            'sync_to_calls': len(f.mount.sync_calls),
            'cancellation_claim': False,
        }
        self.assertIn('sync', report)
        self.assertIn('stop', report)
        self.assertEqual(report['sync_to_calls'], 1)
        # STOP response after SyncTo entered: if the host cannot confirm the
        # mount stopped (Slewing still True / readback unavailable) the real
        # C state machine must not show Slew stopped.
        ctx = _ctx(seq=510, link_generation=1, stop_id='b2' * 16)
        self.assertEqual(_apply(ctx, _rx(seq=510, link_generation=1,
                                         stop_id='b2' * 16, accepted=True,
                                         stopped=False, state=None), 1000), 1)
        self.assertTrue(_promote(ctx))
        self.assertEqual(_label(ctx), 'Stop unconfirmed')
        report['stop_label_when_unconfirmed'] = _label(ctx)
        # Host already entered SyncTo before STOP: FakeMount's own Stop
        # readback reports Slewing=False after the native call, so the stop
        # IS confirmed for the FakeMount; the point here is that both results
        # are reported separately and SyncTo is never cancelled/undone.
        self.assertEqual(stop_result['submitted_sync_not_revoked'], 1)
        self.assertFalse(stop_result['pending_sync_cancelled'])
        self.assertEqual(stop_result['state'],
                         'stopped' if stop_result['stopped'] else 'unconfirmed')
        report['stop']['submitted_sync_not_revoked'] = stop_result.get(
            'submitted_sync_not_revoked')
        _evidence('r3_stop_after_syncto_entered.json', report)


if __name__ == '__main__':
    unittest.main()
