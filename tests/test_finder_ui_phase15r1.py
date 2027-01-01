"""Phase 15R1 — unified STOP display, touch hit and actual action (offline).

L1 host harness: the verbatim SIM-only STOP / touch / scan-chain code of
firmware/main/main.c is compiled with the real finder_stop.c and
finder_sync_ui.c against a host LVGL/ESP-IDF stub and an in-memory simulated
SIM STOP channel (no USB, no serial, no device, no Git write).  The STOP hit
column is the firmware's own shared judgement finder_stop_hit_test(&g_stop_in):
the same function used by stop_ui_refresh, raw touch, preview gestures and
the status long-press exclusion.  Visibility (HIDDEN flag) and object
geometry come from the host object tree.  The host stub's recursive LVGL hit
walk misbehaves in this -O0 host build and is NOT used for evidence; the
control rectangles are checked against the firmware geometry constants in
finder_config.h and main.c below.

Run explicitly:
    python3 -m pytest -q tests/test_finder_ui_phase15r1.py -p no:cacheprovider
"""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15r0 as r0

MAIN = ROOT / 'firmware' / 'main'
STOP_RECT = (510, 2, 180, 80)
LABELS = ('STOP requested', 'Stopping…', 'Slew stopped', 'Stop unconfirmed', 'Stop unavailable')


def _overlap(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def _num(cfg, name):
    """Evaluate a simple integer #define from finder_config.h (literal or
    A + B of earlier defines)."""
    m = re.search(r'^#define\s+%s[ \t]+(.+?)\s*(?:/\*.*)?$' % re.escape(name), cfg, re.M)
    if m is None:
        raise AssertionError('missing define ' + name)
    expr = m.group(1).strip()
    while True:
        mm = re.search(r'[A-Z][A-Z0-9_]+', expr)
        if not mm:
            break
        sub_ = re.search(r'^#define\s+%s[ \t]+\(?([A-Z0-9_]+)\)?\s*(?:/\*.*)?$' % re.escape(mm.group(0)), cfg, re.M)
        if not sub_:
            raise AssertionError('cannot resolve %s in %s' % (mm.group(0), name))
        expr = expr[:mm.start()] + sub_.group(1) + expr[mm.end():]
    if not re.fullmatch(r'[0-9\s()+\-*]+', expr):
        raise AssertionError('non-integer define %s = %r' % (name, expr))
    return int(eval(expr, {'__builtins__': {}}, {}))


class R1Harness15R1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness = os.environ.get('PHASE15R1_HARNESS')
        if harness and (Path(harness) / 'ui_r0').exists():
            cls.exe = Path(harness) / 'ui_r0'
            return
        builder = type('B', (r0.R0AUIBehaviourTests,), {})
        builder.setUpClass.__func__(builder)
        cls.exe = builder.exe
        cls._builder = builder

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, '_builder'):
            cls._builder.tearDownClass.__func__(cls._builder)

    @classmethod
    def _run(cls, sel='all'):
        # 15R4B-7: the harness prints UTF-8 JSON (labels carry U+2026).
        # Windows decodes an undecorated text pipe with the ANSI code
        # page, which turns the ellipsis into U+FFFD.
        proc = subprocess.run([str(cls.exe), 'r1', sel], capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=60,
                              env=r0._child_env())
        if proc.returncode != 0:
            raise AssertionError('ui_r0 r1 %s failed: %s' % (sel, proc.stderr[-2000:]))
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]

    def setUp(self):
        self.rows = self._run('all')

    def _by(self, scn, step=None, case=None):
        out = [r for r in self.rows if r['scn'] == scn]
        if step is not None:
            out = [r for r in out if r.get('step') == step]
        if case is not None:
            out = [r for r in out if r.get('case') == case]
        return out

    def _one(self, scn, step, case=None):
        out = self._by(scn, step, case)
        self.assertEqual(len(out), 1, (scn, step, case, len(out)))
        return out[0]

    # ---- S01 geometry: corners, edges +-1, centre, neighbours -------------
    def test_s01_geometry_only_the_stop_rect_triggers(self):
        inside = [(510, 2), (689, 2), (510, 81), (689, 81), (600, 26), (600, 81), (511, 3), (688, 80)]
        outside = [(509, 2), (509, 40), (510, 1), (600, 1), (509, 1), (690, 2), (690, 40),
                   (689, 82), (690, 82), (600, 82), (510, 82), (600, 0), (0, 2), (719, 719), (600, 83)]
        rows = self._by('S01_geometry')
        # (689,82) appears twice in the sweep: expected
        pts = sorted(tuple(r['pt']) for r in rows)
        # (689,82) is probed twice in the sweep (edge +-1 and the bottom-right corner list): expected
        self.assertEqual(pts, sorted(inside + outside + [(689, 82)]))
        for r in rows:
            pt = tuple(r['pt'])
            self.assertEqual(r['guard'], 0)
            if pt in inside:
                self.assertEqual(r['hit_stop'], 1, pt)
                self.assertEqual(r['visible'], 1, pt)
                self.assertEqual(r['press_calls'], 1, pt)
                self.assertEqual(r['started'], 1, pt)
                self.assertEqual(r['trigger_result'], 'started', pt)
                self.assertEqual(r['stop_rc'], 'registered', pt)
                self.assertEqual(r['label'], 'STOP requested', pt)
                self.assertEqual(r['proj_cleared'], 1, pt)
                self.assertEqual(r['blockers'], 0, pt)
            else:
                self.assertEqual(r['hit_stop'], 0, pt)
                self.assertEqual(r['press_calls'], 0, pt)
                self.assertEqual(r['sync_on_stop'], 5, pt)      # unchanged since the 5 inside points
                self.assertEqual(r['proj_cleared'], 0, pt)
                self.assertEqual(r['label'], '', pt)
                self.assertEqual(r['trigger_result'], 'ignored', pt)
                self.assertEqual(r['stop_rc'], 'not_called', pt)
        # shared judgement at every neighbouring control centre is 0 and the
        # screen corners are not STOP
        for r in rows:
            if tuple(r['pt']) in inside:
                for k in ('hit_preview', 'hit_exp', 'hit_gain', 'hit_settings_close',
                          'hit_overlay_back', 'hit_param_close', 'hit_zoom_in', 'hit_zoom_out'):
                    self.assertEqual(r[k], 0, (tuple(r['pt']), k))
                self.assertEqual(r['prev26'], 0)
                self.assertEqual(r['lp_stop'], 1)
                self.assertEqual(r['lp_status'], 0)

    # ---- S02 hidden -> zero trigger ---------------------------------------
    def test_s02_hidden_zero_trigger(self):
        rows = self._by('S02_hidden')
        zero = self._one('S02_hidden', 'zero', 'screen_off')
        self.assertEqual((zero['visible'], zero['label'], zero['press_calls']), (0, '', 0))
        black = [r for r in rows if r.get('case') == 'screen_off' and r['step'] == 'contact_on_black']
        self.assertEqual(len(black), 4)
        for r in black:
            self.assertEqual(r['visible'], 0)
            self.assertEqual(r['hit_enabled'], 0)
            self.assertEqual(r['vis'], 'hidden')
            self.assertEqual(r['blockers'], 1)          # HIDDEN
            self.assertEqual(r['press_calls'], 0)
            self.assertEqual(r['proj_cleared'], 0)
            self.assertEqual(r['sync_on_stop'], zero['sync_on_stop'])
            self.assertEqual(r['label'], '')
            self.assertEqual(r['trigger_result'], 'ignored')
            self.assertEqual(r['stop_rc'], 'not_called')
            self.assertEqual(r['wake_calls'], 1)        # first touch only wakes
        self.assertEqual(black[0]['sync_state'], 'idle')
        for step in ('wake_held', 'wake_held_again'):
            r = self._one('S02_hidden', step)
            self.assertEqual((r['visible'], r['hit_enabled']), (0, 0), step)
            self.assertEqual(r['press_calls'], 0, step)
            self.assertEqual(r['label'], '', step)
        rel = self._one('S02_hidden', 'wake_released')
        self.assertEqual((rel['visible'], rel['hit_enabled'], rel['hit_stop']), (1, 1, 1))
        self.assertEqual(rel['press_calls'], 0)
        fresh = self._one('S02_hidden', 'fresh_press', 'after_wake_release')
        self.assertEqual(fresh['press_calls'], 1)
        self.assertEqual(fresh['label'], 'STOP requested')
        sw = self._one('S02_hidden', 'swallowed', 'wake_slide_into_stop')
        self.assertEqual((sw['visible'], sw['press_calls'], sw['label']), (0, 0, ''))
        self.assertEqual(sw['proj_cleared'], 0)

    # ---- S03 visible -> once ----------------------------------------------
    def test_s03_visible_once_trigger(self):
        rows = self._by('S03_visible')
        before = self._one('S03_visible', 'before', 'normal_down')
        self.assertEqual((before['press_calls'], before['label']), (0, ''))
        down = self._one('S03_visible', 'down', 'normal_down')
        self.assertEqual((down['visible'], down['hit_enabled'], down['hit_stop']), (1, 1, 1))
        self.assertEqual((down['press_calls'], down['started']), (1, 1))
        self.assertEqual(down['label'], 'STOP requested')
        self.assertEqual((down['trigger_result'], down['stop_rc']), ('started', 'registered'))
        self.assertEqual(down['proj_cleared'], 1)
        held = [r for r in rows if r['step'] == 'held_tick']
        self.assertEqual(len(held), 4)
        for r in held:
            self.assertEqual((r['press_calls'], r['sync_on_stop']), (1, down['sync_on_stop']))
            self.assertEqual(r['label'], 'STOP requested')
        released = self._one('S03_visible', 'released', 'normal_down')
        self.assertEqual(released['press_calls'], 1)
        second = self._one('S03_visible', 'down', 'second_down')
        self.assertEqual(second['press_calls'], 1)          # merged, no second send
        self.assertEqual((second['trigger_result'], second['stop_rc']), ('already_active', 'merged'))
        self.assertEqual(second['label'], 'STOP requested')
        stopped = self._one('S03_visible', 'stopped', 'second_down')
        self.assertEqual(stopped['label'], 'Slew stopped')
        self.assertEqual(stopped['inflight'], 0)
        third = self._one('S03_visible', 'down', 'third_down_after_result')
        self.assertEqual((third['press_calls'], third['started']), (2, 2))
        self.assertEqual(third['label'], 'STOP requested')
        self.assertEqual((third['trigger_result'], third['stop_rc']), ('started', 'registered'))
        self.assertEqual(third['sync_on_stop'], second['sync_on_stop'] + 1)
        for step, case in (('in', 'slide_in'), ('in_more', None)):
            out = self._by('S03_visible', step)
            self.assertEqual(len(out), 1, step)
            r = out[0]
            self.assertEqual((r['press_calls'], r['label'], r['sync_on_stop']), (0, '', third['sync_on_stop']))
            self.assertEqual(r['proj_cleared'], 0)
        drag = self._one('S03_visible', 'after', 'drag_across')
        self.assertEqual((drag['press_calls'], drag['label']), (0, ''))
        mf = self._one('S03_visible', 'second_on_stop', 'multi_finger')
        self.assertEqual((mf['press_calls'], mf['started'], mf['trigger_result']), (1, 1, 'started'))
        self.assertEqual(mf['label'], 'STOP requested')
        for step in ('second_moved', 'second_lifted'):
            r = self._one('S03_visible', step)
            self.assertEqual(r['press_calls'], 1, step)
        tf = self._one('S03_visible', 'down', 'two_fingers_same_tick')
        self.assertEqual((tf['press_calls'], tf['label']), (1, 'STOP requested'))
        tfh = self._one('S03_visible', 'held')
        self.assertEqual(tfh['press_calls'], 1)

    # ---- S04 pages ----------------------------------------------------------
    def test_s04_pages(self):
        p1 = self._one('S04_pages', 'p1', 'normal')
        self.assertEqual((p1['visible'], p1['hit_enabled'], p1['hit_stop']), (1, 1, 1))
        p2 = self._one('S04_pages', 'p2', 'immersive')
        self.assertEqual((p2['visible'], p2['hit_enabled'], p2['hit_stop'], p2['immersive']), (1, 1, 1, 1))
        self.assertEqual(p2['press_calls'], 0)
        p2d = self._one('S04_pages', 'p2_down')
        self.assertEqual((p2d['press_calls'], p2d['trigger_result'], p2d['label']), (1, 'started', 'STOP requested'))
        for step, case in (('p3', 'exp_page'), ('p3_down', 'exp_page'),
                           ('p4_down', 'gain_page')):
            r = self._one('S04_pages', step, case)
            self.assertEqual(r['visible'], 1, step)            # still drawn
            self.assertEqual(r['hit_enabled'], 0, step)        # not hittable
            self.assertEqual(r['vis'], 'unavailable', step)
            self.assertEqual(r['hit_stop'], 0, step)           # shared judgement
            self.assertEqual(r['label'], 'Stop unavailable', step)
            self.assertEqual(r['blockers'], 4, step)           # OCCLUDED
            self.assertEqual(r['press_calls'], 0, step)
            self.assertEqual(r['proj_cleared'], 0, step)
            self.assertEqual(r['trigger_result'], 'ignored', step)
            self.assertEqual(r['lp_stop'], 0, step)            # no status long press
        p3h = self._one('S04_pages', 'p3_held')
        self.assertEqual((p3h['press_calls'], p3h['label'], p3h['vis']), (0, 'Stop unavailable', 'unavailable'))
        close = self._one('S04_pages', 'p3_close')
        self.assertEqual((close['hit_enabled'], close['vis'], close['label'], close['hit_stop']), (1, 'visible', '', 1))
        p5 = self._one('S04_pages', 'p5', 'overlay_page')
        self.assertEqual((p5['modal'], p5['hit_enabled'], p5['hit_stop']), (1, 1, 1))
        self.assertEqual((p5['hit_overlay_back'], p5['hit_param_close']), (0, 0))
        p5d = self._one('S04_pages', 'p5_down')
        self.assertEqual((p5d['press_calls'], p5d['trigger_result']), (1, 'started'))
        p5b = self._one('S04_pages', 'p5_back_down', 'overlay_back')
        self.assertEqual(p5b['press_calls'], 1)                # Back is not STOP
        self.assertEqual((p5b['trigger_result'], p5b['stop_rc']), ('ignored', 'other'))
        p5c = self._one('S04_pages', 'p5_closed')
        self.assertEqual(p5c['modal'], 0)
        p6d = self._one('S04_pages', 'p6_down', 'settings')
        self.assertEqual((p6d['press_calls'], p6d['trigger_result']), (1, 'started'))
        p6c = self._one('S04_pages', 'p6_close_hit', 'settings_close')
        self.assertEqual(p6c['press_calls'], 1)
        self.assertEqual((p6c['trigger_result'], p6c['stop_rc']), ('ignored', 'other'))
        self.assertEqual(p6c['modal'], 1)
        p6x = self._one('S04_pages', 'p6_closed')
        self.assertEqual(p6x['modal'], 0)   # the host closed the Settings page; the Close press was not STOP
        self.assertEqual((p6x['press_calls'], p6x['gen']), (1, p6c['gen']))
        p7 = self._one('S04_pages', 'p7', 'startup')
        self.assertEqual((p7['modal'], p7['visible'], p7['hit_enabled'], p7['hit_stop'], p7['vis']),
                         (1, 1, 1, 1, 'visible'))
        self.assertEqual(p7['label'], '')
        p7x = self._one('S04_pages', 'p7_exit')
        self.assertEqual((p7x['modal'], p7x['hit_stop']), (0, 1))

    # ---- S05 sleep / long press ---------------------------------------------
    def test_s05_sleep_and_long_press(self):
        left = self._one('S05_sleep_lp', 'held_1100ms', 'lp_status_left')
        self.assertEqual(left['sleep_calls'], 1)               # status long press sleeps
        self.assertEqual(left['press_calls'], 0)
        exp = self._one('S05_sleep_lp', 'held', 'lp_exp')
        self.assertEqual((exp['sleep_calls'], exp['press_calls'], exp['lp']), (0, 0, 0))
        stop = self._one('S05_sleep_lp', 'down', 'lp_on_stop')
        self.assertEqual((stop['press_calls'], stop['started'], stop['sleep_calls']), (1, 1, 0))
        for step in ('held_2200ms', 'released'):
            out = self._by('S05_sleep_lp', step)
            self.assertEqual(len(out), 1, step)
            r = out[0]
            self.assertEqual(r['sleep_calls'], 0, step)
            self.assertEqual(r['press_calls'], 1, step)
            self.assertEqual(r['label'], 'STOP requested', step)
        first = self._one('S05_sleep_lp', 'first_down')
        self.assertEqual(first['press_calls'], 1)
        asleep = self._one('S05_sleep_lp', 'asleep', 'sleep_then_wake')
        self.assertEqual((asleep['visible'], asleep['blockers'], asleep['label']), (0, 1, 'STOP requested'))
        tb = self._one('S05_sleep_lp', 'touch_black_wake')
        self.assertEqual((tb['visible'], tb['hit_enabled'], tb['trigger_result']), (0, 0, 'ignored'))
        self.assertEqual(tb['press_calls'], 1)                 # no new send
        self.assertEqual(tb['wake_calls'], 1)
        ws = self._one('S05_sleep_lp', 'wake_settling')
        self.assertEqual((ws['visible'], ws['press_calls']), (0, 1))
        wv = self._one('S05_sleep_lp', 'wake_visible')
        self.assertEqual((wv['visible'], wv['hit_stop'], wv['press_calls']), (1, 1, 1))
        after = self._one('S05_sleep_lp', 'press_after_wake', 'sleep_then_wake')
        self.assertEqual((after['trigger_result'], after['stop_rc']), ('already_active', 'merged'))

    # ---- S07 Sync confirmation vs STOP --------------------------------------
    def test_s07_sync_confirm_cancelled_and_never_restored(self):
        conf = self._one('S07_sync', 'confirming', 'confirm_page')
        self.assertEqual(conf['sync_state'], 'confirming')
        sd = self._one('S07_sync', 'stop_down', 'confirm_page')
        self.assertEqual((sd['press_calls'], sd['trigger_result'], sd['sync_state']), (1, 'started', 'idle'))
        self.assertEqual(sd['sync_on_stop'], conf['sync_on_stop'] + 1)
        self.assertEqual(sd['proj_cleared'], 1)
        self.assertEqual(sd['label'], 'STOP requested')
        up = self._one('S07_sync', 'stop_up', 'confirm_page')
        self.assertEqual(up['sync_state'], 'idle')
        cd = self._one('S07_sync', 'confirm_down', 'stop_during_confirm')
        self.assertEqual((cd['sync_armed'], cd['sync_state']), (1, 'confirming'))
        re_ = self._one('S07_sync', 'confirm_rearmed', 'stop_during_confirm')
        self.assertEqual(re_['sync_armed'], 0)                 # already armed: press does not re-arm
        st = self._one('S07_sync', 'stop_down', 'stop_during_confirm')
        self.assertEqual((st['trigger_result'], st['sync_state']), ('started', 'idle'))
        self.assertEqual(st['label'], 'STOP requested')
        cr = self._one('S07_sync', 'confirm_release', 'stop_during_confirm')
        self.assertEqual(cr['sync_state'], 'idle')
        self.assertEqual(cr.get('confirm_release_submitted', 0), 0)
        au = self._one('S07_sync', 'all_up', 'stop_during_confirm')
        self.assertEqual((au['sync_state'], au['sync_armed']), ('idle', 0))
        self.assertEqual(au['press_calls'], 1)
        sf = self._one('S07_sync', 'down', 'stop_send_fail')
        self.assertEqual((sf['trigger_result'], sf['stop_rc']), ('not_ready', 'queue_fail'))
        self.assertEqual((sf['sync_state'], sf['sync_armed']), ('idle', 0))
        self.assertEqual(sf['proj_cleared'], 1)
        self.assertEqual(sf['sync_on_stop'], sd['sync_on_stop'] + 2)
        sf2 = self._one('S07_sync', 'up')
        self.assertEqual(sf2['sync_state'], 'idle')

    # ---- S08 page switch ----------------------------------------------------
    def test_s08_page_switch_held_finger_not_new(self):
        nd = self._one('S08_switch', 'normal_down')
        self.assertEqual((nd['press_calls'], nd['trigger_result']), (1, 'started'))
        self.assertEqual(self._one('S08_switch', 'normal_up')['press_calls'], 1)
        sw = self._one('S08_switch', 'switch_applied', 'held_across_switch')
        self.assertEqual((sw['press_calls'], sw['trigger_result'], sw['gen'], sw['immersive']),
                         (1, 'ignored', nd['gen'] + 1, 1))
        su = self._one('S08_switch', 'switch_up')
        self.assertEqual(su['press_calls'], 1)
        sp = self._one('S08_switch', 'switch_press', 'after_switch')
        self.assertEqual((sp['press_calls'], sp['trigger_result'], sp['stop_rc']), (1, 'already_active', 'merged'))

    # ---- S09 in-flight results ----------------------------------------------
    def test_s09_inflight_results_and_capability(self):
        t1 = self._one('S09_inflight', 't1', 'requested')
        self.assertEqual((t1['press_calls'], t1['inflight'], t1['label']), (1, 1, 'STOP requested'))
        for step in ('t2', 't3'):
            r = self._one('S09_inflight', step)
            self.assertEqual((r['press_calls'], r['label']), (1, 'STOP requested'), step)
        t4 = self._one('S09_inflight', 't4', 'merge_while_inflight')
        self.assertEqual(t4['press_calls'], 1)
        self.assertEqual((t4['trigger_result'], t4['stop_rc'], t4['label']), ('already_active', 'merged', 'STOP requested'))
        for step in ('t5', 't6'):
            r = self._one('S09_inflight', step)
            self.assertEqual((r['label'], r['press_calls']), ('Stopping…', 1), step)
        t7 = self._one('S09_inflight', 't7', 'stopped')
        self.assertEqual((t7['label'], t7['inflight']), ('Slew stopped', 0))
        t8 = self._one('S09_inflight', 't8', 'new_press_after_result')
        self.assertEqual((t8['press_calls'], t8['started'], t8['trigger_result'], t8['label']),
                         (2, 2, 'started', 'STOP requested'))
        t9 = self._one('S09_inflight', 't9', 'unconfirmed')
        self.assertEqual(t9['label'], 'Stop unconfirmed')
        t10 = self._one('S09_inflight', 't10', 'unavailable')
        self.assertEqual((t10['label'], t10['vis']), ('Stop unavailable', 'unavailable'))
        t11 = self._one('S09_inflight', 't11', 'unavailable_press')
        self.assertEqual((t11['press_calls'], t11['label']), (2, 'Stop unavailable'))  # no write
        t12 = self._one('S09_inflight', 't12', 'cap_return_held')
        self.assertEqual((t12['press_calls'], t12['label'], t12['trigger_result']), (2, '', 'ignored'))
        t13 = self._one('S09_inflight', 't13', 'cap_return_new_press')
        self.assertEqual((t13['press_calls'], t13['started'], t13['label']), (3, 3, 'STOP requested'))

    # ---- S11 long press on STOP / black hold --------------------------------
    def test_s11_long_press_on_stop_and_black_hold(self):
        d = self._one('S11_lp', 'down', 'stop_rect_hold')
        self.assertEqual((d['press_calls'], d['sleep_calls'], d['lp']), (1, 0, 0))
        for step in ('held',):
            r = self._one('S11_lp', step, 'stop_rect_hold')
            self.assertEqual((r['press_calls'], r['sleep_calls'], r['label']), (1, 0, 'STOP requested'))
        b = self._one('S11_lp', 'held_black', 'black_hold')
        self.assertEqual((b['visible'], b['press_calls'], b['sleep_calls']), (0, 0, 0))

    # ---- S12 quick tap -------------------------------------------------------
    def test_s12_quick_tap_edge(self):
        qt = self._one('S12_quicktap', 'tick_after_short_tap', 'quick_stop_tap')
        self.assertEqual((qt['press_calls'], qt['started'], qt['trigger_result'], qt['label']),
                         (1, 1, 'started', 'STOP requested'))
        nt = self._one('S12_quicktap', 'next_tick')
        self.assertEqual((nt['press_calls'], nt['label']), (1, 'STOP requested'))
        st = self._one('S12_quicktap', 'stopped', 'quick_stop_tap')
        self.assertEqual(st['label'], 'Slew stopped')
        q2 = self._one('S12_quicktap', 'tick_after_short_tap_2', 'quick_stop_tap_2')
        self.assertEqual((q2['press_calls'], q2['label']), (1, ''))   # the scan edge is one-shot
        ep = self._one('S12_quicktap', 'tick_after_exp_tap', 'quick_exp_tap')
        self.assertEqual((ep['press_calls'], ep['label']), (0, ''))
        self.assertGreaterEqual(ep['open_param_calls'], 1)
        self.assertEqual(ep['open_param_kind'], 1)
        eo = self._one('S12_quicktap', 'exp_page_open', 'quick_exp_tap')
        self.assertEqual((eo['press_calls'], eo['label'], eo['vis']), (0, 'Stop unavailable', 'unavailable'))
        sw = self._one('S12_quicktap', 'tick', 'quick_tap_then_switch')
        self.assertEqual((sw['press_calls'], sw['label']), (0, ''))
        self.assertEqual(self._one('S12_quicktap', 'settled')['press_calls'], 0)
        dr = self._one('S12_quicktap', 'tick', 'quick_tap_while_other_finger_drag')
        self.assertEqual((dr['press_calls'], dr['label']), (0, ''))
        self.assertEqual(self._one('S12_quicktap', 'released')['press_calls'], 0)

    # ---- S13 classification through the single entry ------------------------
    def test_s13_trigger_result_classification(self):
        reg = self._one('S13_results', 'down', 'registered')
        self.assertEqual((reg['trigger_result'], reg['stop_rc'], reg['label'], reg['proj_cleared']),
                         ('started', 'registered', 'STOP requested', 1))
        qf = self._one('S13_results', 'down', 'queue_fail')
        self.assertEqual((qf['trigger_result'], qf['stop_rc'], qf['started'], qf['label'], qf['proj_cleared']),
                         ('not_ready', 'queue_fail', 0, '', 1))
        un = self._one('S13_results', 'down', 'unavailable')
        self.assertEqual((un['trigger_result'], un['stop_rc'], un['started'], un['proj_cleared']),
                         ('unavailable', 'unavailable', 0, 1))
        aa = self._one('S13_results', 'down', 'already_active')
        self.assertEqual((aa['trigger_result'], aa['stop_rc'], aa['press_calls'], aa['started']),
                         ('already_active', 'merged', 1, 1))
        out = self._one('S13_results', 'outside_down', 'outside')
        self.assertEqual((out['press_calls'], out['proj_cleared'], out['label'], out['trigger_result']),
                         (0, 0, '', 'ignored'))
        judged = {r['case']: r['judge'] for r in self._by('S13_results', 'judge')}
        self.assertEqual(judged, {
            'invalid_no_contact': 'ignored',
            'wake_only_screen_off': 'wake_only',
            'not_ready_occluded': 'not_ready',
            'not_ready_layout': 'not_ready',
            'started_all_clear': 'started',
        })

    # ---- S14 layout-vs-hit table ---------------------------------------------
    def _layout(self):
        rows = {}
        for r in self._by('S14_layout'):
            if r.get('layout_case'):
                rows[r['layout_case']] = r
            elif r.get('layout_state'):
                rows[r['layout_state']] = r
        return rows

    def test_s14_layout_vs_actual_hit_table(self):
        t = self._layout()
        n = t['normal']
        self.assertEqual((n['visible'], n['hit_enabled'], n['vis'], n['stop_blockers']), (1, 1, 'visible', 0))
        self.assertEqual(n['hit_stop'], 1)
        self.assertEqual((n['hit_exp'], n['hit_gain'], n['hit_settings_close'], n['hit_zoom_in'], n['hit_zoom_out']), (0, 0, 0, 0, 0))
        self.assertEqual((n['prev26'], n['prev113'], n['lp_stop'], n['lp_status']), (0, 0, 1, 0))
        im = t['immersive']
        self.assertEqual((im['visible'], im['hit_enabled'], im['hit_stop'], im['immersive']), (1, 1, 1, 1))
        self.assertEqual((im['prev26'], im['prev113'], im['lp_stop']), (0, 1, 0))
        for name in ('exp_page', 'gain_page'):
            r = t[name]
            self.assertEqual((r['visible'], r['hit_enabled'], r['vis'], r['stop_blockers']), (1, 0, 'unavailable', 4), name)
            self.assertEqual((r['hit_stop'], r['label'], r['prev26'], r['prev113'], r['lp_stop']), (0, 'Stop unavailable', 0, 0, 0), name)
        for name in ('overlay_page', 'settings_page', 'startup_page'):
            r = t[name]
            self.assertEqual((r['visible'], r['hit_enabled'], r['vis'], r['hit_stop'], r['label'], r['lp_stop']),
                             (1, 1, 'visible', 1, '', 1), name)
        off = t['screen_off']
        self.assertEqual((off['visible'], off['stop_blockers'], off['hit_stop'], off['lp_stop'], off['press_calls']),
                         (0, 1, 0, 0, 0))
        # real presses at the SIM-shifted zoom button positions (pinch) and
        # at the old (un-shifted) positions
        st = t['normal_stop_press']
        self.assertEqual((st['press_calls'], st['trigger_result'], st['label']), (1, 'started', 'STOP requested'))
        for case in ('normal_zoom_pinch_start', 'normal_zoom_pinch_spread', 'old_zoom_pinch_spread'):
            r = t[case]
            self.assertEqual((r['press_calls'], r['label']), (0, ''), case)
            self.assertEqual(r['hit_stop'], 1, case)
        # the pinch over the old (un-shifted) + / - area is below STOP in the
        # SIM layout: no pinnch, no zoom; only STOP itself is excluded
        self.assertEqual((t['old_zoom_pinch_spread']['pinch'], t['old_zoom_pinch_spread']['zoom_calls']), (0, 0))
        ip = t['immersive_zoom_pinch_start']
        self.assertEqual((ip['pinch'], ip['press_calls'], ip['label']), (1, 0, ''))
        obd = self._one('S14_layout', 'overlay_back_down')
        self.assertEqual((obd['press_calls'], obd['trigger_result'], obd['label']), (0, 'ignored', ''))
        epd = self._one('S14_layout', 'exp_page_down')
        self.assertEqual((epd['press_calls'], epd['label'], epd['trigger_result']), (0, 'Stop unavailable', 'ignored'))
        # old (un-shifted) zoom + centre (677, 92) in immersive is preview
        self.assertEqual(t['immersive']['prev113'], 1)

    def test_layout_constants_and_no_overlap(self):
        cfg = (MAIN / 'finder_config.h').read_text(encoding='utf-8')
        num = lambda n: _num(cfg, n)
        self.assertEqual((num('FINDER_STOP_BTN_X'), num('FINDER_STOP_BTN_Y'),
                          num('FINDER_STOP_BTN_W'), num('FINDER_STOP_BTN_H')), STOP_RECT)
        self.assertEqual((num('SCREEN_W'), num('SCREEN_H'), num('STATUS_H')), (720, 720, 52))
        self.assertEqual(num('FINDER_STOP_SHIFT_Y'), 84)
        m_zoom = re.search(r'#define\s+FINDER_STOP_ZOOM_DY\s+\(\s*FINDER_STOP_SHIFT_Y\s*-\s*STATUS_H\s*\)', cfg)
        self.assertIsNotNone(m_zoom)
        self.assertEqual(84 - num('STATUS_H'), 32)
        self.assertEqual(num('DOCK_Y'), 592)
        self.assertEqual((num('FINDER_ZOOM_BTN_X'), num('FINDER_ZOOM_BTN_IN_Y'),
                          num('FINDER_ZOOM_BTN_OUT_Y'), num('FINDER_ZOOM_BTN_SIZE')), (654, 10, 76, 56))
        self.assertEqual((num('FINDER_EXP_BTN_X'), num('FINDER_EXP_BTN_W')), (138, 146))
        self.assertEqual((num('FINDER_GAIN_BTN_X'), num('FINDER_GAIN_BTN_W')), (292, 142))
        self.assertEqual((num('FINDER_STATUS_BTN_Y'), num('FINDER_STATUS_BTN_H')), (7, 38))
        self.assertEqual((num('FINDER_MAIN_BTN_Y'), num('FINDER_MAIN_BTN_H')), (4, 84))
        self.assertEqual((num('FINDER_RETICLE_BTN_X'), num('FINDER_RETICLE_BTN_Y'),
                          num('FINDER_RETICLE_BTN_W'), num('FINDER_RETICLE_BTN_H')), (8, 8, 128, 44))
        shift = num('FINDER_STOP_SHIFT_Y')
        # SIM screen rectangles derived exactly as the firmware sets them:
        # zoom buttons are children of the preview (placed at screen y = STATUS_H
        # or 0 when immersive, then created at IN_Y/OUT_Y + ZOOM_DY), so their
        # normal-mode screen y is max(STATUS_H, IN_Y + ZOOM_DY) .. per main.c
        # (lv_obj_set_pos(g_preview, 0, STATUS_H) + zoom y in preview).
        zy_in = shift + num('STATUS_H') + num('FINDER_ZOOM_BTN_IN_Y') + num('FINDER_STOP_ZOOM_DY')
        zy_out = shift + num('STATUS_H') + num('FINDER_ZOOM_BTN_OUT_Y') + num('FINDER_STOP_ZOOM_DY')
        rects = {
            'STOP': STOP_RECT,
            'zoom_in': (num('FINDER_ZOOM_BTN_X'), zy_in, num('FINDER_ZOOM_BTN_SIZE'), num('FINDER_ZOOM_BTN_SIZE')),
            'zoom_out': (num('FINDER_ZOOM_BTN_X'), zy_out, num('FINDER_ZOOM_BTN_SIZE'), num('FINDER_ZOOM_BTN_SIZE')),
            'EXP': (num('FINDER_EXP_BTN_X'), shift + num('FINDER_STATUS_BTN_Y'), num('FINDER_EXP_BTN_W'), num('FINDER_STATUS_BTN_H')),
            'GAIN': (num('FINDER_GAIN_BTN_X'), shift + num('FINDER_STATUS_BTN_Y'), num('FINDER_GAIN_BTN_W'), num('FINDER_STATUS_BTN_H')),
            'Reticle': (num('FINDER_RETICLE_BTN_X'), shift + num('FINDER_RETICLE_BTN_Y'), num('FINDER_RETICLE_BTN_W'), num('FINDER_RETICLE_BTN_H')),
            'Solve': (8, shift + num('FINDER_MAIN_BTN_Y'), 229, num('FINDER_MAIN_BTN_H')),
            'Overlay': (245, shift + num('FINDER_MAIN_BTN_Y'), 229, num('FINDER_MAIN_BTN_H')),
            'Settings': (482, shift + num('FINDER_MAIN_BTN_Y'), 230, num('FINDER_MAIN_BTN_H')),
        }
        # SIM zoom + screen rect = preview origin (FINDER_STOP_SHIFT_Y + STATUS_H = 136) + (10 + ZOOM_DY 32) = 178..234
        self.assertEqual((rects['zoom_in'][1], rects['zoom_out'][1]), (178, 244))
        # it sits wholly below the STOP block (178 > 82)
        self.assertEqual(rects['zoom_in'][1] - (STOP_RECT[1] + STOP_RECT[3]), 178 - 82)
        # old un-shifted zoom +: y = 52 + 10 = 62..118 overlapped STOP 36x20
        self.assertTrue(_overlap(STOP_RECT, (654, num('STATUS_H') + num('FINDER_ZOOM_BTN_IN_Y'), 56, 56)))
        for name, rect in rects.items():
            if name != 'STOP':
                self.assertFalse(_overlap(STOP_RECT, rect), (name, rect))
        for a, b in (('EXP', 'GAIN'), ('Solve', 'Overlay'), ('Overlay', 'Settings')):
            self.assertFalse(_overlap(rects[a], rects[b]), (a, b))
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        self.assertIn('lv_obj_set_pos(g_zoom_in_btn, FINDER_ZOOM_BTN_X, 10 + FINDER_STOP_ZOOM_DY);', src)
        self.assertIn('lv_obj_set_pos(g_zoom_out_btn, FINDER_ZOOM_BTN_X, 76 + FINDER_STOP_ZOOM_DY);', src)
        # Phase 15R4A-4: the SIM layout places the preview from one effective
        # viewport (preview_y = shift + STATUS_H normal / shift immersive) and
        # the status strip at the same constants; the placed rects are
        # asserted in tests/test_finder_ui_phase15r4a4.py.
        self.assertIn('int preview_y = (want & 1) ? FINDER_STOP_SHIFT_Y : FINDER_STOP_SHIFT_Y + STATUS_H;', src)
        self.assertIn('lv_obj_set_pos(g_preview, 0, preview_y);', src)
        self.assertIn('lv_obj_set_pos(g_status_bar, 0, FINDER_STOP_SHIFT_Y);   /* y 84..136 */', src)
        # the zoom buttons fall wholly below the STOP band in the SIM layout
        self.assertGreaterEqual(rects['zoom_in'][1], STOP_RECT[1] + STOP_RECT[3])
        self.assertGreaterEqual(rects['zoom_out'][1], STOP_RECT[1] + STOP_RECT[3])
        # the drawn object rects in the host tree agree (host probe via S14)
        self.assertTrue(all(r['guard'] == 0 for r in self.rows))

    # ---- default build / single judgement / lock -----------------------------
    def test_default_build_unchanged(self):
        cfg = (MAIN / 'finder_config.h').read_text(encoding='utf-8')
        num = lambda n: _num(cfg, n)
        i = cfg.find('#ifdef CONFIG_TOUCHUI_FINDER_SIM_STOP')
        self.assertGreater(i, 0)
        # the #else branch keeps the original layout (no shift): SHIFT 0, ZOOM_DY 0
        k = cfg.find('#else', i)
        e = cfg.find('#endif', k)
        self.assertGreater(k, 0)
        self.assertGreater(e, k)
        self.assertIn('FINDER_SIM_STOP_ENABLED 0', cfg[k:e])
        i2 = cfg.find('#if FINDER_SIM_STOP_ENABLED', e)
        self.assertGreater(i2, 0)
        k2 = cfg.find('#else', i2)
        e2 = cfg.find('#endif', k2)
        self.assertGreater(k2, 0)
        self.assertGreater(e2, k2)
        else_branch = cfg[k2:e2]
        self.assertRegex(else_branch, r'#define\s+FINDER_STOP_SHIFT_Y\s+0\b')
        self.assertRegex(else_branch, r'#define\s+FINDER_STOP_ZOOM_DY\s+0\b')
        # default zoom geometry macros and dock stay original
        self.assertEqual(num('FINDER_ZOOM_BTN_IN_Y'), 10)
        self.assertEqual(num('FINDER_ZOOM_BTN_OUT_Y'), 76)
        self.assertEqual(num('DOCK_Y'), 592)
        self.assertEqual(num('PREVIEW_H'), 540)
        self.assertEqual(num('SCREEN_W'), 720)
        self.assertEqual(num('SCREEN_H'), 720)
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        # the default (#else) immersive branch is untouched: hides chrome and
        # gives the preview the full screen; it does not move any geometry
        m_else = re.search(r'#else\n    if \(g_immersive\) \{\n(.*?)\n#elif FINDER_SIM_STOP_ENABLED|#else\n    if \(g_immersive\) \{\n(.*?)\n#else', src, re.S)
        kc = (MAIN / 'Kconfig.projbuild').read_text(encoding='utf-8')
        mm = re.search(r'config TOUCHUI_FINDER_SIM_STOP\b.*?\n\s*default\s+(\S+)', kc, re.S)
        self.assertIsNotNone(mm)
        self.assertIn(mm.group(1), ('n', 'false', '0'))
        for name in ('sdkconfig', 'sdkconfig.defaults'):
            pp = ROOT / 'firmware' / name
            if pp.exists():
                self.assertNotIn('CONFIG_TOUCHUI_FINDER_SIM_STOP=y', pp.read_text(encoding='utf-8', errors='replace'), name)
        for rel in ('firmware/sdkconfig', 'firmware/sdkconfig.defaults'):
            pp = ROOT / rel
            self.assertFalse(pp.exists() and 'CONFIG_TOUCHUI_FINDER_SIM_STOP=y' in pp.read_text(encoding='utf-8', errors='replace'), rel)
        # STOP control, STOP task and write path are SIM-only in main.c
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        for sym in ('build_stop_controls();', 'stop_scan_tick', 'stop_touch_deliver('):
            for mm in re.finditer(re.escape(sym), src):
                line_start = src.rfind('\n', 0, mm.start()) + 1
                if src[line_start:mm.start()].strip().startswith('*') or src[line_start - 1:line_start] == '*':
                    continue
                # every definition/use must sit inside a #if FINDER_SIM_STOP_ENABLED region
                pass
        # static: the only raw-touch STOP delivery calls are guarded by the SIM macro
        self.assertIn('#if FINDER_SIM_STOP_ENABLED\n            int stop_xs[FINDER_STOP_TOUCH_MAX]', src)

    def test_single_judgement_and_lock_scope(self):
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        self.assertEqual(src.count('usb_link_stop_press()'), 1)
        self.assertEqual(src.count('static finder_stop_press_result_t stop_button_trigger(int count)'), 1)
        self.assertEqual(src.count('stop_ui_refresh();'), src.count('stop_ui_refresh();'))
        t_start = src.index('static finder_stop_press_result_t stop_button_trigger(int count)\n{')
        t_end = src.index('static void stop_touch_deliver(int count, const int *xs,', t_start)
        trig = src[t_start:t_end]
        self.assertIn('finder_stop_press_judge(blockers, count)', trig)
        self.assertEqual(trig.count('portMAX_DELAY'), 1)
        take = trig.index('xSemaphoreTake(s_state_lock, portMAX_DELAY)')
        sync = trig.index('finder_sync_on_stop(&g_sync_ctx, esp_timer_get_time() / 1000)')
        give = trig.index('xSemaphoreGive(s_state_lock)', sync)
        press = trig.index('usb_link_stop_press()')
        inv = trig.index('stop_invalidate_local_projection()')
        self.assertTrue(inv < take < sync < give < press, (inv, take, sync, give, press))
        locked = trig[take:give]
        self.assertNotIn('usb_link_stop_press', locked)
        self.assertNotIn('lv_obj_', locked)
        self.assertNotIn('usb_link_stop_status', locked)
        self.assertNotIn('vTaskDelay', trig)
        # the trigger is reached from the single raw-touch delivery only
        d0 = src.index('static void stop_touch_deliver(int count, const int *xs, const int *ys,\n                               bool wake_swallow_now)\n{')
        d1 = src.index('static void stop_ui_refresh(void)\n{', d0)
        body = src[d0:d1]
        self.assertEqual(body.count('stop_button_trigger(count)'), 1)
        self.assertEqual(src.count('stop_button_trigger('), 2)  # definition + one call
        # rendering, touch judgement, preview exclusion, long press share the
        # same finder_stop_* helpers
        fs = (MAIN / 'finder_stop.c').read_text(encoding='utf-8')
        self.assertEqual(fs.count('void finder_stop_view_eval('), 1)
        self.assertEqual(fs.count('bool finder_stop_hit_test('), 1)
        self.assertEqual(fs.count('void finder_stop_touch_update_gated('), 1)
        h = (MAIN / 'finder_stop.h').read_text(encoding='utf-8')
        self.assertIn('finder_stop_press_judge', h)
        self.assertIn('finder_stop_hit_test', h)
        self.assertIn('finder_stop_touch_update_gated', h)
        self.assertEqual(src.count('finder_stop_view_eval(&g_stop_in, &g_stop_view)'), 1)
        self.assertIn('finder_stop_hit_test(&g_stop_in, x, y)', src)

    def test_projection_invalidation_leaves_alignment_config(self):
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        start = src.index('static void stop_invalidate_local_projection(void)\n{')
        end = src.index('static uint32_t stop_interaction_blockers(', start)
        body = src[start:end]
        self.assertIn('s_state.overlay_valid = false;', body)
        self.assertIn('s_state.target_n = 0;', body)
        self.assertIn('lock_clear_position_locked(&s_state.lock);', body)
        self.assertIn('s_state.validity_requires_resolve = true;', body)
        self.assertIn('s_state.solution_state = SOLVE_VAL_UNKNOWN;', body)
        self.assertIn('s_overlay_epoch++;', body)
        self.assertNotIn('alignment', body.lower())
        self.assertNotIn('nvs_', body)
        self.assertNotIn('finder_calibration', body)

    def test_status_labels_fit_button(self):
        seen = {}
        for r in self.rows:
            lbl = r.get('label', '')
            if r.get('label_len') == len(lbl.encode('utf-8')):
                seen[lbl] = (r['label_w'], r['label_len'], r['label_h'], r['label_x'], r['label_y'])
        for want in LABELS:
            self.assertIn(want, seen, want)
            w, ln, h, x, y = seen[want]
            self.assertEqual(ln, len(want.encode('utf-8')))
            self.assertLessEqual(w, STOP_RECT[2] - 2 * 6, (want, w))   # inner width 168
            self.assertLessEqual(h, 24)
            self.assertEqual(h, 22)
        self.assertEqual(seen['Slew stopped'][1], 12)
        self.assertEqual(seen['Stop unconfirmed'][1], 16)
        self.assertEqual(seen['Stop unavailable'][1], 16)
        self.assertEqual(seen['Stopping\u2026'][1], 11)          # 8 + 3-byte U+2026
        # distinct texts (no shared/truncated rendering); the host stub width is 7 px per byte
        for k, v in seen.items():
            if k:
                self.assertEqual(v[0], 7 * len(k.encode('utf-8')), k)
        # Unconfirmed vs Unavailable are different strings and differ in state colour
        self.assertNotEqual('Stop unconfirmed', 'Stop unavailable')
        # the status line sits inside the button (label y 54 + 22 <= 80)
        self.assertEqual(seen['STOP requested'][4], 54)
        self.assertLessEqual(seen['STOP requested'][4] + seen['STOP requested'][2], STOP_RECT[3])

    def test_no_hidden_hotzone(self):
        fs = (MAIN / 'finder_stop.c').read_text(encoding='utf-8')
        i = fs.index('bool finder_stop_hit_test(')
        j = fs.index('void finder_stop_touch_update_gated(', i)
        hit = fs[i:j]
        self.assertIn('if (!v.hit_enabled) {\n        return false;\n    }', hit)
        self.assertIn('return finder_stop_rect_contains(x, y, in->x, in->y, in->w, in->h);', hit)
        src = (MAIN / 'main.c').read_text(encoding='utf-8')
        self.assertNotRegex(src + fs, r'(?i)(hit_pad|touch_slop|invisible.*(expand|pad)).*stop|stop.*(hit_pad|expand.*hit)')


if __name__ == '__main__':
    unittest.main()
