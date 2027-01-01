"""Phase 15R0 — independent offline behavioural reproductions (baseline).

Read-only checks of the actual workspace before any Phase 15R fix: these
tests do NOT modify product logic, never open a serial port, never flash or
touch the board/Surface/SharpCap, and do not write to Git.

Three baseline defects from the 15R task book are reproduced with runnable
behavioural tests that execute the real code under test:
  R0-A hidden hot zone  -> verbatim firmware/main/main.c STOP UI + touch code
                           compiled into a host LVGL-behaviour harness,
                           actual finder_stop.c compiled via ctypes;
  R0-B capability misjudgement -> real bridge.usb_link.UsbLinkRelay (default,
                           no simulation channel) receiving a device HELLO,
                           plus real firmware/main/usb_link.c compiled as a
                           host harness with the same relay HELLO JSON;
  R0-C late reply       -> actual firmware/main/finder_stop.c compiled via
                           ctypes, response applied at deadline_ms + 1 with no
                           timeout task run.

Run this file explicitly (it is intentionally not in the default pytest
collection while the baseline defects are unfixed):
    python3 -m pytest -q tests/test_finder_ui_phase15r0.py -p no:cacheprovider

Each test asserts the behaviour required by the task book ("修复后判据"). At
the 15R0 baseline the tests FAIL and print/record the observed legacy
trajectory; after the matching 15R stage fixes the defect they must PASS
without changing these assertions. No xfail/skip is used to hide them.
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

_RELAY_TEMP_KEEP = []          # 15R4B-3: keeps r0 relay temp dirs alive until cleanup
ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15a as p15a
import test_finder_ui_phase15b as p15b
import test_finder_ui_phase15c as p15c
import test_finder_ui_phase15e as p15e
import bridge.finder_sim as finder_sim
import bridge.finder_stop as finder_stop
import bridge.finder_sync as finder_sync
import bridge.usb_link as usb_link
import bridge.host_diagnostics as host_diagnostics

MAIN = ROOT / 'firmware' / 'main'
FW = ROOT / 'firmware'
TOKEN = 'phase15r0-sim-token-0123456789abcdef'
SESSION_ID = 'c' * 32
# Phase 15R1: the SIM STOP trial geometry is 180x80 at (510,2), x=[510,690), y=[2,82).
STOP_X, STOP_Y, STOP_W, STOP_H = 510, 2, 180, 80
# p15b.request_frame signs with the shared Phase 15 device identity.
DEVICE_ID = p15b.DEVICE_ID
SECRET = p15b.SECRET
EVIDENCE_DIR = os.environ.get('PHASE15R0_EVIDENCE_DIR')

# Press points from the 15R task book: (600,26) is the centre of the 180x80
# STOP block at (510,2); (600,60) is below the old 48 px height (a point that
# used to fall outside the floating rectangle and now hits the 80 px block).
PROBE_POINT = (600, 26)
CONTRAST_POINT = (600, 60)


def _ui_host_compile_flags():
    # 15R4B-7: build the extracted firmware objects (compile_c below) as
    # position independent code on Linux and macOS.  Ubuntu's gcc defaults to
    # -fPIE, and ld.bfd refuses to mix those objects with non-PIC ones, so
    # every object in the link has to be PIC.  MSYS/MinGW has no position
    # independence to preserve.
    return ['-fPIC'] if (sys.platform.startswith('linux') or sys.platform == 'darwin') else []


def _ui_host_link_flags():
    # 15R4B-7: the harness links on the host compiler defaults.  On macOS the
    # stand-in LVGL symbols (lv_font_montserrat_20 etc.) resolve through the
    # dynamic lookup default; on Linux the executable is a normal PIE binary
    # with the dynamic symbol table exported (-rdynamic), so the stand-in
    # symbols stay resolvable at run time the same way.  MSYS/MinGW keeps its
    # own defaults.
    if sys.platform.startswith('linux'):
        return ['-rdynamic']
    return []


def _compiler():
    # 15R4B-7: returns an argv prefix list (path or None) so that platform
    # flags stay separate argv items (no shell quoting).  Windows: cc from
    # the shell PATH (Git Bash -> MSYS2 UCRT64 MinGW-w64) first, then the
    # known MinGW/cc directories (shared with the bench fixture loader).
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    _saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = _saved
    return module.find_compiler()


def _child_env():
    """Environment for host harness subprocesses (Windows: compiler PATH)."""
    if sys.platform != 'win32':
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    _saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = _saved
    return module.env_with_windows_cc(os.environ)


def _text_run_kwargs():
    """text= / UTF-8 decoding for harness pipes (15R4B-7: Windows pipes default
    to the ANSI code page)."""
    return {'text': True, 'encoding': 'utf-8', 'errors': 'replace'}


def _write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ===========================================================================
# R0-A: hidden hot zone — verbatim main.c STOP/touch code in a host LVGL stub
# ===========================================================================

def _extract_main_stop_code():
    """Locate verbatim main.c blocks by exact anchors; fail loudly if moved.

    Phase 15R1: functions are sliced with brace matching so nested blocks are
    kept intact; the R0-A harness still checks the post-fix criterion
    (hidden STOP -> zero trigger)."""
    lines = (MAIN / 'main.c').read_text(encoding='utf-8').split('\n')

    def find_def(prefix, lo, hi):
        """Find the single DEFINITION (multi-line signature ending in '{ ' on
        its own line) that starts with prefix."""
        hits = []
        for i in range(lo, hi):
            if not lines[i].startswith(prefix):
                continue
            if '{' in lines[i]:
                continue          # one-line forward declaration
            j = i
            while j < len(lines) and j < i + 6 and lines[j] != '{':
                if lines[j].rstrip().endswith(';'):
                    break             # multi-line forward declaration
                j += 1
            if j < len(lines) and lines[j] == '{':
                hits.append(i)
        assert len(hits) == 1, (prefix, hits)
        return hits[0]

    def take(i):
        # start counting at the opening brace line of the definition
        j = i
        while lines[j] != '{':
            j += 1
        start = j
        depth = 0
        while j < len(lines):
            line = lines[j]
            depth += line.count('{') - line.count('}')
            if depth == 0 and j > start:
                return '\n'.join(lines[i:j + 1])
            j += 1
        raise AssertionError('unterminated function at %d' % i)

    out = {}
    defs_lo = max(i for i, l in enumerate(lines) if l.startswith('static finder_sync_ctx_t g_sync_ctx;'))
    out['build_stop_controls'] = take(find_def('static void build_stop_controls(void)', defs_lo, len(lines)))
    out['stop_invalidate_local_projection'] = take(find_def('static void stop_invalidate_local_projection(void)', 0, len(lines)))
    out['stop_button_trigger'] = take(find_def('static finder_stop_press_result_t stop_button_trigger(int count)', 0, len(lines)))
    out['stop_ui_refresh'] = take(find_def('static void stop_ui_refresh(void)', 10000, len(lines)))
    out['preview_point_allowed'] = take(find_def('static bool preview_point_allowed(int x, int y)', 6000, len(lines)))
    # Phase 15R4A-4: the helpers preview_point_allowed now calls
    pc = [i for i, l in enumerate(lines) if l.startswith('static bool preview_point_hits_control(int x, int y)') and l.rstrip().endswith(')') ]
    if pc:
        out['preview_point_hits_control'] = take(find_def('static bool preview_point_hits_control(int x, int y)', 0, len(lines)))
    pv = [i for i, l in enumerate(lines) if l.startswith('static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1)') and l.rstrip().endswith(')')]
    if pv:
        out['preview_viewport_now'] = take(find_def('static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1)', 0, len(lines)))
    out['status_point_on_control'] = take(find_def('static bool status_point_on_control(int x, int y)', 6000, len(lines)))
    out['stop_layout_want_state'] = take(find_def('static int stop_layout_want_state(void)', 0, len(lines)))
    out['stop_layout_apply_now'] = take(find_def('static void stop_layout_apply_now(void)', 0, len(lines)))
    out['stop_ui_layout_request'] = take(find_def('static void stop_ui_layout_request(void)', 0, len(lines)))
    out['stop_interaction_blockers'] = take(find_def('static uint32_t stop_interaction_blockers(bool screen_on, bool wake_swallow_now,', defs_lo, len(lines)))
    out['stop_touch_deliver'] = take(find_def('static void stop_touch_deliver(int count, const int *xs, const int *ys,', defs_lo, len(lines)))
    out['stop_layout_hide_page'] = take(find_def('static void stop_layout_hide_page(int state)', 0, len(lines)))
    out['stop_immersive_toggle_apply'] = take(find_def('static void stop_immersive_toggle_apply(void)', 0, len(lines)))
    out['stop_modal_page_changing'] = take(find_def('static bool stop_modal_page_changing(void)', 0, len(lines)))
    out['stop_modal_track'] = take(find_def('static void stop_modal_track(void)', 0, len(lines)))
    out['stop_modal_list'] = take(find_def('static void stop_modal_list(lv_obj_t **t)', 0, len(lines)))
    out['stop_ui_gen_revoke'] = take(find_def('static void stop_ui_gen_revoke(void)', 0, len(lines)))
    out['stop_modal_crop_top'] = take(find_def('static void stop_modal_crop_top(lv_obj_t *modal)', 0, len(lines)))
    out['stop_modal_shown'] = take(find_def('static void stop_modal_shown(lv_obj_t *modal)', 0, len(lines)))
    out['stop_modal_panel_shift'] = take(find_def('static void stop_modal_panel_shift(lv_obj_t *modal, lv_obj_t **slot, int y)', 0, len(lines)))
    out['stop_modal_panels_shift'] = take(find_def('static void stop_modal_panels_shift(void)', 0, len(lines)))
    out['stop_ui_modal_top_apply'] = take(find_def('static void stop_ui_modal_top_apply(void)', 0, len(lines)))
    ts = None
    tail = None
    for i in range(len(lines)):
        if lines[i].strip() == '/* ---- touch gesture state machine ------------------------------------- */' and ts is None:
            ts = i
        if ts is not None and i > ts and lines[i] == '#if FINDER_SIM_STOP_ENABLED' and \
                i + 1 < len(lines) and lines[i + 1] == '    stop_ui_refresh();' and tail is None:
            tail = i
            break
    assert ts is not None and tail is not None, (ts, tail)
    out['touch_chain'] = '\n'.join(lines[ts:tail])
    # key-scan task block (SIM only, before cmd_task)
    ss = None
    for i in range(len(lines)):
        if lines[i].startswith('/* ---- Phase 15R1 SIM-only key-scan task') and ss is None:
            ss = i
    assert ss is not None
    # scan task block ends at the '#endif' that closes the SIM key-scan block
    # (nested #if blocks inside the block are counted).
    ee = None
    depth = 1          # the block starts inside its already-open outer #if
    for i in range(ss, len(lines)):
        st = lines[i].strip()
        if st.startswith('#if'):
            depth += 1
        elif st.startswith('#endif'):
            depth -= 1
            if depth == 0:
                ee = i
                break
    assert ee is not None
    # only the scan-task code (up to the end of stop_scan_tick); the
    # generation/consume helpers stay in the UI TU verbatim (they are small)
    tick_end = next(i for i in range(ss, ee) if lines[i].startswith('static void stop_scan_consume(void)'))
    while lines[tick_end - 1].strip() == '':
        tick_end -= 1
    out['stop_scan_block'] = '\n'.join(['#if FINDER_SIM_STOP_ENABLED'] + lines[ss:tick_end] + ['#endif'])
    gen_start = next(i for i in range(ss, ee) if lines[i].startswith('static void stop_scan_consume(void)'))
    # generation helpers: keep their constants/state declarations + the funcs
    gen_decl = [i for i in range(ss, gen_start) if lines[i].startswith('#define STOP_SCAN_') or lines[i].startswith('static ') or lines[i].startswith('static volatile')]
    gen_head = []
    for i in range(ss, gen_start):
        l = lines[i]
        if l.startswith('#define STOP_SCAN_') or (l.startswith('static ') and '(' not in l):
            gen_head.append(l)
    out['stop_gen_block'] = '\n'.join(gen_head + [''] + lines[gen_start:ee])
    out['stop_generation'] = '\n'.join(lines[gen_start:ee])
    return out, [ts + 1, tail]


# Proven host-only LVGL/ESP-IDF shims (in-memory LVGL behaviour model:
# flags, parent-relative geometry, ancestor-hidden visibility, z-order child
# order and hit-testing; no rendering, no device, no serial, no display).
LV_STUB_H = r"""#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#define LV_OBJ_FLAG_HIDDEN 0x0001u
#define LV_OBJ_FLAG_CLICKABLE 0x0002u
#define LV_OBJ_FLAG_SCROLLABLE 0x0010u
#define LV_STATE_PRESSED 0x0020u
#define LV_ALIGN_TOP_LEFT 0
#define LV_ALIGN_TOP_RIGHT 1
#define LV_ALIGN_BOTTOM_RIGHT 2
#define LV_ALIGN_LEFT_MID 3
#define LV_ALIGN_RIGHT_MID 4
#define LV_ALIGN_CENTER 5
#define LV_TEXT_ALIGN_LEFT 0
#define LV_TEXT_ALIGN_RIGHT 2
#define LV_OPA_COVER 255
#define LV_OPA_TRANSP 0
#define LV_LABEL_LONG_MODE_DOTS 1
#define LV_LABEL_LONG_MODE_WRAP 2
typedef struct { uint32_t raw; } lv_color_t;
typedef struct { int x; int y; } lv_point_t;
typedef struct lv_obj_t lv_obj_t;
typedef void (*lv_event_cb_t)(void *e);
typedef struct lv_timer_t lv_timer_t;
typedef struct lv_indev_t lv_indev_t;
typedef struct { const void *dummy; } lv_font_t;
typedef struct { uint32_t bg, panel, btn, btn_active, text, dim, accent, info, ok, bad, border; } theme_palette_t;
extern const lv_font_t lv_font_montserrat_14, lv_font_montserrat_16, lv_font_montserrat_20;
#define LV_MAX_CHILDREN 64
struct lv_obj_t {
    lv_obj_t *parent;
    lv_obj_t *children[LV_MAX_CHILDREN];
    int child_count;
    int x, y, w, h;
    uint32_t flags;
    char text[192];
    char first_text[192];
    uint32_t bg_color;
    uint32_t border_color;
};
extern lv_obj_t g_lv_layer_top, g_lv_layer_screen;
lv_obj_t *lv_layer_top(void);
lv_obj_t *lv_layer_screen(void);
lv_obj_t *ui_lv_(lv_obj_t *parent);
lv_obj_t *lv_button_create(lv_obj_t *parent);
lv_obj_t *lv_label_create(lv_obj_t *parent);
lv_obj_t *lv_obj_create(lv_obj_t *parent);
void ui_lv_set_next_parent(lv_obj_t *p);
void lv_obj_set_pos(lv_obj_t *o, int x, int y);
void lv_obj_set_size(lv_obj_t *o, int w, int h);
void lv_obj_set_width(lv_obj_t *o, int w);
void lv_obj_set_height(lv_obj_t *o, int h);
void lv_obj_remove_flag(lv_obj_t *o, uint32_t f);
void lv_obj_add_flag(lv_obj_t *o, uint32_t f);
bool lv_obj_has_flag(const lv_obj_t *o, uint32_t f);
void lv_obj_move_foreground(lv_obj_t *o);
void lv_obj_align(lv_obj_t *o, int align, int x, int y);
void lv_obj_center(lv_obj_t *o);
lv_obj_t *lv_obj_get_child(lv_obj_t *o, int idx);
uint32_t lv_obj_get_child_count(const lv_obj_t *o);
int lv_obj_get_x(const lv_obj_t *o);
int lv_obj_get_y(const lv_obj_t *o);
void lv_obj_invalidate(lv_obj_t *o);
void lv_obj_add_event_cb(lv_obj_t *o, lv_event_cb_t cb, int filter, void *user_data);
void lv_label_set_text(lv_obj_t *o, const char *text);
void lv_label_set_long_mode(lv_obj_t *o, int mode);
void lv_obj_set_style_text_font(lv_obj_t *o, const lv_font_t *f, int sel);
void lv_obj_set_style_text_align(lv_obj_t *o, int a, int sel);
lv_color_t lv_color_hex(uint32_t c);
#define lv_obj_set_style_radius(o,v,s) ((void)0)
#define lv_obj_set_style_shadow_width(o,v,s) ((void)0)
#define lv_obj_set_style_border_width(o,v,s) ((void)0)
#define lv_obj_set_style_border_color(o,v,s) ui_lv_set_border(o,v,s)
void ui_lv_set_border(lv_obj_t *o, lv_color_t v, int sel);
#define lv_obj_set_style_pad_all(o,v,s) ((void)0)
#define lv_obj_set_style_bg_color(o,v,s) ui_lv_set_bg(o,v,s)
void ui_lv_set_bg(lv_obj_t *o, lv_color_t v, int sel);
#define lv_obj_set_style_text_color(o,v,s) ((void)0)
#define lv_obj_set_style_bg_opa(o,v,s) ((void)0)
#define lv_obj_remove_style_all(o) ((void)0)
uint32_t lv_tick_get(void);
void ui_lv_set_tick(uint32_t t);
bool ui_lv_visible(const lv_obj_t *o);
lv_obj_t *ui_lv_hit_test(int x, int y);
lv_obj_t *ui_lv_hit_test_abs(int x, int y);
void ui_lv_reset(int n_objs);
void lv_obj_delete(lv_obj_t *o);
"""

LV_STUB_C = r"""#include "lv_stub.h"
#include <stdio.h>
#include <stdlib.h>
lv_obj_t g_lv_layer_top, g_lv_layer_screen;
const lv_font_t lv_font_montserrat_14 = {0};
const lv_font_t lv_font_montserrat_16 = {0};
const lv_font_t lv_font_montserrat_20 = {0};
static uint32_t g_tick = 0;
static lv_obj_t *g_next_parent = NULL;
static lv_obj_t *g_pool = NULL;
static int g_pool_n = 0, g_pool_cap = 0;
void ui_lv_set_tick(uint32_t t) { g_tick = t; }
uint32_t lv_tick_get(void) { return g_tick; }
lv_obj_t *lv_layer_top(void) { return &g_lv_layer_top; }
lv_obj_t *lv_layer_screen(void) { return &g_lv_layer_screen; }
void ui_lv_reset(int n_objs) {
    memset(&g_lv_layer_top, 0, sizeof(g_lv_layer_top));
    memset(&g_lv_layer_screen, 0, sizeof(g_lv_layer_screen));
    g_lv_layer_top.w = g_lv_layer_top.h = 720;
    g_lv_layer_screen.w = g_lv_layer_screen.h = 720;
    /* LVGL: lv_display creates top/sys layers and removes CLICKABLE from
     * them (lv_display.c lines 146-147). */
    g_lv_layer_top.flags = 0;
    g_lv_layer_screen.flags = 0;
    g_tick = 0;
    g_next_parent = NULL;
    free(g_pool);
    g_pool_cap = n_objs + 64;
    g_pool = calloc((size_t)g_pool_cap, sizeof(lv_obj_t));
    g_pool_n = 0;
}
void lv_obj_delete(lv_obj_t *o) {
    if (!o || !o->parent) return;
    lv_obj_t *p = o->parent;
    for (int i = 0; i < p->child_count; i++) {
        if (p->children[i] == o) {
            for (int k = i; k < p->child_count - 1; k++) p->children[k] = p->children[k + 1];
            p->child_count--;
            break;
        }
    }
    o->parent = NULL;
    o->child_count = 0;
}
void ui_lv_set_next_parent(lv_obj_t *p) { g_next_parent = p; }
lv_obj_t *ui_lv_(lv_obj_t *parent) {
    if (g_next_parent != NULL) { parent = g_next_parent; g_next_parent = NULL; }
    if (!g_pool || g_pool_n >= g_pool_cap) return NULL;
    lv_obj_t *o = &g_pool[g_pool_n++];
    memset(o, 0, sizeof(*o));
    /* LVGL defaults: lv_obj_constructor sets CLICKABLE, lv_label removes it
     * (lv_obj.c 495, lv_label.c 735).  lv_button keeps both flags. */
    o->flags = LV_OBJ_FLAG_CLICKABLE;
    if (parent == &g_lv_layer_screen) o->flags &= ~LV_OBJ_FLAG_CLICKABLE;   /* page background: click-through */
    o->parent = parent;
    if (parent && parent->child_count < LV_MAX_CHILDREN) {
        parent->children[parent->child_count++] = o;
    }
    return o;
}
lv_obj_t *lv_button_create(lv_obj_t *parent) { return ui_lv_(parent); }
lv_obj_t *lv_label_create(lv_obj_t *parent) {
    lv_obj_t *o = ui_lv_(parent);
    if (o) o->flags &= ~LV_OBJ_FLAG_CLICKABLE;
    return o;
}
lv_obj_t *lv_obj_create(lv_obj_t *parent) { return ui_lv_(parent); }
void lv_obj_set_pos(lv_obj_t *o, int x, int y) { if (o) { o->x = x; o->y = y; } }
void lv_obj_set_size(lv_obj_t *o, int w, int h) { if (o) { o->w = w; o->h = h; } }
void lv_obj_set_width(lv_obj_t *o, int w) { if (o) o->w = w; }
void lv_obj_set_height(lv_obj_t *o, int h) { if (o) o->h = h; }
void lv_obj_remove_flag(lv_obj_t *o, uint32_t f) { if (o) o->flags &= ~f; }
void lv_obj_add_flag(lv_obj_t *o, uint32_t f) { if (o) o->flags |= f; }
bool lv_obj_has_flag(const lv_obj_t *o, uint32_t f) { return o && (o->flags & f); }
void lv_obj_move_foreground(lv_obj_t *o) {
    if (!o || !o->parent) return;
    lv_obj_t *p = o->parent;
    int idx = -1;
    for (int i = 0; i < p->child_count; i++) if (p->children[i] == o) { idx = i; break; }
    if (idx < 0) return;
    for (int i = idx; i < p->child_count - 1; i++) p->children[i] = p->children[i + 1];
    p->children[p->child_count - 1] = o;
}
void lv_obj_align(lv_obj_t *o, int a, int x, int y) {
    if (!o || !o->parent) return;
    lv_obj_t *p = o->parent;
    switch (a) {
    case LV_ALIGN_TOP_LEFT: o->x = x; o->y = y; break;
    case LV_ALIGN_TOP_RIGHT: o->x = p->w - o->w + x; o->y = y; break;
    case LV_ALIGN_BOTTOM_RIGHT:
        o->x = p->w - o->w + x;
        o->y = p->h - o->h + y;
        break;
    case LV_ALIGN_CENTER: o->x = (p->w - o->w) / 2 + x; o->y = (p->h - o->h) / 2 + y; break;
    default: o->x = x; o->y = y; break;
    }
}
void lv_obj_center(lv_obj_t *o) { (void)o; }
lv_obj_t *lv_obj_get_child(lv_obj_t *o, int idx) {
    if (!o || idx < 0 || idx >= o->child_count) return NULL;
    return o->children[idx];
}
uint32_t lv_obj_get_child_count(const lv_obj_t *o) { return o ? (uint32_t)o->child_count : 0; }
int lv_obj_get_x(const lv_obj_t *o) { return o ? o->x : 0; }
int lv_obj_get_y(const lv_obj_t *o) { return o ? o->y : 0; }
void lv_obj_invalidate(lv_obj_t *o) { (void)o; }
void lv_obj_add_event_cb(lv_obj_t *o, lv_event_cb_t cb, int filter, void *ud) { (void)o;(void)cb;(void)filter;(void)ud; }
static void label_text(lv_obj_t *o, const char *t) {
    if (!o) return;
    snprintf(o->text, sizeof(o->text), "%s", t ? t : "");
    /* stub layout: width = 7 px per character (montserrat 14/16/20 upper
     * bound), height = 22 px per line for the STOP status label. */
    o->w = (int)strlen(o->text) * 7;
    o->h = 22;
}
void lv_label_set_text(lv_obj_t *o, const char *t) {
    if (!o) return;
    label_text(o, t);
    snprintf(o->first_text, sizeof(o->first_text), "%s", t ? t : "");
}
void lv_label_set_long_mode(lv_obj_t *o, int m) { (void)o;(void)m; }
void lv_obj_set_style_text_font(lv_obj_t *o, const lv_font_t *f, int sel) { (void)o;(void)f;(void)sel; }
void lv_obj_set_style_text_align(lv_obj_t *o, int a, int sel) { (void)o;(void)a;(void)sel; }
lv_color_t lv_color_hex(uint32_t c) { lv_color_t r; r.raw = c; return r; }
void ui_lv_set_bg(lv_obj_t *o, lv_color_t v, int sel) { (void)sel; if (o) o->bg_color = v.raw; }
void ui_lv_set_border(lv_obj_t *o, lv_color_t v, int sel) { (void)sel; if (o) o->border_color = v.raw; }
bool ui_lv_visible(const lv_obj_t *o) {
    for (const lv_obj_t *p = o; p; p = p->parent) {
        if (p->flags & LV_OBJ_FLAG_HIDDEN) return false;
    }
    return true;
}
static lv_obj_t *hit_in(lv_obj_t *parent, int x, int y) {
    for (int i = parent->child_count - 1; i >= 0; i--) {
        lv_obj_t *c = parent->children[i];
        if (c->flags & LV_OBJ_FLAG_HIDDEN) continue;
        if (x >= c->x && x < c->x + c->w && y >= c->y && y < c->y + c->h) {
            lv_obj_t *deep = hit_in(c, x, y);
            return deep ? deep : c;
        }
    }
    return NULL;
}
lv_obj_t *ui_lv_hit_test(int x, int y) {
    lv_obj_t *h = hit_in(&g_lv_layer_top, x, y);
    return h ? h : hit_in(&g_lv_layer_screen, x, y);
}
/* Screen-absolute hit test in LVGL draw order.  Pure boolean judgement in
 * the LVGL stub TU (same TU as the tree), then object lookup:
 * lv_indev_search_obj visits a child only when its screen rectangle
 * [ax, ax+w) x [ay, ay+h) contains the point (ancestors must contain it
 * too), topmost (last) child first, and hit_test_ok requires the CLICKABLE
 * flag (lv_obj_hit_test).  Layer objects themselves are never results unless
 * clickable, and a hidden object hides its subtree. */
static int lv_area_contains(int px, int py, int w, int h, int x, int y) {
    return (x >= px) && (x < px + w) && (y >= py) && (y < py + h);
}
static int lv_rect_hit(lv_obj_t *o, int px, int py, int qx, int qy) {
    if (o == NULL) return 0;
    if (o->flags & LV_OBJ_FLAG_HIDDEN) return 0;
    int ax = o->x + px, ay = o->y + py;
    if (!lv_area_contains(ax, ay, o->w, o->h, qx, qy)) return 0;
    for (int i = o->child_count - 1; i >= 0; i--) {
        if (lv_rect_hit(o->children[i], ax, ay, qx, qy)) return 1;
    }
    return (o->flags & LV_OBJ_FLAG_CLICKABLE) ? 1 : 0;
}
static lv_obj_t *lv_walk_hit(lv_obj_t *o, int px, int py, int qx, int qy) {
    if (o == NULL || (o->flags & LV_OBJ_FLAG_HIDDEN)) return NULL;
    int ax = o->x + px, ay = o->y + py;
    if (!lv_area_contains(ax, ay, o->w, o->h, qx, qy)) return NULL;
    for (int i = o->child_count - 1; i >= 0; i--) {
        lv_obj_t *r = lv_walk_hit(o->children[i], ax, ay, qx, qy);
        if (r != NULL) return r;
    }
    return (o->flags & LV_OBJ_FLAG_CLICKABLE) ? o : NULL;
}
lv_obj_t *ui_lv_hit_test_abs(int x, int y) {
    /* LVGL hit test as an explicit stack walk (no recursion / no aggregate
     * returns: the host -O0 codegen miscompiled the recursive forms in this
     * TU).  Depth-first, topmost (last) child first, a child is visited only
     * when the point lies in its screen rect, hidden subtrees are skipped,
     * and only CLICKABLE objects can be hit (lv_indev_search_obj /
     * lv_obj_hit_test).  A non-clickable object without a matching child is
     * skipped so the search continues with its lower siblings.  Layers are
     * searched top first, then the screen; a layer is returned only if it is
     * clickable. */
    lv_obj_t *layers[2] = { &g_lv_layer_top, &g_lv_layer_screen };
    for (int li = 0; li < 2; li++) {
        if ((layers[li]->flags & LV_OBJ_FLAG_HIDDEN) != 0) continue;
        lv_obj_t *root = layers[li];
        if ((root->flags & LV_OBJ_FLAG_HIDDEN) != 0) continue;
        lv_obj_t *n_o[128]; int n_px[128], n_py[128]; int sp = 0;
        lv_obj_t *found = NULL;
        if (root->child_count == 0) {
            if ((root->flags & LV_OBJ_FLAG_CLICKABLE) != 0) found = root;
        } else {
            for (int k = (int)root->child_count - 1; k >= 0; k--) {
                lv_obj_t *c = root->children[k];
                if ((c->flags & LV_OBJ_FLAG_HIDDEN) != 0) continue;
                int cx = root->x + c->x, cy = root->y + c->y;
                if (!(x >= cx && x < cx + c->w && y >= cy && y < cy + c->h)) continue;
                if (sp < 128) { n_o[sp] = c; n_px[sp] = cx; n_py[sp] = cy; sp++; }
            }
        }
        while (sp > 0 && found == NULL) {
            sp--;
            lv_obj_t *o = n_o[sp];
            int px = n_px[sp], py = n_py[sp];
            int pushed = 0;
            for (int k = (int)o->child_count - 1; k >= 0; k--) {
                lv_obj_t *c = o->children[k];
                if ((c->flags & LV_OBJ_FLAG_HIDDEN) != 0) continue;
                int cx = px + c->x, cy = py + c->y;
                if (!(x >= cx && x < cx + c->w && y >= cy && y < cy + c->h)) continue;
                if (sp < 128) { n_o[sp] = c; n_px[sp] = cx; n_py[sp] = cy; sp++; pushed++; }
            }
            if (pushed == 0 && (o->flags & LV_OBJ_FLAG_CLICKABLE) != 0) { found = o; }
        }
        if (found != NULL) return found;
    }
    return NULL;
}"""

UI_REDIRECT_H = r"""#pragma once
#include "lv_stub.h"
#ifndef UI_NO_LV_REDIRECT
#define lv_button_create(parent) ui_lv_(parent)
#define lv_label_create(parent) ui_lv_(parent)
#define lv_obj_create(parent) ui_lv_(parent)
#endif
"""

MAIN_ENV_H = r"""#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lv_stub.h"
#include "finder_stop.h"
#include "usb_link.h"
#include "finder_config.h"
#if FINDER_SIM_STOP_ENABLED
#include "finder_obs.h"
/* Phase 15R4: host stand-in for the SIM-only BSP GT911 counters. */
typedef struct {
    uint32_t samples;
    uint32_t read_errors;
    uint32_t press_edges;
    uint32_t release_edges;
    uint32_t max_points;
} bsp_touch_diag_t;
void bsp_touch_diag_snapshot(bsp_touch_diag_t *out);
#endif
#define FINDER_SIM_STOP_ENABLED 1
#ifndef FINDER_CROP_DY
#define FINDER_CROP_DY (FINDER_STOP_SHIFT_Y - STATUS_H)
#endif
typedef struct {
    int active;
    uint32_t seq;
} target_lock_state_t;
typedef struct {
    target_lock_state_t lock;
    bool overlay_valid;
    int target_n;
    char solution_id[44];
    char validity_rejected_id[44];
    bool validity_requires_resolve;
    bool validity_seen;
    uint8_t solution_state;
    char solution_reason[32];
    bool solution_age_known;
    int64_t validity_last_host_ok_ms;
} host_app_state_t;
#define SOLVE_VAL_FRESH 2
#define SOLVE_VAL_SOLVING 3
#define SOLVE_VAL_UNKNOWN 0
extern int g_view_h;
bool modal_any_open(void);
extern host_app_state_t s_state;
extern SemaphoreHandle_t s_state_lock;
extern volatile uint32_t s_overlay_epoch;
extern volatile uint32_t s_preview_force_gen;
extern bool g_screen_on, g_immersive, s_startup_ui_visible, g_modal_open, g_calibrating;
extern int64_t g_now_ms_host;
extern int target_lock_recheck_calls, sync_on_stop_calls, usb_stop_press_calls, usb_stop_press_started, usb_stop_available_calls;
extern bool usb_stop_press_result;
#include "finder_sync_ui.h"
typedef struct { int state; } app_state_t;
/* host hooks into the real finder_sync_ui.c state machine */
extern int sync_on_stop_calls, sync_refresh_calls;
void finder_sync_host_init(void);
void host_sync_boot_reset(void);
void host_sync_open_confirm(void);
const char *host_sync_state(void);
int host_sync_confirm_armed(void);
void host_sync_open_confirm(void);
int host_sync_lvgl_press(int x, int y);
int host_sync_lvgl_release(int x, int y, int contacts);
void target_lock_force_recheck(void);
void lock_clear_position_locked(target_lock_state_t *lk);
const theme_palette_t *pal(void);
extern lv_obj_t *g_stop_btn, *g_stop_sim_label, *g_stop_title_label, *g_stop_status_label;
extern finder_stop_touch_state_t g_stop_touch;
extern finder_stop_interact_t g_stop_in;
extern finder_stop_view_t g_stop_view;
extern volatile bool g_stop_view_valid;
extern volatile uint32_t s_stop_touch_gen;
extern finder_stop_touch_result_t g_stop_dr;
extern bool g_stop_ui_was_active, g_stop_button_has_inflight;
extern bool g_stop_layout_pending;
extern int s_stop_layout_done;
extern bool g_stop_apply_pending;
extern bool g_stop_view_hold;
extern bool g_stop_modal_was_shown[10];
extern bool s_camera_overlay_visible;
extern int g_lock_chip_rect_visible, g_lock_chip_rect_x, g_lock_chip_rect_y, g_lock_chip_rect_w, g_lock_chip_rect_h;
extern lv_obj_t *g_reticle_btn;
extern lv_obj_t *g_zoom_in_btn, *g_zoom_out_btn;
extern lv_obj_t *g_modal_panel, *g_param_modal, *g_overlay_modal, *g_modal;
extern lv_obj_t *g_status_bar, *g_dock, *g_preview, *g_reticle_layer;
extern lv_obj_t *g_overlay_panel, *g_overlay_back_btn, *g_param_panel, *g_param_close_btn;
extern lv_obj_t *g_solve_btn, *g_overlay_btn, *g_settings_btn, *g_modal_close_btn, *g_sys_back_btn, *g_cam_close_btn;
extern lv_obj_t *g_alignment_modal, *g_view_modal, *g_target_modal, *g_assist_modal,
    *g_camera_modal, *g_camera_picker_modal, *g_cam_confirm_modal, *g_startup_modal, *g_sync_modal;
extern lv_obj_t *g_alignment_panel, *g_view_panel, *g_target_panel, *g_assist_panel, *g_sys_modal, *g_sys_panel;
extern bool g_params_open;
extern lv_obj_t *g_camera_panel, *g_camera_picker_panel, *g_cam_confirm_panel, *g_startup_panel, *g_sync_panel;
/* Phase 15R4A-4: objects the extracted preview point gate and layout read */
extern lv_obj_t *g_sync_entry_btn;
extern lv_obj_t *g_cal_panel, *g_cal_info_label;
extern bool g_touch_active, g_preview_touch, g_drag_active, g_pinch_active, g_pinch_to_single, g_lp_candidate, g_sleep_need_release, g_wake_swallow;
extern uint32_t g_last_activity_tick, g_lp_start_tick, g_press_start_tick;
extern lv_point_t g_press_start_point, g_last_touch, g_lp_point;
extern float g_pan_x, g_pan_y, g_zoom, g_pinch_base_zoom, g_pinch_base_dist;
extern uint32_t g_pinch_end_time;
extern lv_obj_t *g_sleep_overlay;
typedef int finder_tap_event_t;
extern int g_tap;
void finder_tap_reset(int *t);
finder_tap_event_t finder_tap_press(int *t, uint32_t now, int x, int y);
finder_tap_event_t finder_tap_release(int *t, uint32_t now, int x, int y, bool tap);
finder_tap_event_t finder_tap_tick(int *t, uint32_t now, bool rel);
void handle_tap_event(finder_tap_event_t ev);
void screen_wake(void); void screen_sleep(void); void calibration_pick_screen(int x, int y);
void apply_zoom(float z); void sync_ui_refresh(void);
static void toggle_immersive(void);
int camera_controls_ready(void);
void open_param(uint8_t kind);
void state_set_message(const char *text);
bool finder_sync_entry_rect_contains(int x, int y);
int bsp_touch_raw_count(void); bool bsp_touch_raw_point(int index, int *x, int *y);
void host_set_raw(int count, const int *xs, const int *ys);
void host_sensor(int valid, int x, int y);
void host_sensor_reset(void);
void usb_link_stop_set_status_for_host(const usb_link_stop_status_t *s);
static inline int64_t esp_timer_get_time(void) { return g_now_ms_host * 1000; }
#define FINDER_DRAG_THRESHOLD_PX 12
#define FINDER_TAP_MAX_MOVE_PX 20
#define FINDER_LONG_PRESS_MOVE_PX 30
#define FINDER_LOGD(tag, fmt, ...) ((void)0)
#ifndef ESP_LOGI
#define ESP_LOGI(tag, fmt, ...) ((void)0)
#endif
#define FINDER_TAG_UI "finder.ui"
#define SCREEN_W 720
#define SCREEN_H 720
#define STATUS_H 52
/* Phase 15R4A-4: the extracted SIM layout / preview point gate of main.c
 * uses the finder_config.h dock + zoom constants (values as in finder_config.h) */
#ifndef DOCK_Y
#define DOCK_Y 592
#endif
#ifndef FINDER_ZOOM_BTN_X
#define FINDER_ZOOM_BTN_X 654
#endif
#ifndef FINDER_ZOOM_BTN_SIZE
#define FINDER_ZOOM_BTN_SIZE 56
#endif
#ifndef FINDER_RETICLE_BTN_X
#define FINDER_RETICLE_BTN_X 16
#endif
#define FINDER_RETICLE_BTN_W 128
#define FINDER_RETICLE_BTN_H 44
const char *host_vis_name(int v);
void host_toggle_immersive(void);
void host_modal_show_for_host(lv_obj_t *m);
void host_tick(void);
void host_layer_top_keep(lv_obj_t *o);
void host_page_objects(lv_obj_t *screen);
void stop_scan_block_reset_for_host(void);
void lv_states_reset(void);
void scan_clock_advance(uint32_t ms);
"""


MAIN_ENV_C = r"""#include "main_env.h"
#include <string.h>
#include <stdio.h>
void host_guard_reset(void);
void host_ui_usb_reset(void);
host_app_state_t s_state;
SemaphoreHandle_t s_state_lock = NULL;
volatile uint32_t s_overlay_epoch = 0;
volatile uint32_t s_preview_force_gen = 1;
finder_stop_press_result_t r1_last_result = FINDER_STOP_PRESS_IGNORED;
bool g_screen_on = true, g_immersive = false, s_startup_ui_visible = false, g_modal_open = false, g_calibrating = false;
int64_t g_now_ms_host = 100000;
int target_lock_recheck_calls = 0, sync_on_stop_calls = 0, usb_stop_press_calls = 0, usb_stop_press_started = 0, usb_stop_available_calls = 0;
bool usb_stop_press_result = false;
int s_sync_on_stop_total = 0;   /* cumulative count of verbatim finder_sync_on_stop calls */
finder_sync_ctx_t g_sync_ctx;
lv_obj_t *g_stop_btn = NULL;
lv_obj_t *g_stop_sim_label = NULL, *g_stop_title_label = NULL, *g_stop_status_label = NULL;
finder_stop_touch_state_t g_stop_touch;
finder_stop_interact_t g_stop_in;
finder_stop_view_t g_stop_view;
volatile bool g_stop_view_valid = false;
finder_stop_touch_result_t g_stop_dr;
bool g_stop_ui_was_active = false;
#if FINDER_SIM_STOP_ENABLED
int g_stop_obs_last_state = -1;
bool g_stop_obs_was_active = false;
/* Phase 15R4A-5 SIM-only obs state (mirrors main.c declarations). */
uint32_t g_stop_obs_last_gen = 0;
bool g_stop_obs_last_available = false;
bool g_stop_obs_avail_valid = false;
uint8_t g_sync_obs_last_state = 0xFFu;
bsp_touch_diag_t g_host_bsp_diag;
void bsp_touch_diag_snapshot(bsp_touch_diag_t *out) { if (out) *out = g_host_bsp_diag; }
#endif
bool g_stop_button_has_inflight = false;
bool g_stop_layout_pending = false;
int s_stop_layout_done = -1;
bool g_stop_apply_pending = false;
bool g_stop_view_hold = false;
bool g_stop_modal_was_shown[10];
static int g_stop_layout_hidden_done = -1;
lv_obj_t *g_modal_panel = NULL, *g_param_modal = NULL, *g_overlay_modal = NULL, *g_modal = NULL;
lv_obj_t *g_status_bar = NULL, *g_dock = NULL, *g_preview = NULL, *g_reticle_layer = NULL;
lv_obj_t *g_alignment_modal = NULL, *g_view_modal = NULL, *g_target_modal = NULL, *g_assist_modal = NULL,
    *g_camera_modal = NULL, *g_camera_picker_modal = NULL, *g_cam_confirm_modal = NULL, *g_startup_modal = NULL, *g_sync_modal = NULL;
lv_obj_t *g_alignment_panel = NULL, *g_view_panel = NULL, *g_target_panel = NULL, *g_assist_panel = NULL, *g_sys_modal = NULL, *g_sys_panel = NULL;
bool g_params_open = false;
lv_obj_t *g_camera_panel = NULL, *g_camera_picker_panel = NULL, *g_cam_confirm_panel = NULL, *g_startup_panel = NULL, *g_sync_panel = NULL;
/* distinct colours so checks can tell the style apart (host palette only) */
static const theme_palette_t k_pal = {0x110000,0x110001,0x110002,0x110003,0x110004,0x110005,0x110006,0x110007,0x110008,0x110009,0x11000A};
void target_lock_force_recheck(void) { target_lock_recheck_calls++; }
void lock_clear_position_locked(target_lock_state_t *lk) { lk->active = 0; }
const theme_palette_t *pal(void) { return &k_pal; }
void usb_link_stop_set_status_for_host(const usb_link_stop_status_t *s);
/* Host-side simulated SIM STOP channel state (no USB, no thread). */
usb_link_stop_status_t g_host_usb_status;
int g_host_usb_available = 1;
int g_host_usb_press_rc = 1;
int g_host_usb_last_result = FINDER_STOP_PRESS_STARTED;
int g_host_usb_ignored_result = FINDER_STOP_PRESS_IGNORED;
static finder_stop_touch_state_t g_host_ctx_stub_state;
static finder_stop_ctx_t g_host_stop_ctx;
void host_usb_reset(void) {
    memset(&g_host_usb_status, 0, sizeof(g_host_usb_status));
    g_host_usb_status.state = FINDER_STOP_IDLE;
    g_host_usb_available = 1; g_host_usb_press_rc = 1; g_host_usb_last_result = FINDER_STOP_PRESS_STARTED;
    finder_stop_init(&g_host_stop_ctx);
    host_ui_usb_reset();
}
void usb_link_stop_set_status_for_host(const usb_link_stop_status_t *s) { g_host_usb_status = *s; }
/* Phase 15R4: the host harness links the real finder_obs.c; ui_render/commit
 * notes are compiled into the extracted main.c STOP refresh helpers. */

bool usb_link_stop_available(void) { usb_stop_available_calls++; return g_host_usb_available != 0; }
void usb_link_stop_status(usb_link_stop_status_t *out) { if (out) *out = g_host_usb_status; }
void host_ui_usb_reset(void);
bool usb_link_stop_press(void) {
    usb_stop_press_calls++;
    if (g_host_usb_press_rc) {
        usb_stop_press_started++;
        /* usable channel: the real handler sets STARTED for a registered
         * request or ALREADY_ACTIVE for a merged duplicate (usb_link.c) */
        g_host_usb_last_result = FINDER_STOP_PRESS_STARTED;
        if (g_host_usb_last_result == FINDER_STOP_PRESS_STARTED) {
            /* model the registered request as in flight (REQUESTED) */
            g_host_usb_status.active = true;
            g_host_usb_status.state = FINDER_STOP_REQUESTED;
            g_host_usb_status.generation++;
        }
    }
    return g_host_usb_press_rc != 0;
}
finder_stop_press_result_t usb_link_stop_last_result(void) { return g_host_usb_last_result; }
void usb_link_stop_ui_observed(uint32_t generation) { (void)generation; }
/* The real firmware finder_sync_ui.c state machine is linked in.  These
 * wrappers drive it through its public API with synthetic ids only. */
static uint32_t s_host_sync_gen = 0;
void finder_sync_host_init(void) {
    finder_sync_init(&g_sync_ctx);
    s_host_sync_gen = 0;
}
void host_sync_reset(void) { host_sync_refresh_calls = 0; sync_on_stop_calls = 0; finder_sync_host_init(); }
void host_sync_boot_reset(void) { host_sync_reset(); host_sync_modal_present(); }
const char *host_sync_state(void) { return finder_sync_state_name(g_sync_ctx.state); }
int host_sync_confirm_armed(void) { return g_sync_ctx.confirm_armed ? 1 : 0; }
int host_sync_active(void) { return finder_sync_any_modal_visible(&g_sync_ctx) ? 1 : 0; }
static int64_t host_sync_now_ms(void) { return g_now_ms_host; }
/* panel -> solving -> preparing -> confirming with synthetic ids. */
void host_sync_open_confirm(void) {
    finder_sync_init(&g_sync_ctx);
    int64_t t = host_sync_now_ms();
    finder_sync_open_panel(&g_sync_ctx, true, "MOUNT-SIM", "PROFILE-SIM", t);
    uint32_t gen = 0;
    if (finder_sync_begin_solve(&g_sync_ctx, "0102030405060708090a0b0c0d0e0f10", t, &gen)) {
        char sol[FINDER_SYNC_SOLUTION_BUF];
        for (int i = 0; i < 32; i++) sol[i] = 'a' + (i % 6);
        sol[32] = 0;
        /* the flow's solve job id must equal the solution id (fresh solve) */
        finder_sync_note_job(&g_sync_ctx, gen, sol);
        uint32_t pgen = 0;
        if (finder_sync_solve_finished(&g_sync_ctx, gen, true, true, sol, t + 10, &pgen)) {
            (void)finder_sync_on_prepare_result(&g_sync_ctx, pgen, true,
                "1112131415161718191a1b1c1d1e1f20", sol, 1.0, 2.0, "PROFILE-SIM", "MOUNT-SIM",
                "epoch-sim", 0.5, 60000.0, 0.0, false, 0.0, false, "ok", "", t + 20);
        }
    }
    s_host_sync_gen = g_sync_ctx.generation;
}
/* Mirrors main.c sync_confirm_pressed_cb (with the SIM STOP guard): the
 * LVGL confirm press is ignored while STOP owns the gesture state. */
int host_sync_lvgl_press(int x, int y) {
    if (g_stop_dr.consume_gesture) return 0;
    int arming = 0;
    bool armed_before = g_sync_ctx.confirm_armed;
    (void)finder_sync_confirm_press(&g_sync_ctx, s_host_sync_gen, x, y,
                                    host_sync_now_ms());
    if (g_sync_ctx.confirm_armed && !armed_before) arming = 1;
    return arming ? 1 : 0;
}
/* Mirrors main.c sync_confirm_released_cb: STOP first cancels the
 * unsubmitted confirmation; otherwise the normal release rule submits. */
int host_sync_lvgl_release(int x, int y, int contacts) {
    if (g_stop_dr.consume_gesture) {
        sync_on_stop_calls++;
        finder_sync_on_stop(&g_sync_ctx, host_sync_now_ms());
        return 0;
    }
    int submitted = 0;
    if (finder_sync_confirm_release(&g_sync_ctx, s_host_sync_gen, x, y,
                                    contacts, host_sync_now_ms())) {
        submitted = 1;
    }
    return submitted;
}
void stop_scan_block_reset_for_host(void);
void host_r1_live_clear(void);
void host_r1_live(int slot, int down, int x, int y);
void host_build_stop_controls(void);
void host_layer_top_keep(lv_obj_t *o);
void host_page_objects(lv_obj_t *screen);
extern int host_screen_sleep_calls, host_wake_calls, host_zoom_calls, host_cal_pick_calls;
static void host_reset_impl(void) {
    ui_lv_reset(400);
    g_stop_btn = NULL; g_stop_sim_label = NULL; g_stop_title_label = NULL; g_stop_status_label = NULL;
    finder_stop_touch_reset(&g_stop_touch);
    memset(&g_stop_in, 0, sizeof(g_stop_in));
    memset(&g_stop_view, 0, sizeof(g_stop_view));
    g_stop_view_valid = false;
    memset(&g_stop_dr, 0, sizeof(g_stop_dr));
    g_stop_ui_was_active = false; g_stop_button_has_inflight = false;
    s_stop_touch_gen = 0; g_stop_layout_pending = false; s_stop_layout_done = -1;
    g_stop_apply_pending = false; g_stop_view_hold = false;
    memset(g_stop_modal_was_shown, 0, sizeof(g_stop_modal_was_shown));
    g_stop_layout_hidden_done = -1;
    g_params_open = false;
    lv_states_reset();
    g_status_bar = g_dock = g_preview = g_reticle_layer = g_zoom_in_btn = g_zoom_out_btn = g_reticle_btn = NULL;
    g_modal = g_modal_panel = g_overlay_modal = g_param_modal = g_sys_modal = g_sys_panel = NULL;
    g_startup_modal = g_startup_panel = g_camera_modal = g_camera_panel = g_cam_confirm_modal = g_cam_confirm_panel = NULL;
    lv_obj_t *screen = lv_layer_screen();
    host_page_objects(screen);
    stop_scan_block_reset_for_host();
    g_screen_on = true; g_immersive = false; s_startup_ui_visible = false;
    g_wake_swallow = false; g_modal_open = false; g_calibrating = false;
    g_sleep_need_release = false;
    host_r1_live_clear();
    { int z[5] = {0}; host_set_raw(0, z, z); }
    host_sensor_reset();
    host_screen_sleep_calls = host_wake_calls = host_zoom_calls = host_cal_pick_calls = 0;
    host_guard_reset();
    memset(&s_state, 0, sizeof(s_state));
    s_state.lock.active = 1; s_state.lock.seq = 3;
    s_state.overlay_valid = true; s_state.target_n = 2;
    snprintf(s_state.solution_id, sizeof(s_state.solution_id), "sol-before-stop");
    s_state.validity_requires_resolve = false;
    s_state.validity_seen = true; s_state.solution_state = SOLVE_VAL_FRESH;
    s_preview_force_gen = 1; s_overlay_epoch = 0;
    target_lock_recheck_calls = 0; sync_on_stop_calls = 0;
    usb_stop_press_calls = 0; usb_stop_press_started = 0; usb_stop_press_result = false;
    usb_stop_available_calls = 0;
    host_usb_reset();
    /* Real firmware has no reset entry: each scenario = a fresh boot, so the
     * Sync state machine starts from idle (host_reset only rebuilds before
     * boot).  Kept in host_reset_impl via the shared wrapper. */
    host_sync_boot_reset();
    ui_lv_set_tick(1000);
    ui_lv_set_next_parent(lv_layer_top());
    host_build_stop_controls();
    host_layer_top_keep(g_stop_btn);
    host_layer_top_keep(g_stop_sim_label);
    host_layer_top_keep(g_stop_title_label);
    host_layer_top_keep(g_stop_status_label);
}
/* Real-modal semantics (main.c modal_any_open): any primary modal page
 * visible (HIDDEN flags).  g_param_modal is NOT in the list: the EXP/GAIN
 * parameter page is a layer over the live page, so the live page's STOP /
 * zoom stay visible under it, while stop_occluded_by_cancelling_modal marks
 * STOP unavailable (isolated Close owns the rectangle). */
bool modal_any_open(void) {
    lv_obj_t *m[10] = {g_modal, g_overlay_modal, g_alignment_modal, g_view_modal, g_target_modal,
                       g_assist_modal, g_camera_modal, g_startup_modal, g_cam_confirm_modal, g_sync_modal};
    for (int i = 0; i < 10; i++) {
        if (m[i] != NULL && !lv_obj_has_flag(m[i], LV_OBJ_FLAG_HIDDEN)) return true;
    }
    return g_params_open;
}
/* Mirror of main.c modal_any_open(): primary modal pages, not the
 * EXP/GAIN parameter layer (it never clears g_modal_open). */
int host_modal_any_open(void) {
    lv_obj_t *m[9] = {g_modal, g_overlay_modal, g_alignment_modal, g_view_modal, g_target_modal,
                      g_camera_modal, g_cam_confirm_modal, g_startup_modal, g_sync_modal};
    for (int i = 0; i < 9; i++) {
        if (m[i] != NULL && !lv_obj_has_flag(m[i], LV_OBJ_FLAG_HIDDEN)) return 1;
    }
    return 0;
}
/* Host reset of the Sync state (fresh boot model): idle, modal hidden. */
void host_sync_modal_present(void) {
    if (g_sync_modal != NULL) {
        if (finder_sync_any_modal_visible(&g_sync_ctx)) {
            lv_obj_remove_flag(g_sync_modal, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_sync_modal);
        } else {
            lv_obj_add_flag(g_sync_modal, LV_OBJ_FLAG_HIDDEN);
        }
        g_modal_open = modal_any_open();
    }
}

TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait) { (void)s;(void)wait; return pdTRUE; }
BaseType_t xSemaphoreGive(SemaphoreHandle_t s) { (void)s; return pdTRUE; }
"""

OPEN_PARAM_H = r"""static bool camera_controls_ready(void) { return true; }
static void open_param(uint8_t kind) {
    g_params_open = true;
    if (g_param_modal != NULL) {
        lv_obj_remove_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
        g_param_modal->x = (kind == 1) ? 1 : 2;
    }
}
"""

SHARED_C = r"""#include "main_env.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
void host_modal_shown_cb(lv_obj_t *m);
void host_page_generation_bump(void);
void stop_page_generation_bump(void);
int g_raw_count = 0;
int g_raw_x[5], g_raw_y[5];
void host_set_raw(int count, const int *xs, const int *ys) {
    g_raw_count = count;
    for (int i = 0; i < count && i < 5; i++) { g_raw_x[i] = xs[i]; g_raw_y[i] = ys[i]; }
}
lv_obj_t *g_status_left = NULL, *g_status_right = NULL, *g_exp_btn = NULL, *g_gain_btn = NULL;
lv_obj_t *g_exp_btn_label = NULL, *g_gain_btn_label = NULL;
lv_obj_t *g_solve_btn = NULL, *g_overlay_btn = NULL, *g_settings_btn = NULL, *g_modal_close_btn = NULL, *g_sys_back_btn = NULL, *g_cam_close_btn = NULL;
lv_obj_t *g_overlay_panel = NULL, *g_overlay_back_btn = NULL, *g_param_panel = NULL, *g_param_close_btn = NULL;
bool s_camera_overlay_visible = false;
/* The real toggle_immersive is static in the UI TU: it calls the exported
 * host wrapper (same body as main.c SIM branch). */
void host_modal_show_for_host(lv_obj_t *m) { host_modal_shown_cb(m); }
int g_lock_chip_rect_visible = 0, g_lock_chip_rect_x, g_lock_chip_rect_y, g_lock_chip_rect_w, g_lock_chip_rect_h;
lv_obj_t *g_reticle_btn = NULL;
lv_obj_t *g_zoom_in_btn = NULL, *g_zoom_out_btn = NULL;
/* Phase 15R4A-4: calibration panel objects read by the extracted SIM layout
 * and the Sync entry button read by the preview point gate (hidden by
 * default: the host exercises the base page rows) */
lv_obj_t *g_cal_panel = NULL, *g_cal_info_label = NULL;
lv_obj_t *g_sync_entry_btn = NULL;
bool g_touch_active, g_preview_touch, g_drag_active, g_pinch_active, g_pinch_to_single, g_lp_candidate, g_sleep_need_release, g_wake_swallow;
uint32_t g_last_activity_tick, g_lp_start_tick, g_press_start_tick;
lv_point_t g_press_start_point, g_last_touch, g_lp_point;
float g_pan_x, g_pan_y, g_zoom = 1.0f, g_pinch_base_zoom = 1.0f, g_pinch_base_dist = 1.0f;
uint32_t g_pinch_end_time;
lv_obj_t *g_sleep_overlay = NULL;
int g_tap;
int host_screen_sleep_calls = 0, host_wake_calls = 0, host_zoom_calls = 0, host_cal_pick_calls = 0;
int host_modal_toggle = 0;
void finder_tap_reset(int *t) { (void)t; }
finder_tap_event_t finder_tap_press(int *t, uint32_t now, int x, int y) { (void)t;(void)now;(void)x;(void)y; return 0; }
finder_tap_event_t finder_tap_release(int *t, uint32_t now, int x, int y, bool tap) { (void)t;(void)now;(void)x;(void)y;(void)tap; return 0; }
finder_tap_event_t finder_tap_tick(int *t, uint32_t now, bool rel) { (void)t;(void)now;(void)rel; return 0; }
void handle_tap_event(finder_tap_event_t ev) { (void)ev; }
void screen_wake(void) { host_wake_calls++; g_screen_on = true; g_wake_swallow = true; host_page_generation_bump(); g_stop_view_valid = false; g_stop_in.screen_on = true; g_stop_in.wake_settled = false; g_stop_in.control_ready = false; finder_stop_touch_reset(&g_stop_touch); }
void screen_sleep(void) { host_screen_sleep_calls++; g_screen_on = false; g_sleep_need_release = (bsp_touch_raw_count() > 0); g_wake_swallow = false; host_page_generation_bump(); g_stop_in.screen_on = false; g_stop_in.wake_settled = false; g_stop_in.control_ready = false; g_stop_view_valid = false; finder_stop_touch_reset(&g_stop_touch); if (g_stop_btn) lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN); }
void calibration_pick_screen(int x, int y) { (void)x;(void)y; host_cal_pick_calls++; }
void apply_zoom(float z) { host_zoom_calls++; g_zoom = z; }
void host_sensor_reset(void);
/* Raw snapshot shared by every reader (touch-machine gate, key-scan task):
 * the driver models the LVGL adapter's sample of the raw sensor by setting
 * this snapshot before ticking the scan or the UI.  No BSP code runs. */
int bsp_touch_raw_count(void) { return g_raw_count; }
bool bsp_touch_raw_point(int index, int *x, int *y) {
    if (index < 0 || index >= g_raw_count) return false;
    *x = g_raw_x[index]; *y = g_raw_y[index]; return true;
}
/* Sensor model: contact j at (x, y); a single "touched" contact that the 15 ms
 * sampler may see between ticks is contact 0 (plus contacts 1.. for multi). */
int g_sensor_valid = 0, g_sensor_x = 0, g_sensor_y = 0;
int g_scan_contacts = 0, g_scan_contact_down[FINDER_STOP_TOUCH_MAX];
int g_scan_contact_x[FINDER_STOP_TOUCH_MAX], g_scan_contact_y[FINDER_STOP_TOUCH_MAX];
void host_sensor(int valid, int x, int y) {
    int j = -1;
    for (int i = 0; i < g_scan_contacts; i++) if (g_scan_contact_y[i] == 0) { j = i; break; }
    if (valid) {
        if (j < 0 && g_scan_contacts < FINDER_STOP_TOUCH_MAX) j = g_scan_contacts++;
        if (j >= 0) { g_scan_contact_down[j] = 1; g_scan_contact_x[j] = x; g_scan_contact_y[j] = y; }
    } else if (j >= 0) {
        for (int i = j; i < g_scan_contacts - 1; i++) {
            g_scan_contact_down[i] = g_scan_contact_down[i + 1];
            g_scan_contact_x[i] = g_scan_contact_x[i + 1];
            g_scan_contact_y[i] = g_scan_contact_y[i + 1];
        }
        g_scan_contacts--;
    }
    g_sensor_valid = valid; g_sensor_x = x; g_sensor_y = y;
}
void host_sensor_reset(void) {
    g_scan_contacts = 0;
    for (int i = 0; i < 5; i++) { g_scan_contact_down[i] = 0; g_scan_contact_x[i] = 0; g_scan_contact_y[i] = 0; }
    host_sensor(0, 0, 0);
}
void host_page_objects(lv_obj_t *screen) {
    g_status_bar = lv_obj_create(screen); lv_obj_set_pos(g_status_bar, 0, 0); lv_obj_set_size(g_status_bar, SCREEN_W, STATUS_H);
    g_status_left = lv_label_create(g_status_bar); lv_obj_set_pos(g_status_left, 8, 18);
    lv_label_set_text(g_status_left, "Camera: ready");
    g_exp_btn = lv_button_create(g_status_bar); lv_obj_set_pos(g_exp_btn, FINDER_EXP_BTN_X, FINDER_STATUS_BTN_Y); lv_obj_set_size(g_exp_btn, FINDER_EXP_BTN_W, FINDER_STATUS_BTN_H);
    g_exp_btn_label = lv_label_create(g_exp_btn); lv_label_set_text(g_exp_btn_label, "EXP 50 ms");
    g_gain_btn = lv_button_create(g_status_bar); lv_obj_set_pos(g_gain_btn, FINDER_GAIN_BTN_X, FINDER_STATUS_BTN_Y); lv_obj_set_size(g_gain_btn, FINDER_GAIN_BTN_W, FINDER_STATUS_BTN_H);
    g_gain_btn_label = lv_label_create(g_gain_btn); lv_label_set_text(g_gain_btn_label, "GAIN 100");
    g_status_right = lv_label_create(g_status_bar); lv_obj_set_pos(g_status_right, FINDER_SOLVE_TEXT_X, 17); lv_label_set_text(g_status_right, "Solve 12s");
    g_preview = lv_obj_create(screen); lv_obj_set_pos(g_preview, 0, STATUS_H); lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H);
    lv_obj_remove_flag(g_preview, LV_OBJ_FLAG_CLICKABLE);
    g_reticle_layer = lv_obj_create(g_preview); lv_obj_set_pos(g_reticle_layer, 0, 0); lv_obj_set_size(g_reticle_layer, SCREEN_W, PREVIEW_H);
    lv_obj_remove_flag(g_reticle_layer, LV_OBJ_FLAG_CLICKABLE);
    g_reticle_btn = lv_button_create(g_preview); lv_obj_set_pos(g_reticle_btn, FINDER_RETICLE_BTN_X, FINDER_RETICLE_BTN_Y); lv_obj_set_size(g_reticle_btn, FINDER_RETICLE_BTN_W, FINDER_RETICLE_BTN_H);
    g_zoom_in_btn = lv_button_create(g_preview); lv_obj_set_pos(g_zoom_in_btn, FINDER_ZOOM_BTN_X, FINDER_ZOOM_BTN_IN_Y); lv_obj_set_size(g_zoom_in_btn, FINDER_ZOOM_BTN_SIZE, FINDER_ZOOM_BTN_SIZE);
    g_zoom_out_btn = lv_button_create(g_preview); lv_obj_set_pos(g_zoom_out_btn, FINDER_ZOOM_BTN_X, FINDER_ZOOM_BTN_OUT_Y); lv_obj_set_size(g_zoom_out_btn, FINDER_ZOOM_BTN_SIZE, FINDER_ZOOM_BTN_SIZE);
    g_dock = lv_obj_create(screen); lv_obj_set_pos(g_dock, 0, DOCK_Y); lv_obj_set_size(g_dock, SCREEN_W, SCREEN_H - DOCK_Y);
    lv_obj_remove_flag(g_dock, LV_OBJ_FLAG_CLICKABLE);
    g_solve_btn = lv_button_create(g_dock); lv_obj_set_pos(g_solve_btn, 8, FINDER_MAIN_BTN_Y); lv_obj_set_size(g_solve_btn, 229, FINDER_MAIN_BTN_H);
    g_overlay_btn = lv_button_create(g_dock); lv_obj_set_pos(g_overlay_btn, 245, FINDER_MAIN_BTN_Y); lv_obj_set_size(g_overlay_btn, 229, FINDER_MAIN_BTN_H);
    g_settings_btn = lv_button_create(g_dock); lv_obj_set_pos(g_settings_btn, 482, FINDER_MAIN_BTN_Y); lv_obj_set_size(g_settings_btn, 230, FINDER_MAIN_BTN_H);
    g_modal = lv_obj_create(screen); lv_obj_set_pos(g_modal, 0, 0); lv_obj_set_size(g_modal, SCREEN_W, SCREEN_H); lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
    g_modal_panel = lv_obj_create(g_modal); lv_obj_set_pos(g_modal_panel, 16, 12); lv_obj_set_size(g_modal_panel, 688, 696);
    g_modal_close_btn = lv_button_create(g_modal_panel); lv_obj_set_pos(g_modal_close_btn, 350, 8); lv_obj_set_size(g_modal_close_btn, 116, 44);
    g_overlay_modal = lv_obj_create(screen); lv_obj_set_pos(g_overlay_modal, 0, 0); lv_obj_set_size(g_overlay_modal, SCREEN_W, SCREEN_H); lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
    g_overlay_panel = lv_obj_create(g_overlay_modal); lv_obj_set_pos(g_overlay_panel, 16, 120); lv_obj_set_size(g_overlay_panel, 688, 420);
    g_overlay_back_btn = lv_button_create(g_overlay_panel); lv_obj_set_pos(g_overlay_back_btn, 552, 76); lv_obj_set_size(g_overlay_back_btn, 116, 44);
    g_param_modal = lv_obj_create(screen); lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN); lv_obj_set_pos(g_param_modal, 0, 0); lv_obj_set_size(g_param_modal, SCREEN_W, SCREEN_H);
    g_param_panel = lv_obj_create(g_param_modal); lv_obj_set_pos(g_param_panel, 20, 140); lv_obj_set_size(g_param_panel, 680, 400);
    g_param_close_btn = lv_button_create(g_param_panel); lv_obj_set_pos(g_param_close_btn, 540, 122); lv_obj_set_size(g_param_close_btn, 120, 46);
    g_sys_modal = lv_obj_create(screen); lv_obj_add_flag(g_sys_modal, LV_OBJ_FLAG_HIDDEN); lv_obj_set_pos(g_sys_modal, 0, 0); lv_obj_set_size(g_sys_modal, SCREEN_W, SCREEN_H);
    g_sys_panel = lv_obj_create(g_sys_modal); lv_obj_set_pos(g_sys_panel, 16, 12); lv_obj_set_size(g_sys_panel, 688, 696);
    g_sys_back_btn = lv_button_create(g_sys_panel); lv_obj_set_pos(g_sys_back_btn, 350, 8); lv_obj_set_size(g_sys_back_btn, 116, 44);
    g_startup_modal = lv_obj_create(screen); lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN); lv_obj_set_pos(g_startup_modal, 0, 0); lv_obj_set_size(g_startup_modal, SCREEN_W, SCREEN_H);
    g_startup_panel = lv_obj_create(g_startup_modal); lv_obj_set_pos(g_startup_panel, 16, 122); lv_obj_set_size(g_startup_panel, 688, 520);
    g_camera_modal = lv_obj_create(screen); lv_obj_add_flag(g_camera_modal, LV_OBJ_FLAG_HIDDEN); lv_obj_set_pos(g_camera_modal, 0, 0); lv_obj_set_size(g_camera_modal, SCREEN_W, SCREEN_H);
    g_camera_panel = lv_obj_create(g_camera_modal); lv_obj_set_pos(g_camera_panel, 16, 44); lv_obj_set_size(g_camera_panel, 688, 696);
    g_cam_close_btn = lv_button_create(g_camera_panel); lv_obj_set_pos(g_cam_close_btn, 552, 10); lv_obj_set_size(g_cam_close_btn, 116, 44);
    g_cam_confirm_modal = lv_obj_create(screen); lv_obj_add_flag(g_cam_confirm_modal, LV_OBJ_FLAG_HIDDEN); lv_obj_set_pos(g_cam_confirm_modal, 0, 0); lv_obj_set_size(g_cam_confirm_modal, SCREEN_W, SCREEN_H);
    g_cam_confirm_panel = lv_obj_create(g_cam_confirm_modal); lv_obj_set_pos(g_cam_confirm_panel, 16, 150); lv_obj_set_size(g_cam_confirm_panel, 688, 420);
}
int g_view_h = 540;
static lv_obj_t *g_layer_top_children[8];
static int g_layer_top_count = 0;
void lv_states_reset(void) {
    /* 15R4B-7: the recorded layer-top objects live in the LVGL stub pool,
     * which host_reset_impl() frees and renews (ui_lv_reset(400)) BEFORE this
     * runs.  Touching them after the free is a heap use-after-free: it passes
     * by luck on macOS/arm64 and Windows but crashes with SIGSEGV under
     * glibc on Linux.  The list is only forget-holding; drop it. */
    g_layer_top_count = 0;
}
void host_layer_top_keep(lv_obj_t *o) {
    if (o && g_layer_top_count < 8) g_layer_top_children[g_layer_top_count++] = o;
}
"""

MAIN_UI_HOST_C = r"""#define UI_NO_LV_REDIRECT 1
/* The touch chain uses the raw gate functions; in this TU the raw count is
 * the shared raw snapshot (same source as on the device: bsp_touch_raw_*).
 * The BSP read helpers are declared by main_env.h and defined in SHARED_C. */
int host_sync_refresh_calls = 0;
int host_sync_calls(void) { return host_sync_refresh_calls; }
void host_sync_reset(void);
void host_sync_modal_present(void);
void sync_ui_refresh(void) {
    /* Mirror of main.c sync_ui_refresh: the Sync modal object follows the
     * real finder_sync_ui state machine. */
    host_sync_refresh_calls++;
    host_sync_modal_present();
}
/* ====== UI TU (Phase 15R1: separate translation unit) ====== */
/* Host-only harness: verbatim STOP functions + touch-STOP/refresh section of
 * firmware/main/main.c inside an LVGL behaviour stub. Not firmware; no
 * device, serial or display is touched.  It does not link any USB symbol:
 * usb_link_stop_press/available/status come from the faux-channel TU. */
#include "main_env.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "main_env.c"
#include "preview_point_allowed.inc"
#include "status_point_on_control.inc"
/* key-scan task + page-generation helpers: scan_host.c TU (it owns the
 * static scan state; the UI TU only calls them through these prototypes) */
void stop_scan_block_reset_for_host(void);
void scan_tick_host(void);
static void stop_page_generation_bump(void);
static void stop_scan_reset_edges(void);
static bool stop_scan_take_stop_tap(uint32_t page_gen);
static uint32_t stop_scan_take_status_mask(uint32_t page_gen);
static void stop_ui_refresh(void);
static void stop_layout_apply_now(void);
static void stop_ui_modal_top_apply(void);
static void stop_modal_track(void);
static void stop_modal_panels_shift(void);
static void stop_modal_crop_top(lv_obj_t *modal);
static void stop_modal_shown(lv_obj_t *modal);
static void stop_modal_panel_shift(lv_obj_t *modal, lv_obj_t **slot, int y);
static void stop_modal_panels_shift(void);
static bool g_crop_applied = false;
static bool g_stop_panels_shifted = false;
#include "stop_modal_list.inc"
#include "stop_modal_crop_top.inc"
#include "stop_modal_shown.inc"
#include "stop_modal_panel_shift.inc"
#include "stop_modal_panels_shift.inc"
#include "stop_ui_modal_top_apply.inc"
static bool stop_occluded_by_cancelling_modal(void) {
    return g_params_open && g_param_modal != NULL && !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
}
#include "build_stop_controls.inc"
void host_build_stop_controls(void) { build_stop_controls(); }
#include "stop_invalidate_local_projection.inc"
#include "stop_layout_want_state.inc"
#include "stop_interaction_blockers.inc"
uint32_t host_blockers_get(void) {
    return stop_interaction_blockers(g_screen_on, g_wake_swallow,
                                     (g_params_open && g_param_modal != NULL &&
                                      !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN)));
}
#define stop_button_trigger r1_stop_button_trigger_real
#include "stop_button_trigger.inc"
#undef stop_button_trigger
/* One wrapper around the verbatim stop_button_trigger so the shared result
 * of the single trigger entry is observable (host driver only). */
extern finder_stop_press_result_t r1_last_result;
static finder_stop_press_result_t stop_button_trigger(int count) {
    finder_stop_press_result_t r = r1_stop_button_trigger_real(count);
    r1_last_result = r;
    return r;
}
#include "stop_touch_deliver.inc"
#include "stop_layout_hide_page.inc"
#include "stop_layout_apply_now.inc"
#include "stop_immersive_toggle_apply.inc"
#include "stop_ui_refresh.inc"
#include "stop_ui_gen_revoke.inc"
static bool stop_modal_page_changing(void);
static void stop_ui_gen_revoke(void);
#if FINDER_SIM_STOP_ENABLED
static void stop_scan_consume(void);
#endif
static void stop_layout_hide_page(int state);
static void stop_touch_deliver(int count, const int *xs, const int *ys, bool wake_swallow_now);
static bool preview_point_allowed(int x, int y);
static bool status_point_on_control(int x, int y);
static bool host_was_count_zero(void) { return true; }
static void host_update_ui_touch(void)
{
    /* the firmware update_ui declares snap/state before the touch block;
     * the harness expands only the touch part.  last_count is the real
     * update_ui static (was_count in the chain): persists across ticks. */
    app_state_t snap; (void)snap;
    static int last_count = 0;
    int stop_triggered_flag = 0; (void)stop_triggered_flag;
#include "touch_chain.inc"
#if FINDER_SIM_STOP_ENABLED
    /* main.c stop_scan_note_press re-writes the shared STOP rectangle from
     * FINDER_STOP_BTN_* before every hit-test judgement (it runs in the
     * key-scan task; a host tick that does not call scan_tick_host would
     * otherwise leave the rectangle zeroed after a reset).  Kept in sync. */
    g_stop_in.x = FINDER_STOP_BTN_X;
    g_stop_in.y = FINDER_STOP_BTN_Y;
    g_stop_in.w = FINDER_STOP_BTN_W;
    g_stop_in.h = FINDER_STOP_BTN_H;
    g_stop_view_hold = false;
    stop_ui_refresh();
    sync_ui_refresh();
    if (g_stop_view_valid && g_stop_view.drawn && g_stop_btn != NULL) {
        lv_obj_move_foreground(g_stop_btn);
    }
    /* Quick-tap fallback for the status-bar EXP/GAIN buttons: a fresh press
     * seen by the key-scan task that LVGL's 15 ms sampling missed opens the
     * same page the LVGL click would have opened. */
    stop_triggered_flag = stop_triggered ? 1 : 0;
    if (!stop_triggered_flag && g_screen_on && !g_wake_swallow && !g_modal_open &&
        !g_calibrating && g_stop_view_valid && g_stop_view.hit_enabled) {
        uint32_t quick_status = stop_scan_take_status_mask(stop_page_gen);
        if (quick_status != 0) {
            /* Same rules as the EXP/GAIN LVGL click handlers (overlay/param
             * page or calibration never opens a parameter page). */
            bool overlay_open = g_overlay_modal != NULL &&
                !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
            bool cam_ok = camera_controls_ready();
            if (!overlay_open && !g_calibrating) {
                if (!cam_ok) {
                    state_set_message("Select a camera first");
                } else if (quick_status & 1u) {
                    open_param(1);
                } else if (quick_status & 2u) {
                    open_param(2);
                }
            }
        }
    }
#endif
}

#include "stop_ui_layout_request.inc"
#include "stop_modal_page_changing.inc"
#include "stop_modal_track.inc"
/* ---- Phase 15R1 page-generation helpers (verbatim from main.c) ---- */
volatile uint32_t s_stop_touch_gen = 0;   /* shared with scan TU (extern in main_env.h) */
#define STOP_SCAN_STATUS_FRESH_MS 600
void scan_state_flush(void);   /* scan TU: mirror remembered edges into UI copy */
void scan_state_push(void);    /* UI copy (consumed flags) -> scan copy */
/* Scan-task state lives in the scan TU (prefixed scanx_ via scan_ns.h in
 * both TUs); these verbatim helpers clear the remembered press edges. */
#include "scan_ns.h"
#include "ui_generation.inc"
int open_param_kind_for_host = 0;
int host_open_param_calls = 0;
void open_param(uint8_t kind) {
    open_param_kind_for_host = kind; host_open_param_calls++;
    g_params_open = true;
#if FINDER_SIM_STOP_ENABLED
    /* main.c open_param: a parameter page is a modal page for the gesture
     * machine (g_modal_open = true; g_modal_pause = true) and the live page's
     * STOP is occluded (local "Stop unavailable" feedback only).  It is not
     * part of modal_any_open(), so after param_close_cb (g_params_open =
     * false) g_modal_open is false again. */
    if (g_param_modal != NULL) {
        lv_obj_remove_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(g_param_modal);
    }
    g_modal_open = true;
#endif
}
void state_set_message(const char *m) { (void)m; }
int camera_controls_ready(void) { return 1; }
void host_modal_shown_cb(lv_obj_t *m) { stop_modal_shown(m); }
/* Fresh faux channel at reset: the UI's in-flight flag belongs to the
 * channel state (stop_ui_refresh clears it when the channel is idle). */
void host_ui_usb_reset(void) { g_stop_button_has_inflight = false; }
void scan_state_push(void);
void host_page_generation_bump(void) { stop_page_generation_bump(); scan_state_flush(); scan_state_push(); }
void host_toggle_immersive(void) {
    if (g_calibrating) return;
    g_immersive = !g_immersive;
    g_lp_candidate = false;
    g_stop_apply_pending = true;
    stop_ui_layout_request();
}
int host_stopcalls_total(void) { return usb_stop_press_calls; }
/* shared globals live in SHARED_C (compiled once) */
void host_reset(void) {
    host_reset_impl();
    g_screen_on = true; g_immersive = false; s_startup_ui_visible = false;
    g_wake_swallow = false; g_modal_open = false; g_calibrating = false;
    int rx0[1] = {0}, ry0[1] = {0};
    host_set_raw(0, rx0, ry0);
    /* boot: one zero-contact tick evaluates the first page like the
     * firmware update_ui timer does right after build_ui */
    ui_lv_set_tick(1016); g_now_ms_host++;
    g_stop_view_hold = true;
    host_update_ui_touch();
}
void host_tick(void) {
    ui_lv_set_tick(lv_tick_get() + 16); g_now_ms_host++;
    g_stop_view_hold = true;
    host_update_ui_touch();
}
/* ---- Phase 15R1 driver helpers (no USB, no BSP, no threads) ---- */
void host_bsp_counters_reset(void) { usb_stop_press_calls = 0; usb_stop_press_started = 0; }
/* Mirror of the firmware update_ui tick: run the real touch chain and then
 * the STOP/Sync refresh; returns how many STOP presses the tick started. */
int host_last_trigger_result = -1;   /* check of the last trigger entry */
static int host_guard_tripped = 0;   /* host-only: shared-judgement consistency guard tripped */
void host_guard_reset(void);
int host_guard_tripped_get(void) { return host_guard_tripped; }
void host_guard_reset(void) { host_guard_tripped = 0; }

int host_tick_trig(void) {
    ui_lv_set_tick(lv_tick_get() + 16); g_now_ms_host++;
    int before = usb_stop_press_calls;
    int base_calls = sync_on_stop_calls;
    int base_total = s_sync_on_stop_total;
    g_stop_view_hold = true;
    g_stop_dr.trigger = false;
    r1_last_result = FINDER_STOP_PRESS_IGNORED;
    /* The real firmware creates s_state_lock at boot; the host faux channel
     * has no lock object, so stand in a non-null token for the tick only. */
    bool had_lock = s_state_lock != NULL;
    if (!had_lock) s_state_lock = (SemaphoreHandle_t)(uintptr_t)1;
    scan_state_push();   /* one shared state before the tick, as in main.c */
    host_update_ui_touch();
    if (!had_lock) s_state_lock = NULL;
    scan_state_flush();  /* see what the tick consumed (quick-tap memory) */
    sync_on_stop_calls = base_calls + (s_sync_on_stop_total - base_total);
    host_last_trigger_result = (int)r1_last_result;
    return usb_stop_press_calls - before;
}
int host_last_trigger(void) { return host_last_trigger_result; }
int host_stop_press_calls(void) { return usb_stop_press_calls; }
/* Multi-contact raw model: slot i is an independent finger. */
static int r1_live[FINDER_STOP_TOUCH_MAX];
static int r1_live_xy[FINDER_STOP_TOUCH_MAX * 2];
void r1_sensor_sync(void) {
    int xs[FINDER_STOP_TOUCH_MAX] = {0}, ys[FINDER_STOP_TOUCH_MAX] = {0};
    int n = 0;
    for (int i = 0; i < FINDER_STOP_TOUCH_MAX; i++) {
        if (!r1_live[i]) continue;
        xs[n] = r1_live_xy[i * 2]; ys[n] = r1_live_xy[i * 2 + 1]; n++;
    }
    host_set_raw(n, xs, ys);
}
void host_r1_live(int slot, int down, int x, int y) {
    if (slot < 0 || slot >= FINDER_STOP_TOUCH_MAX) return;
    r1_live[slot] = down ? 1 : 0;
    r1_live_xy[slot * 2] = x; r1_live_xy[slot * 2 + 1] = y;
    r1_sensor_sync();
}
void host_r1_live_clear(void) {
    for (int i = 0; i < FINDER_STOP_TOUCH_MAX; i++) r1_live[i] = 0;
    r1_sensor_sync();
}
int host_r1_live_count(void) {
    int n = 0;
    for (int i = 0; i < FINDER_STOP_TOUCH_MAX; i++) n += r1_live[i];
    return n;
}
void host_advance_ms(uint32_t ms) { ui_lv_set_tick(lv_tick_get() + ms); g_now_ms_host += (int64_t)ms; scan_clock_advance(ms); }
uint32_t host_gen(void) { return s_stop_touch_gen; }
int host_view_valid(void) { return g_stop_view_valid ? 1 : 0; }
int host_hit_enabled(void) { return g_stop_view.hit_enabled ? 1 : 0; }
int host_drawn(void) { return g_stop_view.drawn ? 1 : 0; }
const char *host_vis(void) { return host_vis_name(g_stop_view.visibility); }
int host_busy(void) { return g_stop_view.busy ? 1 : 0; }
int host_x(void) { return g_stop_in.x; }
int host_y(void) { return g_stop_in.y; }
int host_w(void) { return g_stop_in.w; }
int host_h(void) { return g_stop_in.h; }
int host_latched(void) { return g_stop_touch.down_latched ? 1 : 0; }
int host_consumed(void) { return g_stop_touch.gesture_consumed ? 1 : 0; }
int host_inflight_flag(void) { return g_stop_button_has_inflight ? 1 : 0; }
int host_lp_candidate(void) { return g_lp_candidate ? 1 : 0; }
int host_screen_sleep_calls_get(void) { return host_screen_sleep_calls; }
int host_wake_calls_get(void) { return host_wake_calls; }
int host_zoom_calls_get(void) { return host_zoom_calls; }
int host_touch_active(void) { return g_touch_active ? 1 : 0; }
int host_preview_touch(void) { return g_preview_touch ? 1 : 0; }
int host_drag_active(void) { return g_drag_active ? 1 : 0; }
int host_pinch_active(void) { return g_pinch_active ? 1 : 0; }
int host_zoom_x100(void) { return (int)(g_zoom * 100.0f + 0.5f); }
int host_layout_done(void) { return s_stop_layout_done; }
int host_layout_pending(void) { return g_stop_layout_pending ? 1 : 0; }
int host_apply_pending(void) { return g_stop_apply_pending ? 1 : 0; }
int host_immersive(void) { return g_immersive ? 1 : 0; }
int host_view_hold(void) { return g_stop_view_hold ? 1 : 0; }
int host_overlay_epoch(void) { return (int)s_overlay_epoch; }
int host_preview_force_gen(void) { return (int)s_preview_force_gen; }
int host_target_n(void) { return s_state.target_n; }
int host_lock_active(void) { return s_state.lock.active; }
const char *host_rejected_id(void) { return s_state.validity_rejected_id; }
int host_requires_resolve(void) { return s_state.validity_requires_resolve ? 1 : 0; }
int host_solution_state(void) { return (int)s_state.solution_state; }
const char *host_solution_reason(void) { return s_state.solution_reason; }
int host_invalidate_calls(void) { extern int host_target_recheck_total(void); return 0; }
int host_label_len(void) { return g_stop_status_label ? (int)strlen(g_stop_status_label->text) : -1; }
int host_label_w(void) { return g_stop_status_label ? g_stop_status_label->w : -1; }
int host_label_h(void) { return g_stop_status_label ? g_stop_status_label->h : -1; }
int host_label_x(void) { return g_stop_status_label ? g_stop_status_label->x : -1; }
int host_label_y(void) { return g_stop_status_label ? g_stop_status_label->y : -1; }
int host_widget_w(void *o) { return o ? ((lv_obj_t *)o)->w : -1; }
int host_widget_h(void *o) { return o ? ((lv_obj_t *)o)->h : -1; }
int host_widget_x(void *o) { return o ? ((lv_obj_t *)o)->x : -1; }
int host_widget_y(void *o) { return o ? ((lv_obj_t *)o)->y : -1; }
int host_widget_visible(void *o) { return (o && ui_lv_visible((lv_obj_t *)o)) ? 1 : 0; }
int host_widget_text(void *o, char *out, int n) {
    if (!o || !out || n <= 0) return 0;
    snprintf(out, (size_t)n, "%s", ((lv_obj_t *)o)->first_text);
    return 1;
}
int host_obj_is_top_foreground(void *o) {
    if (!o) return 0;
    lv_obj_t *t = lv_layer_top();
    lv_obj_t *want = (lv_obj_t *)o;
    for (int i = 0; i < t->child_count; i++) {
        if (t->children[i] == want) return i == t->child_count - 1 ? 1 : 0;
    }
    return 0;
}
void *host_stop_widget(void) { return g_stop_btn; }
void *host_stop_sim_widget(void) { return g_stop_sim_label; }
void *host_stop_title_widget(void) { return g_stop_title_label; }
void *host_stop_status_widget(void) { return g_stop_status_label; }
void *host_widget_child(void *parent, int idx) { return lv_obj_get_child((lv_obj_t *)parent, idx); }
void *host_widget_at(int x, int y) { return ui_lv_hit_test(x, y); }
void host_set_screen_on(int on) { g_screen_on = on ? true : false; if (!on) { if (g_stop_btn) lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN); g_stop_in.screen_on = false; g_stop_in.control_ready = false; g_stop_view_valid = false; } }
void host_show_modal(lv_obj_t *m) {
    if (m == NULL) return;
    lv_obj_remove_flag(m, LV_OBJ_FLAG_HIDDEN);
    if (m != g_overlay_modal && m != g_param_modal) stop_modal_shown(m);
    g_modal_open = modal_any_open();
}
void host_hide_modal(lv_obj_t *m) { if (m == NULL) return; lv_obj_add_flag(m, LV_OBJ_FLAG_HIDDEN); g_modal_open = modal_any_open(); }
void host_open_overlay(int open) {
    /* Mirror of main.c overlay_page_open_cb / overlay_page_back_cb: the
     * overlay page is a modal page (Settings closed beneath it, g_modal_open
     * = true) and Back hides the overlay and re-opens Settings. */
    if (open) {
        if (g_modal != NULL) lv_obj_add_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
        if (g_param_modal != NULL && !g_params_open) lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
        if (g_overlay_modal != NULL) {
            lv_obj_remove_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_overlay_modal);
        }
        g_modal_open = true;
    } else {
        if (g_overlay_modal != NULL) lv_obj_add_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN);
        if (g_modal != NULL) {
            lv_obj_remove_flag(g_modal, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(g_modal);
        }
        g_modal_open = true;
    }
}
void host_open_param(int kind) {
    /* main.c open_param(): parameter layer; g_modal_open = true. */
    open_param((uint8_t)kind);
}
void host_close_param(void) {
    /* Mirror of main.c param_close_cb: hides only the layer; g_modal_open is
     * not recomputed here (stays true until the next overlay/modal close or
     * reset), so a tick is needed for the gesture machine to see g_modal_open
     * false — matching the firmware. */
    g_params_open = false;
    lv_obj_add_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN);
}
int host_overlay_visible(void) {
    return (g_overlay_modal != NULL && !lv_obj_has_flag(g_overlay_modal, LV_OBJ_FLAG_HIDDEN)) ? 1 : 0;
}
int host_hit_is_overlay_back(int x, int y) {
    lv_obj_t *p = g_overlay_back_btn;
    int x0 = 0, y0 = 0;
    for (lv_obj_t *o = p; o != NULL && o != lv_layer_screen(); o = o->parent) { x0 += o->x; y0 += o->y; }
    return (ui_lv_hit_test(x, y) == p) ? 1 : (x >= x0 && x < x0 + p->w && y >= y0 && y < y0 + p->h ? 2 : 0);
}
int host_rect_overlap(int ax, int ay, int aw, int ah, int bx, int by, int bw, int bh) {
    return (aw > 0 && ah > 0 && bw > 0 && bh > 0 && ax < bx + bw && bx < ax + aw && ay < by + bh && by < ay + ah) ? 1 : 0;
}
/* Judge result names for the last stop_button_trigger call: a direct check
 * through the real single trigger entry (used by the default-build and
 * outcome-table tests). */
const char *host_trigger_result(int count) {
    static char buf[96];
    finder_stop_press_result_t r = stop_button_trigger(count);
    snprintf(buf, sizeof(buf), "%s", finder_stop_press_result_name(r));
    return buf;
}
void host_touch(int count, const int *xs, const int *ys) {
    host_set_raw(count, xs, ys);
    host_tick();
}
void host_press(int x, int y) {
    int xs[1] = {x}, ys[1] = {y};
    host_touch(1, xs, ys);
}
int host_stop_visible(void) { return (g_stop_btn && ui_lv_visible(g_stop_btn)) ? 1 : 0; }
int host_stop_hidden_flag(void) { return (g_stop_btn && lv_obj_has_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN)) ? 1 : 0; }
int host_hit_is_stop(int x, int y) {
    /* Actual STOP hit = the single shared judgement (finder_stop_hit_test
     * over the same g_stop_in snapshot that rendering, the raw touch machine,
     * the preview-gesture admission and the status long-press exclusion
     * use).  The host LVGL-stub walk is NOT used for this column (the stub
     * mis-compiles recursion in the host -O0 build; the script-level layout
     * check verifies the STOP rect against the geometry constants instead). */
    int shared = finder_stop_hit_test(&g_stop_in, x, y) ? 1 : 0;
    return shared;
}
int host_hit_is(void *o, int x, int y) {
    lv_obj_t *hh = ui_lv_hit_test_abs(x, y);
    lv_obj_t *want = (lv_obj_t *)o;
    int eq = (hh == want) ? 1 : 0;
    return eq;
}
/* Output-argument variants (host clang 21 -O0 miscompiles some functions
 * that return a value computed from local values after a call). */
void host_hit_is_out(void *o, int x, int y, int *out) {
    lv_obj_t *hh = ui_lv_hit_test_abs(x, y);
    lv_obj_t *want = (lv_obj_t *)o;
    *out = (hh == want) ? 1 : 0;
}
void host_hit_stop_out(int x, int y, int *out) {
    lv_obj_t *h = ui_lv_hit_test_abs(x, y);
    lv_obj_t *want = g_stop_btn;
    int lvgl = (h == want) ? 1 : 0;
    int shared = finder_stop_hit_test(&g_stop_in, x, y) ? 1 : 0;
    *out = (lvgl == shared) ? lvgl : -1;
}
void host_abs_out(void *o, int *ax, int *ay) {
    int vx = 0, vy = 0;
    for (lv_obj_t *c = (lv_obj_t *)o; c != NULL && c != &g_lv_layer_screen && c != &g_lv_layer_top; c = c->parent) { vx += c->x; vy += c->y; }
    if (o == NULL) { vx = -1; vy = -1; }
    *ax = vx; *ay = vy;
}
void host_rect_geom_out(void *o, int *x, int *y, int *w, int *h, int *vis) {
    lv_obj_t *q = (lv_obj_t *)o;
    int vx = 0, vy = 0;
    for (lv_obj_t *c = q; c != NULL && c != &g_lv_layer_screen && c != &g_lv_layer_top; c = c->parent) { vx += c->x; vy += c->y; }
    *x = q ? vx : -1; *y = q ? vy : -1;
    *w = q ? q->w : -1; *h = q ? q->h : -1;
    *vis = (q && ui_lv_visible(q)) ? 1 : 0;
}
void host_rect_hit_match_out(void *o, int x, int y, int *out) {
    /* An object is hit exactly when the LVGL hit test returns it, i.e. the
     * point lies in its drawn screen rect and no higher clickable object
     * (or deeper clickable child) claims it.  Compared with the rect test
     * made from the drawn coordinates. */
    lv_obj_t *q = (lv_obj_t *)o;
    lv_obj_t *h = ui_lv_hit_test_abs(x, y);
    int ax = 0, ay = 0, got = 0;
    host_abs_out(o, &ax, &ay);
    int inrect = (q && x >= ax && x < ax + q->w && y >= ay && y < ay + q->h) ? 1 : 0;
    int returned = (h == q) ? 1 : 0;
    got = (q && ui_lv_visible(q)) ? ((returned == inrect) ? 1 : 0) : 1;
    *out = got;
}
/* Probe points for the screen-layout-vs-actual-hit table (same points as
 * the R1 driver's hit_* columns). */
int host_hit_preview_pt(int x, int y) { return host_hit_is(g_preview, x, y); }
int host_flag_hidden(void *o) { return (o && lv_obj_has_flag((lv_obj_t *)o, LV_OBJ_FLAG_HIDDEN)) ? 1 : 0; }
int host_preview_pt_ok(int x, int y) { return preview_point_allowed(x, y) ? 1 : 0; }
int host_status_lp_pt(int x, int y) { return status_point_on_control(x, y) ? 1 : 0; }
int host_hit_solve_pt(int x, int y) { return host_hit_is(g_solve_btn, x, y); }
int host_hit_overlay_pt(int x, int y) { return host_hit_is(g_overlay_btn, x, y); }
int host_hit_settings_pt(int x, int y) { return host_hit_is(g_settings_btn, x, y); }
int host_layout_want(void) { return stop_layout_want_state(); }
int host_rect_x(void *o) { return o ? ((lv_obj_t *)o)->x : -1; }
int host_rect_y(void *o) { return o ? ((lv_obj_t *)o)->y : -1; }
int host_rect_w(void *o) { return o ? ((lv_obj_t *)o)->w : -1; }
int host_rect_h(void *o) { return o ? ((lv_obj_t *)o)->h : -1; }
int host_rect_visible(void *o) { return (o && ui_lv_visible((lv_obj_t *)o)) ? 1 : 0; }
/* Screen-absolute drawn rect of an object: sum of ancestor offsets. */
int host_abs_x(void *o) {
    int v = 0;
    for (lv_obj_t *c = (lv_obj_t *)o; c != NULL && c != &g_lv_layer_screen && c != &g_lv_layer_top; c = c->parent) v += c->x;
    return o ? v : -1;
}
int host_abs_y(void *o) {
    int v = 0;
    for (lv_obj_t *c = (lv_obj_t *)o; c != NULL && c != &g_lv_layer_screen && c != &g_lv_layer_top; c = c->parent) v += c->y;
    return o ? v : -1;
}
int host_rect_hit_match(void *o, int x, int y) {
    if (!o) return 0;
    lv_obj_t *q = (lv_obj_t *)o;
    if (!ui_lv_visible(q)) return 1;
    for (lv_obj_t *c = q->parent; c != NULL && c != &g_lv_layer_screen && c != &g_lv_layer_top; c = c->parent) {
        if (!(c->flags & LV_OBJ_FLAG_CLICKABLE)) continue;
        if (host_hit_is((void *)c, x, y)) return 1;   /* covered by a higher clickable ancestor */
    }
    lv_obj_t *h = ui_lv_hit_test_abs(x, y);
    int ax = host_abs_x(o), ay = host_abs_y(o);
    int inrect = (x >= ax && x < ax + q->w && y >= ay && y < ay + q->h) ? 1 : 0;
    int deeper_clickable = 0;
    if (inrect) {
        for (int i = 0; i < q->child_count; i++) {
            lv_obj_t *k = q->children[i];
            if (k && ui_lv_visible(k) && (k->flags & LV_OBJ_FLAG_CLICKABLE)) {
                if (host_hit_is((void *)k, x, y)) deeper_clickable = 1;
            }
        }
    }
    if (deeper_clickable) return (h != q) ? 1 : 0;
    return ((h == q) == (inrect == 1)) ? 1 : 0;
}
int host_rect_hit_match_old(void *o, int x, int y) {
    /* Does the LVGL hit test return this object exactly when the point lies
     * in its screen rectangle (for a visible object)? */
    if (!o) return 0;
    lv_obj_t *h = ui_lv_hit_test_abs(x, y);
    int ax = host_abs_x(o), ay = host_abs_y(o);
    lv_obj_t *q = (lv_obj_t *)o;
    int inrect = (x >= ax && x < ax + q->w && y >= ay && y < ay + q->h) ? 1 : 0;
    return ((h == q) == (inrect == 1)) ? 1 : 0;
}
const char *host_stop_status_label(void) { return g_stop_status_label ? g_stop_status_label->text : ""; }
int host_projection_invalidated(void) { return (!s_state.overlay_valid && s_overlay_epoch > 0) ? 1 : 0; }
const char *host_vis_name(int v) {
    switch (v) { case FINDER_STOP_VIS_HIDDEN: return "hidden"; case FINDER_STOP_VIS_VISIBLE: return "visible";
    case FINDER_STOP_VIS_UNAVAILABLE: return "unavailable"; case FINDER_STOP_VIS_BUSY: return "busy"; default: return "?"; }
}
void host_report_a(const char *step, const char *page_name, int x, int y) {
    printf("{\"probe\":\"A\",\"page\":\"%s\",\"step\":\"%s\",\"point\":[%d,%d],\"visible\":%d,\"hit\":%d,\"trigger_send_calls\":%d,\"projection_invalidated\":%d,\"sync_on_stop_calls\":%d,\"label\":\"%s\"}\n",
           page_name, step, x, y, host_stop_visible(), host_hit_is_stop(x, y),
           usb_stop_press_calls, host_projection_invalidated(), sync_on_stop_calls,
           host_stop_status_label());
    fflush(stdout);
}
void host_emit(int page_index, const char *page_name, int x, int y) {
    host_reset();
    usb_link_stop_status_t st; memset(&st, 0, sizeof(st)); st.state = FINDER_STOP_IDLE;
    usb_link_stop_set_status_for_host(&st);
    if (page_index == 1) { host_toggle_immersive(); host_tick(); }
    if (page_index == 2) { s_startup_ui_visible = true; lv_obj_remove_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN); host_modal_show_for_host(g_startup_modal); lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN); }
    host_tick();
    int visible = host_stop_visible();
    int hidden_flag = host_stop_hidden_flag();
    host_press(x, y);
    int hit = host_hit_is_stop(x, y);
    printf("{\"page\":\"%s\",\"point\":[%d,%d],\"visible\":%d,\"hidden_flag\":%d,\"hit\":%d,\"trigger_send_calls\":%d,\"projection_invalidated\":%d,\"sync_on_stop_calls\":%d,\"label\":\"%s\"}\n",
           page_name, x, y, visible, hidden_flag, hit, usb_stop_press_calls,
           host_projection_invalidated(), sync_on_stop_calls, host_stop_status_label());
    int z[1] = {0}, w[1] = {0};
    host_touch(0, z, w);
}
"""

R1_DRIVER_C = r"""#include "main_env.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
/* Phase 15R1 offline behaviour driver.  Calls only host harness functions;
 * no USB, no BSP, no threads, no device.  Each run prints JSON lines with a
 * scenario/step name, small integers, state names and UI label strings. */
void host_reset(void);
int host_tick_trig(void);
void host_advance_ms(uint32_t ms);
void host_set_screen_on(int on);
void host_show_modal(lv_obj_t *m);
void host_hide_modal(lv_obj_t *m);
void host_open_overlay(int open);
void host_open_param(int kind);
void host_close_param(void);
void host_press(int x, int y);
void host_r1_live(int slot, int down, int x, int y);
void host_r1_live_clear(void);
int host_r1_live_count(void);
void scan_tick_host(void);
void scan_clock_advance(uint32_t ms);
int host_stop_visible(void);
int host_hit_enabled(void);
int host_view_valid(void);
int host_drawn(void);
int host_layout_done(void);
int host_layout_pending(void);
int host_apply_pending(void);
int host_immersive(void);
int host_view_hold(void);
int host_overlay_epoch(void);
int host_preview_force_gen(void);
int host_target_n(void);
int host_lock_active(void);
int host_requires_resolve(void);
int host_solution_state(void);
int host_latched(void);
int host_consumed(void);
int host_inflight_flag(void);
int host_lp_candidate(void);
int host_touch_active(void);
int host_preview_touch(void);
int host_drag_active(void);
int host_pinch_active(void);
int host_screen_sleep_calls_get(void);
int host_wake_calls_get(void);
int host_zoom_calls_get(void);
int host_zoom_x100(void);
int host_label_w(void);
int host_label_h(void);
int host_label_len(void);
int host_label_x(void);
int host_label_y(void);
int host_widget_visible(void *o);
int host_widget_text(void *o, char *out, int n);
int host_obj_is_top_foreground(void *o);
void *host_stop_widget(void);
void *host_stop_status_widget(void);
void *host_widget_child(void *parent, int idx);
int host_hit_is(void *o, int x, int y);
int host_stop_hidden_flag(void);
int host_hit_is_stop(int x, int y);
const char *host_vis(void);
int host_modal_any_open(void);
void host_sync_open_confirm(void);
int host_sync_lvgl_press(int x, int y);
int host_sync_lvgl_release(int x, int y, int contacts);
const char *host_sync_state(void);
int host_sync_confirm_armed(void);
int host_sync_active(void);
uint32_t host_gen(void);
void host_touch(int count, const int *xs, const int *ys);
void host_toggle_immersive(void);
int host_last_trigger(void);
extern int usb_stop_press_calls, usb_stop_press_started;
extern int sync_on_stop_calls, target_lock_recheck_calls;
extern volatile uint32_t s_preview_force_gen, s_overlay_epoch;
extern int s_sync_on_stop_total;
extern int g_host_usb_available, g_host_usb_press_rc, g_host_usb_last_result;
extern lv_obj_t *g_preview, *g_exp_btn, *g_gain_btn, *g_zoom_in_btn, *g_zoom_out_btn;
extern lv_obj_t *g_modal, *g_modal_panel, *g_modal_close_btn, *g_sys_back_btn, *g_cam_close_btn;
extern lv_obj_t *g_overlay_modal, *g_overlay_back_btn, *g_param_modal, *g_param_panel, *g_param_close_btn;
extern lv_obj_t *g_status_bar, *g_dock, *g_solve_btn, *g_overlay_btn, *g_settings_btn;
extern lv_obj_t *g_sync_modal, *g_startup_modal, *g_camera_modal, *g_sys_modal;
extern bool g_wake_swallow, g_screen_on;
extern int host_last_trigger_result;
extern int host_open_param_calls, open_param_kind_for_host;
int host_guard_tripped_get(void);
int host_rect_w(void *o);
int host_rect_h(void *o);
int host_rect_visible(void *o);
int host_layout_want(void);
int host_abs_x(void *o);
int host_abs_y(void *o);
int host_rect_hit_match(void *o, int x, int y);
int host_hit_is(void *o, int x, int y);
void *host_stop_widget(void);
const char *host_stop_status_label(void);
int host_flag_hidden(void *o);
int host_preview_pt_ok(int x, int y);
int host_status_lp_pt(int x, int y);
int host_judge_pt(int x, int y);
static uint32_t host_blockers_now(void);
uint32_t host_blockers_get(void);

static int r1_row_id = 0;
int host_guard_tripped_get(void);
static const char *r1_cur = "";
static char r1_extra[4096];

static const char *result_name_of(int r) {
    switch (r) {
    case 0: return "ignored";
    case 1: return "wake_only";
    case 2: return "not_ready";
    case 3: return "unavailable";
    case 4: return "already_active";
    case 5: return "started";
    default: return "none";
    }
}
static void r1_note(const char *fmt, ...) {
    __builtin_va_list ap;
    __builtin_va_start(ap, fmt);
    size_t n = strlen(r1_extra);
    vsnprintf(r1_extra + n, sizeof(r1_extra) - n, fmt, ap);
    __builtin_va_end(ap);
}
/* Phase 15R1: the row fields are computed into locals first and the row is
 * printed in a separate call (the harness never passes a function call as a
 * printf variadic argument). */
static void r1_emit(const char *step) {
    char label[96] = "";
    host_widget_text(host_stop_status_widget(), label, (int)sizeof(label));
    int res = host_last_trigger();
    const char *stop_rc = "not_called";
    if (usb_stop_press_calls != 0) {
        if (res == 5) stop_rc = "registered";
        else if (res == 4) stop_rc = "merged";
        else if (res == 3) stop_rc = "unavailable";
        else if (res == 2) stop_rc = "queue_fail";
        else stop_rc = "other";
    }
    int f_id = r1_row_id++;
    const char *f_scn = r1_cur;
    const char *f_step = step;
    int f_visible = host_stop_visible();
    int f_hidden = host_stop_hidden_flag();
    int f_hit_en = host_hit_enabled();
    int f_view_valid = host_view_valid();
    int f_drawn = host_drawn();
    const char *f_vis = host_vis();
    int f_press = usb_stop_press_calls;
    int f_started = usb_stop_press_started;
    int f_sync = s_sync_on_stop_total;
    int f_proj = host_overlay_epoch() > 0 && !host_lock_active() && host_target_n() == 0;
    int f_latched = host_latched();
    int f_consumed = host_consumed();
    int f_inflight = host_inflight_flag();
    int f_lp = host_lp_candidate();
    unsigned f_gen = host_gen();
    int f_immersive = host_immersive();
    int f_ldone = host_layout_done();
    int f_lpend = host_layout_pending();
    int f_apend = host_apply_pending();
    int f_tact = host_touch_active();
    int f_ptouch = host_preview_touch();
    int f_drag = host_drag_active();
    int f_pinch = host_pinch_active();
    int f_sleep = host_screen_sleep_calls_get();
    int f_wake = host_wake_calls_get();
    int f_zoom_calls = host_zoom_calls_get();
    int f_zoom_x100 = host_zoom_x100();
    int f_lw = host_label_w();
    int f_lh = host_label_h();
    int f_llen = host_label_len();
    int f_lx = host_label_x();
    int f_ly = host_label_y();
    int f_modal = host_modal_any_open();
    const char *f_sstate = host_sync_state();
    int f_sarmed = host_sync_confirm_armed();
    int f_sactive = host_sync_active();
    int f_topfg = host_obj_is_top_foreground(host_stop_widget());
    /* Shared STOP judgement (finder_stop_hit_test over g_stop_in: the same
     * function the firmware uses for rendering, raw touch, preview gestures
     * and long press) at the centre of each control. */
    int f_hit_stop = finder_stop_hit_test(&g_stop_in, 600, 26) ? 1 : 0;
    int f_hit_prev = finder_stop_hit_test(&g_stop_in, 600, 113) ? 1 : 0;
    int f_hit_exp = finder_stop_hit_test(&g_stop_in, 213, 112) ? 1 : 0;
    int f_hit_gain = finder_stop_hit_test(&g_stop_in, 360, 112) ? 1 : 0;
    int f_hit_qmod = finder_stop_hit_test(&g_stop_in, 420, 113) ? 1 : 0;
    int f_hit_ovb = finder_stop_hit_test(&g_stop_in, 610, 219) ? 1 : 0;
    int f_hit_pc = finder_stop_hit_test(&g_stop_in, 612, 286) ? 1 : 0;
    int f_hit_zin = finder_stop_hit_test(&g_stop_in, 677, 209) ? 1 : 0;
    int f_hit_zout = finder_stop_hit_test(&g_stop_in, 677, 276) ? 1 : 0;
    int f_prev26 = host_preview_pt_ok(600, 26);
    int f_prev113 = host_preview_pt_ok(600, 113);
    int f_lp_stop = host_status_lp_pt(600, 26);
    int f_lp_status = host_status_lp_pt(60, 100);
    int f_hit_stop_edge_l = finder_stop_hit_test(&g_stop_in, 510, 40) ? 1 : 0;
    int f_hit_stop_edge_r = finder_stop_hit_test(&g_stop_in, 690, 40) ? 1 : 0;
    int f_hit_stop_edge_b = finder_stop_hit_test(&g_stop_in, 600, 82) ? 1 : 0;
    int f_lock = host_lock_active();
    int f_tn = host_target_n();
    int f_oep = host_overlay_epoch();
    int f_rres = host_requires_resolve();
    int f_sol = host_solution_state();
    int f_pgen = host_preview_force_gen();
    int f_tre = target_lock_recheck_calls;
    const char *f_result = result_name_of(res);
    unsigned f_blockers = host_blockers_now();
    int f_guard = host_guard_tripped_get();
    printf("{\"id\":%d,\"scn\":\"%s\",\"step\":\"%s\",\"visible\":%d,\"hidden_flag\":%d,"
           "\"hit_enabled\":%d,\"view_valid\":%d,\"drawn\":%d,\"vis\":\"%s\","
           "\"press_calls\":%d,\"started\":%d,\"sync_on_stop\":%d,"
           "\"proj_cleared\":%d,\"label\":\"%s\",\"latched\":%d,\"consumed\":%d,"
           "\"inflight\":%d,\"lp\":%d,\"gen\":%u,\"immersive\":%d,"
           "\"layout_done\":%d,\"layout_pending\":%d,\"apply_pending\":%d,"
           "\"touch_active\":%d,\"preview_touch\":%d,\"drag\":%d,\"pinch\":%d,"
           "\"sleep_calls\":%d,\"wake_calls\":%d,\"zoom_calls\":%d,\"zoom_x100\":%d,"
           "\"label_w\":%d,\"label_h\":%d,\"label_len\":%d,\"label_x\":%d,\"label_y\":%d,"
           "\"modal\":%d,\"sync_state\":\"%s\",\"sync_armed\":%d,\"sync_active\":%d,"
           "\"top_fg\":%d,\"hit_stop\":%d,\"hit_preview\":%d,\"hit_exp\":%d,"
           "\"hit_gain\":%d,\"hit_settings_close\":%d,\"hit_overlay_back\":%d,"
           "\"hit_param_close\":%d,\"hit_zoom_in\":%d,\"hit_zoom_out\":%d,"
           "\"proj_lock\":%d,\"proj_targets\":%d,\"proj_overlay_epoch\":%d,"
           "\"proj_resolve\":%d,\"proj_sol_state\":%d,\"preview_gen\":%d,"
           "\"target_recheck\":%d,\"trigger_result\":\"%s\",\"stop_rc\":\"%s\","
           "\"blockers\":%u,\"guard\":%d,"
           "\"hit_stop_edge_l\":%d,\"hit_stop_edge_r\":%d,\"hit_stop_edge_b\":%d,"
           "\"prev26\":%d,\"prev113\":%d,\"lp_stop\":%d,\"lp_status\":%d%s}\n",
           f_id, f_scn, f_step, f_visible, f_hidden,
           f_hit_en, f_view_valid, f_drawn, f_vis,
           f_press, f_started, f_sync,
           f_proj, label, f_latched, f_consumed, f_inflight,
           f_lp, f_gen, f_immersive,
           f_ldone, f_lpend, f_apend,
           f_tact, f_ptouch, f_drag, f_pinch,
           f_sleep, f_wake, f_zoom_calls, f_zoom_x100, f_lw,
           f_lh, f_llen, f_lx, f_ly,
           f_modal, f_sstate, f_sarmed,
           f_sactive, f_topfg,
           f_hit_stop, f_hit_prev,
           f_hit_exp,
           f_hit_gain,
           f_hit_qmod,
           f_hit_ovb,
           f_hit_pc,
           f_hit_zin,
           f_hit_zout,
           f_lock, f_tn, f_oep,
           f_rres, f_sol,
           f_pgen, f_tre,
           f_result, stop_rc,
           f_blockers,
           f_guard, f_hit_stop_edge_l, f_hit_stop_edge_r, f_hit_stop_edge_b,
           f_prev26, f_prev113, f_lp_stop, f_lp_status, r1_extra);
    fflush(stdout);
    r1_extra[0] = '\0';
}
static void r1_set_usb(int available, int press_rc, int last_result) {
    g_host_usb_available = available;
    g_host_usb_press_rc = press_rc;
    g_host_usb_last_result = last_result;
    /* fresh faux-channel STOP state (idle, not in flight) for the case */
    usb_link_stop_status_t st;
    memset(&st, 0, sizeof(st));
    st.state = FINDER_STOP_IDLE;
    usb_link_stop_set_status_for_host(&st);
}
static void r1_live_down(int slot, int x, int y) { host_r1_live(slot, 1, x, y); }
static void r1_live_up(int slot) { host_r1_live(slot, 0, 0, 0); }
int host_tick_trig(void);
static void r1_tick(void) { (void)host_tick_trig(); }
static void r1_reset_plain(void) {
    host_reset();
    r1_tick();
    r1_extra[0] = '\0';
}
/* Host-only: the shared blockers mask for the current state (same inputs as
 * the firmware call inside stop_button_trigger). */
uint32_t host_blockers_get(void);
static uint32_t host_blockers_now(void) { return host_blockers_get(); }

/* ---- S01: geometry matrix (corners, edge +-1, centre, neighbours) ---- */
static void scn_geometry(void) {
    r1_cur = "S01_geometry";
    static const int pts[][2] = {
        {510, 2}, {689, 2}, {510, 81}, {689, 81}, {600, 26},
        {509, 2}, {509, 40}, {510, 1}, {600, 1}, {509, 1},
        {690, 2}, {690, 40}, {689, 82}, {690, 82}, {600, 82},
        {510, 82}, {689, 82}, {600, 0}, {0, 2}, {719, 719},
        {600, 83}, {600, 81}, {511, 3}, {688, 80},
    };
    int n = (int)(sizeof(pts) / sizeof(pts[0]));
    for (int i = 0; i < n; i++) {
        r1_reset_plain();
        host_r1_live(0, 1, pts[i][0], pts[i][1]);
        r1_tick();
        r1_note(",\"pt\":[%d,%d],\"hit_stop\":%d",
                pts[i][0], pts[i][1], host_hit_is_stop(pts[i][0], pts[i][1]));
        r1_emit("down");
        host_r1_live(0, 0, 0, 0);
        r1_tick();
    }
}

/* ---- S02: hidden states -> zero triggers, no side effects ---- */
static void scn_hidden_zero(void) {
    r1_cur = "S02_hidden";
    /* screen off (black) */
    r1_reset_plain();
    host_set_screen_on(0);
    r1_tick();
    r1_note(",\"case\":\"screen_off\"");
    r1_emit("zero");
    for (int i = 0; i < 4; i++) {
        host_r1_live(0, 1, 600, 26);
        r1_tick();
        r1_note(",\"case\":\"screen_off\"");
        r1_emit("contact_on_black");
    }
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* dark wake: first contact after screen_wake is swallowed; a finger
     * already on STOP when the wake handshake started cannot trigger */
    r1_reset_plain();
    host_set_screen_on(0);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    screen_wake();
    r1_tick();
    r1_note(",\"case\":\"wake_held_finger\"");
    r1_emit("wake_held");
    r1_tick();
    r1_emit("wake_held_again");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_note(",\"case\":\"wake_held_finger\"");
    r1_emit("wake_released");
    /* after release a fresh press works */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"after_wake_release\"");
    r1_emit("fresh_press");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* wake contact sliding onto STOP stays swallowed until lift */
    r1_reset_plain();
    host_set_screen_on(0);
    r1_tick();
    host_r1_live(0, 1, 100, 300);
    r1_tick();
    screen_wake();
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"wake_slide_into_stop\"");
    r1_emit("swallowed");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* not built / layout pending: the boot tick before the view exists */
    r1_reset_plain();
    /* the view was already built in host_reset; emulate not-ready by
     * toggling immersive (layout pending between request and apply) */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    host_r1_live(0, 0, 0, 0);
    r1_tick();
}

/* ---- S03: visible states -> one trigger per independent down ---- */
static void scn_visible_once(void) {
    r1_cur = "S03_visible";
    r1_reset_plain();
    r1_note(",\"case\":\"normal_down\"");
    r1_emit("before");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"normal_down\"");
    r1_emit("down");
    for (int i = 0; i < 4; i++) { r1_tick(); r1_emit("held_tick"); }
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_note(",\"case\":\"normal_down\"");
    r1_emit("released");
    /* second independent down */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"second_down\"");
    r1_emit("down");
    /* resolve the first request: Slew stopped, a new press is allowed */
    {
        usb_link_stop_status_t st2;
        memset(&st2, 0, sizeof(st2));
        st2.state = FINDER_STOP_STOPPED;
        usb_link_stop_set_status_for_host(&st2);
        r1_tick();
        r1_note(",\"case\":\"second_down\"");
        r1_emit("stopped");
    }
    /* lift, then a third independent down after the result: new press */
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"third_down_after_result\"");
    r1_emit("down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* slide-in from outside: never a trigger */
    r1_reset_plain();
    host_r1_live(0, 1, 450, 40);
    r1_tick();
    host_r1_live(0, 1, 600, 40);
    r1_tick();
    r1_note(",\"case\":\"slide_in\"");
    r1_emit("in");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_emit("in_more");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* down-start outside, drag across STOP, release outside: no trigger */
    r1_reset_plain();
    host_r1_live(0, 1, 100, 300);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    host_r1_live(0, 1, 100, 300);
    r1_tick();
    r1_note(",\"case\":\"drag_across\"");
    r1_emit("after");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* multi-finger: finger A on preview dragging, finger B taps STOP */
    r1_reset_plain();
    host_r1_live(0, 1, 200, 300);
    r1_tick();
    host_r1_live(0, 1, 240, 340);
    r1_tick();
    host_r1_live(1, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"multi_finger\"");
    r1_emit("second_on_stop");
    host_r1_live(1, 1, 610, 30);
    r1_tick();
    r1_emit("second_moved");
    host_r1_live(1, 0, 0, 0);
    r1_tick();
    r1_emit("second_lifted");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* two fingers land on STOP in the same tick: one trigger */
    r1_reset_plain();
    host_r1_live(0, 1, 560, 26);
    host_r1_live(1, 1, 640, 60);
    r1_tick();
    r1_note(",\"case\":\"two_fingers_same_tick\"");
    r1_emit("down");
    r1_tick();
    r1_emit("held");
    host_r1_live(0, 0, 0, 0); host_r1_live(1, 0, 0, 0);
    r1_tick();
}

/* ---- S04: pages (immersive / exp / gain / overlay / settings / startup) ---- */
static void scn_pages(void) {
    r1_cur = "S04_pages";
    r1_reset_plain();
    r1_note(",\"case\":\"normal\"");
    r1_emit("p1");
    /* immersive: toggle through the real path; STOP stays visible */
    host_toggle_immersive();
    r1_tick();
    r1_note(",\"case\":\"immersive\"");
    r1_emit("p2");
    r1_tick();
    r1_emit("p2_settled");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"immersive\"");
    r1_emit("p2_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_toggle_immersive();
    r1_tick();
    r1_emit("p1_back");
    r1_tick();
    /* EXP page: visible, local feedback only, no STOP write; Close untouched */
    r1_reset_plain();
    r1_tick();
    host_open_param(1);
    r1_tick();
    r1_note(",\"case\":\"exp_page\"");
    r1_emit("p3");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"exp_page\"");
    r1_emit("p3_down");
    r1_tick();
    r1_emit("p3_held");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_close_param();
    r1_tick();
    r1_emit("p3_close");
    r1_tick();
    /* GAIN page */
    r1_reset_plain();
    r1_tick();
    host_open_param(2);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"gain_page\"");
    r1_emit("p4_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_close_param();
    r1_tick();
    r1_emit("p4_close");
    /* overlay page (dense annotation): occluded like param */
    r1_reset_plain();
    host_open_overlay(1);
    r1_tick();
    r1_note(",\"case\":\"overlay_page\"");
    r1_emit("p5");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"overlay_page\"");
    r1_emit("p5_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* overlay Back (screen 552..668, 196..240; STOP is 510..690, 2..82):
     * hit is the Back button, never STOP, no STOP trigger */
    host_r1_live(0, 1, 610, 219);
    r1_tick();
    r1_note(",\"case\":\"overlay_back\"");
    r1_emit("p5_back_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* Back returns to the Settings page (main.c overlay_page_back_cb) */
    host_open_overlay(0);
    r1_tick();
    r1_note(",\"case\":\"overlay_back\"");
    r1_emit("p5_back");
    host_hide_modal(g_modal);
    r1_tick();
    r1_emit("p5_closed");
    r1_tick();
    /* Settings modal: cropped to y 84..720, STOP visible and usable */
    r1_reset_plain();
    host_show_modal(g_modal);
    r1_tick();
    r1_note(",\"case\":\"settings\"");
    r1_emit("p6");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"settings\"");
    r1_emit("p6_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* Settings Close (screen x 366..482) does not touch STOP */
    host_r1_live(0, 1, 420, 113);
    r1_tick();
    r1_note(",\"case\":\"settings_close\"");
    r1_emit("p6_close_hit");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_hide_modal(g_modal);
    r1_tick();
    r1_emit("p6_closed");
    /* startup: STARTING HARDWARE page */
    r1_reset_plain();
    s_startup_ui_visible = true;
    host_show_modal(g_startup_modal);
    r1_tick();
    r1_note(",\"case\":\"startup\"");
    r1_emit("p7");
    host_hide_modal(g_startup_modal);
    s_startup_ui_visible = false;
    r1_tick();
    r1_emit("p7_exit");
    r1_tick();
}

/* ---- S05: sleep, wake, long-press, long-press on STOP ---- */
static void scn_sleep_lp(void) {
    r1_cur = "S05_sleep_lp";
    r1_reset_plain();
    /* long-press arm: firmware arms only for ry < STATUS_H (y 0..51) away
     * from STOP or EXP/GAIN; (60, 8) is in that top band and not on STOP/EXP/GAIN */
    host_r1_live(0, 1, 60, 8);
    r1_tick();
    r1_note(",\"case\":\"lp_status_left\"");
    r1_emit("down");
    host_advance_ms(1100);
    r1_tick();
    r1_note(",\"case\":\"lp_status_left\"");
    r1_emit("held_1100ms");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* EXP hold (inside real EXP rect): opens after release + long press;
     * here only the STOP hit must not be taken */
    r1_reset_plain();
    host_r1_live(0, 1, 213, 112);
    r1_tick();
    host_advance_ms(1100);
    r1_tick();
    r1_note(",\"case\":\"lp_exp\"");
    r1_emit("held");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("exp_released");
    /* long hold on STOP: triggers once on down (no long-press sleep) */
    r1_reset_plain();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"lp_on_stop\"");
    r1_emit("down");
    host_advance_ms(1100);
    r1_tick();
    r1_emit("held_1100ms");
    host_advance_ms(1100);
    r1_tick();
    r1_emit("held_2200ms");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("released");
    /* sleep with finger held: backlight off -> wake -> still held -> lift -> new press */
    r1_reset_plain();
    r1_set_usb(1, 1, 5);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_emit("first_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_tick();
    screen_sleep();
    r1_tick();
    r1_note(",\"case\":\"sleep_then_wake\"");
    r1_emit("asleep");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_emit("touch_black_wake");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_emit("wake_settling");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("wake_visible");
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"sleep_then_wake\"");
    r1_emit("press_after_wake");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
}

/* ---- S06/07/08: repeated taps, page switch, sync confirm cancel ---- */
static void scn_sync(void) {
    r1_cur = "S07_sync";
    /* confirm page: STOP cancels the unsubmitted confirmation; the
     * LVGL confirm press/release during the STOP contact never submits */
    r1_reset_plain();
    r1_set_usb(1, 1, 5);
    host_sync_open_confirm();
    r1_tick();
    r1_note(",\"case\":\"confirm_page\"");
    r1_emit("confirming");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"confirm_page\"");
    r1_emit("stop_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_note(",\"case\":\"confirm_page\"");
    r1_emit("stop_up");
    /* second: finger on confirm, STOP pressed while Confirm is armed */
    r1_reset_plain();
    r1_set_usb(1, 1, 5);
    host_sync_open_confirm();
    r1_tick();
    int confirm_x = FINDER_SYNC_CONFIRM_X + FINDER_SYNC_CONFIRM_W / 2;
    int confirm_y = FINDER_SYNC_CONFIRM_Y + FINDER_SYNC_CONFIRM_H / 2;
    host_r1_live(0, 1, confirm_x, confirm_y);
    r1_tick();
    int armed = host_sync_lvgl_press(confirm_x, confirm_y);
    r1_tick();
    r1_note(",\"confirm_pressed\":%d,\"case\":\"stop_during_confirm\"", armed);
    r1_emit("confirm_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    int armed2 = host_sync_lvgl_press(confirm_x, confirm_y);
    r1_note(",\"confirm_armed_after_release\":%d,\"case\":\"stop_during_confirm\"", armed2);
    r1_emit("confirm_rearmed");
    /* finger 1 lands on STOP while the confirm press is armed */
    host_r1_live(1, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"stop_during_confirm\"");
    r1_emit("stop_down");
    /* the LVGL confirm release fires in the same tick as the STOP contact:
     * the STOP pair must cancel it and never submit Sync */
    int submitted = host_sync_lvgl_release(confirm_x, confirm_y, 1);
    r1_note(",\"confirm_release_submitted\":%d,\"case\":\"stop_during_confirm\"", submitted);
    r1_emit("confirm_release");
    host_r1_live(1, 0, 0, 0);
    r1_tick();
    r1_note(",\"case\":\"stop_during_confirm\"");
    r1_emit("all_up");
    /* STOP send fails (queue full): confirm still cancelled, no restore */
    r1_reset_plain();
    r1_set_usb(1, 0, 2);
    host_sync_open_confirm();
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"stop_send_fail\"");
    r1_emit("down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("up");
}

/* ---- S09: in-flight / result labels and repeats ---- */
static void scn_inflight(void) {
    r1_cur = "S09_inflight";
    r1_reset_plain();
    r1_set_usb(1, 1, 5);
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"requested\"");
    r1_emit("t1");
    r1_tick();
    r1_emit("t2");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("t3");
    /* while in flight: second independent press merges */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"merge_while_inflight\"");
    r1_emit("t4");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* accepted -> Stopping... held for one frame then promote */
    usb_link_stop_status_t st; memset(&st, 0, sizeof(st));
    st.active = true; st.state = FINDER_STOP_ACCEPTED; st.generation = 2;
    usb_link_stop_set_status_for_host(&st);
    r1_tick();
    r1_note(",\"case\":\"accepted\"");
    r1_emit("t5");
    r1_tick();
    r1_emit("t6");
    /* final stopped */
    memset(&st, 0, sizeof(st)); st.active = false; st.state = FINDER_STOP_STOPPED; st.generation = 2;
    usb_link_stop_set_status_for_host(&st);
    r1_tick();
    r1_note(",\"case\":\"stopped\"");
    r1_emit("t7");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"new_press_after_result\"");
    r1_emit("t8");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* unconfirmed result */
    memset(&st, 0, sizeof(st)); st.active = false; st.state = FINDER_STOP_UNCONFIRMED; st.generation = 3;
    usb_link_stop_set_status_for_host(&st);
    r1_tick();
    r1_note(",\"case\":\"unconfirmed\"");
    r1_emit("t9");
    /* unavailable (capability off) */
    r1_set_usb(0, 0, 3);
    r1_tick();
    r1_note(",\"case\":\"unavailable\"");
    r1_emit("t10");
    /* visible unavailable: press = local feedback only, no write */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"unavailable_press\"");
    r1_emit("t11");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* capability returns while finger still down: must not trigger */
    r1_set_usb(1, 1, 5);
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"cap_return_held\"");
    r1_emit("t12");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"cap_return_new_press\"");
    r1_emit("t13");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
}

/* ---- S10: sync confirm visible only after fresh solve and page gen ---- */
static void scn_switch(void) {
    r1_cur = "S08_switch";
    r1_reset_plain();
    /* finger goes down on the normal page's STOP, then the page switches
     * (user could not: layout request from LVGL).  A contact held across a
     * page switch only latches: after the switch lands it must lift first. */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_emit("normal_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("normal_up");
    /* page switch with contact held (simulate request during contact) */
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_tick();
    host_toggle_immersive();          /* request pending */
    r1_tick();
    r1_note(",\"case\":\"held_across_switch\"");
    r1_emit("switch_applied");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    r1_emit("switch_up");
    host_r1_live(0, 1, 600, 26);
    r1_tick();
    r1_note(",\"case\":\"after_switch\"");
    r1_emit("switch_press");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
}

/* ---- S11: status-bar long-press must never sleep from the STOP rect --- */
static void scn_lp_rect(void) {
    r1_cur = "S11_lp";
    r1_reset_plain();
    host_r1_live(0, 1, 600, 60);    /* inside old status bar y<82 and STOP */
    r1_tick();
    r1_note(",\"case\":\"stop_rect_hold\"");
    r1_emit("down");
    host_advance_ms(1100);
    r1_tick();
    r1_note(",\"case\":\"stop_rect_hold\"");
    r1_emit("held");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* hidden STOP (immersive hides zoom but STOP visible; use screen off) */
    r1_reset_plain();
    host_set_screen_on(0);
    r1_tick();
    host_r1_live(0, 1, 600, 60);
    r1_tick();
    host_advance_ms(1100);
    r1_tick();
    r1_note(",\"case\":\"black_hold\"");
    r1_emit("held_black");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
}

/* ---- S12: quick tap (short press seen only by key-scan task) ---- */
static void scn_quicktap(void) {
    r1_cur = "S12_quicktap";
    r1_reset_plain();
    r1_set_usb(1, 1, 5);
    /* 0 -> 1 -> 0 entirely between two UI ticks */
    host_advance_ms(16);
    host_r1_live(0, 1, 600, 26);
    scan_tick_host();
    host_advance_ms(8);
    host_r1_live(0, 0, 0, 0);
    scan_tick_host();
    r1_tick();
    r1_note(",\"case\":\"quick_stop_tap\"");
    r1_emit("tick_after_short_tap");
    r1_tick();
    r1_emit("next_tick");
    /* resolve the first request (Slew stopped) -> a new press is allowed */
    {
        usb_link_stop_status_t st;
        memset(&st, 0, sizeof(st));
        st.state = FINDER_STOP_STOPPED;
        usb_link_stop_set_status_for_host(&st);
        r1_tick();
        r1_note(",\"case\":\"quick_stop_tap\"");
        r1_emit("stopped");
    }
    /* second independent short tap works again (fresh channel state so the
     * verdict does not depend on the first press's last-result) */
    host_advance_ms(8);
    r1_set_usb(1, 1, FINDER_STOP_PRESS_STARTED);
    host_r1_live(0, 1, 560, 40);
    scan_tick_host();
    host_advance_ms(8);
    host_r1_live(0, 0, 0, 0);
    scan_tick_host();
    r1_tick();
    r1_note(",\"case\":\"quick_stop_tap_2\"");
    r1_emit("tick_after_short_tap_2");
    /* short tap outside STOP (EXP, quick) is not a STOP */
    r1_reset_plain();
    host_advance_ms(16);
    host_r1_live(0, 1, 213, 112);
    scan_tick_host();
    host_advance_ms(8);
    host_r1_live(0, 0, 0, 0);
    scan_tick_host();
    r1_tick();
    r1_note(",\"case\":\"quick_exp_tap\",\"open_param_calls\":%d,\"open_param_kind\":%d,\"param_modal\":%d",
            host_open_param_calls, open_param_kind_for_host,
            (g_param_modal && !lv_obj_has_flag(g_param_modal, LV_OBJ_FLAG_HIDDEN)) ? 1 : 0);
    r1_emit("tick_after_exp_tap");
    host_tick();   /* real param_close_cb semantics (clears g_params_open) */
    r1_note(",\"case\":\"quick_exp_tap\",\"open_param_calls\":%d,\"open_param_kind\":%d",
            host_open_param_calls, open_param_kind_for_host);
    r1_emit("exp_page_open");

    /* quick tap on STOP during page switch is dropped */
    r1_reset_plain();
    host_advance_ms(16);
    host_r1_live(0, 1, 600, 26);
    scan_tick_host();
    host_advance_ms(8);
    host_r1_live(0, 0, 0, 0);
    scan_tick_host();
    host_toggle_immersive();          /* page request before the tick */
    r1_tick();
    r1_note(",\"case\":\"quick_tap_then_switch\"");
    r1_emit("tick");
    r1_tick();
    r1_emit("settled");
    /* quick tap while a finger is already down elsewhere: not delivered */
    r1_reset_plain();
    host_advance_ms(16);
    host_r1_live(0, 1, 600, 26);
    host_r1_live(1, 1, 200, 300);
    scan_tick_host();
    host_advance_ms(8);
    host_r1_live(0, 0, 0, 0);
    scan_tick_host();
    r1_tick();
    r1_note(",\"case\":\"quick_tap_while_other_finger_drag\"");
    r1_emit("tick");
    host_r1_live(1, 0, 0, 0);
    r1_tick();
    r1_emit("released");
}

/* ---- S13: trigger result classification through the single entry ---- */
static void scn_results(void) {
    r1_cur = "S13_results";
    static const struct { const char *name; int avail, rc, last; } cases[] = {
        {"registered", 1, 1, 5},
        {"queue_fail", 1, 0, 2},
        {"unavailable", 1, 0, 3},   /* channel usable at view time, press loses the session: UNAVAILABLE */
        {"already_active", 1, 1, 5},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        r1_reset_plain();
        r1_set_usb(cases[i].avail, cases[i].rc, cases[i].last);
        r1_tick();
        if (i == 3) {
            /* first valid press registers the request; it stays in flight */
            host_r1_live(0, 1, 600, 26);
            r1_tick();
            host_r1_live(0, 0, 0, 0);
            r1_tick();
            usb_link_stop_status_t st; memset(&st, 0, sizeof(st));
            st.active = true; st.state = FINDER_STOP_REQUESTED;
            usb_link_stop_set_status_for_host(&st);
            r1_tick();
        }
        host_r1_live(0, 1, 600, 26);
        r1_tick();
        r1_note(",\"case\":\"%s\"", cases[i].name);
        r1_emit("down");
        host_r1_live(0, 0, 0, 0);
        r1_tick();
    }
    /* invalid contact (outside): no side effects */
    r1_reset_plain();
    host_r1_live(0, 1, 300, 400);
    r1_tick();
    r1_note(",\"case\":\"outside\"");
    r1_emit("outside_down");
    host_r1_live(0, 0, 0, 0);
    r1_tick();
    /* classify the single entry's return value directly (host call of the
     * verbatim stop_button_trigger; no contact, no view change) */
    {
        static const struct { const char *name; unsigned blockers; int count; } jc[] = {
            {"invalid_no_contact", FINDER_STOP_BLOCK_NONE, 0},
            {"wake_only_screen_off", FINDER_STOP_BLOCK_HIDDEN, 1},
            {"not_ready_occluded", FINDER_STOP_BLOCK_OCCLUDED, 1},
            {"not_ready_layout", FINDER_STOP_BLOCK_NOT_READY, 1},
            {"started_all_clear", FINDER_STOP_BLOCK_NONE, 1},
        };
        for (size_t i = 0; i < sizeof(jc) / sizeof(jc[0]); i++) {
            finder_stop_press_result_t jr =
                finder_stop_press_judge(jc[i].blockers, jc[i].count);
            int jri = (int)jr;
            const char *jname = jc[i].name;
            const char *jres = result_name_of(jri);
            r1_note(",\"case\":\"%s\",\"judge\":\"%s\"", jname, jres);
            r1_emit("judge");
        }
    }
}

/* ---- S14: screen-layout vs actual-hit rectangle table -------------------
 * For each page/state: the real geometry of the objects (screen-absolute
 * drawn rect, visible flag), the LVGL hit test at the probe points, the
 * shared STOP judgement (finder_stop_hit_test over g_stop_in) and the raw
 * contact result. */
static void r1_layout_row(const char *page, const char *state) {
    (void)page;
    r1_note(",\"layout_state\":\"%s\",\"layout_want\":%d,"
            "\"status_hidden\":%d,\"dock_hidden\":%d,\"zoom_hidden\":%d,"
            "\"stop_visible\":%d,\"stop_hit_enabled\":%d,\"stop_vis\":\"%s\","
            "\"stop_blockers\":%u,\"stop_label\":\"%s\","
            "\"stop_hit_centre\":%d,\"stop_hit_tl\":%d,\"stop_hit_br_in\":%d,"
            "\"stop_hit_x690\":%d,\"stop_hit_y82\":%d,\"stop_hit_x509\":%d,"
            "\"stop_hit_y1\":%d,\"stop_hit_x510_y81\":%d,\"stop_hit_shot_x689_y81\":%d,"
            "\"preview_gesture_centre\":%d,\"preview_gesture_600_113\":%d,"
            "\"status_lp_on_stop\":%d,\"status_lp_on_status\":%d",
            state, host_layout_want(),
            host_flag_hidden(g_status_bar), host_flag_hidden(g_dock), host_flag_hidden(g_zoom_in_btn),
            host_stop_visible(), host_hit_enabled(), host_vis(),
            host_blockers_now(), host_stop_status_label(),
            finder_stop_hit_test(&g_stop_in, 600, 26) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 510, 2) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 689, 81) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 690, 40) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 600, 82) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 509, 40) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 600, 1) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 510, 81) ? 1 : 0,
            finder_stop_hit_test(&g_stop_in, 689, 81) ? 1 : 0,
            host_preview_pt_ok(600, 26),
            host_preview_pt_ok(600, 113),
            host_status_lp_pt(600, 26),
            host_status_lp_pt(60, 100));
}
static void scn_layout(void) {
    r1_cur = "S14_layout";
    r1_reset_plain();
    r1_layout_row("S14_layout", "normal");
    r1_emit("normal");
    /* normal: a real press on STOP and on the SIM-shifted zoom + button */
    host_r1_live(0, 1, 600, 26); r1_tick();
    r1_note(",\"layout_case\":\"normal_stop_press\"");
    r1_emit("normal_stop_press");
    host_r1_live(0, 0, 0, 0); r1_tick();
    r1_reset_plain();
    /* two fingers on the SIM-shifted zoom + / - buttons: a real pinch
     * gesture (width 100 px between y 208 and y 262 at x 677 -> 665; the
     * shifted buttons are at x 654..710, y 178..234 and 244..300); it zooms
     * and never triggers STOP */
    host_r1_live(0, 1, 677, 208);
    host_r1_live(1, 1, 677, 262);
    r1_tick();
    r1_note(",\"layout_case\":\"normal_zoom_pinch_start\"");
    r1_emit("normal_zoom_pinch_start");
    host_r1_live(0, 1, 665, 208);
    host_r1_live(1, 1, 665, 262);
    r1_tick();
    r1_note(",\"layout_case\":\"normal_zoom_pinch_spread\"");
    r1_emit("normal_zoom_pinch_spread");
    host_r1_live(0, 0, 0, 0); host_r1_live(1, 0, 0, 0);
    r1_tick();
    r1_reset_plain();
    /* the same pinch at the OLD un-shifted + / - (y 92..148) is below the
     * STOP block in the SIM layout: preview zone, no STOP, no zoom */
    host_r1_live(0, 1, 677, 92);
    host_r1_live(1, 1, 677, 146);
    r1_tick();
    host_r1_live(0, 1, 665, 92);
    host_r1_live(1, 1, 665, 146);
    r1_tick();
    r1_note(",\"layout_case\":\"old_zoom_pinch_spread\"");
    r1_emit("old_zoom_pinch_spread");
    host_r1_live(0, 0, 0, 0); host_r1_live(1, 0, 0, 0);
    r1_tick();
    r1_reset_plain();
    r1_reset_plain();
    host_toggle_immersive(); r1_tick();
    r1_layout_row("S14_layout", "immersive");
    r1_emit("immersive");
    /* immersive hides the zoom buttons: the same pinch position is preview */
    host_r1_live(0, 1, 677, 208);
    host_r1_live(1, 1, 677, 262);
    r1_tick();
    r1_note(",\"layout_case\":\"immersive_zoom_pinch_start\"");
    r1_emit("immersive_zoom_pinch_start");
    host_r1_live(0, 0, 0, 0); host_r1_live(1, 0, 0, 0);
    r1_tick();
    host_toggle_immersive(); r1_tick();
    host_open_param(1); r1_tick();
    r1_layout_row("S14_layout", "exp_page");
    r1_note(",\"page_state\":\"exp\",\"occluded\":%d", g_stop_in.occluded ? 1 : 0);
    r1_emit("exp_page");
    host_r1_live(0, 1, 600, 26); r1_tick();
    r1_note(",\"page_state\":\"exp\",\"occluded\":%d", g_stop_in.occluded ? 1 : 0);
    r1_emit("exp_page_down");
    host_r1_live(0, 0, 0, 0); r1_tick();
    host_close_param(); host_tick();
    host_open_param(2); r1_tick();
    r1_layout_row("S14_layout", "gain_page");
    r1_note(",\"page_state\":\"gain\",\"occluded\":%d", g_stop_in.occluded ? 1 : 0);
    r1_emit("gain_page");
    host_close_param(); host_tick();
    r1_reset_plain();
    host_open_overlay(1); r1_tick();
    r1_layout_row("S14_layout", "overlay_page");
    r1_emit("overlay_page");
    host_r1_live(0, 1, 610, 219); r1_tick();
    r1_note(",\"page_state\":\"overlay_back\"");
    r1_emit("overlay_back_down");
    host_r1_live(0, 0, 0, 0); r1_tick();
    host_open_overlay(0); r1_tick();
    r1_layout_row("S14_layout", "settings_page");
    r1_emit("settings_page");
    host_hide_modal(g_modal); r1_tick();
    r1_reset_plain();
    s_startup_ui_visible = true;
    host_show_modal(g_startup_modal); r1_tick();
    r1_layout_row("S14_layout", "startup_page");
    r1_emit("startup_page");
    host_hide_modal(g_startup_modal); s_startup_ui_visible = false; r1_tick();
    r1_reset_plain();
    host_set_screen_on(0); r1_tick();
    r1_layout_row("S14_layout", "screen_off");
    r1_emit("screen_off");
}

int r1_main(int argc, char **argv) {
    const char *sel = argc > 2 ? argv[2] : "all";
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S01") == 0) scn_geometry();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S02") == 0) scn_hidden_zero();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S03") == 0) scn_visible_once();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S04") == 0) scn_pages();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S05") == 0) scn_sleep_lp();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S07") == 0) scn_sync();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S09") == 0) scn_inflight();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S08") == 0) scn_switch();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S11") == 0) scn_lp_rect();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S12") == 0) scn_quicktap();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S13") == 0) scn_results();
    if (strcmp(sel, "all") == 0 || strcmp(sel, "S14") == 0) scn_layout();
    return 0;
}
"""


UI_DRIVER_C = r"""#include "main_env.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
void vTaskDelay(TickType_t t) { (void)t; }
void host_reset(void); void host_touch(int c, const int *x, const int *y); void host_press(int x,int y); void host_emit(int p, const char *n, int x, int y);
void host_sensor(int valid, int x, int y); void host_advance_ms(uint32_t ms); void scan_tick_host(void); void scan_reset_edges_host(void);
void host_tick(void); void host_modal_show_for_host(lv_obj_t *m); void host_toggle_immersive(void); void host_set_raw(int c, const int *x, const int *y);
void host_usb_reset(void);
void host_report_a(const char *step, const char *page_name, int x, int y);
int host_stop_visible(void); int host_projection_invalidated(void); int host_hit_is_stop(int x, int y);
void usb_link_stop_set_status_for_host(const usb_link_stop_status_t *s);
#include "r1_driver.inc"
int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "r1") == 0) {
        return r1_main(argc, argv);
    }
    (void)argc; (void)argv;
    const char *names[3] = {"normal", "immersive", "starting_hardware"};
    for (int page = 0; page < 3; page++) {
        host_reset();
        usb_link_stop_status_t st; memset(&st, 0, sizeof(st)); st.state = FINDER_STOP_IDLE;
        usb_link_stop_set_status_for_host(&st);
        if (page == 1) { host_toggle_immersive(); host_tick(); }
        if (page == 2) { s_startup_ui_visible = true; lv_obj_remove_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN); host_modal_show_for_host(g_startup_modal); lv_obj_add_flag(g_startup_modal, LV_OBJ_FLAG_HIDDEN); }
        host_tick();
        host_report_a("page_set_zero_contacts", names[page], 600, 26);
        host_report_a("tick_zero", names[page], 600, 26);
        host_press(600, 26);
        host_report_a("tick_press_600_26", names[page], 600, 26);
        int z[1] = {0}, w[1] = {0};
        host_touch(0, z, w);
        host_report_a("tick_release", names[page], 600, 26);
    }
    host_reset();
    g_screen_on = false;
    lv_obj_add_flag(g_stop_btn, LV_OBJ_FLAG_HIDDEN);
    host_tick();
    host_press(600, 26);
    printf("{\"probe\":\"A\",\"page\":\"screen_off\",\"step\":\"tick_press_600_26\",\"point\":[600,26],\"visible\":%d,\"hit\":%d,\"trigger_send_calls\":%d,\"projection_invalidated\":%d}\n",
           host_stop_visible(), host_hit_is_stop(600, 26), usb_stop_press_calls, host_projection_invalidated());
    int z[1] = {0}, w[1] = {0};
    host_touch(0, z, w);
    return 0;
}
"""


class R0AUIBehaviourTests(unittest.TestCase):
    """R0-A: a hidden STOP control must never be triggered by raw touch."""

    @classmethod
    def setUpClass(cls):
        cc = _compiler()
        if cc is None:
            raise unittest.SkipTest('no host C compiler available')
        cls._tmp = tempfile.TemporaryDirectory(prefix='phase15r0-ui-')
        base = Path(cls._tmp.name)
        blocks, line_range = _extract_main_stop_code()
        cls.line_range = line_range
        for name, text in blocks.items():
            if name.startswith('_'):
                continue
            (base / (name + '.inc')).write_text(text + '\n', encoding='utf-8')
        scan_src = blocks['stop_scan_block']
        for name, text in [('lv_stub.h', LV_STUB_H), ('lv_stub.c', LV_STUB_C),
                           ('lv_redirect.h', UI_REDIRECT_H), ('main_env.h', MAIN_ENV_H),
                           ('main_env.c', MAIN_ENV_C), ('main_ui_host.c', MAIN_UI_HOST_C),
                           ('ui_driver.c', UI_DRIVER_C), ('shared.c', SHARED_C),
                           ('r1_driver.inc', R1_DRIVER_C),
                           ('open_param.inc', OPEN_PARAM_H)]:
            (base / name).write_text(text, encoding='utf-8')
        # Phase 15R4A-4: the extracted preview_point_allowed calls its two SIM
        # helpers; forward-declare them ahead of the includes that use them.
        fwd = []
        if 'preview_point_hits_control' in blocks:
            fwd.append('static bool preview_point_hits_control(int x, int y);')
        if 'preview_viewport_now' in blocks:
            fwd.append('static bool preview_viewport_now(int *x0, int *y0, int *x1, int *y1);')
        if fwd:
            fwd_text = '\n'.join(fwd) + '\n'
            # main_ui_host.c holds preview_point_allowed and the helpers: put
            # the helpers ahead of it (both SIM helpers precede the gate in
            # main.c).  shared.c only needs the declarations.
            host = base / 'main_ui_host.c'
            host_text = host.read_text(encoding='utf-8')
            anchor = '#include "main_env.h"\n'
            assert anchor in host_text
            helper_text = ''
            if 'preview_viewport_now' in blocks:
                helper_text += blocks['preview_viewport_now'] + '\n'
            if 'preview_point_hits_control' in blocks:
                helper_text += blocks['preview_point_hits_control'] + '\n'
            host.write_text(host_text.replace(anchor, anchor + helper_text + fwd_text, 1), encoding='utf-8')
            shared = base / 'shared.c'
            shared_text = shared.read_text(encoding='utf-8')
            assert anchor in shared_text
            shared.write_text(shared_text.replace(anchor, anchor + fwd_text, 1), encoding='utf-8')
        scan_host = r'''#define UI_NO_LV_REDIRECT 1
#include "freertos/FreeRTOS.h"
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
/* Host-only harness TU: verbatim SIM key-scan task block of main.c.  The
 * page-generation helpers (which the UI TU calls) keep their real names; the
 * scan-task-internal state is prefixed via scan_ns.h so both TUs link and the
 * driver can tick the scan between update_ui frames without threads.  No USB,
 * no device, no serial. */
#include "main_env.h"
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
''' + '#include "scan_ns.h"\n' + scan_src + r'''
void stop_scan_block_reset_for_host(void) {
    s_stop_scan_prev_count = 0;
    s_stop_scan_prev_tick = 0;
    s_stop_scan_prev_gen = 0;
    s_stop_scan_tap_valid = false;
    s_stop_scan_status_valid = false;
    s_stop_scan_status_bits = 0;
}
/* Driver helper: run the REAL scan task body once for the current raw
 * snapshot (the firmware task loops vTaskDelay + this body; here the driver
 * calls it explicitly between UI ticks, no threads).  The body is taken
 * verbatim from main.c stop_scan_tick (it is self-contained; the task's
 * while/vTaskDelay wrapper is not needed to run it single-step). */
void scan_step_host(void)
{
    uint32_t gen = s_stop_touch_gen;
    uint32_t now = lv_tick_get();
    int count = bsp_touch_raw_count();
    if (s_stop_scan_prev_count > 0 && count == s_stop_scan_prev_count &&
        (now - s_stop_scan_prev_tick) >= STOP_SCAN_STALL_MS) {
        s_stop_scan_prev_count = 0;
    }
    if (!g_screen_on || g_wake_swallow || g_stop_layout_pending ||
        g_stop_apply_pending || g_stop_view_hold ||
        !g_stop_view_valid || !g_stop_view.hit_enabled) {
        s_stop_scan_prev_count = 0;
        s_stop_scan_prev_gen = gen;
        s_stop_scan_tap_valid = false;
        s_stop_scan_status_valid = false;
        s_stop_scan_status_bits = 0;
        s_stop_scan_prev_tick = now;
        return;
    }
    stop_scan_drop_stale(gen);
    if (count <= 0) {
        s_stop_scan_prev_count = 0;
    } else {
        int prev = s_stop_scan_prev_count;
        if (prev < 0) prev = 0;
        if (prev > count) prev = count;
        for (int i = prev; i < count && i < FINDER_STOP_TOUCH_MAX; i++) {
            int x = 0, y = 0;
            if (!bsp_touch_raw_point(i, &x, &y)) continue;
            stop_scan_note_press(x, y, now, gen);
        }
        s_stop_scan_prev_count = count;
        s_stop_scan_presses++;
    }
    s_stop_scan_prev_tick = now;
}
void scan_mirror_into_ui(uint32_t tap_tick, uint32_t tap_gen, int tap_valid,
                         uint32_t status_tick, uint32_t status_gen, uint32_t status_bits,
                         int status_valid, int presses);
void scan_mirror_from_ui(uint32_t tap_tick, uint32_t tap_gen, int tap_valid,
                         uint32_t status_tick, uint32_t status_gen, uint32_t status_bits,
                         int status_valid, int presses)
{
    s_stop_scan_tap_tick = tap_tick; s_stop_scan_tap_gen = tap_gen;
    s_stop_scan_tap_valid = tap_valid != 0;
    s_stop_scan_status_tick = status_tick; s_stop_scan_status_gen = status_gen;
    s_stop_scan_status_bits = status_bits; s_stop_scan_status_valid = status_valid != 0;
    s_stop_scan_presses = (uint32_t)presses;
}
void scan_state_flush(void) {
    scan_mirror_into_ui(s_stop_scan_tap_tick, s_stop_scan_tap_gen,
                        s_stop_scan_tap_valid ? 1 : 0, s_stop_scan_status_tick,
                        s_stop_scan_status_gen, s_stop_scan_status_bits,
                        s_stop_scan_status_valid ? 1 : 0, (int)s_stop_scan_presses);
}
void scan_tick_host(void) { scan_step_host(); scan_state_flush(); }
void scan_state_push(void);
void scan_clock_advance(uint32_t ms) {
    scan_state_push();
    s_stop_scan_tap_tick += ms; s_stop_scan_status_tick += ms; s_stop_scan_prev_tick += ms;
    scan_state_flush();
}
/* Host-only instrumentation (not in main.c): a pure read of what the scan
 * task calls on BSP/board objects while it runs; no USB linked in scan TU. */
void stop_scan_block_reset_prev_count(void) {
    uint32_t gen = s_stop_touch_gen;
    uint32_t now = lv_tick_get();
    int count = bsp_touch_raw_count();
    if (s_stop_scan_prev_count > 0 && count == s_stop_scan_prev_count &&
        (now - s_stop_scan_prev_tick) >= STOP_SCAN_STALL_MS) {
        s_stop_scan_prev_count = 0;
    }
    if (!g_screen_on || g_wake_swallow || g_stop_layout_pending ||
        g_stop_apply_pending || g_stop_view_hold ||
        !g_stop_view_valid || !g_stop_view.hit_enabled) {
        s_stop_scan_prev_count = 0;
        s_stop_scan_prev_gen = gen;
        s_stop_scan_tap_valid = false;
        s_stop_scan_status_valid = false;
        s_stop_scan_status_bits = 0;
        s_stop_scan_prev_tick = now;
        return;
    }
    stop_scan_drop_stale(gen);
    if (count <= 0) {
        s_stop_scan_prev_count = 0;
    } else {
        int prev = s_stop_scan_prev_count;
        if (prev < 0) prev = 0;
        if (prev > count) prev = count;
        for (int i = prev; i < count && i < FINDER_STOP_TOUCH_MAX; i++) {
            int x = 0, y = 0;
            if (!bsp_touch_raw_point(i, &x, &y)) continue;
            stop_scan_note_press(x, y, now, gen);
        }
        s_stop_scan_prev_count = count;
        s_stop_scan_presses++;
    }
    s_stop_scan_prev_tick = now;
}
'''
        (base / 'scan_host.c').write_text(scan_host, encoding='utf-8')
        ns_names = ['stop_scan_drop_stale', 'stop_scan_note_press', 'stop_scan_tick',
                    'stop_scan_consume', 'stop_scan_take_stop_tap', 'stop_scan_take_status_mask',
                    'stop_page_generation_bump',
                    's_stop_scan_presses', 's_stop_scan_prev_count', 's_stop_scan_prev_tick',
                    's_stop_scan_prev_gen', 's_stop_scan_tap_tick', 's_stop_scan_tap_gen',
                    's_stop_scan_tap_valid', 's_stop_scan_status_tick', 's_stop_scan_status_gen',
                    's_stop_scan_status_bits', 's_stop_scan_status_valid']
        # Only scan-local names are renamed; page generation functions stay shared
        # Only scan-local FUNCTIONS are renamed; the state variables are
        # shared with the UI TU's generation helpers (same names as main.c).
        local = ['stop_scan_drop_stale', 'stop_scan_note_press', 'stop_scan_tick',
                 's_stop_scan_tap_tick', 's_stop_scan_tap_gen', 's_stop_scan_tap_valid',
                 's_stop_scan_status_tick', 's_stop_scan_status_gen',
                 's_stop_scan_status_bits', 's_stop_scan_status_valid', 's_stop_scan_presses',
                 's_stop_scan_prev_count', 's_stop_scan_prev_tick', 's_stop_scan_prev_gen']
        rename_scanp = {}
        ns_lines = ['#pragma once']
        for n in local:
            alias = rename_scanp.get(n, 'scanx_' + n)
            ns_lines.append('#define %s %s' % (n, alias))
        (base / 'scan_ns.h').write_text('\n'.join(ns_lines) + '\n', encoding='utf-8')
        src_lines = (MAIN / 'main.c').read_text(encoding='utf-8').split('\n')
        st = next(i for i, l in enumerate(src_lines) if l.startswith('#define STOP_SCAN_PERIOD_MS'))
        en = next(i for i, l in enumerate(src_lines) if i > st and l.startswith('static void stop_scan_drop_stale('))
        state_decl = '\n'.join(l for l in src_lines[st:en]
                               if l.startswith('#define STOP_SCAN_') or
                               (l.startswith('static ') and '(' not in l))
        # Scan-task state lives in the scan TU only (renamed via scan_ns.h
        # there); the UI TU reads it only through the generation helpers, which
        # main.c keeps together with the state in one file.
        (base / 'stop_scan_state.inc').write_text(
            '#include "freertos/FreeRTOS.h"\n' + state_decl + '\n', encoding='utf-8')
        # generation helpers + the remembered-edge state they clear, kept
        # together verbatim in the UI TU.  In main.c the key-scan task and
        # these helpers share one static state; the harness runs one process
        # with the scan task in its own TU, so the scan TU mirrors its four
        # remembered values into this UI copy after every step/clock/page
        # change (scan_mirror_from_scan / scan_state_flush host hooks).
        (base / 'ui_generation.inc').write_text(
            '#pragma once\n#include "freertos/FreeRTOS.h"\n'
            + '\n'.join(l for l in state_decl.split('\n') if l.strip())
            + '\n' + '#define stop_page_generation_bump r1_orig_generation_bump\n'
            + blocks['stop_generation'] + '\n'
            + '#undef stop_page_generation_bump\n'
            + 'void scan_state_flush(void);\n'
            + 'static void stop_page_generation_bump(void)\n{\n'
            + '    r1_orig_generation_bump();\n    scan_state_flush();\n}\n'
            + """
void scan_mirror_into_ui(uint32_t tap_tick, uint32_t tap_gen, int tap_valid,
                         uint32_t status_tick, uint32_t status_gen, uint32_t status_bits,
                         int status_valid, int presses)
{
    s_stop_scan_tap_tick = tap_tick; s_stop_scan_tap_gen = tap_gen;
    s_stop_scan_tap_valid = tap_valid != 0;
    s_stop_scan_status_tick = status_tick; s_stop_scan_status_gen = status_gen;
    s_stop_scan_status_bits = status_bits; s_stop_scan_status_valid = status_valid != 0;
    s_stop_scan_presses = (uint32_t)presses;
}
/* Mirror the UI copy (consumed flags) back into the scan TU copy. */
void scan_mirror_from_ui(uint32_t tap_tick, uint32_t tap_gen, int tap_valid,
                         uint32_t status_tick, uint32_t status_gen, uint32_t status_bits,
                         int status_valid, int presses);
void scan_state_push(void) {
    scan_mirror_from_ui(s_stop_scan_tap_tick, s_stop_scan_tap_gen,
                        s_stop_scan_tap_valid ? 1 : 0,
                        s_stop_scan_status_tick, s_stop_scan_status_gen,
                        s_stop_scan_status_bits, s_stop_scan_status_valid ? 1 : 0,
                        (int)s_stop_scan_presses);
}
""", encoding='utf-8')
        shim = base / 'sdk'
        for sub in ('freertos', 'esp', 'mbedtls', 'cJSON', 'tinyusb'):
            (shim / sub).mkdir(parents=True, exist_ok=True)
        (shim / 'sdkconfig.h').write_text('#pragma once\n#define CONFIG_TOUCHUI_FINDER_SIM_STOP 1\n#define CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS 0\n#define CONFIG_TOUCHUI_FINDER_PERF_DIAG 0\n#define CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE 720\n#define CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY 80\n', encoding='utf-8')
        (shim / 'esp_err.h').write_text('#pragma once\n#include <stdint.h>\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_ERR_TIMEOUT 0x107\n', encoding='utf-8')
        (shim / 'freertos' / 'FreeRTOS.h').write_text('#pragma once\n#include <stdint.h>\n#include <stdbool.h>\n#include <stddef.h>\ntypedef void *SemaphoreHandle_t;\ntypedef int BaseType_t;\ntypedef uint32_t TickType_t;\n#define portMAX_DELAY 0xffffffffu\n#define pdTRUE 1\nvoid vTaskDelay(TickType_t t);\n#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))\n', encoding='utf-8')
        (shim / 'freertos' / 'semphr.h').write_text('#pragma once\nTickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait);\nBaseType_t xSemaphoreGive(SemaphoreHandle_t s);\n', encoding='utf-8')
        (base / 'finder_stop.o')
        cmd_fs = list(cc) + ['-std=c11', '-fPIC', '-c', '-I', str(MAIN), str(MAIN / 'finder_stop.c'), '-o', str(base / 'finder_stop.o')]
        r = subprocess.run(cmd_fs, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError(r.stderr + r.stdout)
        r = subprocess.run(list(cc) + _ui_host_compile_flags() + ['-std=gnu17', '-O0', '-I', str(base), '-c', str(base / 'lv_stub.c'), '-o', str(base / 'lv_stub.o')], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError('host UI stub compile failed: ' + r.stderr[-3000:])
        r = subprocess.run(list(cc) + _ui_host_compile_flags() + ['-std=gnu17', '-O0', '-I', str(base), '-I', str(shim), '-I', str(MAIN),
                            '-c', str(base / 'scan_host.c'), '-o', str(base / 'scan_host.o')], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError('scan host compile failed: ' + r.stderr[-3000:])
        def compile_c(src, obj, extra=()):
            cmd = list(cc) + _ui_host_compile_flags() + ['-std=gnu17', '-O0', '-fno-strict-aliasing',
                   '-I', str(base), '-I', str(shim), '-I', str(MAIN)] + list(extra) + [
                   '-c', str(src), '-o', str(obj)]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise AssertionError('%s compile failed: %s' % (Path(src).name, r.stderr[-4000:]))
        for src, obj, extra in [
                (base / 'shared.c', base / 'shared.o', ()),
                (base / 'main_ui_host.c', base / 'main_ui_host.o', ('-include', str(base / 'lv_redirect.h'))),
                (MAIN / 'finder_sync_ui.c', base / 'finder_sync_ui_obs.o',
                 ('-Dfinder_sync_on_stop=r1_real_finder_sync_on_stop',)),
        ]:
            compile_c(src, obj, extra)
        # real finder_stop.c PIC object for BOTH the ctypes fixtures and the harness
        r = subprocess.run(list(cc) + ['-std=c11', '-fPIC', '-c', '-I', str(MAIN), str(MAIN / 'finder_stop.c'), '-o', str(base / 'finder_stop_pic.o')], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise AssertionError(r.stderr + r.stdout)
        compile_c(MAIN / 'finder_stop.c', base / 'finder_stop.o', ())
        compile_c(MAIN / 'finder_obs.c', base / 'finder_obs.o', ())
        # Observable call count for finder_sync_on_stop without changing it:
        # the firmware function is compiled under an internal name and a thin
        # wrapper (identical behaviour) counts and forwards.
        (base / 'wrap_sync.c').write_text(
            'extern void r1_real_finder_sync_on_stop(void *ctx, long long now_ms);\n'
            'extern int sync_on_stop_calls;\n'
            'extern int s_sync_on_stop_total;\n'
            'void finder_sync_on_stop(void *ctx, long long now_ms)\n{\n'
            '    sync_on_stop_calls++; s_sync_on_stop_total++; (void)s_sync_on_stop_total;\n'
            '    r1_real_finder_sync_on_stop(ctx, now_ms);\n}\n', encoding='utf-8')
        cmd = list(cc) + _ui_host_link_flags() + ['-std=gnu17', '-O0', '-fno-strict-aliasing',
               '-I', str(base), '-I', str(shim), '-I', str(MAIN),
               str(base / 'main_ui_host.o'), str(base / 'shared.o'),
               str(base / 'lv_stub.o'), str(base / 'ui_driver.c'),
               str(base / 'scan_host.o'), str(base / 'finder_stop.o'),
               str(base / 'finder_obs.o'),
               str(base / 'finder_sync_ui_obs.o'), str(base / 'wrap_sync.c'),
               '-lm', '-o', str(base / 'ui_r0')]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise AssertionError('host UI harness compile failed: ' + r.stderr[-4000:])
        cls.exe = base / 'ui_r0'
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        import os as _os, shutil as _sh
        if _os.environ.get('PHASE15R1_KEEP_HARNESS'):
            _sh.rmtree(_os.environ['PHASE15R1_KEEP_HARNESS'], ignore_errors=True)
            _sh.copytree(cls._tmp.name, _os.environ['PHASE15R1_KEEP_HARNESS'])
        cls._tmp.cleanup()

    def _run(self):
        # 15R4B-7: 'Stopping\u2026' is printed as UTF-8; decode the pipe as
        # UTF-8 on every host (bufsize=0: the harness writes the line as one
        # block, so a text-mode command prompt or pipe never sees '\n' alone).
        # On Windows a text-mode command prompt may deliver '\r\n'; the
        # harness main also exits on a line holding only whitespace, which
        # is exactly what an LF-only EOF line carries when the C runtime
        # reads it as a lone '\n'.
        stdin_path = self.base / 'stdin_lf.bin'
        stdin_path.write_bytes(b'\r\n' if sys.platform == 'win32' else b'\n')
        with open(stdin_path, 'rb') as stdin_file:
            proc = subprocess.run([str(self.exe)], stdin=stdin_file,
                                  capture_output=True, bufsize=0, timeout=30,
                                  env=_child_env(), **_text_run_kwargs())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        return {row['page'] + ('@%d' % row['point'][0]) if row['page'] == 'normal' else row['page']: row for row in rows}, rows

    def test_r0a_hidden_stop_never_triggers_from_raw_touch(self):
        by_page, rows = self._run()
        _write_evidence('r0a_legacy_trajectory.json', {
            'scenario': 'R0-A hidden hot zone (old behaviour at 15R0 baseline)',
            'probe_point': [600, 26],
            'verbatim_main_c_lines': self.line_range,
            'rows': rows,
        })
        hidden_pages = [by_page['immersive'], by_page['starting_hardware']]
        observed = []
        for row in hidden_pages:
            observed.append({
                'page': row['page'], 'visible': row['visible'], 'hit': row['hit'],
                'trigger_send_calls': row['trigger_send_calls'],
                'projection_invalidated': row['projection_invalidated'],
            })
            # Post-fix criterion: hidden STOP (visible=0) must not trigger a
            # command or clear the solve/projection for the same contact.
            if row['visible'] == 0:
                self.assertEqual(
                    row['trigger_send_calls'], 0,
                    'R0-A defect: page=%s visible=0 but trigger_send_calls=%d '
                    '(projection_invalidated=%d)' % (
                        row['page'], row['trigger_send_calls'],
                        row['projection_invalidated']))
                self.assertEqual(
                    row['projection_invalidated'], 0,
                    'R0-A defect: page=%s visible=0 but projection was cleared' % row['page'])
        # Guard: if the fix makes STOP visible on these pages, visible=1 rows
        # are acceptable provided an actual visible hit triggered it once
        # (visible and trigger consistent); visible=0,trigger=1 is never OK.
        for row in rows:
            if row['page'] == 'screen_off':
                continue
            self.assertFalse(row['visible'] == 0 and row['trigger_send_calls'] > 0,
                             'R0-A defect: visible=0,trigger=1 on %s' % row['page'])

    def test_r0a_normal_page_visible_trigger_is_consistent(self):
        by_page, rows = self._run()
        normal = by_page['normal@600']
        # On the normal page the control is visible; its press must be
        # reported consistently (visible=1, hit=1, one trigger attempt) and
        # the STOP trigger must not be duplicated.
        self.assertEqual(normal['visible'], 1, by_page)
        self.assertEqual(normal['hit'], 1, by_page)
        self.assertEqual(normal['trigger_send_calls'], 1, by_page)


# ===========================================================================
# R0-B: capability misjudgement — default UsbLinkRelay + firmware availability
# ===========================================================================

USB_HARNESS_TU_C = r"""
/* Host-only harness TU: includes the actual firmware/main/usb_link.c and
 * drives it in-process with no-op ESP-IDF shims. Never flashed; no serial
 * port, NVS or real device is opened. */
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <setjmp.h>
#include "esp_err.h"
#include "finder_obs.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "mbedtls/md.h"
#include "mbedtls/sha256.h"
#include "tinyusb_cdc_acm.h"
#include "nvs.h"
#include "nvs_flash.h"
/* The 15R4 host hooks header provides the H_TAKE/H_GIVE/H_DELAY wrappers
 * used by firmware/main/usb_link.c (15R4B: the product now includes it in
 * the HOST_RT_HOOKS section, as the archived 15R4A harness did). */
#include "host_rt_hooks.inc"

/* Host-hook definitions the product's HOST_RT_HOOKS section refers to
 * (observation-only; never called by the decision paths in this stub). */
/* The product's HOST_RT_HOOKS observation section declares its own
 * minimal host task record (struct host_task_hook_s + host_cur_task) and
 * refers to the harness-side observation hooks below.  These are inert
 * no-ops (observation-only; never invoked on the decision paths exercised
 * by this stub harness). */
bool s_host_blocking_enabled = false;
void usb_link_host_set_blocking(bool enabled) { s_host_blocking_enabled = enabled; }
void host_tx_note_tag(const char *tag) { (void)tag; }
void host_tx_stop_sent_hook(int task_id, int seq) { (void)task_id; (void)seq; }
void host_chain_add_ev(int kind, int a, int b) { (void)kind; (void)a; (void)b; }
void host_tx_frame_hook(void) {}
void host_rx_frame_hook(const uint8_t *payload, size_t len) { (void)payload; (void)len; }
void host_echo_shadow_add(const void *payload, size_t len) { (void)payload; (void)len; }
void host_task_enter(void) {}
void host_task_rx_wait(void) {}
BaseType_t host_take(SemaphoreHandle_t s, TickType_t wait) { (void)s; (void)wait; return pdTRUE; }
BaseType_t host_give(SemaphoreHandle_t s) { (void)s; return pdTRUE; }
void host_delay(TickType_t ticks) { (void)ticks; }
void host_link_idle_hook(void) {}
void host_exec_hook(int cap_tx, const char *kind) { (void)cap_tx; (void)kind; }
int host_cap_tx_fault_consume(int *out) { if (out != NULL) *out = 0; return 0; }
int host_gate_gate_waiting = 0;
long host_stop_enter_started = 0;
long host_stop_enter_with_wait = 0;
long host_stop_task_entered = 0;
void host_stop_note_params(const char *id, const char *dev, uint32_t gen, uint16_t seq, const char *key)
{ (void)id; (void)dev; (void)gen; (void)seq; (void)key; }
void host_note_stop_sem(SemaphoreHandle_t sem) { (void)sem; }
int64_t host_now_ms(void) { return 0; }
long host_rx_reads = 0;
int host_gate_resp_wait(SemaphoreHandle_t s, TickType_t ticks, int *timed_out)
{ (void)s; (void)ticks; if (timed_out != NULL) *timed_out = 1; return 0; }
void host_tx_lock_busy_hook(int priority) { (void)priority; }
void host_tx_priority_wait_hook(void) {}
void host_tx_service_try_hook(void) {}
void host_fx_backoff_hook(uint16_t seq) { (void)seq; }
int host_task_id_of(void) { return -1; }
/* 15R4B-3: the product STOP reply path stamps its handler/apply points
 * through this host hook under HOST_RT_HOOKS (inert here: the stub harness
 * never runs the product STOP handler) */
void host_reply_stamp(int id, int arg) { (void)id; (void)arg; }

static int64_t g_now_us = 1000000;
void host_set_now_us(int64_t v) { g_now_us = v; }
int64_t esp_timer_get_time(void) { return g_now_us; }
static uint8_t g_rng[1024];
static size_t g_rng_pos = 0;
static bool g_rng_seeded = false;
void esp_fill_random(void *buf, size_t len) {
    if (!g_rng_seeded) {
        /* Deterministic non-repeating stream (xorshift64) for the harness:
         * the real device uses the hardware RNG. */
        uint64_t x = 0x9e3779b97f4a7c15ULL;
        g_rng_seeded = true;
        for (size_t i = 0; i < sizeof(g_rng); i++) {
            x ^= x << 13; x ^= x >> 7; x ^= x << 17;
            g_rng[i] = (uint8_t)(x & 0xFF);
        }
        g_rng_pos = 0;
    }
    uint8_t *out = (uint8_t *)buf;
    for (size_t i = 0; i < len; i++) {
        out[i] = g_rng[g_rng_pos % sizeof(g_rng)];
        g_rng_pos++;
    }
}
void *heap_caps_calloc(size_t n, size_t size, uint32_t caps) { (void)caps; return calloc(n, size); }
void *heap_caps_malloc(size_t size, uint32_t caps) { (void)caps; return malloc(size); }
static int g_sem_dummy;
/* Host-side semaphore model: each create returns a distinct token with a
 * count (mutexes start taken/free = 1 so take succeeds), binary semaphores
 * start empty (0) and a blocking take returns pdFALSE: the harness cannot
 * wait, so a blocking request (capability negotiation) behaves like a
 * request whose reply has not arrived yet while its pending marker is
 * already set.  Giving wakes the next blocking take.  This mirrors the
 * firmware's real "request in flight" state so a late RESP can still bind. */
typedef struct { int kind; int count; int blocking_waiters; } host_sem_t;
static host_sem_t g_sems[64];
static int g_sem_next = 0;
SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s) {
    (void)s;
    host_sem_t *h = &g_sems[g_sem_next % 64];
    h->kind = 0; h->count = 0; h->blocking_waiters = 0;
    g_sem_next++;
    return (SemaphoreHandle_t)h;
}
SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s) {
    (void)s;
    host_sem_t *h = &g_sems[g_sem_next % 64];
    h->kind = 1; h->count = 1; h->blocking_waiters = 0;
    g_sem_next++;
    return (SemaphoreHandle_t)h;
}
TickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait) {
    host_sem_t *h = (host_sem_t *)s;
    if (h == NULL) return pdTRUE;
    if (h->count > 0) { h->count--; return pdTRUE; }
    /* A blocking wait (finite timeout or portMAX_DELAY on a real task):
     * the host cannot block, so report "not taken yet". */
    if (wait == portMAX_DELAY || wait > 0) {
        h->blocking_waiters++;
        return pdFALSE;
    }
    return pdFALSE;
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t s) {
    host_sem_t *h = (host_sem_t *)s;
    if (h == NULL) return pdTRUE;
    if (h->kind == 1) { h->count = 1; return pdTRUE; }
    if (h->count == 0) { h->count = 1; }
    return pdTRUE;
}
TaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, StackType_t *stackbuf, StaticTask_t *tcb) { (void)fn;(void)name;(void)stack;(void)arg;(void)prio;(void)stackbuf;(void)tcb; return &g_sem_dummy; }
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out, int core) { (void)fn;(void)name;(void)stack;(void)arg;(void)prio;(void)core; if (out) *out = &g_sem_dummy; return pdPASS; }
void vTaskDelay(TickType_t ticks) { (void)ticks; }
TickType_t xTaskGetTickCount(void) { return (TickType_t)(g_now_us / 1000); }
void vTaskDelete(TaskHandle_t h) { (void)h; }
static uint8_t g_nvs_secret[32];
static bool g_nvs_secret_ok = false;
esp_err_t nvs_flash_init(void) { return ESP_OK; }
esp_err_t nvs_flash_erase(void) { return ESP_OK; }
esp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h) { (void)ns;(void)mode; if (h) *h = 0; return ESP_OK; }
esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *out, size_t *len) { (void)h;(void)k;(void)out;(void)len; return ESP_ERR_NVS_NOT_FOUND; }
esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) { (void)h;(void)k;(void)v; return ESP_OK; }
esp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *out, size_t *len)
{ (void)h;(void)k; if (!g_nvs_secret_ok) return ESP_ERR_NVS_NOT_FOUND; if (out) memcpy(out, g_nvs_secret, 32); if (len) *len = 32; return ESP_OK; }
esp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t len) { (void)h;(void)k;(void)v;(void)len; return ESP_OK; }
esp_err_t nvs_erase_key(nvs_handle_t h, const char *k) { (void)h;(void)k; return ESP_OK; }
esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
void nvs_close(nvs_handle_t h) { (void)h; }
esp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out) { (void)itf;(void)buf;(void)len; if (out) *out = 0; return ESP_ERR_TIMEOUT; }
static int g_tx_bytes = 0;
static int g_tx_frames = 0;
static int g_tx_stopable_frames = 0;
static bool g_tx_capture = true;
static uint8_t g_last_tx[8192];
static size_t g_last_tx_len = 0;
static uint8_t g_tx_log[8192];
static size_t g_tx_log_len = 0;
size_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *data, size_t size) {
    (void)itf;
    g_tx_bytes += (int)size;
    if (g_tx_capture && size < sizeof(g_last_tx)) {
        memcpy(g_last_tx, data, size); g_last_tx_len = size;
    }
#if 1 /* Phase 15R4A-2 host harness (SIM-enabled legacy harness build) */
    /* the challenge TX service writes the real
     * frame body (device-id length prefix + JSON), while this host TU prints
     * the TX body as JSON text.  Strip the raw length prefix here so the
     * NEGOTIATE/TX commands keep printing parseable JSON (host-only). */
    if (size > 40 && data[size - 1] == 0 && data[size - 2] == '}' &&
        strstr((const char *)data, "host.diagnostics") != NULL &&
        strstr((const char *)data, "finder_sim_challenge") != NULL) {
        /* host-only: print the JSON body (find the first '{' after the
         * raw/COBS-encoded device-id length prefix) */
        for (size_t k = 0; k + 2 < size; k++) {
            if (data[k] == '{' && data[k + 1] == '"') {
                data += k;
                size -= k;
                break;
            }
        }
    }
#endif
    if (g_tx_log_len + size < sizeof(g_tx_log)) {
        memcpy(g_tx_log + g_tx_log_len, data, size);
        g_tx_log_len += size;
    }
    return size;
}
esp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned timeout_ticks) { (void)itf;(void)timeout_ticks; return ESP_OK; }
/* Real SHA-256 for the host-side firmware harness (identical to mbedtls on
 * the board); the production firmware still uses mbedtls. */
typedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t n; } host_sha256_t;
static uint32_t host_rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
static void host_sha256_block(host_sha256_t *c, const uint8_t *p) {
    static const uint32_t K[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u};
    uint32_t w[64];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[i*4]<<24)|((uint32_t)p[i*4+1]<<16)|((uint32_t)p[i*4+2]<<8)|p[i*4+3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = host_rotr(w[i-15],7)^host_rotr(w[i-15],18)^(w[i-15]>>3);
        uint32_t s1 = host_rotr(w[i-2],17)^host_rotr(w[i-2],19)^(w[i-2]>>10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    uint32_t a=c->h[0],b=c->h[1],cc=c->h[2],d=c->h[3],e=c->h[4],f=c->h[5],g=c->h[6],h=c->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = host_rotr(e,6)^host_rotr(e,11)^host_rotr(e,25);
        uint32_t ch = (e&f)^(~e&g);
        uint32_t t1 = h + S1 + ch + K[i] + w[i];
        uint32_t S0 = host_rotr(a,2)^host_rotr(a,13)^host_rotr(a,22);
        uint32_t maj = (a&b)^(a&cc)^(b&cc);
        uint32_t t2 = S0 + maj;
        h=g; g=f; f=e; e=d+t1; d=cc; cc=b; b=a; a=t1+t2;
    }
    c->h[0]+=a;c->h[1]+=b;c->h[2]+=cc;c->h[3]+=d;c->h[4]+=e;c->h[5]+=f;c->h[6]+=g;c->h[7]+=h;
}
static void host_sha256_init(host_sha256_t *c) {
    c->h[0]=0x6a09e667u;c->h[1]=0xbb67ae85u;c->h[2]=0x3c6ef372u;c->h[3]=0xa54ff53au;
    c->h[4]=0x510e527fu;c->h[5]=0x9b05688cu;c->h[6]=0x1f83d9abu;c->h[7]=0x5be0cd19u;
    c->len=0;c->n=0;
}
static void host_sha256_update(host_sha256_t *c, const uint8_t *in, size_t len) {
    c->len += len;
    while (len > 0) {
        size_t take = 64 - c->n; if (take > len) take = len;
        memcpy(c->buf + c->n, in, take); c->n += take; in += take; len -= take;
        if (c->n == 64) { host_sha256_block(c, c->buf); c->n = 0; }
    }
}
static void host_sha256_finish(host_sha256_t *c, uint8_t out[32]) {
    uint64_t bits = c->len * 8;
    uint8_t pad[72]; size_t pl = 0;
    pad[pl++] = 0x80;
    while (((c->len + pl) % 64) != 56) pad[pl++] = 0;
    for (int i = 7; i >= 0; i--) pad[pl++] = (uint8_t)(bits >> (i * 8));
    host_sha256_update(c, pad, pl);
    for (int i = 0; i < 8; i++) {
        out[i*4] = (uint8_t)(c->h[i] >> 24); out[i*4+1] = (uint8_t)(c->h[i] >> 16);
        out[i*4+2] = (uint8_t)(c->h[i] >> 8); out[i*4+3] = (uint8_t)c->h[i];
    }
}
void mbedtls_sha256_init(mbedtls_sha256_context *ctx) { host_sha256_init((host_sha256_t *)ctx); }
void mbedtls_sha256_free(mbedtls_sha256_context *ctx) { (void)ctx; }
int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224) { (void)is224; host_sha256_init((host_sha256_t *)ctx); return 0; }
int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *in, size_t ilen) { host_sha256_update((host_sha256_t *)ctx, in, ilen); return 0; }
int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char *out) { host_sha256_finish((host_sha256_t *)ctx, out); return 0; }
int mbedtls_sha256(const unsigned char *in, size_t len, unsigned char *out, int is224) { host_sha256_t ctx; (void)is224; host_sha256_init(&ctx); host_sha256_update(&ctx, in, len); host_sha256_finish(&ctx, out); return 0; }
const mbedtls_md_info_t *mbedtls_md_info_from_type(int type) { (void)type; return NULL; }
int mbedtls_md_setup(mbedtls_md_context_t *ctx, const mbedtls_md_info_t *info, int hmac) { (void)ctx;(void)info;(void)hmac; return 0; }
int mbedtls_md_hmac_starts(mbedtls_md_context_t *ctx, const unsigned char *key, size_t klen) { (void)ctx;(void)key;(void)klen; return 0; }
int mbedtls_md_hmac_update(mbedtls_md_context_t *ctx, const unsigned char *in, size_t ilen) { (void)ctx;(void)in;(void)ilen; return 0; }
int mbedtls_md_hmac_finish(mbedtls_md_context_t *ctx, unsigned char *out) { (void)ctx; memset(out, 0, 32); return 0; }
void mbedtls_md_free(mbedtls_md_context_t *ctx) { (void)ctx; }

#include "usb_link.c"

/* USB wire frame builder for the host peer. Uses the firmware's own CRC32
 * and COBS encoder directly (same TU, stateless) so the wire frame is byte
 * identical to what the real relay would send; the REAL firmware
 * handle_payload then verifies CRC/tag and parses every field. No firmware
 * validation logic is stubbed. */
/* Real HMAC-SHA256 (first TAG_LEN bytes) with the firmware s_secret. */
static void host_hmac_tag(const uint8_t *data, size_t len, uint8_t out[TAG_LEN]);
static void host_hmac_tag_key(const uint8_t *key, size_t klen, const uint8_t *data, size_t len, uint8_t out[TAG_LEN]);
static void host_hmac_tag_key(const uint8_t *key, size_t klen,
                              const uint8_t *data, size_t len,
                              uint8_t out[TAG_LEN]) {
    host_sha256_t c;
    uint8_t kb[64], ipad[64], opad[64], inner[32], digest[32];
    memset(kb, 0, sizeof(kb));
    if (klen > sizeof(kb)) {
        host_sha256_init(&c);
        host_sha256_update(&c, key, klen);
        host_sha256_finish(&c, kb);
    } else {
        memcpy(kb, key, klen);
    }
    for (int i = 0; i < 64; i++) { ipad[i] = kb[i] ^ 0x36; opad[i] = kb[i] ^ 0x5c; }
    host_sha256_init(&c);
    host_sha256_update(&c, ipad, 64);
    host_sha256_update(&c, data, len);
    host_sha256_finish(&c, inner);
    host_sha256_init(&c);
    host_sha256_update(&c, opad, 64);
    host_sha256_update(&c, inner, 32);
    host_sha256_finish(&c, digest);
    memcpy(out, digest, TAG_LEN);
}
static void host_hmac_tag(const uint8_t *data, size_t len, uint8_t out[TAG_LEN]) {
    host_hmac_tag_key(s_secret, sizeof(s_secret), data, len, out);
}
static size_t host_build_frame(uint8_t type, uint16_t seq, uint8_t flags,
                               const uint8_t *body, size_t body_len,
                               uint8_t *raw_out, uint8_t *wire_out) {
    raw_out[0] = type;
    put_u16(raw_out + 1, seq);
    raw_out[3] = flags;
    memcpy(raw_out + HEADER_LEN, body, body_len);
    size_t n = HEADER_LEN + body_len;
    if (flags & LINK_FLAG_AUTH) {
        /* Real HMAC-SHA256 tag keyed with the firmware secret (same bytes
         * the device holds in s_secret) so signed frames pass the firmware
         * tag check in the harness. */
        host_hmac_tag(raw_out, n, raw_out + n);
        n += TAG_LEN;
    }
    put_u32(raw_out + n, crc32_ieee(raw_out, n));
    n += CRC_LEN;
    size_t w = cobs_encode(raw_out, n, wire_out);
    wire_out[w++] = 0;
    return n;
}
static void ensure_rx_text(void) {
    if (s_rx_text == NULL) s_rx_text = calloc(1, LINK_RESP_BODY_MAX);
}
/* Feed one frame through the real handle_payload with the raw payload
 * (header + body + [tag] + CRC); the firmware decoder verified it above. */
static void host_feed(const char *json, uint16_t seq, uint8_t flags) {
    static uint8_t raw[8192], wire[8400], payload[8192];
    ensure_rx_text();
    size_t n = host_build_frame(LINK_TYPE_RESP, seq, flags,
                                (const uint8_t *)json, strlen(json), raw, wire);
    size_t encoded = 0;
    while (encoded < sizeof(wire) && wire[encoded] != 0) encoded++;
    size_t plen = sizeof(payload);
    int rc = cobs_decode(wire, encoded, payload, &plen);
    if (rc != 0 || plen != n || memcmp(payload, raw, n) != 0) {
        fprintf(stderr, "host_feed: COBS roundtrip failed rc=%d plen=%zu n=%zu\n",
                rc, plen, n);
        return;
    }
    link_rx_timing_t timing; memset(&timing, 0, sizeof(timing));
    handle_payload(payload, plen, &timing);
}
/* Phase 15R3: a properly framed RESP whose authentication tag is wrong
 * (computed with a different key); the firmware tag check must reject it. */
static void host_feed_tagfail(uint8_t type, uint16_t seq, const char *json) {
    static uint8_t raw[8192], wire[8400], payload[8192];
    ensure_rx_text();
    size_t body_len = strlen(json);
    raw[0] = type;
    put_u16(raw + 1, seq);
    raw[3] = LINK_FLAG_AUTH;
    memcpy(raw + HEADER_LEN, json, body_len);
    size_t n = HEADER_LEN + body_len;
    uint8_t saved[32];
    memcpy(saved, s_secret, 32);
    for (int i = 0; i < 32; i++) s_secret[i] ^= 0x5A;
    host_hmac_tag(raw, n, raw + n);
    memcpy(s_secret, saved, 32);
    n += TAG_LEN;
    put_u32(raw + n, crc32_ieee(raw, n));
    n += CRC_LEN;
    size_t w = cobs_encode(raw, n, wire);
    wire[w++] = 0;
    size_t encoded = 0;
    while (encoded < sizeof(wire) && wire[encoded] != 0) encoded++;
    size_t plen = sizeof(payload);
    int rc = cobs_decode(wire, encoded, payload, &plen);
    if (rc != 0 || plen != n) return;
    link_rx_timing_t timing; memset(&timing, 0, sizeof(timing));
    handle_payload(payload, plen, &timing);
}
/* Send options */
static int g_send_hello = 0;
static int g_send_stop = 0;
static int g_other_writes = 0;
static jmp_buf g_abort;
static bool host_should_send_hello(void) { return g_send_hello != 0; }
static finder_tx_result_t host_send_frame(uint8_t type, uint16_t seq, uint8_t flags,
        const uint8_t *body, size_t len, bool auth, bool priority) {
    (void)flags; (void)auth;
    g_tx_frames++;
    if (type == LINK_TYPE_HELLO) { g_send_hello++; }
    else if (type == LINK_TYPE_REQ) {
        /* STOP/Sync requests are the only REQ frames issued with priority. */
        if (priority) g_send_stop++; else g_other_writes++;
    }
    return FINDER_TX_OK;
}
/* options are read right before the frame send; allow the harness to choose
 * whether the stop worker really transmits. */
static void print_status(const char *tag)
{
    usb_link_stop_status_t st;
    usb_link_stop_status(&st);
    printf("%s avail=%d active=%d state=%d gen=%u link_state=%d tx_bytes=%d "
           "hello_frames=%d stop_frames=%d other_req_frames=%d\n",
           tag, (int)usb_link_stop_available(), (int)usb_link_stop_active(),
           (int)st.state, (unsigned)st.generation, (int)usb_link_state(), g_tx_bytes,
           g_send_hello, g_send_stop, g_other_writes);
    fflush(stdout);
}
int main(void)
{
    char line[8192];
    memset(g_nvs_secret, 0x33, sizeof(g_nvs_secret));
    g_nvs_secret_ok = true;
    if (getenv("PHASE15R2_SECRET") != NULL) {
        const char *hx = getenv("PHASE15R2_SECRET");
        if (strlen(hx) == 64) {
            for (int i = 0; i < 32; i++) {
                unsigned v = 0;
                if (sscanf(hx + i * 2, "%2x", &v) == 1) g_nvs_secret[i] = (uint8_t)v;
            }
        }
    }
    usb_link_start();
    snprintf(s_device_id, sizeof(s_device_id), "phase15r0-sim-device-0001");
    if (getenv("PHASE15R2_DEVICE_ID") != NULL &&
        strlen(getenv("PHASE15R2_DEVICE_ID")) < sizeof(s_device_id)) {
        snprintf(s_device_id, sizeof(s_device_id), "%s",
                 getenv("PHASE15R2_DEVICE_ID"));
    }
    memcpy(s_secret, g_nvs_secret, 32);
    s_has_secret = true;
    s_has_secret = true;
    g_send_hello = 0; g_send_stop = 0; g_other_writes = 0;
    s_stop_task_handle = &g_sem_dummy; /* host: never run the worker task */
    while (fgets(line, sizeof(line), stdin)) {
        line[strcspn(line, "\r\n")] = 0;
        /* 15R4B-7: an empty line is EOF from an LF-only stdin (Windows CRLF
         * translation): the harness main exits, never an implicit press. */
        if (line[0] == 0 || strspn(line, " \t") == strlen(line)) break;
        if (strncmp(line, "HELLO ", 6) == 0) {
            uint16_t seq = 0;
            char *sp = strchr(line + 6, ' ');
            if (sp) { *sp = 0; seq = (uint16_t)atoi(sp + 1); }
            char *json = sp ? sp + 1 : line + 6;
            g_send_hello = 0;
            s_pending_hello_seq = seq;
            s_has_secret = false; /* HELLO reply is unauthenticated when unpaired */
            host_feed(json, seq, 0);
            s_has_secret = true;
            print_status("hello");
        } else if (strcmp(line, "PRESS") == 0) {
            /* Model the real worker sending a priority STOP request when the
             * press actually starts one (the worker task itself is NOT run,
             * so no timeout task and no real transmit happen). */
            g_send_stop = 0;
            int r = (int)usb_link_stop_press();
            printf("press=%d\n", r);
            if (r && s_stop_ctx.active && s_stop_ctx.state == FINDER_STOP_REQUESTED) {
                g_send_stop++;
            }
            print_status("after_press");
        } else if (strncmp(line, "RESP ", 5) == 0) {
            /* RESP seq json */
            char *sp1 = strchr(line + 5, ' ');
            if (sp1) {
                *sp1 = 0;
                uint16_t seq = (uint16_t)atoi(line + 5);
                host_feed(sp1 + 1, seq, LINK_FLAG_AUTH);
            }
            print_status("after_resp");
        } else if (strcmp(line, "STATUS") == 0) {
            print_status("status");
        } else if (strcmp(line, "NEGOTIATE") == 0) {
            /* run one background negotiation attempt (link task function)
             * and print the last transmitted REQ frame decoded as JSON */
            g_tx_log_len = 0;
            g_last_tx_len = 0;
            /* Deterministic harness clock for the opaque transport epoch:
             * tests set TIME 1000 first, so the challenge epoch is 1000 and
             * the relay (whose transport epoch is not injectable) receives
             * the challenge over the real signed path with its matching
             * connection epoch substituted below.  The firmware under test
             * has no clock-dependent capability logic beyond echo seq. */
            usb_link_sim_cap_negotiate();
            /* Phase 15R4A-2: a challenge is registered first (QUEUED); the
             * single TX is then served by the challenge TX service (the STOP
             * worker's TX slot).  The host TU has no running worker task, so
             * the command drives that service step directly. */
            usb_link_sim_cap_tx_service(0);
            if (g_tx_log_len > 1) {
                static uint8_t raw[8192];
                size_t enc = g_tx_log_len;
                while (enc > 0 && g_tx_log[enc - 1] == 0) enc--;
                size_t dec = sizeof(raw);
                if (cobs_decode(g_tx_log, enc, raw, &dec) == 0) {
                    size_t body_len = dec - HEADER_LEN - TAG_LEN - CRC_LEN;
                    printf("tx type=%u seq=%u json=%.*s\n",
                           (unsigned)raw[0], (unsigned)get_u16(raw + 1),
                           (int)body_len,
                           (const char *)(raw + HEADER_LEN));
                }
            }
            print_status("after_negotiate");
        } else if (strncmp(line, "TIME ", 5) == 0) {
            host_set_now_us(atoll(line + 5) * 1000);
            printf("time=%lld\n", (long long)(g_now_us / 1000));
            fflush(stdout);
        } else if (strcmp(line, "TX") == 0) {
            if (g_last_tx_len > 1) {
                static uint8_t raw[8192];
                size_t enc = g_last_tx_len;
                while (enc > 0 && g_last_tx[enc - 1] == 0) enc--;
                size_t dec = sizeof(raw);
                if (cobs_decode(g_last_tx, enc, raw, &dec) == 0 &&
                    dec > HEADER_LEN + TAG_LEN + CRC_LEN) {
                    size_t body_len = dec - HEADER_LEN - TAG_LEN - CRC_LEN;
                    printf("tx type=%u seq=%u json=%.*s\n",
                           (unsigned)raw[0], (unsigned)get_u16(raw + 1),
                           (int)body_len, (const char *)(raw + HEADER_LEN));
                    fflush(stdout);
                }
            }
        } else if (strcmp(line, "CAP") == 0) {
            usb_link_sim_capability_t cap;
            usb_link_sim_capability(&cap);
            printf("cap stop=%d sync=%d gen=%lu stopped=%d\n",
                   (int)cap.stop, (int)cap.sync,
                   (unsigned long)usb_link_link_generation(),
                   (int)s_cap_stop);
            fflush(stdout);
        } else if (strcmp(line, "STOP_TX") == 0) {
            /* Model the real stop worker's request formatting for the active
             * FINDER_STOP_REQUESTED context (the worker task itself is not
             * run in the host harness).  Prints the exact STOP document the
             * firmware would send (finder_stop_format_request_ex incl. the
             * bound finder_sim_version/finder_sim_request). */
            char stop_id[FINDER_STOP_ID_BUF];
            char sess[FINDER_STOP_SESSION_BUF];
            char stkey[FINDER_STOP_ID_BUF];
            uint32_t lgen = 0;
            bool have = false;
            xSemaphoreTake(s_stop_lock, portMAX_DELAY);
            if (s_stop_ctx.active &&
                s_stop_ctx.state == FINDER_STOP_REQUESTED) {
                snprintf(stop_id, sizeof(stop_id), "%s", s_stop_ctx.stop_id);
                snprintf(sess, sizeof(sess), "%s", s_stop_ctx.session_id);
                lgen = s_stop_ctx.link_generation;
                snprintf(stkey, sizeof(stkey), "%s", s_stop_frame_key);
                have = true;
            }
            xSemaphoreGive(s_stop_lock);
            static char stop_doc[1024];
            size_t n = have ? finder_stop_format_request_ex(
                stop_doc, sizeof(stop_doc), s_device_id, stop_id, sess,
                lgen, stkey) : 0;
            printf("stop_tx have=%d len=%zu dev=%s sid=%s sess=%s key=%s json=%s\n",
                   (int)have, n, s_device_id, stop_id, sess, stkey,
                   n > 0 ? stop_doc : "");
            fflush(stdout);
        } else if (strncmp(line, "OBSINIT ", 8) == 0) {
            /* OBSINIT <build-id> <boot_reason> <now_ms> */
            char build[24] = "harness";
            unsigned reason = 0;
            long long now_ms = 0;
            sscanf(line + 8, "%23s %u %lld", build, &reason, &now_ms);
            finder_obs_init(build, (uint32_t)reason, (int64_t)now_ms);
            printf("obsinit ok\n");
            fflush(stdout);
        } else if (strcmp(line, "OBS") == 0) {
            static char obs_json[8192];
            size_t olen = finder_obs_summary_json(obs_json, sizeof(obs_json),
                                                  esp_timer_get_time() / 1000);
            printf("obs json=%s\n", olen > 0 ? obs_json : "{}");
            fflush(stdout);
        } else if (strcmp(line, "CAPDBG") == 0) {
            printf("capdbg seq=%u key=%d epoch=%u session=%d hassec=%d\n",
                   (unsigned)s_cap_diag_seq, (int)(s_cap_frame_key[0] != 0),
                   (unsigned)s_cap_epoch, (int)(s_cap_session_id[0] != 0),
                   (int)s_has_secret);
            fflush(stdout);
        } else if (strcmp(line, "LINK_DOWN") == 0) {
            usb_link_stop_note_link_down("test_down");
            print_status("after_down");
        } else if (strncmp(line, "AUTHFAIL ", 9) == 0) {
            host_feed(line + 9, 77, LINK_FLAG_AUTH);
            print_status("after_authfail");
        } else if (strncmp(line, "TAGFAIL ", 8) == 0) {
            /* TAGFAIL type seq json : valid JSON text but a bad frame tag. */
            char *sp1 = strchr(line + 8, ' ');
            if (sp1) {
                *sp1 = 0;
                uint8_t ftype = (uint8_t)atoi(line + 8);
                uint16_t fseq = (uint16_t)atoi(sp1 + 1);
                host_feed_tagfail(ftype, fseq, sp1 + 1);
            }
            print_status("after_tagfail");
        } else if (strncmp(line, "PLAINRESP ", 10) == 0) {
            /* PLAINRESP seq json : RESP without the AUTH flag (drops at
             * the flag check; must not change the current operation). */
            char *sp1 = strchr(line + 10, ' ');
            if (sp1) {
                *sp1 = 0;
                host_feed(sp1 + 1, (uint16_t)atoi(line + 10), 0);
            }
            print_status("after_plain");
        } else if (strcmp(line, "UIOBS") == 0) {
            usb_link_stop_ui_observed(0);
            print_status("after_uio");
        } else if (strncmp(line, "UIOBS ", 6) == 0) {
            usb_link_stop_ui_observed((uint32_t)strtoul(line + 6, NULL, 10));
            print_status("after_uio");
        } else if (strcmp(line, "CTX") == 0) {
            usb_link_stop_status_t stx;
            usb_link_stop_status(&stx);
            xSemaphoreTake(s_stop_lock, portMAX_DELAY);
            printf("ctx state=%d active=%d final=%d has_final=%d gen=%u "
                   "req_ms=%lld deadline_ms=%lld accept_ms=%lld "
                   "reason=%s seq=%u link_gen=%lu\n",
                   (int)s_stop_ctx.state, (int)(s_stop_ctx.active != 0),
                   (int)s_stop_ctx.final_state, (int)(s_stop_ctx.has_final != 0),
                   (unsigned)s_stop_ctx.generation,
                   (long long)s_stop_ctx.requested_ms,
                   (long long)s_stop_ctx.deadline_ms,
                   (long long)s_stop_ctx.accept_ms, s_stop_ctx.reason,
                   (unsigned)s_stop_ctx.seq,
                   (unsigned long)s_stop_ctx.link_generation);
            fflush(stdout);
            xSemaphoreGive(s_stop_lock);
        } else if (strcmp(line, "QUIT") == 0) {
            break;
        }
    }
    return 0;
}
"""




# 15R4B-3: single process-wide build directory for the r0 host USB harness.
_USB_BUILD_LOCK = threading.Lock()
_USB_BUILD_STATE = {'dir': None}
# 15R4B-7: last probe result of _usb_harness_check (None = the exe ran)
_USB_PROBE_ERROR = {'msg': None}


def _usb_probe_error():
    return _USB_PROBE_ERROR['msg']


def _usb_path_parts():
    '''Windows: PATH entries for host harness children (MinGW runtime dirs
    first; same rule as the bench fixture loader).'''
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    _saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = _saved
    return module.env_with_windows_cc({'PATH': ''})['PATH'].split(os.pathsep)


def _usb_build_dir():
    import atexit
    import shutil
    if _USB_BUILD_STATE['dir'] is None:
        d = tempfile.mkdtemp(prefix='phase15r0-usb-')
        _USB_BUILD_STATE['dir'] = d

        def _rm(dirname=d):
            shutil.rmtree(dirname, True)
        # registered while objects are alive: runs last-in-first-out before
        # any weakref finalizer of earlier-registered objects; the directory
        # is not held by a TemporaryDirectory object at all
        atexit.register(_rm)
    return _USB_BUILD_STATE['dir']


def _compile_usb_harness(test, cc, base):
    (base / 'usb_harness_tu.c').write_text(USB_HARNESS_TU_C, encoding='utf-8')
    shim = base / 'shim'
    for sub in ('freertos', 'esp', 'tinyusb', 'mbedtls', 'cJSON'):
        (shim / sub).mkdir(parents=True, exist_ok=True)
    hooks = ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame' / 'host_rt_hooks.inc'
    test.assertTrue(hooks.is_file(), 'host_rt_hooks.inc fixture missing')
    # the product's H_TAKE/H_GIVE/H_DELAY wrappers come from the host
    # hooks header (included by the harness TU before the product source)
    (shim / 'host_rt_hooks.inc').write_text(hooks.read_text(encoding='utf-8'), encoding='utf-8')
    (shim / 'esp_err.h').write_text('#pragma once\n#include <stdint.h>\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_ERR_TIMEOUT 0x107\n#define ESP_ERR_NVS_NOT_FOUND 0x1102\n#define ESP_ERR_NVS_NO_FREE_PAGES 0x110d\n#define ESP_ERR_NVS_NEW_VERSION_FOUND 0x1110\n#define ESP_ERR_NO_MEM 0x101\n#define ESP_ERR_INVALID_ARG 0x102\n#define ESP_ERR_INVALID_STATE 0x103\n#define ESP_ERR_INVALID_SIZE 0x104\n#define ESP_ERR_NOT_FINISHED 0x10C\n#define ESP_FAIL -1\n', encoding='utf-8')
    (shim / 'sdkconfig.h').write_text('#pragma once\n#define CONFIG_TOUCHUI_FINDER_SIM_STOP 1\n#define CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS 0\n#define CONFIG_TOUCHUI_FINDER_PERF_DIAG 0\n#define CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE 720\n#define CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY 72\n', encoding='utf-8')
    (shim / 'freertos' / 'FreeRTOS.h').write_text('#pragma once\n#include <stdint.h>\n#include <stdbool.h>\n#include <stddef.h>\ntypedef void *SemaphoreHandle_t;\ntypedef int BaseType_t;\ntypedef void *TaskHandle_t;\ntypedef uint32_t TickType_t;\ntypedef void (*TaskFunction_t)(void *);\ntypedef struct { int d; } StaticSemaphore_t;\ntypedef uint8_t StackType_t;\ntypedef struct { int d; } StaticTask_t;\n#define portMAX_DELAY 0xffffffffu\n#define pdTRUE 1\n#define pdFALSE 0\n#define pdPASS 1\n#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))\n', encoding='utf-8')
    (shim / 'freertos' / 'task.h').write_text('#pragma once\n#include "FreeRTOS.h"\nTaskHandle_t xTaskCreateStatic(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, StackType_t *sb, StaticTask_t *t);\nBaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, unsigned prio, TaskHandle_t *out, int core);\nvoid vTaskDelay(TickType_t t);\nTickType_t xTaskGetTickCount(void);\nvoid vTaskDelete(TaskHandle_t h);\n', encoding='utf-8')
    (shim / 'freertos' / 'semphr.h').write_text('#pragma once\n#include "FreeRTOS.h"\nSemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *s);\nSemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *s);\nTickType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait);\nBaseType_t xSemaphoreGive(SemaphoreHandle_t s);\n', encoding='utf-8')
    (shim / 'esp_log.h').write_text('#pragma once\n#define ESP_LOGE(tag, fmt, ...) ((void)0)\n#define ESP_LOGW(tag, fmt, ...) ((void)0)\n#define ESP_LOGI(tag, fmt, ...) ((void)0)\n#define ESP_LOGD(tag, fmt, ...) ((void)0)\n', encoding='utf-8')
    (shim / 'esp_random.h').write_text('#pragma once\n#include <stddef.h>\nvoid esp_fill_random(void *b, size_t n);\n', encoding='utf-8')
    (shim / 'esp_timer.h').write_text('#pragma once\n#include <stdint.h>\nint64_t esp_timer_get_time(void);\n', encoding='utf-8')
    (shim / 'esp_heap_caps.h').write_text('#pragma once\n#include <stddef.h>\nvoid *heap_caps_calloc(size_t n, size_t s, unsigned c);\nvoid *heap_caps_malloc(size_t s, unsigned c);\n#define MALLOC_CAP_SPIRAM 0\n#define MALLOC_CAP_8BIT 0\n', encoding='utf-8')
    (shim / 'nvs.h').write_text('#pragma once\n#include "esp_err.h"\n#include <stddef.h>\ntypedef uint32_t nvs_handle_t;\n#define NVS_READWRITE 1\nesp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h);\nesp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *o, size_t *l);\nesp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v);\nesp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *o, size_t *l);\nesp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t l);\nesp_err_t nvs_erase_key(nvs_handle_t h, const char *k);\nesp_err_t nvs_commit(nvs_handle_t h);\nvoid nvs_close(nvs_handle_t h);\n', encoding='utf-8')
    (shim / 'nvs_flash.h').write_text('#pragma once\n#include "esp_err.h"\nesp_err_t nvs_flash_init(void);\nesp_err_t nvs_flash_erase(void);\n', encoding='utf-8')
    (shim / 'tinyusb_cdc_acm.h').write_text('#pragma once\n#include <stddef.h>\n#include "esp_err.h"\n#define TINYUSB_CDC_ACM_0 0\nesp_err_t tinyusb_cdcacm_read(int itf, uint8_t *buf, size_t len, size_t *out);\nsize_t tinyusb_cdcacm_write_queue(int itf, const uint8_t *data, size_t size);\nesp_err_t tinyusb_cdcacm_write_flush(int itf, unsigned t);\n', encoding='utf-8')
    (shim / 'mbedtls' / 'md.h').write_text('#pragma once\n#include <stddef.h>\ntypedef struct { int d; } mbedtls_md_context_t;\ntypedef struct { int d; } mbedtls_md_info_t;\nconst mbedtls_md_info_t *mbedtls_md_info_from_type(int t);\nint mbedtls_md_setup(mbedtls_md_context_t *c, const mbedtls_md_info_t *i, int h);\nint mbedtls_md_hmac_starts(mbedtls_md_context_t *c, const unsigned char *k, size_t l);\nint mbedtls_md_hmac_update(mbedtls_md_context_t *c, const unsigned char *i, size_t l);\nint mbedtls_md_hmac_finish(mbedtls_md_context_t *c, unsigned char *o);\nvoid mbedtls_md_free(mbedtls_md_context_t *c);\n', encoding='utf-8')
    (shim / 'mbedtls' / 'sha256.h').write_text('#pragma once\n#include <stddef.h>\n#include <stdint.h>\ntypedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t n; } mbedtls_sha256_context;\nvoid mbedtls_sha256_init(mbedtls_sha256_context *c);\nvoid mbedtls_sha256_free(mbedtls_sha256_context *c);\nint mbedtls_sha256_starts(mbedtls_sha256_context *c, int is224);\nint mbedtls_sha256_update(mbedtls_sha256_context *c, const unsigned char *i, size_t l);\nint mbedtls_sha256_finish(mbedtls_sha256_context *c, unsigned char *o);\nint mbedtls_sha256(const unsigned char *i, size_t l, unsigned char *o, int is224);\n', encoding='utf-8')
    # cJSON 1.7.19 (MIT, Dave Gamble and cJSON contributors) is committed
    # with the host test fixtures so this probe never depends on a
    # machine-specific ESP-IDF path; the other candidates are fallbacks.
    cands = [ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame' /
             'cJSON' / 'cJSON.h']
    idf = os.environ.get('IDF_PATH')
    if idf:
        cands.append(Path(idf) / 'components' / 'json' / 'cJSON' / 'cJSON.h')
    cands += sorted((FW / 'managed_components').glob(
        'lvgl__lvgl/src/libs/cjson/cJSON.h'))
    cands = [c for c in cands if c.is_file()]
    test.assertTrue(cands, 'cJSON.h not found (fixtures missing?)')
    cjson_src = cands[0]
    shutil.copy(cjson_src, shim / 'cJSON' / 'cJSON.h')
    cjson_c = cjson_src.parent / 'cJSON.c'
    test.assertTrue(cjson_c.is_file(), 'cJSON.c not found: %s' % cjson_c)
    # 15R4B-7: the harness runs real pthreads; MinGW links pthread in
    # libwinpthread, which gcc without -pthread does not pull in.
    win_pthread = ['-pthread'] if sys.platform == 'win32' else []
    cmd = list(cc) + ['-std=gnu17', '-O0', '-w'] + win_pthread + [
           '-I', str(shim), '-I', str(MAIN), '-I', str(shim / 'cJSON'),
           str(base / 'usb_harness_tu.c'), str(MAIN / 'finder_stop.c'),
           str(MAIN / 'finder_obs.c'),
           str(MAIN / 'finder_health.c'), str(MAIN / 'finder_link_tx.c'),
           str(MAIN / 'finder_rx_policy.c'), str(cjson_c), '-lm',
           '-o', str(base / 'usb_r0')]
    # 15R4B-7: compiler PATH (Windows MinGW-w64) and UTF-8 diagnostics.
    r = subprocess.run(cmd, capture_output=True, timeout=180,
                       env=_child_env(), **_text_run_kwargs())
    if r.returncode != 0:
        raise AssertionError('firmware usb harness compile failed: ' + r.stderr[-3000:])
    return base / 'usb_r0'


class R0BCapabilityTests(unittest.TestCase):
    """R0-B: a default relay's HELLO session must not make STOP available."""

    def _start_default_relay(self):
        temp = tempfile.TemporaryDirectory(prefix='phase15r0-relay-')
        # 15R4B-3: explicit cleanup + keep alive until then (no implicit
        # finalizer ResourceWarning at exit)
        def _relay_temp_cleanup():
            temp._finalizer.detach()
            temp.cleanup()
        _RELAY_TEMP_KEEP.append(temp)
        self.addCleanup(_relay_temp_cleanup)
        store = usb_link.DeviceStore(os.path.join(temp.name, 'usb_devices.json'))
        store.add(DEVICE_ID, 'phase15r0 default relay', SECRET)
        fake_host = p15a.BlockingGateway(blocked=())
        self.addCleanup(fake_host.close)
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1', fake_host.port, timeout=2.0)
        transport = p15a.ScriptedSerialTransport('phase15r0-default-relay')
        self.addCleanup(transport.close)
        logs = []
        # Real production relay: no finder_stop_channel (exactly what
        # bridge/usb_session.py builds for every real host).
        relay = usb_link.UsbLinkRelay(transport, forwarder, store,
                                      log=lambda name, **kw: logs.append((name, dict(kw))))
        self.addCleanup(relay.stop)
        return relay, transport, fake_host, store, logs

    @staticmethod
    def _frame_after(transport, seq, start_index, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frames = [f for f in p15b.decode_responses(transport)
                      if f['seq'] == seq]
            if len(frames) > start_index:
                return frames[start_index]
            time.sleep(0.01)
        return None

    def test_r0b_default_relay_hello_paired_with_session_yet_no_simulation_capability(self):
        # Phase 15R2 (R0-B fix): HELLO is discovery/pairing only and never
        # grants a write capability.  The default relay's HELLO carries no
        # session id at all; even a legacy relay that DOES echo a session id
        # cannot make the firmware's STOP available, because availability
        # now requires a signed host.diagnostics capability bound to the
        # authenticated connection.  The real relay, the forwarder and the
        # firmware C state machine are exercised together.
        relay, transport, fake_host, store, logs = self._start_default_relay()
        self.assertIsNone(relay._finder_stop_channel)
        self.assertFalse(relay._priority_mode)
        relay.start()
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'phase15r0'}).encode('utf-8')
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 1, hello_body))
        hello = self._frame_after(transport, 1, 0)
        self.assertIsNotNone(hello, 'HELLO reply missing')
        self.assertEqual(hello['type'], usb_link.FRAME_RESP)
        reply_body = hello['body']
        self.assertTrue(reply_body.get('paired'))
        self.assertNotIn('session_id', reply_body,
                         'default relay HELLO must not echo a simulation session id')
        self.assertEqual(set(reply_body.keys()), {'paired', 'label'})
        snap = relay.snapshot()
        self.assertTrue(snap['paired_seen'])
        # 1) Relay default forwarder conclusion for finder.stop.
        stop_params = {'stop_id': 'ab' * 16, 'device_id': DEVICE_ID,
                       'session_id': 'a' * 32, 'link_generation': 1}
        stop_doc = json.dumps({'command': 'finder.stop', 'params': stop_params},
                              separators=(',', ':')).encode('utf-8')
        error = relay.forwarder.check_request('POST', '/api/command', stop_doc)
        self.assertEqual(error, 'command not allowed: finder.stop')
        # 2) Real relay receives finder.stop from the device: error reply,
        #    nothing forwarded to the isolated loopback host.
        transport.feed(p15b.request_frame(2, 'finder.stop', stop_params))
        stop_reply = self._frame_after(transport, 2, 0)
        self.assertIsNotNone(stop_reply, 'relay stop reply missing')
        self.assertEqual(stop_reply['type'], usb_link.FRAME_RESP)
        self.assertEqual(stop_reply['body']['status'], 403)
        self.assertEqual(stop_reply['body']['body'],
                         {'error': 'command not allowed: finder.stop'})
        self.assertEqual(fake_host.commands(), [])
        # Same for the four Sync write commands.
        sync_cmds = sorted(finder_sync.FINDER_SYNC_COMMANDS)
        sync_params = {
            'finder.sync.prepare': {'solution_id': 'sol-phase15r0', 'operation_id': '1' * 32},
            'finder.sync.confirm': {'intent_id': '2' * 32, 'operation_id': '1' * 32},
            'finder.sync.cancel': {'operation_id': '1' * 32, 'intent_id': '2' * 32},
            'finder.sync.status': {'operation_id': '1' * 32},
        }
        sync_results = {}
        for index, command in enumerate(sync_cmds):
            seq = 10 + index
            transport.feed(p15b.request_frame(seq, command, sync_params[command]))
            frame = self._frame_after(transport, seq, 0)
            self.assertIsNotNone(frame, 'sync reply missing: ' + command)
            sync_results[command] = (frame['body']['status'],
                                     frame['body']['body'].get('error'))
            self.assertEqual(frame['body']['status'], 403)
        self.assertEqual(fake_host.commands(), [])
        # 3) host.diagnostics payload actually served by this default relay
        #    through the production builder: an authenticated request with a
        #    board-style binding challenge gets the ordinary diagnostics
        #    result with NO finder_sim / echo declaration.
        seq = 20
        challenge = {'version': 1, 'seq': seq, 'link_generation': 1,
                     'device_id': DEVICE_ID, 'session_id': 'a' * 32,
                     'transport_epoch': 12345, 'nonce': 'cd' * 16,
                     'request_key': 'ef' * 16}
        diag_request = {'device_id': DEVICE_ID, 'method': 'POST',
                        'path': '/api/command',
                        'body': {'command': 'host.diagnostics',
                                 'params': {'finder_sim_challenge': challenge}},
                        'headers': {}}
        transport.feed(usb_link.encode_request(seq, DEVICE_ID, diag_request, SECRET))
        diag = self._frame_after(transport, seq, 0)
        self.assertIsNotNone(diag, 'diagnostics reply missing')
        diag_result = diag['body']['body']['result']
        direct = host_diagnostics.build_payload('paired', None, {}, 1000)
        self.assertEqual(sorted(direct.keys()), sorted(diag_result.keys()))
        sim_fields_direct = sorted(k for k in direct
                                   if 'sim' in k.lower() or 'finder' in k.lower())
        sim_fields_relay = sorted(k for k in diag_result
                                  if 'sim' in k.lower() or 'finder' in k.lower())
        self.assertEqual(sim_fields_direct, [])
        self.assertEqual(sim_fields_relay, [])
        self.assertIsNone(relay._finder_sim_capability())
        # 4) Feed the default relay HELLO JSON (no session id) to the actual
        #    firmware usb_link.c and press STOP: unavailable, zero writes.
        firmware = self._run_firmware_harness(reply_body)
        # 5) Even a LEGACY-style relay that echoes a session id in HELLO
        #    cannot make STOP available without the signed capability: the
        #    firmware negotiates (ordinary signed host.diagnostics challenge)
        #    and, with no capability in the reply, stays unavailable.
        legacy_hello = {'paired': True, 'label': 'phase15r0 default relay',
                        'session_id': 'a' * 32}
        legacy = self._run_usb_session([
            ('HELLO 1 ' + json.dumps(legacy_hello, separators=(',', ':')), None),
            ('CAP', None), ('PRESS', None), ('CAP', None), ('QUIT', None),
        ])
        legacy_cap_after_hello = [l for l in legacy if l.startswith('cap ')][0]
        self.assertIn('stop=0', legacy_cap_after_hello)
        legacy_cap_after_press = [l for l in legacy if l.startswith('cap ')][1]
        self.assertIn('stop=0', legacy_cap_after_press)
        self.assertIn('press=0', '\n'.join(legacy))
        legacy_press = [l for l in legacy if l.startswith('after_press ')][0]
        self.assertIn('stop_frames=0', legacy_press)
        _write_evidence('r0b_relay_hello.json', {
            'scenario': 'R0-B default relay (no simulation channel) HELLO after 15R2 fix',
            'relay_uses_simulation_channel': False,
            'relay_priority_mode': False,
            'hello_paired': reply_body.get('paired'),
            'hello_has_session_id': 'session_id' in reply_body,
            'hello_keys': sorted(reply_body.keys()),
            'relay_forwarder_finder_stop_error': error,
            'relay_finder_stop_reply_status': stop_reply['body']['status'],
            'relay_finder_stop_reply_body': stop_reply['body']['body'],
            'relay_sync_reply_results': sync_results,
            'loopback_host_commands_after_stop_and_sync': fake_host.commands(),
            'host_diagnostics_keys': sorted(diag_result.keys()),
            'host_diagnostics_sim_capability_fields': sim_fields_relay,
            'relay_finder_sim_capability_after_challenge': relay._finder_sim_capability(),
            'firmware_harness_lines': firmware['lines'],
            'firmware_avail_after_hello': firmware['avail_after_hello'],
            'firmware_press_after_hello': firmware['press_after_hello'],
            'firmware_state_after_press': firmware['state_after_press'],
            'firmware_stop_frames_after_press': firmware['stop_frames'],
            'legacy_session_echo_harness_lines': legacy,
            'relay_log_events': sorted(set(name for name, _ in logs)),
        })
        self.assertEqual(firmware['avail_after_hello'], 0)
        self.assertEqual(firmware['press_after_hello'], 0)
        self.assertEqual(firmware['stop_frames'], 0)
        self.assertEqual(dict((k, v[0]) for k, v in sync_results.items()),
                         dict((k, 403) for k in sync_cmds))
        self.assertEqual(fake_host.commands(), [])

    def _run_usb_session(self, steps):
        """Run the host USB harness binary interactively (real usb_link.c)."""
        exe = self._build_usb_harness()
        # 15R4B-7: the harness prints UTF-8 (labels such as "Stopping\u2026");
        # decode the pipes as UTF-8 on every host (Windows pipes default to
        # the ANSI code page and turned the ellipsis into a replacement char).
        proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=_child_env(), **dict(
                                    _text_run_kwargs(), bufsize=1))
        out_lines = []
        stderr_tail = ''
        try:
            for command, callback in steps:
                if command is not None:
                    proc.stdin.write(command + '\n')
                    proc.stdin.flush()
                if callback is not None:
                    callback(out_lines, proc)
            proc.stdin.close()
            rest = proc.stdout.read().splitlines()
            out_lines.extend(rest)
            proc.wait(timeout=30)
            if proc.returncode != 0:
                stderr_tail = proc.stderr.read()[-2000:]
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            # 15R4B-3: reap the child and close its pipes explicitly (an
            # unclosed TextIOWrapper raises ResourceWarning at GC ->
            # PytestUnraisableExceptionWarning)
            for _stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if _stream is not None and not _stream.closed:
                        _stream.close()
                except (BrokenPipeError, OSError, ValueError):
                    pass
        if proc.returncode != 0:
            raise AssertionError('usb harness exit %s: %s' % (
                proc.returncode, stderr_tail))
        return out_lines

    def _usb_harness_check(self, exe):
        # 15R4B-7: a cached harness is only reused when the file exists AND
        # runs (probe session).  A clean exit alone is not enough on
        # Windows: a DLL load failure (e.g. libgcc_s_seh-1.dll or
        # libwinpthread-1.dll not found by the loader) exits with status
        # 0xC0000135 and no output.  A test binary that cannot start is
        # never used silently: with a working compiler the harness is simply
        # rebuilt (the message below is kept for diagnostics).
        exe = Path(exe)
        if not exe.is_file():
            return False
        try:
            proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    env=_child_env(), **dict(
                                        _text_run_kwargs(), bufsize=1))
        except OSError as exc:
            _USB_PROBE_ERROR['msg'] = 'usb_r0 probe could not start: %s' % (exc,)
            return False
        # 15R4B-7: the result goes into a local first and is stored in
        # _USB_PROBE_ERROR only at the end: callers run this on throw-away
        # instances (object.__new__(R0BCapabilityTests)) whose Python cleanups
        # run when the method returns or raises.
        msg = None
        ok = False
        try:
            try:
                out, err = proc.communicate('STATUS\nQUIT\n', timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
                msg = 'usb_r0 probe timed out (15 s)'
            if msg is None and proc.returncode != 0:
                parts = [
                    'usb_r0 probe exit 0x%08X (expected 0): %s' % (
                        proc.returncode & 0xFFFFFFFF, (err or '')[-600:]),
                    'exe=' + str(exe)]
                if sys.platform == 'win32':
                    # the loader's own search: exe dir, then PATH
                    dlls = {}
                    for d in [str(exe.parent)] + _usb_path_parts():
                        try:
                            names = os.listdir(d)
                        except OSError:
                            names = []
                        for n in names:
                            ln = n.lower()
                            # (the harness is C only: libgcc and
                            # libwinpthread are its runtime DLLs)
                            if ln.startswith(('libwinpthread', 'libgcc_s-')) and ln.endswith('.dll'):
                                dlls.setdefault(ln, []).append(d)
                    child_path = (_child_env() or os.environ).get('PATH', '')
                    parts.append('runtime dlls on search path: %r' % ({k: v[:3] for k, v in sorted(dlls.items())},))
                    parts.append('child PATH[:400]=%r' % (child_path[:400],))
                    parts.append('MSYSTEM=%r' % (os.environ.get('MSYSTEM'),))
                msg = ' | '.join(parts)
            elif msg is None and 'status ' not in (out or ''):
                msg = ('usb_r0 probe produced no status line: %s'
                       % ((out or '')[-300:],))
            elif msg is None:
                ok = True
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        _USB_PROBE_ERROR['msg'] = msg
        return ok

    def _build_usb_harness(self):
        # 15R4B-7: the exe cache lives on R0BCapabilityTests itself (r2/r3/r4
        # call this method on a throw-away instance of that class; looking the
        # cache up on type(self) missed R0BCapabilityTests._usb_exe whenever
        # the caller was a subclass or a different class object).
        cache_owner = R0BCapabilityTests
        cached = getattr(cache_owner, '_usb_exe', None)
        if cached is not None and Path(cached).is_file() and self._usb_harness_check(cached):
            return Path(cached)
        cc = _compiler()
        if cc is None:
            # 15R4B-7: a runner without any host C compiler (cc/clang/gcc or
            # the Windows MinGW directories) skips the host-C harness tests
            # with a reason instead of failing on a missing toolchain.
            raise unittest.SkipTest('host C compiler not available')
        # 15R4B-3: the harness exe is built once per process into one
        # module-level directory removed explicitly at interpreter exit
        # (atexit, after the last subprocess has been closed).  A per-test
        # TemporaryDirectory cleaned by a unittest cleanup raced with its
        # atexit weakref finalizer ("Implicitly cleaning up" ResourceWarning)
        # when another harness (r2 UsbHarness) copied the exe out of it.
        with _USB_BUILD_LOCK:
            cached = getattr(cache_owner, '_usb_exe', None)
            if cached is not None and Path(cached).is_file() and self._usb_harness_check(cached):
                return Path(cached)
            base = Path(_usb_build_dir())
            (base / 'usb_harness_tu.c').write_text(USB_HARNESS_TU_C, encoding='utf-8')
            _compile_usb_harness(self, cc, base)
            exe = base / 'usb_r0'
            if not self._usb_harness_check(exe):
                # not cached: every caller reports the real cause instead of
                # a misleading missing-file error
                raise AssertionError('firmware usb harness built but cannot '
                                     'run: ' + str(_usb_probe_error()))
            cache_owner._usb_exe = exe
            cache_owner._usb_tmp = base
        return cache_owner._usb_exe


    def _run_firmware_harness(self, hello):
        hello_json = json.dumps(hello, separators=(',', ':'))
        lines = self._run_usb_session([
            ('STATUS', None),
            ('HELLO 1 ' + hello_json, None),
            ('PRESS', None),
            ('QUIT', None),
        ])
        res = {'lines': lines}
        for line in lines:
            if line.startswith('hello ') or line.startswith('after_press '):
                kv = dict(part.split('=', 1) for part in line.split()[1:])
                if line.startswith('hello '):
                    res['avail_after_hello'] = int(kv['avail'])
                    res['link_state_after_hello'] = int(kv['link_state'])
                else:
                    res['press_after_hello'] = int(kv['active'])
                    res['state_after_press'] = int(kv['state'])
                    res['stop_frames'] = int(kv['stop_frames'])
                    res['tx_bytes'] = int(kv['tx_bytes'])
        self.assertIn('avail_after_hello', res, res['lines'])
        self.assertIn('press_after_hello', res, res['lines'])
        return res


# ===========================================================================
# R0-C: late response — actual finder_stop.c at deadline_ms + 1
# ===========================================================================

class R0CLateResponseTests(unittest.TestCase):
    """R0-C: a success response entering at deadline_ms+1 is unconfirmed."""

    def test_r0c_response_at_deadline_plus_one_never_shows_slew_stopped(self):
        lib = p15c.firmware_lib()
        ctx = p15c.CStopCtx()
        lib.finder_stop_init(ctypes.byref(ctx))
        stop_id = 'ab' * 16
        device_id = 'phase15r0-sim-device-0001'
        session_id = 'c' * 32
        requested_ms = 1000
        timeout_ms = 5000
        self.assertTrue(lib.finder_stop_begin(
            ctypes.byref(ctx), stop_id.encode(), device_id.encode(),
            session_id.encode(), 7, 1234, requested_ms, timeout_ms))
        self.assertEqual(ctx.deadline_ms, requested_ms + timeout_ms)
        # No timeout task is run: the response path decides first.
        rx = p15c.CStopResponse()
        rx.frame_is_resp = True
        rx.authenticated = True
        rx.seq = 1234
        rx.status = 200
        rx.gateway_ok = True
        rx.has_result = True
        rx.has_accepted = True
        rx.accepted = True
        rx.has_stopped = True
        rx.stopped = True
        rx.has_link_generation = True
        rx.link_generation = 7
        rx.stop_id = stop_id.encode()
        rx.device_id = device_id.encode()
        rx.session_id = session_id.encode()
        rx.state_text = b'stopped'
        late_now = ctx.deadline_ms + 1
        applied = lib.finder_stop_apply_response(ctypes.byref(ctx), ctypes.byref(rx), late_now)
        label_after_apply = lib.finder_stop_state_label(ctx.state).decode('utf-8')
        promoted = bool(lib.finder_stop_promote(ctypes.byref(ctx)))
        label_after_promote = lib.finder_stop_state_label(ctx.state).decode('utf-8')
        state_after = int(ctx.state)
        active_after = bool(lib.finder_stop_is_active(ctypes.byref(ctx)))
        # Later late packets arriving after the deadline/promote cannot
        # change an unconfirmed result (record legacy result too).
        rx2 = p15c.CStopResponse()
        rx2.frame_is_resp = True; rx2.authenticated = True; rx2.seq = 1234
        rx2.status = 200; rx2.gateway_ok = True; rx2.has_result = True
        rx2.has_accepted = True; rx2.accepted = True; rx2.has_stopped = True; rx2.stopped = True
        rx2.has_link_generation = True; rx2.link_generation = 7
        rx2.stop_id = stop_id.encode(); rx2.device_id = device_id.encode()
        rx2.session_id = session_id.encode(); rx2.state_text = b'stopped'
        applied_late2 = lib.finder_stop_apply_response(
            ctypes.byref(ctx), ctypes.byref(rx2), late_now + 2000)
        label_after_late2 = lib.finder_stop_state_label(ctx.state).decode('utf-8')
        # Boundary contrast: response at deadline_ms exactly is also late
        # (valid acceptance must be strictly before the deadline).
        ctx2 = p15c.CStopCtx()
        lib.finder_stop_init(ctypes.byref(ctx2))
        lib.finder_stop_begin(ctypes.byref(ctx2), stop_id.encode(), device_id.encode(),
                              session_id.encode(), 7, 1234, requested_ms, timeout_ms)
        applied_at_deadline = lib.finder_stop_apply_response(
            ctypes.byref(ctx2), ctypes.byref(rx), ctx2.deadline_ms)
        state_at_deadline = int(ctx2.state)
        label_at_deadline = lib.finder_stop_state_label(ctx2.state).decode('utf-8')
        _write_evidence('r0c_legacy_trajectory.json', {
            'scenario': 'R0-C late response at deadline_ms+1 (old behaviour at 15R0 baseline)',
            'requested_ms': requested_ms, 'timeout_ms': timeout_ms,
            'deadline_ms': int(ctx.deadline_ms), 'applied_ms_offset': 1,
            'apply_response_result': int(applied), 'state_after_apply': state_after,
            'label_after_apply': label_after_apply,
            'promoted': promoted, 'label_after_promote': label_after_promote,
            'active_after': active_after, 'late2_applied': int(applied_late2),
            'label_after_late2': label_after_late2,
            'at_exact_deadline': {'result': int(applied_at_deadline),
                                  'state': state_at_deadline,
                                  'label': label_at_deadline},
            'constants': {'REQUESTED': 1, 'ACCEPTED': 2, 'STOPPED': 3,
                          'UNCONFIRMED': 4, 'UNAVAILABLE': 5},
        })
        # Post-fix criterion (task book): must be unconfirmed, must never
        # show 'Slew stopped', and later late packets cannot change it.
        self.assertNotEqual(label_after_apply, 'Slew stopped')
        self.assertNotEqual(label_after_promote, 'Slew stopped')
        self.assertEqual(state_after, 4,
                         'R0-C defect: state=%d label=%r (expected UNCONFIRMED=4)'
                         % (state_after, label_after_apply))
        self.assertEqual(label_after_promote, 'Stop unconfirmed')
        self.assertFalse(active_after)
        self.assertEqual(label_after_late2, 'Stop unconfirmed')
        self.assertEqual(int(applied_late2), 0)
        self.assertEqual(state_at_deadline, 4,
                         'response at exact deadline_ms must also be unconfirmed')
        self.assertEqual(label_at_deadline, 'Stop unconfirmed')


if __name__ == '__main__':
    unittest.main()
