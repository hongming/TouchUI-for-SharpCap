"""Phase 15R4A-5 — offline replay of real-C redacted observation events and the
STOP-stall checkpoint (L1 only: host C compile, in-memory byte streams, no
serial port, no board, no network, no SharpCap).

Covers:
  * `tools/phase15r_capture.py replay` verdicts on export documents produced
    by the REAL firmware/main/finder_obs.c compiled on the host, on L1_SIM
    chain records and on synthesized negative samples;
  * where each STOP stopped advancing (last trustworthy checkpoint) and the
    loss counts (ring gap, duplicates, out-of-order, invalid lines, boots);
  * determinism (same input -> identical verdict/counters) and redaction of
    fictional sensitive markers from stdout/stderr;
  * `--mode real` refused with exit 2 for every command (before any file or
    peripheral access); replay refuses non-regular inputs;
  * the default ELF build compiles finder_obs.c to no-op stubs (no export);
  * `SHIM_FILES`/`DEFAULT_SDKCONFIG_H` reused from the 15R4A suite.

Run:  python3 -B -m pytest -q -p no:cacheprovider tests/test_finder_ui_phase15r4a5.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15r4a as R4A  # noqa: E402

TOOL = [sys.executable, str(ROOT / 'tools' / 'phase15r_capture.py')]
MAIN = ROOT / 'firmware' / 'main'

# Host driver around the REAL finder_obs.c (SIM build): writes the redacted
# export documents as JSON Lines into a file / stdout -- the 'in-memory
# receiver' is the finder_obs_export_buf_t text buffer; nothing touches a
# device or a network address.
GEN_C = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "finder_obs.h"
static finder_obs_export_buf_t xb;
static void emit(int64_t now_ms)
{
    finder_obs_export_json(&xb, sizeof(xb.text), true, now_ms);
    if (xb.info.ok && xb.text[0]) { fputs(xb.text, stdout); fputc('\n', stdout); }
}
static void render(bool vis, bool hit, bool sup, const char *reason, int64_t ms)
{
    finder_obs_note_ui_render(vis, hit, sup, FINDER_OBS_SRC_UI, reason ? reason : "", ms);
}
static void ev(finder_obs_source_t s, const char *event, int64_t ms, const char *result,
               const char *reason)
{
    (void)finder_obs_event(s, "", event, ms, result, reason);
}
int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    const char *sc = argv[1];
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    if (strcmp(sc, "default") == 0) {
        /* default (non-SIM) build: every call is a no-op stub, no export */
        finder_obs_init("l1-gen", 1, 1000);
        finder_obs_op_begin("stop1", 1);
        finder_obs_note_touch_sample(1, false, true, false);
        finder_obs_export_json(&xb, sizeof(xb.text), true, 1100);
        printf("{\"default_build\":true,\"export_ok\":%d,\"export_bytes\":%u}\n",
               xb.info.ok ? 1 : 0, (unsigned)xb.info.bytes);
        return 0;
    }
    finder_obs_init("l1-gen", 1, 1000);
    finder_obs_set_link_generation(6);
    render(false, false, false, "", 1000);
    finder_obs_op_begin("hbt", 0);
    ev(FINDER_OBS_SRC_HEARTBEAT, "heartbeat", 31000, "ok", "hb");
    emit(31000);
    ev(FINDER_OBS_SRC_HEARTBEAT, "heartbeat", 61000, "ok", "hb");
    emit(61000);
    if (strcmp(sc, "idle_two_heartbeats") == 0) { emit(61100); return 0; }
    finder_obs_op_begin("stop1", 1);
    if (strcmp(sc, "bsp_no_edge") == 0) {
        /* BSP read error, no edge, UI hidden: zero STOP logs */
        finder_obs_note_touch_sample(0, true, false, false);
        emit(62000);
        return 0;
    }
    if (strcmp(sc, "bsp_read_error_hidden") == 0) {
        ev(FINDER_OBS_SRC_BSP, "bsp", 1010, "read_error", "edge");
        emit(1030);
        return 0;
    }
    if (strcmp(sc, "hit_not_registered") == 0) {
        ev(FINDER_OBS_SRC_BSP, "bsp", 1010, "ok", "edge");
        render(true, true, false, "", 1005);
        finder_obs_note_touch_sample(1, false, true, false);
        emit(1030);
        return 0;
    }
    if (strcmp(sc, "edge_ui_hidden") == 0) {
        /* BSP read error instead of a valid edge, UI still hidden: the last
         * trustworthy record is the hidden UI snapshot, not a BSP edge */
        ev(FINDER_OBS_SRC_BSP, "bsp", 1010, "read_error", "edge");
        emit(1030);
        return 0;
    }
    if (strcmp(sc, "no_capability") == 0) {
        render(true, true, false, "", 1005);
        ev(FINDER_OBS_SRC_CONFIG, "cap", 1018, "unbound", "no_bound_capability");
        finder_obs_note_stop_press(3, 0, 1020);
        render(true, false, false, "", 1030);
        emit(1040);
        return 0;
    }
    if (strcmp(sc, "press_rejected") == 0) {
        render(true, true, false, "", 1005);
        finder_obs_note_stop_press(2, 0, 1020);
        ev(FINDER_OBS_SRC_STOP_TRIGGER, "press", 1020, "not_ready", "lock_busy");
        emit(1040);
        return 0;
    }
    if (strcmp(sc, "double_press_merged") == 0) {
        render(true, true, false, "", 1005);
        ev(FINDER_OBS_SRC_CAPTURE, "cap", 1019, "ok", "stop");
        finder_obs_note_stop_press(5, 1, 1020);
        finder_obs_note_stop_press(4, 1, 1022);
        emit(1040);
        return 0;
    }
    /* accepted STOP round: cap bound/registered then press started */
    render(true, true, false, "", 1005);
    finder_obs_note_touch_sample(1, false, true, false);
    ev(FINDER_OBS_SRC_CAPTURE, "cap", 1019, "ok", "stop");
    finder_obs_note_stop_press(5, 1, 1020);
    finder_obs_note_stop_sent(1030);
    if (strcmp(sc, "wrong_key") == 0) {
        /* relay rejected the request key: bad_key on the uplink */
        finder_obs_note_stop_resp(false, "bad_key", 1040);
        emit(1050);
        return 0;
    }
    finder_obs_note_stop_resp(true, "", 1040);
    ev(FINDER_OBS_SRC_GATEWAY, "gateway_forwarded", 1045, "ok", "verified");
    ev(FINDER_OBS_SRC_DISPATCH, "dispatch_accepted", 1050, "ok", "handler");
    ev(FINDER_OBS_SRC_MOUNT, "mount_enter", 1055, "started", "native_stop");
    ev(FINDER_OBS_SRC_MOUNT, "mount_return", 1060, "ok", "native_stop");
    if (strcmp(sc, "sent_no_reply") == 0) {
        finder_obs_note_stop_final(4, "timeout", 6020);
        render(true, true, true, "timeout", 6040);
        emit(181000);
        return 0;
    }
    if (strcmp(sc, "readback_missing") == 0) {
        ev(FINDER_OBS_SRC_MOUNT, "slewing_fresh", 1065, "fail", "unreadable");
        finder_obs_note_stop_final(3, "readback_failed", 1070);
        finder_obs_note_ui_commit(3, 1, 1080);
        emit(1090);
        return 0;
    }
    ev(FINDER_OBS_SRC_MOUNT, "slewing_fresh", 1065, "ok", "false");
    finder_obs_note_stop_final(3, "", 1070);
    if (strcmp(sc, "final_no_ui_commit") == 0) {
        /* final verdict present, UI commit missing (render suppressed) */
        render(true, true, true, "inflight", 1085);
        emit(1090);
        return 0;
    }
    finder_obs_note_ui_commit(3, 1, 1080);
    render(true, true, false, "", 1090);
    emit(1100);
    if (strcmp(sc, "confirmed") == 0) return 0;
    if (strcmp(sc, "sync_pending") == 0) {
        /* second round: STOP while a Sync verification is pending -> the
         * pending Sync is cancelled, the native mount Stop never entered.
         * Records mirror finder_stop.c/usb_link.c: sync_state pending under
         * the sync op, then the STOP round with its own press/sent and the
         * cancelled final verdict. */
        finder_obs_op_begin("sync1", 2);
        ev(FINDER_OBS_SRC_DISPATCH, "sync_state", 1105, "pending", "verify");
        finder_obs_op_begin("stop2", 2);
        ev(FINDER_OBS_SRC_CAPTURE, "cap", 1106, "ok", "stop");
        ev(FINDER_OBS_SRC_STOP_TRIGGER, "sync_state", 1110, "cancel", "sync1");
        finder_obs_note_stop_press(5, 2, 1112);
        finder_obs_note_stop_sent(1116);
        ev(FINDER_OBS_SRC_GATEWAY, "gateway_forwarded", 1118, "ok", "verified");
        ev(FINDER_OBS_SRC_DISPATCH, "dispatch_accepted", 1119, "ok", "handler");
        finder_obs_note_stop_final(5, "sync_cancelled", 1120);
        finder_obs_note_ui_commit(5, 2, 1125);
        ev(FINDER_OBS_SRC_DISPATCH, "sync_state", 1128, "cancelled", "stop_won");
        emit(1130);
        return 0;
    }
    if (strcmp(sc, "late_timeout") == 0) {
        /* second round: no reply before the deadline -> unconfirmed timeout;
         * the late reply is judged at the deadline and cannot change it */
        finder_obs_op_begin("stop2", 2);
        render(true, true, false, "", 2100);
        ev(FINDER_OBS_SRC_CAPTURE, "cap", 2102, "ok", "stop");
        finder_obs_note_stop_press(5, 2, 2110);
        finder_obs_note_stop_sent(2120);
        ev(FINDER_OBS_SRC_GATEWAY, "gateway_forwarded", 2130, "ok", "verified");
        ev(FINDER_OBS_SRC_DISPATCH, "dispatch_accepted", 2140, "ok", "handler");
        ev(FINDER_OBS_SRC_MOUNT, "mount_enter", 2145, "started", "native_stop");
        ev(FINDER_OBS_SRC_MOUNT, "mount_return", 2150, "ok", "native_stop");
        finder_obs_note_stop_final(4, "timeout", 6120);
        ev(FINDER_OBS_SRC_MOUNT, "slewing_fresh", 6121, "ok", "false");
        render(true, true, true, "timeout", 6130);
        finder_obs_note_stop_final(4, "timeout", 6120);
        ev(FINDER_OBS_SRC_LINK_RX, "resp_uplink", 6150, "matched", "late");
        ev(FINDER_OBS_SRC_LINK_RX, "resp_apply", 6120, "expired", "late");
        render(true, true, false, "", 6160);
        emit(6200);
        return 0;
    }
    if (strcmp(sc, "ring_overflow") == 0) {
        /* a second round fills the 64-entry ring: 16 events overwritten and
         * reported by the export as a loss marker before the surviving tail */
        finder_obs_op_begin("stop2", 2);
        for (int i = 0; i < 80; i++) {
            char nm[24];
            snprintf(nm, sizeof(nm), "ev%02d", i);
            ev(FINDER_OBS_SRC_UI, nm, 2000 + i, "ok", "r");
        }
        emit(3000);
        return 0;
    }
    if (strcmp(sc, "two_boots") == 0) {
        /* second boot: same boot_reason and link generation, new seq space */
        finder_obs_init("l1-gen", 1, 2000);
        finder_obs_set_link_generation(6);
        render(false, false, false, "", 2010);
        ev(FINDER_OBS_SRC_SYSTEM, "boot", 2012, "warm", "b2");
        emit(2030);
        emit(2100);
        return 0;
    }
    return 4;
}
'''


def _cc():
    return R4A._compiler()


def _gen_build(variant):
    """variant 'sim' -> real finder_obs.c with CONFIG_TOUCHUI_FINDER_SIM_STOP=1;
    'default' -> the product default header (SIM_STOP unset)."""
    cached = _gen_build.cache.get(variant)
    if cached:
        return Path(cached)
    cc = _cc()
    if cc is None:
        raise unittest.SkipTest('host C compiler not found')
    base = Path(tempfile.mkdtemp(prefix='phase15r4a5-gen-'))
    _gen_build.dirs.append(str(base))
    (base / 'sdkconfig.h').write_text(
        R4A.SHIM_FILES['sdkconfig.h'] if variant == 'sim' else R4A.DEFAULT_SDKCONFIG_H,
        encoding='utf-8')
    (base / 'gen.c').write_text(GEN_C, encoding='utf-8')
    exe = base / 'gen'
    r = subprocess.run(
        list(cc) + ['-std=c11', '-O0', '-Wall', '-Wextra', '-Werror', '-I', str(base),
         '-I', str(MAIN), str(base / 'gen.c'), str(MAIN / 'finder_obs.c'), '-o', str(exe)],
        capture_output=True, text=True, timeout=240)
    if r.returncode != 0:
        raise AssertionError('gen compile failed: ' + r.stderr[-3000:])
    _gen_build.cache[variant] = str(exe)
    return exe


_gen_build.cache = {}
_gen_build.dirs = []


def tearDownModule():
    for d in _gen_build.dirs:
        shutil.rmtree(d, True)


def _gen(scenario, variant='sim'):
    r = subprocess.run([str(_gen_build(variant)), scenario], capture_output=True,
                       timeout=60)
    return r.returncode, r.stdout.decode('utf-8')


def _stdout_lines(scenario):
    rc, out = _gen(scenario)
    if rc != 0:
        raise AssertionError('gen %s rc=%s' % (scenario, rc))
    return out


def _replay(text, extra=None, use_stdin=True, timeout=120, ident=True):
    ident_args = ['--run-id', 'r15r4a5', '--trial', '1'] if ident else []
    args = TOOL + ['replay', '--input', '-'] + ident_args + ['--json'] + list(extra or [])
    data = text.encode('utf-8') if isinstance(text, str) else text
    r = subprocess.run(args, input=data if use_stdin else None, capture_output=True,
                       timeout=timeout, cwd=str(ROOT))
    verdict = None
    if r.stdout:
        try:
            verdict = json.loads(r.stdout.decode('utf-8'))
        except ValueError:
            verdict = None
    return r.returncode, verdict, r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')


def _ops(verdict):
    t = verdict['trials'][0]
    return t['checkpoint_evidence']


# ---------------------------------------------------------------------------
# sample builders for synthesized L1_SIM / negative inputs
# ---------------------------------------------------------------------------
def _l1(stop_source='L1_SIM', **over):
    base = {'schema_version': 'u4.obs.v1', 'run_id': 'r15r4a5-s', 'trial': 2,
            'source': stop_source, 'clock_id': 'host_mono', 'boot_alias': 5001,
            'link_generation': 6, 'op_alias': 'stop1', 'op_generation': 1,
            'event_index': 1}
    evs = [
        ('event_index', 1, 'cap', 'bound', 'registered', 1200),
        ('event_index', 2, 'press', 'started', '', 1210),
        ('event_index', 3, 'sent', 'ok', '', 1220),
        ('event_index', 4, 'gateway_forwarded', 'ok', 'verified', 1230),
        ('event_index', 5, 'dispatch_accepted', 'ok', 'handler', 1240),
        ('event_index', 6, 'mount_enter', 'started', 'native_stop', 1250),
        ('event_index', 7, 'mount_return', 'ok', 'native_stop', 1260),
        ('event_index', 8, 'slewing_fresh', 'fresh', 'false', 1270),
        ('event_index', 9, 'final', 'stopped', '', 1280),
        ('event_index', 10, 'ui_commit', 'stopped', '', 1290),
    ]
    rows = []
    for _, idx, event, result, reason, ms in evs:
        rec = dict(base)
        rec.update({'event_index': idx, 'event': event, 'result': result,
                    'reason': reason, 'monotonic_ms': ms})
        rec.update(over)
        rows.append(rec)
    return rows


def _text(rows):
    return ''.join((o if isinstance(o, str) else json.dumps(o, separators=(',', ':'))) + '\n'
                   for o in rows)


SENSITIVE = ('FAKE-TOKEN-123', 'FICTIONAL-PASS-xyz', 'FICTIONAL-SECRET-77',
             'FICTIONAL-RAW-SECRET-98', 'FAKE-RAW-TOKEN-11', 'FICTIONAL-HMAC-55',
             'FICTIONAL-DEVID-44')


class R4A5ReplayHostCTests(unittest.TestCase):
    """Real finder_obs.c (host compile) redacted export -> offline replay."""

    values = (
        ('confirmed_sim', 'confirmed', 'CONFIRMED_STOPPED', 'ui_commit', None),
        ('normal_blocked', 'confirmed', 'CONFIRMED_STOPPED', 'ui_commit', None),
        ('wrong_key', 'wrong_key', 'UNVERIFIED_EVIDENCE_MISSING', 'relay_verify',
         'relay_verify'),
        ('sent_no_reply', 'sent_no_reply', 'UNCONFIRMED', 'reply_verdict', None),
        ('readback_missing', 'readback_missing', 'UNCONFIRMED', 'reply_verdict', None),
        ('final_no_ui_commit', 'final_no_ui_commit', 'UNVERIFIED_EVIDENCE_MISSING',
         'ui_commit', 'ui_commit'),
        ('bsp_no_edge', 'bsp_no_edge', 'NOT_VERIFIED', None, 'press_accepted'),
        ('bsp_read_error_hidden', 'bsp_read_error_hidden', 'UNVERIFIED_EVIDENCE_MISSING',
         'ui_hidden', 'ui_hit'),
        ('hit_not_registered', 'hit_not_registered', 'UNVERIFIED_EVIDENCE_MISSING',
         'ui_hit', 'press_accepted'),
        ('idle_two_heartbeats', 'idle_two_heartbeats', 'NOT_VERIFIED', None, None),
        ('edge_ui_hidden', 'edge_ui_hidden', 'UNVERIFIED_EVIDENCE_MISSING', 'ui_hidden',
         'ui_hit'),
        ('no_capability', 'no_capability', 'NORMAL_REJECTION', 'press_reject', None),
        ('press_rejected', 'press_rejected', 'NORMAL_REJECTION', 'press_reject',
         'press_accepted'),
        ('double_press_merged', 'double_press_merged', 'SUPPRESSED_MERGED',
         'press_merge', None),
    )

    def test_real_c_export_documents_are_redacted_and_replayable(self):
        rc, out = _gen('confirmed')
        self.assertEqual(rc, 0)
        lines = [json.loads(l) for l in out.splitlines() if l.strip()]
        self.assertTrue(lines)
        for doc in lines:
            self.assertEqual(doc['type'], 'finder_obs_export')
            for key in ('boot_alias', 'link_generation', 'op_alias', 'op_generation',
                        'events', 'events_total', 'ring_cap', 'counters'):
                self.assertIn(key, doc)
            for ev in doc['events']:
                for key in ('seq', 'boot_alias', 'link_generation', 'op_alias',
                            'op_generation', 'ms', 'src', 'event', 'result', 'reason'):
                    self.assertIn(key, ev)
        # redaction: no long hex, no secret-ish keys in the export text
        import re
        self.assertIsNone(re.search(r'[0-9a-fA-F]{24,}', out))
        for bad in ('token', 'secret', 'request_key', 'device_id', 'session_id'):
            self.assertNotIn(bad, out)
        verdict_rc, verdict, so, se = _replay(out)
        self.assertIn(verdict['classification'], ('CONFIRMED_STOPPED', 'NOT_VERIFIED'))

    def test_host_c_verdicts_and_checkpoints(self):
        results = {}
        for name, scenario, cls, cp, at in self.values:
            text = _stdout_lines(scenario)
            rc, verdict, so, se = _replay(text)
            self.assertIsNotNone(verdict, (name, so, se))
            ev = _ops(verdict)
            if name in ('bsp_no_edge', 'idle_two_heartbeats'):
                # no STOP record in this export at all (zero STOP logs): no
                # round is invented, NOT_VERIFIED, never a fault verdict
                self.assertNotIn(verdict['classification'],
                                 ('CONFIRMED_STOPPED', 'NORMAL_REJECTION'))
                results[name] = [(verdict['classification'], None, None)]
                continue
            if name in ('bsp_read_error_hidden',):
                # BSP read error without a valid edge and the UI hidden: the
                # last trustworthy record is the hidden UI snapshot, never a
                # BSP edge stage
                self.assertEqual(ev[0]['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
                self.assertEqual(ev[0]['last_trustworthy_checkpoint'], 'ui_hidden')
                results[name] = [(ev[0]['classification'], ev[0]['last_trustworthy_checkpoint'],
                                  ev[0]['stopped_advancing_at'])]
                continue
            self.assertTrue(ev, name)
            got = [(e['classification'], e['last_trustworthy_checkpoint'],
                    e['stopped_advancing_at']) for e in ev]
            results[name] = got
            if name == 'wrong_key':
                # aligned C (cap bound registered before the press, bad_key
                # on the uplink): the newest relay-side record after the
                # verified forward is the rejection -> normal rejection at
                # relay_verify, never confirmed; the round did not progress
                # past the relay verdict
                self.assertEqual(got[0][0], 'NORMAL_REJECTION', (name, got))
                self.assertEqual(got[0][1], 'relay_verify', (name, got))
                continue
            if cls is None:
                # no STOP round at all in this export: no round is invented
                self.assertNotIn('CONFIRMED_STOPPED', verdict['classification'], name)
                for g in got:
                    self.assertNotEqual(g[0], 'CONFIRMED_STOPPED', name)
                continue
            first = got[0]
            self.assertEqual(first[0], cls, (name, got, so))
            if cp is not None:
                self.assertEqual(first[1], cp, (name, got))
            self.assertEqual(first[2], at, (name, got))
        self.assertEqual(results['hit_not_registered'][0],
                         ('UNVERIFIED_EVIDENCE_MISSING', 'ui_hit', 'press_accepted'))
        self.assertEqual(results['bsp_read_error_hidden'][0][1], 'ui_hidden')

    def test_bsp_read_error_is_not_a_valid_edge_or_a_fault_verdict(self):
        text = _stdout_lines('bsp_read_error_hidden')
        rc, verdict, so, se = _replay(text)
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'ui_hidden')
        self.assertIn('not "no edge"', e['detail'])
        self.assertEqual(e['facts'].get('bsp_read_error_is_not'), 'no_edge')
        # zero STOP logs / read error never infer a broken touch controller
        rc, verdict, so, se = _replay(_stdout_lines('bsp_no_edge'))
        joined = so + se
        self.assertNotIn('gt911_broken', joined.replace('"zero_stop_logs_is_not": "gt911_broken"', ''))
        ev = _ops(verdict)
        self.assertTrue(all(e['classification'] != 'CONFIRMED_STOPPED' for e in ev))

    def test_wrong_request_key_is_a_normal_rejection_separate_from_missing_evidence(self):
        # real C (capability bound + registered, forward verified, then the
        # uplink reply rejected bad_key): the newest relay-side record after
        # the verified forward is the rejection -> normal rejection at the
        # relay verdict, never confirmed, never dispatched to a mount
        rc, verdict, so, se = _replay(_stdout_lines('wrong_key'))
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'NORMAL_REJECTION')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'relay_verify')
        self.assertEqual(e['stopped_advancing_at'], 'relay_verify')
        self.assertNotIn('dispatcher_accepted', e['reached_stages'])
        # L1_SIM: the relay itself rejected the reply key (zero writes)
        rc, verdict, so, se = _replay(_text(_l1()[:3] + [
            {'schema_version': 'u4.obs.v1', 'run_id': 'r15r4a5-s', 'trial': 2,
             'source': 'L1_SIM', 'clock_id': 'host_mono', 'boot_alias': 5001,
             'link_generation': 6, 'op_alias': 'stop1', 'op_generation': 1,
             'event_index': 4, 'event': 'relay_verify', 'result': 'rejected',
             'reason': 'request_key_mismatch', 'monotonic_ms': 1230}]))
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'NORMAL_REJECTION')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'sent')
        self.assertIn('request_key_mismatch', e['detail'])
        # a sent request with no reply and no verdict record at all is
        # NOT proven either way: unverified evidence at the relay stage
        l1 = _l1()
        rc, verdict, so, se = _replay(_text(l1[:3]))
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'relay_verify')
        # a firmware timeout verdict with no relay reply/readback record
        # after the verified forward: the verdict is unconfirmed, so the
        # round stopped at the relay stage (never confirmed)
        rows = l1[:3] + [dict(l1[8], result='unconfirmed', reason='timeout')]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNCONFIRMED')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'relay_verify')
        # full relay + readback records but firmware verdict unconfirmed
        rows = l1[:8] + [dict(l1[8], result='unconfirmed', reason='timeout')]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNCONFIRMED')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'reply_verdict')
        # sent with a relay reply that timed out/expired and no verdict at
        # all: the late reply expired -> unconfirmed, never confirmed
        rc, verdict, so, se = _replay(_text(l1[:4] + [
            {'schema_version': 'u4.obs.v1', 'run_id': 'r15r4a5-s', 'trial': 2,
             'source': 'L1_SIM', 'clock_id': 'host_mono', 'boot_alias': 5001,
             'link_generation': 6, 'op_alias': 'stop1', 'op_generation': 1,
             'event_index': 5, 'event': 'resp_apply', 'result': 'expired',
             'reason': 'timeout', 'monotonic_ms': 6000}]))
        e = _ops(verdict)[0]
        self.assertIn(e['classification'], ('UNCONFIRMED', 'UNVERIFIED_EVIDENCE_MISSING'))
        self.assertNotIn(e['classification'], ('CONFIRMED_STOPPED', 'NORMAL_REJECTION'))
        # registered (press accepted) but never sent: unverified, stopped at
        # the sent stage
        rows = l1[:2]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'sent')

    def test_stop_while_sync_pending_never_claims_mount_stop(self):
        # first round confirmed; second round stopped by sync_cancelled
        # one export session: the full sync_pending export (round 1 is the
        # confirmed STOP, round 2 is the STOP that cancels the pending Sync)
        sync = _stdout_lines('sync_pending').splitlines()
        self.assertEqual(len(sync), 4)
        text = '\n'.join(sync) + '\n'
        rc, verdict, so, se = _replay(text)
        self.assertIsNotNone(verdict, (so, se))
        by = {e['op_alias']: e for e in _ops(verdict)}
        self.assertEqual(by['stop1']['classification'], 'CONFIRMED_STOPPED')
        s2 = by.get('stop2')
        self.assertIsNotNone(s2, so)
        self.assertEqual(s2['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(s2['last_trustworthy_checkpoint'], 'mount_native')
        self.assertEqual(s2['stopped_advancing_at'], 'reply_verdict')
        self.assertIn('sync_cancelled', s2['detail'])

    def test_late_success_after_deadline_cannot_confirm(self):
        text = _stdout_lines('late_timeout')
        rc, verdict, so, se = _replay(text)
        by = {e['op_alias']: e for e in _ops(verdict)}
        self.assertEqual(by['stop1']['classification'], 'CONFIRMED_STOPPED')
        self.assertEqual(by['stop2']['classification'], 'UNCONFIRMED')
        self.assertEqual(by['stop2']['last_trustworthy_checkpoint'], 'reply_verdict')
        self.assertIn('unconfirmed/timeout', by['stop2']['detail'])

    def test_ring_overflow_gap_is_counted_and_records_after_it_not_judged(self):
        text = _stdout_lines('ring_overflow')
        rc, verdict, so, se = _replay(text)
        self.assertEqual(verdict['classification'], 'CONFLICTING')
        t = verdict['trials'][0]
        loss = t['loss']
        self.assertEqual(loss['gap_markers'], 1)
        self.assertEqual(loss['lost_events'], 16)
        self.assertEqual(loss['unexplained_gaps'], 0)
        self.assertEqual(loss['unexplained_missing_events'], 0)
        by = {e['op_alias']: e for e in _ops(verdict)}
        self.assertEqual(by['stop1']['classification'], 'CONFIRMED_STOPPED')
        self.assertEqual(by['stop1']['last_trustworthy_checkpoint'], 'ui_commit')
        # the second round is across the declared gap: NOT_VERIFIED, its
        # records after the gap (80 filler events) are not judged
        self.assertEqual(by['stop2']['classification'], 'NOT_VERIFIED')
        self.assertEqual(by['stop2']['last_trustworthy_checkpoint'], 'ui_hit')
        self.assertIn('ring gap', by['stop2']['detail'])
        self.assertEqual(by['stop2']['facts']['gap_marker_value'], 16)
        self.assertEqual(by['stop2']['facts']['ring_cap'], 64)
        self.assertEqual(by['stop2']['checkpoint_event']['event'], 'ui_render')

    def test_two_boots_are_separate_groups_and_unproven_loss_is_counted(self):
        text = _stdout_lines('two_boots')
        rc, verdict, so, se = _replay(text)
        t = verdict['trials'][0]
        self.assertEqual(t['loss']['boots_seen'], 2)
        self.assertGreaterEqual(t['loss']['counter_gaps'], 1)
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')

    def test_default_build_has_no_observation_feature(self):
        rc, out = _gen('default', variant='default')
        self.assertEqual(rc, 0)
        self.assertIn('"default_build":true', out)
        self.assertIn('"export_ok":0', out)
        self.assertIn('"export_bytes":0', out)
        # CONFIG_TOUCHUI_FINDER_SIM_STOP is default-off: the committed
        # sdkconfig.defaults never enables it and Kconfig declares the
        # option without a default y (15R4B-6: generated sdkconfig is not
        # committed; a local generated one, if present, must keep it unset)
        defaults = (ROOT / 'firmware' / 'sdkconfig.defaults').read_text(encoding='utf-8')
        self.assertNotIn('CONFIG_TOUCHUI_FINDER_SIM_STOP', defaults)
        kcfg = (ROOT / 'firmware' / 'main' / 'Kconfig.projbuild').read_text(encoding='utf-8')
        idx = kcfg.index('config TOUCHUI_FINDER_SIM_STOP')
        block = kcfg[idx:idx + 400]
        self.assertIn('default n', block)
        local = ROOT / 'firmware' / 'sdkconfig'
        if local.is_file():
            kconfig = local.read_text(encoding='utf-8', errors='replace')
            self.assertIn('# CONFIG_TOUCHUI_FINDER_SIM_STOP is not set', kconfig)
        # no new external diagnostic command / output path in the firmware
        # runtime sources for obs: the export API is called only by the host
        # C test and the dev harness, never by main.c / usb_link.c / tasks
        for name in ('main.c', 'usb_link.c', 'finder_stop.c', 'finder_link_tx.c',
                     'finder_rx_policy.c'):
            src = (MAIN / name).read_text(encoding='utf-8', errors='replace')
            self.assertNotIn('finder_obs_export', src, name)
            self.assertNotIn('finder_obs_summary_json', src, name)
            self.assertNotIn('finder_obs_tick', src, name)


class R4A5ReplayNegativeTests(unittest.TestCase):
    """Synthesized L1_SIM / REPLAY negatives + merge correlation rules."""

    def test_l1_chain_confirmed(self):
        rc, verdict, so, se = _replay(_text(_l1()))
        self.assertEqual(rc, 0)
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'CONFIRMED_STOPPED')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'ui_commit')
        self.assertEqual(e['origin'], 'L1_SIM')
        # every round stage after the press is reached in order; the UI
        # snapshot stages belong to the board export, not to host records
        self.assertEqual(e['reached_stages'], [
            'press_accepted', 'request_registered', 'sent', 'relay_verify',
            'relay_dispatch', 'dispatcher_accepted', 'mount_native', 'slewing_fresh',
            'reply_verdict', 'ui_commit'])
        self.assertEqual(e['missing_stages'], [])

    def test_missing_key_evidence_is_never_success(self):
        # slewing readback true -> unconfirmed
        rows = _l1()
        rows[7].update({'result': 'fresh', 'reason': 'true'})
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNCONFIRMED')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'reply_verdict')
        # readback failed -> unconfirmed
        rows = _l1()
        rows[7].update({'result': 'fail', 'reason': 'unreadable'})
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNCONFIRMED')
        # final stopped but no ui_commit -> unverified at ui_commit
        rows = _l1()[:9]
        rc, verdict, so, se = _replay(_text(rows))
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'ui_commit')
        self.assertEqual(e['stopped_advancing_at'], 'ui_commit')
        # native Stop entered but not returned -> unverified, never confirmed
        rows = _l1()[:6]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'mount_native')
        # mount never reached: final rejected state -> unverified at mount_native
        rows = _l1()[:5] + [dict(_l1()[8], result='unavailable', reason='no_bound_capability')]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'UNVERIFIED_EVIDENCE_MISSING')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'mount_native')

    def test_duplicates_out_of_order_invalid_lines_and_seq_reuse(self):
        rows = _l1()
        # exact duplicate line: tolerated (counted)
        rc, verdict, so, se = _replay(_text(rows + [rows[2]]))
        t = verdict['trials'][0]
        self.assertEqual(t['loss']['duplicates'], 1)
        self.assertEqual(t['loss']['order_conflict_groups'], 0)
        self.assertEqual(_ops(verdict)[0]['classification'], 'CONFIRMED_STOPPED')
        # conflicting duplicate (same index, different payload): NOT_VERIFIED
        bad = dict(rows[2], result='fail')
        rc, verdict, so, se = _replay(_text(rows + [bad]))
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')
        self.assertEqual(_ops(verdict)[0]['classification'], 'NOT_VERIFIED')
        # out-of-order lines: NOT_VERIFIED, nothing after the last safe stage
        swap = list(rows)
        swap[5], swap[6] = swap[6], swap[5]
        rc, verdict, so, se = _replay(_text(swap))
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'NOT_VERIFIED')
        self.assertIn(e['last_trustworthy_checkpoint'],
                      ('press_accepted', 'request_registered', 'sent', 'relay_verify',
                       'relay_dispatch', 'dispatcher_accepted'))
        # invalid lines: counted, never echoed raw; valid records still judged
        lines = _text(rows).splitlines()
        lines.insert(2, '{not json FAKE-TOKEN-123}')
        lines.insert(4, json.dumps({'source': 'SERIAL', 'event': 'press',
                                    'api_key': 'FAKE-RAW-TOKEN-11'}))
        lines.insert(6, json.dumps(dict(rows[0], source='SERIAL')))
        rc, verdict, so, se = _replay('\n'.join(lines) + '\n')
        self.assertEqual(verdict['invalid_line_count'], 3)
        self.assertEqual(verdict['classification'], 'CONFIRMED_STOPPED')
        for marker in ('FAKE-TOKEN-123', 'FAKE-RAW-TOKEN-11'):
            self.assertNotIn(marker, so + se)
        # two boots reusing the same seq numbers for the same operation in one
        # stream: the repeated identical lines are counted as duplicates and
        # the unique tail keeps its own round; never silently a second round
        rows2 = [dict(r, boot_alias=5002) for r in _l1()]
        rc, verdict, so, se = _replay(_text(rows + rows2))
        t = verdict['trials'][0]
        self.assertEqual(t['loss']['boots_seen'], 2)
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')
        # per-boot clocks keep the two boots apart; each boot is confirmed
        # on its own records, and the two views are never merged (no
        # correlation evidence)
        mv = verdict['merged_verdicts']
        self.assertEqual(mv[0]['detail'], 'no_correlation_evidence')
        self.assertEqual(mv[0]['classification'], 'NOT_VERIFIED')
        # the same seq reused inside ONE boot with a different payload is an
        # ordering conflict -> NOT_VERIFIED
        rows3 = rows + [dict(rows[9], result='unconfirmed', reason='timeout')]
        rc, verdict, so, se = _replay(_text(rows3))
        t = verdict['trials'][0]
        self.assertEqual(t['loss']['duplicates'], 1)
        self.assertEqual(t['loss']['order_conflict_groups'], 1)
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')
        e = _ops(verdict)[0]
        self.assertEqual(e['classification'], 'NOT_VERIFIED')
        # the round never progresses past the last safe stage before the
        # conflict (the ui_commit record is the one the conflict is at), and
        # is never confirmed
        self.assertIn(e['last_trustworthy_checkpoint'],
                      ('reply_verdict', 'ui_commit'))
        self.assertEqual(e['facts'].get('order_conflict_event_index'), 10)
        self.assertNotEqual(e['classification'], 'CONFIRMED_STOPPED')

    def test_counter_jump_is_detected(self):
        rows = _l1()
        del rows[4]          # dispatch_accepted (seq 5) silently missing
        rc, verdict, so, se = _replay(_text(rows))
        t = verdict['trials'][0]
        self.assertEqual(t['loss']['unexplained_gaps'], 1)
        self.assertEqual(t['loss']['unexplained_missing_events'], 1)
        self.assertNotEqual(verdict['classification'], 'CONFIRMED_STOPPED')

    def test_sensitive_markers_never_appear_in_output_or_errors(self):
        rows = _l1()
        rows[2].update({'reason': 'FAKE-TOKEN-123'})
        rows[8].update({'reason': 'FICTIONAL-PASS-xyz'})
        rows[9].update({'reason': 'FICTIONAL-SECRET-77'})
        text = _text(rows) + 'raw FICTIONAL-RAW-SECRET-98 FAKE-RAW-TOKEN-11 token=FAKE-RAW-TOKEN-11\n'
        rc, verdict, so, se = _replay(text)
        self.assertIsNotNone(verdict)
        blob = so + se
        for marker in SENSITIVE:
            self.assertNotIn(marker, blob)
        self.assertGreaterEqual(verdict['invalid_line_count'], 1)
        # stderr/stdout JSon still valid and deterministic
        rc2, verdict2, so2, se2 = _replay(text)
        self.assertEqual((rc, so, se), (rc2, so2, se2))

    def test_merge_requires_explicit_unique_correlation_evidence(self):
        # unique correlation: HOST_C round + L1_SIM round on the same trial
        # keyed by (op_alias, op_generation, link_generation)
        host = json.loads(_stdout_lines('confirmed').splitlines()[2])
        l1 = _l1()
        for r in l1:
            r.update({'run_id': 'r15r4a5', 'trial': 1, 'boot_alias': host['boot_alias'],
                      'link_generation': host['link_generation'], 'op_alias': 'stop1',
                      'op_generation': 1})
        rc, verdict, so, se = _replay(_text([host, _text(l1).strip()]))
        self.assertIsNotNone(verdict, (so, se))
        self.assertEqual(verdict['trials_total'], 1)
        t = verdict['trials'][0]
        self.assertEqual(sorted(t['sources']), ['HOST_C', 'L1_SIM'])
        merged = verdict['merged_verdicts']
        self.assertTrue(merged)
        # different generations: never merged by seq/time proximity alone
        l1b = _l1()
        for r in l1b:
            r.update({'run_id': 'r15r4a5', 'trial': 1, 'boot_alias': host['boot_alias'],
                      'link_generation': host['link_generation'], 'op_alias': 'stop9',
                      'op_generation': 9})
        rc, verdict, so, se = _replay(_text([host, _text(l1b).strip()]))
        t = verdict['trials'][0]
        mv = verdict['merged_verdicts']
        self.assertTrue(mv)
        self.assertEqual(mv[0]['detail'], 'no_correlation_evidence', mv)
        self.assertEqual(mv[0]['classification'], 'NOT_VERIFIED', mv)
        # records with no identity at all: never silently attributed
        l1c = _l1()
        for r in l1c:
            r.pop('run_id')
            r.pop('trial')
        # without --run-id/--trial on the command line the records keep no
        # identity -> flagged unattributed, overall NOT_VERIFIED
        rc, verdict, so, se = _replay(_text(l1c), ident=False)
        self.assertEqual(verdict['classification'], 'NOT_VERIFIED')
        self.assertTrue(verdict['trials'])
        self.assertGreater(verdict['unidentified_records'], 0)
        # the per-round verdict is still reported (not hidden)
        self.assertTrue(verdict['operation_verdicts'])
        self.assertEqual(_replay(_text(l1c), ident=False)[1], verdict)
        # explicitly identified identical round IS confirmed
        rc, verdict, so, se = _replay(_text(l1b))
        self.assertEqual(verdict['classification'], 'CONFIRMED_STOPPED')
        self.assertFalse(any(t.get('unattributed') for t in verdict['trials']))

    def test_nonstrict_samples_for_same_press_merged_and_heartbeats(self):
        # two consecutive presses: first accepted, second merged -> SUPPRESSED_MERGED
        rows = _l1()[:2] + [{'schema_version': 'u4.obs.v1', 'run_id': 'r15r4a5-s',
                             'trial': 2, 'source': 'L1_SIM', 'clock_id': 'host_mono',
                             'boot_alias': 5001, 'link_generation': 6, 'op_alias': 'stop1',
                             'op_generation': 1, 'event_index': 3, 'event': 'press',
                             'result': 'already_active', 'reason': '',
                             'monotonic_ms': 1215}]
        e = _ops(_replay(_text(rows))[1])[0]
        self.assertEqual(e['classification'], 'SUPPRESSED_MERGED')
        self.assertEqual(e['last_trustworthy_checkpoint'], 'press_merge')


class R4A5CliSafetyTests(unittest.TestCase):
    """--mode real refusal, input restrictions and packaging rules."""

    def test_mode_real_refused_exit_2_before_any_input_or_side_effect(self):
        tmp = tempfile.mkdtemp(prefix='phase15r4a5-refuse-')
        self.addCleanup(shutil.rmtree, tmp, True)
        missing = Path(tmp) / 'missing.jsonl'
        cases = [
            ['preflight', '--session-dir', str(Path(tmp) / 's'), '--mode', 'real'],
            ['start', '--session-dir', str(Path(tmp) / 's'), '--mode', 'real'],
            ['ready', '--session-dir', str(Path(tmp) / 's'), '--trial', '1', '--mode', 'real'],
            ['counts', '--session-dir', str(Path(tmp) / 's'), '--mode', 'real'],
            ['export', '--session-dir', str(Path(tmp) / 's'), '--trial', '1',
             '--out', str(Path(tmp) / 'x.jsonl'), '--mode', 'real'],
            ['stop', '--session-dir', str(Path(tmp) / 's'), '--mode', 'real'],
            ['cleanup', '--session-dir', str(Path(tmp) / 's'), '--mode', 'real'],
            ['replay', '--input', str(missing), '--mode', 'real'],
            ['replay', '--mode=real'],
            ['replay', '--input', '-', '--mode', 'real'],
            ['--mode', 'real'],
        ]
        for args in cases:
            r = subprocess.run(TOOL + args, input='', capture_output=True, text=True,
                               timeout=60, cwd=str(ROOT))
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertIn('not available', r.stderr)
            self.assertEqual(r.stdout, '')
        self.assertFalse((Path(tmp) / 's').exists())
        self.assertFalse((Path(tmp) / 'x.jsonl').exists())

    def test_replay_refuses_non_regular_inputs(self):
        tmp = tempfile.mkdtemp(prefix='phase15r4a5-fifo-')
        self.addCleanup(shutil.rmtree, tmp, True)
        paths = [tmp, str(Path(tmp) / 'none.jsonl')]
        # 15R4B-7: named pipes and /dev/null are POSIX-only paths; on Windows
        # the directory and the missing file still exercise the refusal.
        if hasattr(os, 'mkfifo'):
            fifo = Path(tmp) / 'fifo'
            os.mkfifo(str(fifo))
            paths.insert(0, str(fifo))
        if os.path.exists('/dev/null'):
            paths.insert(0, '/dev/null')
        for path in paths:
            r = subprocess.run(TOOL + ['replay', '--input', path, '--json'],
                               capture_output=True, text=True, timeout=60, cwd=str(ROOT))
            self.assertEqual(r.returncode, 1, (path, r.stdout, r.stderr))
            self.assertIn('replay input refused', r.stderr)

    def test_replay_has_no_serial_or_network_code_and_is_not_packaged(self):
        src = (ROOT / 'tools' / 'phase15r_capture.py').read_text(encoding='utf-8')
        for forbidden in ('import serial', 'serial.Serial', 'termios', 'fcntl',
                          'pyserial', 'import socket', 'socket.', 'urllib',
                          'http.client', 'requests', 'import subprocess', 'subprocess.',
                          'os.system', 'os.popen'):
            self.assertNotIn(forbidden, src)
        self.assertNotIn('open(port', src)
        # replay never imports a serial module and never opens a device node
        start = src.index('def _replay_load(')
        end = src.index('\n\ndef ', start + 10)
        load = src[start:end]
        self.assertNotIn('/dev/', load)
        self.assertIn('S_ISREG', load)
        self.assertIn('O_NONBLOCK', load)
        manifest = (ROOT / 'packaging' / 'package-files.txt').read_text(encoding='utf-8')
        self.assertNotIn('phase15r_capture', manifest)
        self.assertNotIn('phase15r_capture', (ROOT / 'packaging' / 'windows' /
                                              'TouchUI-for-SharpCap.iss').read_text(
            encoding='utf-8', errors='replace'))
        plugins = sorted(p.name for p in (ROOT / 'tools').glob('p15r4a5*'))
        self.assertEqual(plugins, [], 'dev-only 15R4A-5 scripts live in the run dir')

    def test_help_and_examples_documented(self):
        r = subprocess.run(TOOL + ['replay', '--help'], capture_output=True, text=True,
                           timeout=60, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0)
        for flag in ('--input', '--run-id', '--trial', '--json', '--out', '--mode'):
            self.assertIn(flag, r.stdout)


if __name__ == '__main__':
    unittest.main()
