"""Phase 15R4A-4 — off-axis calibration pick -> main-axis J2000 -> driver args.

L1 offline only: the host compiles the REAL firmware/main/main.c UI (with
this phase's effective-viewport fix) against a header-level LVGL stand-in
(tests/fixtures/esp32_finder/bench/: object tree, geometry, z-order,
visibility, clickable flag, opaque background; NO pixel rendering), and the
bridge side uses the real adapter (bridge/sharpcap_control.py) with a fake
mount/camera (FakeMount, FakeCamera from the phase 15E suite) and synthetic
WCS files.  No board, no serial port, no real device, no SharpCap, no
network.  (The 15R4A-4 pre-fix reproduction evidence stays under the local
ignored run directory; it is not needed by these tests.)

Run:  python3 -B -m pytest -q -p no:cacheprovider tests/test_finder_ui_phase15r4a4.py -v
"""
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time as _time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

HARNESS = ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench'
if str(HARNESS) not in sys.path:
    sys.path.insert(0, str(HARNESS))

EVIDENCE_DIR = os.environ.get('PHASE15R4A4_EVIDENCE_DIR')

# 15R4B-7: fixture modules live under tests/fixtures/ (the fixture-layout
# test forbids __pycache__ there); never write bytecode for them even when
# the test runner runs without -B (CI: python3 -m pytest -q).
_saved_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    import bench as B  # noqa: E402
    import qnorm as Q  # noqa: E402
finally:
    sys.dont_write_bytecode = _saved_bytecode

STOP = (510, 2, 180, 80)
MAIN = ROOT / 'firmware' / 'main'

_build_cache = {}


def _compiler():
    for cand in (os.environ.get('CC'), 'cc', 'clang', 'gcc'):
        if cand and shutil.which(cand):
            return cand
    return None


def _harness(variant):
    if variant in _build_cache and Path(_build_cache[variant]).is_file():
        return _build_cache[variant]
    if _compiler() is None:
        raise unittest.SkipTest('host C compiler not found')
    out = tempfile.mkdtemp(prefix='p15r4a4-harness-')
    # 15R4B-7: compile.sh reads the shared-library build flags of the
    # HOST_RT_HOOKS object from the copied host_rt_hooks.inc header.
    _hooks = ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame' / 'host_rt_hooks.inc'
    if _hooks.is_file():
        shutil.copyfile(_hooks, Path(out) / 'host_rt_hooks.inc')
    _env = dict(os.environ)
    if sys.platform.startswith('linux'):
        # 15R4B-7: the linked ui_r0 binary is executed; Linux gcc/ld defaults to
        # PIE (Ubuntu), macOS clang here links PIE too.  MSYS/MinGW has no PIE.
        _env['CC'] = ((_env.get('CC') + ' ').lstrip() if _env.get('CC') else 'cc ') + '-fPIE -pie'
    _env.setdefault('CC', 'cc')
    os.environ['CC'] = _env['CC']
    try:
        path = B.build(out, variant)
    except subprocess.CalledProcessError as exc:  # pragma: no cover
        raise AssertionError('harness compile failed: %s' % (exc.output or '')[-3000:])
    _build_cache[variant] = path
    return path


def _evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    with open(os.path.join(EVIDENCE_DIR, name), 'w', encoding='utf-8') as fh:
        fh.write(json.dumps(payload, indent=1, sort_keys=True) + '\n')


def _frame_jpeg_ident(sim, mode, jpeg, frame, rot=0, flip_h=0, flip_v=0):
    """Orientation mapping of the JPEG to the camera frame, from the
    firmware's finder_orientation contract (flip first in the image (source)
    space, then rotate clockwise by rot*90): frame <- image is the inverse."""
    iw, ih = jpeg
    fw, fh = frame
    # forward: source (u,v) in [0,iw]x[0,ih] -> after flips -> after rotation
    def fwd(u, v, r, fh_, fv_):
        if fh_:
            u = iw - u
        if fv_:
            v = ih - v
        if r == 0:
            return u, v
        if r == 1:  # 90 cw: x' = ih - v, y' = u
            return ih - v, u
        if r == 2:
            return iw - u, ih - v
        return v, iw - u  # 270 cw
    out = None
    def inv(fx, fy):
        # brute: orientation is an isometry; use the forward definition
        r, a, b = rot, flip_h, flip_v
        x, y = fx, fy
        if r == 1:
            x, y = y, ih - x
        elif r == 2:
            x, y = iw - x, ih - y
        elif r == 3:
            x, y = iw - y, x
        if a:
            x = iw - x
        if b:
            y = ih - y
        return x, y
    return fwd, inv


class Sim(object):
    """One booted host-stand-in instance of the real firmware UI."""

    def __init__(self, variant='sim'):
        self.lib = B.Bench(_harness(variant))
        self.lib.lib.p15_lvgl_init()
        self.sim = variant == 'sim'
        self.lib.lib.p15_set_sim_stop(1, 0, 0, 0, 1)
        self.lib.lib.p15_set_link(2, 1)
        self.profile = {"id": "p15r4a4-temp", "name": "Temp Optics", "state": "uncalibrated",
                        "calibrated": False, "geometry_key": "gk-temp-1"}
        self.geom = {"geometry_key": "gk-temp-1", "image_width": 1280, "image_height": 960}
        self.q_profiles()
        self.lib.q("optics.angular_scale", 200, '{"ok":true,"result":{"available":false,"state":"SCALE_UNKNOWN"}}')
        self.lib.q("host.diagnostics", 200,
                   '{"ok":true,"result":{"host":{"gateway_status":"ready","adapter_status":"ready",'
                   '"sharpcap_status":"running","relay_status":"ready"}}}')
        self.lib.lib.app_main()
        self.lib.lib.p15_harness_mark_tasks_ready()
        self.tick()

    def q_profiles(self):
        doc = {"ok": True, "result": {"active_profile_id": self.profile['id'],
                                      "profiles": [self.profile],
                                      "current_geometry": self.geom}}
        self.lib.q("optics.profiles", 200, json.dumps(doc))

    def load_image(self, jpeg_w, jpeg_h, frame_w, frame_h, rot=0, flip_h=0, flip_v=0):
        # (jpeg_w, jpeg_h) is the DISPLAYED (oriented) buffer size, as an
        # operator sees it on the finder (the fixture names the source size;
        # production calls orient_dims(src) for rot 1/3).  The un-oriented
        # source size is the transpose for odd rotations.
        # the harness derives the un-oriented source dims from the stored
        # orientation internally (production: src dims -> img = orient_dims(src))
        self.lib.lib.p15_state_set_rot(rot, flip_h, flip_v)
        self.lib.lib.p15_state_set_image(jpeg_w, jpeg_h, frame_w, frame_h)
        self.geom = {"geometry_key": "gk-temp-1", "image_width": frame_w, "image_height": frame_h}
        self.q_profiles()
        self.lib.lib.p15_refresh_optics_profiles()
        self.tick()

    def tick(self):
        self.lib.tick()

    def state(self):
        return json.loads(self.lib.state())

    def ui(self):
        return json.loads(self.lib.ui_state())

    def view(self):
        ok, v = self.lib.view()
        return v if ok else None

    def tree(self):
        return Q.Tree(Q.objs(self.lib.lib))

    def objects(self):
        return Q.objs(self.lib.lib)

    def layout(self):
        return Q.layout_objs(self.lib.lib)

    def immersive_via_tap(self, pt, expect=1):
        """Toggle immersive through the real single-tap handler
        (handle_tap_event(FINDER_TAP_SINGLE) -> toggle_immersive()).  The
        LVGL click path is not modelled by the stand-in (no indev read), so
        the tap event is injected directly; a press that is NOT allowed by
        preview_point_allowed can only reach it via the raw handler."""
        before = self.ui()['immersive']
        self.lib.lib.p15_single_tap(int(pt[0]), int(pt[1]))
        self.tick()
        assert self.ui()['immersive'] == expect, (before, expect, self.ui())
        assert before != expect

    def enter_calibration(self):
        assert self.lib.lib.p15_calibration_enter() == 1, self.ui()
        self.tick()

    def pick(self, x, y):
        r = self.lib.lib.p15_calibration_pick(int(x), int(y))
        a = (ctypes.c_float * 4)()
        self.lib.lib.p15_cal_status(a)
        self.tick()
        return bool(r), (a[0], a[1], a[2], a[3])

    def allowed(self, x, y):
        return bool(self.lib.lib.p15_preview_point_allowed(int(x), int(y)))

    def hit(self, x, y):
        return self.lib.lib.p15_hit_test(int(x), int(y))

    def hitcheck_status(self):
        m, c, f = ctypes.c_int(), ctypes.c_int(), ctypes.create_string_buffer(512)
        self.lib.lib.p15_hitcheck_status(ctypes.byref(m), ctypes.byref(c), f)
        return m.value, c.value, f.value.decode('utf-8', 'replace')

    # ---- section 三 helpers: optics profile routing + raw touch ----------
    def q_profiles_doc(self, doc):
        """Queue a complete gateway document {ok, result} for optics.profiles."""
        self.lib.q(OPTICS_PROFILES_MATCH, 200, json.dumps({"ok": True, "result": doc}))

    def refresh_profiles(self, doc):
        """The firmware's own refresh_optics_profiles(): POST /api/command
        {"command":"optics.profiles"} through the usb_link stub, answered with
        the real adapter's profiles document; it also refreshes the angular
        scale.  The boot-time unkeyed optics canned entries are cleared first
        (they would otherwise answer any command containing 'optics.')."""
        # drop boot-time unkeyed canned entries (substring matched any optics.*)
        self.lib.lib.p15_usb_resp_reset()
        self.lib.q(OPTICS_PROFILES_MATCH, 200, json.dumps({'ok': True, 'result': doc}))
        self.lib.q("optics.angular_scale", 200,
                   '{"ok":true,"result":{"available":false,"state":"SCALE_UNKNOWN"}}')
        self.lib.q("host.diagnostics", 200,
                   '{"ok":true,"result":{"host":{"gateway_status":"ready","adapter_status":"ready",'
                   '"sharpcap_status":"running","relay_status":"ready"}}}')
        # the firmware's own refresh_optics_profiles (POST /api/command
        # optics.profiles; the gated cmd_task wrapper refuses in the harness
        # because the stand-in never marks the response pool ready)
        self.lib.lib.p15_optics_refresh_cmd_ungated()
        self.tick()

    def load_image_keep_profiles(self, jpeg_w, jpeg_h, frame_w, frame_h, rot=0, flip_h=0, flip_v=0):
        """Same state writes as load_image() but NO optics.profiles refresh,
        so a test can refresh from the real adapter response afterwards."""
        self.lib.lib.p15_state_set_rot(rot, flip_h, flip_v)
        self.lib.lib.p15_state_set_image(jpeg_w, jpeg_h, frame_w, frame_h)
        self.tick()

    def pop_cmds(self):
        out = []
        c = B.UiCmd()
        while self.lib.lib.p15_queue_pop(ctypes.byref(c)):
            out.append({'kind': c.kind, 'index': c.index, 'gen': c.gen})
        return out

    def log(self):
        return self.lib.usb_log()


def _independent_inv(sim, mode, jpeg, frame, rot, flip_h, flip_v, zoom, pan, fpt):
    """Independent screen placement -> camera frame point (plain Python
    math from the spec; does not call the firmware transform)."""
    Jw, Jh = jpeg
    fw, fh = frame
    p = Q.independent_place(sim, mode, Jw, Jh, fw, fh, zoom, pan[0], pan[1], rot, flip_h, flip_v)
    # frame -> image (inverse orientation): the JPEG is the frame rotated/flipped
    fx, fy = fpt
    # frame point -> jpeg coords: fwd is frame->jpeg
    if rot == 1:
        u, v = fh - fy, fx
    elif rot == 2:
        u, v = fw - fx, fh - fy
    elif rot == 3:
        u, v = fy, fw - fx
    else:
        u, v = fx, fy
    # rotation forward was applied to the flipped source; invert: undo rotation then flips
    if flip_h:
        u = Jw - u
    if flip_v:
        v = Jh - v
    return p['left'] + u * p['scale'], p['top'] + v * p['scale'], p


def _indep_fwd(sim, mode, jpeg, frame, rot, flip_h, flip_v, zoom, pan, uv):
    """image (jpeg) coords -> screen point (independent)."""
    Jw, Jh = jpeg
    fw, fh = frame
    p = Q.independent_place(sim, mode, Jw, Jh, fw, fh, zoom, pan[0], pan[1], rot, flip_h, flip_v)
    return p['left'] + uv[0] * p['scale'], p['top'] + uv[1] * p['scale'], p


def _src_dims(jpeg, rot):
    """Un-oriented source dims: the displayed buffer is the transpose for
    odd rotations (finder_orient_dims)."""
    Jw, Jh = jpeg
    return (Jh, Jw) if rot % 2 == 1 else (Jw, Jh)


def _frame_to_image(fpt, jpeg, frame, rot, flip_h, flip_v):
    """Camera frame -> displayed image (firmware finder_orient_point):
    scale to the un-oriented source image, mirror there, then rotate the
    source clockwise by rot*90 degrees.  jpeg is the DISPLAYED buffer size."""
    src_w, src_h = _src_dims(jpeg, rot)
    fw, fh = frame
    fx, fy = fpt
    u = fx * (src_w / fw)
    v = fy * (src_h / fh)
    x1 = src_w - u if flip_h else u
    y1 = src_h - v if flip_v else v
    if rot == 1:
        return src_h - y1, x1
    if rot == 2:
        return src_w - x1, src_h - y1
    if rot == 3:
        return y1, src_w - x1
    return x1, y1


def _image_to_frame(uv, jpeg, frame, rot, flip_h, flip_v):
    """Displayed image -> camera frame (firmware finder_orient_point_inverse):
    undo rotation in oriented coordinates, undo mirrors in source
    coordinates, scale to the camera frame."""
    src_w, src_h = _src_dims(jpeg, rot)
    fw, fh = frame
    x, y = uv
    if rot == 1:
        x1, y1 = y, src_h - x
    elif rot == 2:
        x1, y1 = src_w - x, src_h - y
    elif rot == 3:
        x1, y1 = src_w - y, x
    else:
        x1, y1 = x, y
    u = src_w - x1 if flip_h else x1
    v = src_h - y1 if flip_v else y1
    return u * (fw / src_w), v * (fh / src_h)


class RectLayoutTests(unittest.TestCase):
    """一 + 二: one effective viewport shared by layout, view snapshot and
    touch; rect + hit-test tables; parameterized round trips."""

    def test_layout_tables_and_shared_viewport(self):
        tables = {}
        for variant in ('sim', 'default'):
            for mode in ('normal', 'immersive'):
                s = Sim(variant)
                s.load_image(720, 540, 1280, 960)
                if mode == 'immersive':
                    s.immersive_via_tap((360, 364 if variant == 'sim' else 322))
                t, lay = s.layout()
                scr = t.kids.get(1, [])
                imm = mode == 'immersive'
                # spec rects (left-closed, right-open), screen coordinates
                if variant == 'sim':
                    exp_status = None if imm else (0, 84, 720, 52)
                    exp_preview = (0, 84, 720, 636) if imm else (0, 136, 720, 456)
                    exp_dock = None if imm else (0, 592, 720, 128)
                    exp_stop = STOP
                else:
                    exp_status = None if imm else (0, 0, 720, 52)
                    exp_preview = (0, 0, 720, 720) if imm else (0, 52, 720, 540)
                    exp_dock = None if imm else (0, 592, 720, 128)
                    exp_stop = None
                v = s.view()
                # preview object rect
                self.assertEqual((lay['preview']['x'], lay['preview']['y'], lay['preview']['w'], lay['preview']['h']),
                                 exp_preview, (variant, mode))
                # status bar
                st = lay['status']
                self.assertEqual(st is not None and st['vis'], venv_bool(exp_status), (variant, mode))
                if exp_status:
                    self.assertEqual((st['x'], st['y'], st['w'], st['h']), exp_status)
                # dock container
                dk = lay['dock']
                self.assertEqual(dk is not None and dk['vis'], venv_bool(exp_dock), (variant, mode))
                if exp_dock:
                    self.assertEqual((dk['x'], dk['y'], dk['w'], dk['h']), exp_dock, (variant, mode))
                # STOP
                sb = lay['stop']
                if variant == 'sim':
                    self.assertIsNotNone(sb)
                    self.assertTrue(sb['vis'])
                    self.assertEqual((sb['x'], sb['y'], sb['w'], sb['h']), exp_stop)
                    self.assertEqual(sb['root'], 1)
                else:
                    self.assertIsNone(sb)
                # view snapshot == effective viewport (the preview object rect)
                self.assertEqual((v['view_x'], v['view_y'], v['view_w'], v['view_h']),
                                 tuple(float(x) for x in exp_preview), (variant, mode, v))
                self.assertEqual(s.ui()['view_h'], exp_preview[3])
                # parent/child and root
                self.assertEqual(lay['preview']['parent'], lay['status']['parent'] if lay['status'] else 1)
                self.assertEqual(lay['preview']['root'], 0)
                # normal mode: the dock row buttons sit inside the bottom dock rect
                if exp_dock:
                    for o in scr:
                        if o['kind'] == 3 and o['text'] == 'SOLVE':
                            self.assertEqual(o['parent'], dk['id'])
                            self.assertEqual((o['x'], o['y'], o['w'], o['h']), (8, 596, 229, 84))
                # z-order: preview before dock in the screen child list
                self.assertLess(lay['preview']['z'], dk['z'])
                # opaque backgrounds: status bar, dock row and preview cover their rects
                self.assertEqual(lay['dock']['bg_opa'], 255)
                if not imm:
                    self.assertEqual(lay['status']['bg_opa'], 255)
                # SIM preview keeps a transparent bg so the dock pages/video layer below stay visible;
                # the default build paints an opaque black bg. Neither uses LV_STYLE_OPA.
                self.assertEqual(lay['preview']['bg_opa'], 0 if variant == 'sim' else 255)
                self.assertEqual(lay['preview']['opa'], 255)
                self.assertEqual(lay['preview']['clk'], True)
                if variant == 'sim':
                    # the stand-in button class has no theme default; main.c paints bg+3px border each refresh
                    self.assertEqual(sb['bg_opa'], 0)
                    self.assertEqual(sb['clk'], True)
                tables['%s-%s' % (variant, mode)] = {
                    'status': exp_status, 'preview': exp_preview, 'dock': exp_dock, 'stop': exp_stop,
                    'view': {k: v[k] for k in ('view_x', 'view_y', 'view_w', 'view_h', 'scale', 'img_left', 'img_top')},
                    'g_view_h': s.ui()['view_h'],
                    'obj_ids': {'status': st['id'] if st else None, 'preview': lay['preview']['id'],
                                'dock': dk['id'] if dk else None, 'stop': sb['id'] if sb else None},
                    'children': [[o['id'], o['kind'], o['text'], o['x'], o['y'], o['w'], o['h']]
                                 for o in scr if o['vis']][:10],
                }
        _evidence('rect_layout_tables.json', tables)
        # the recommended SIM-normal instance (spec example)
        self.assertEqual(tables['sim-normal']['preview'], (0, 136, 720, 456))
        self.assertEqual(tables['sim-normal']['preview'][1] + tables['sim-normal']['preview'][3] / 2, 364.0)
        self.assertEqual(tables['sim-normal']['view']['scale'], 0.8444444537162781 or tables['sim-normal']['view']['scale'])
        self.assertAlmostEqual(tables['sim-normal']['view']['scale'], 456.0 / 540.0, places=6)
        self.assertEqual(tables['sim-normal']['view']['img_left'], 56.0)
        self.assertEqual(tables['sim-normal']['view']['img_top'], 136.0)
        self.assertEqual(tables['sim-immersive']['preview'], (0, 84, 720, 636))
        self.assertEqual(tables['default-normal']['preview'], (0, 52, 720, 540))
        self.assertEqual(tables['default-immersive']['preview'], (0, 0, 720, 720))

    def test_mode_switch_and_shared_viewport_recompute(self):
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        v0 = s.view()
        self.assertEqual((v0['view_y'], v0['view_h']), (136.0, 456.0))
        s.immersive_via_tap((360, 364))
        v1 = s.view()
        self.assertEqual((v1['view_y'], v1['view_h']), (84.0, 636.0))
        # back to normal via another single tap (blank preview point)
        s.immersive_via_tap((360, 402), expect=0)
        v2 = s.view()
        self.assertEqual((v2['view_y'], v2['view_h']), (136.0, 456.0))
        self.assertEqual(v2['scale'], v0['scale'])
        self.assertEqual(s.ui()['immersive'], 0)

    def test_preview_point_allowed_matches_hit_order_all_modes(self):
        """For every point of a coarse grid across the screen:
        preview_point_allowed(x,y) must be true exactly when the point is
        inside the effective preview rect (normal: status strip, dock row,
        STOP block and the other chrome are never preview points) and the
        stand-in hit test lands on the preview object.  Outside the preview
        rect the hit may land on a chrome control or on nothing (areas LVGL
        does not hit-test at all, e.g. the STOP band); it is never allowed."""
        report = {}
        for variant in ('sim', 'default'):
            for mode in ('normal', 'immersive'):
                s = Sim(variant)
                s.load_image(720, 540, 1280, 960)
                if mode == 'immersive':
                    s.immersive_via_tap((360, 364 if variant == 'sim' else 322))
                t, lay = s.layout()
                pv_id = lay['preview']['id']
                exp_pv = ((0, 0, 720, 720) if mode == 'immersive' else (0, 52, 720, 540)) if variant == 'default' else \
                    ((0, 84, 720, 636) if mode == 'immersive' else (0, 136, 720, 456))
                s.lib.lib.p15_hitcheck_reset()
                s.lib.lib.p15_hitcheck_install(1)
                mism = []
                allowed_pts = []
                raised = []      # chrome hit inside the preview rect (legit control)
                rect_nonhit = []  # inside the preview rect, hit falls through to nothing
                n_ok = 0
                for y in range(4, 720, 18):
                    for x in range(4, 720, 18):
                        hit = s.hit(x, y)
                        al = s.allowed(x, y)
                        hit_preview = (hit == 0) or (hit == pv_id)
                        in_rect = (exp_pv[0] <= x < exp_pv[0] + exp_pv[2] and
                                   exp_pv[1] <= y < exp_pv[1] + exp_pv[3])
                        n_ok += 1
                        if al and not (in_rect and hit_preview):
                            mism.append((x, y, al, hit, in_rect))
                        if not al and in_rect and hit_preview:
                            rect_nonhit.append((x, y, hit))
                        if in_rect and hit not in (0, pv_id):
                            raised.append((x, y, hit))
                        if al:
                            allowed_pts.append((x, y))
                s.lib.lib.p15_hitcheck_install(0)
                # hook counters/message are static in the harness TU: read
                # them through the harness accessor p15_hitcheck_status().
                mism_hook, checks_hook, first_msg = s.hitcheck_status()
                self.assertGreater(checks_hook, 0)
                self.assertEqual(mism, [], (variant, mode))
                self.assertEqual(mism_hook, len(rect_nonhit), (variant, mode, first_msg))
                # STOP region never allowed in SIM
                if variant == 'sim':
                    for (x, y) in ((510, 2), (600, 40), (689, 81), (511, 3), (688, 80)):
                        self.assertFalse(s.allowed(x, y))
                        self.assertEqual(s.hit(x, y), lay['stop']['id'])
                # status strip / dock row are never preview points in normal
                if mode == 'normal':
                    st_y = 84 if variant == 'sim' else 0
                    for (x, y) in ((360, st_y + 6), (300, st_y + 16), (360, 592), (60, 650), (400, 700), (700, 600)):
                        self.assertFalse(s.allowed(x, y), (variant, mode, x, y))
                    self.assertTrue(s.allowed(360, 136 if variant == 'sim' else 52))
                    self.assertTrue(s.allowed(360, 591 if variant == 'sim' else 591))
                # sync entry button
                if variant == 'sim':
                    se = lay['sync_entry']
                    self.assertIsNotNone(se)
                    self.assertEqual((se['x'], se['y'], se['w'], se['h']), (8, 518, 176, 58))
                    self.assertFalse(s.allowed(se['x'] + 5, se['y'] + 5))
                    self.assertEqual(s.hit(se['x'] + 5, se['y'] + 5), se['id'])
                # any grid point inside the preview rect whose hit falls through
                # to the preview object although preview_point_allowed is
                # false: the hit test lacks the SLIM guard column of the touch
                # path (pre-existing rule; listed, not hidden).
                report['%s-%s' % (variant, mode)] = {
                    'points': n_ok, 'allowed': len(allowed_pts),
                    'allowed_and_hit_preview': len(allowed_pts),
                    'mismatch_allowed_without_preview': len(mism),
                    'hook_mismatch': mism_hook, 'hook_checks': checks_hook,
                    'chrome_inside_preview_rect': len(raised),
                    'preview_hit_in_guard_or_letterbox_outside_preview_allowed': rect_nonhit[:20],
                    'guard_note': 'slides 52-53: FINDER_ZOOM_GUARD_X column (x>=648) and 8 px around zoom buttons refuse touch; LVGL hit test on the preview object does not know these guards',
                }
        _evidence('hit_order_vs_preview_allowed.json', report)

    def test_zoom_and_reticle_controls_not_preview_points(self):
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        t, lay = s.layout()
        def label_of(o):
            return ''.join(k['text'] for k in t.kids.get(o['id'], []))
        zin = [o for o in t.kids[pv_id_of(lay)] if o['kind'] == 3 and label_of(o) == '+'][0]
        zout = [o for o in t.kids[pv_id_of(lay)] if o['kind'] == 3 and label_of(o) == '-'][0]
        self.assertEqual((zin['x'], zin['y'], zin['w'], zin['h']), (654, 178, 56, 56))
        self.assertEqual((zout['x'], zout['y'], zout['w'], zout['h']), (654, 244, 56, 56))
        for o in (zin, zout):
            cx, cy = o['x'] + o['w'] // 2, o['y'] + o['h'] // 2
            self.assertFalse(s.allowed(cx, cy))
            self.assertEqual(s.hit(cx, cy), o['id'])
            # the corners of the rect are outside hit (the stand-in stores the
            # button's own geometry; the centre is inside)
        ret = [o for o in t.kids[pv_id_of(lay)] if o['kind'] == 3 and any(k['text'] == 'RETICLE' for k in t.kids[o['id']])][0]
        self.assertEqual((ret['x'], ret['y'], ret['w'], ret['h']), (8, 144, 128, 44))
        self.assertFalse(s.allowed(20, 150))
        self.assertEqual(s.hit(20, 150), ret['id'])
        # zoom guard column
        self.assertFalse(s.allowed(660, 200))
        # immersive hides zoom/reticle: those points become preview points
        s.immersive_via_tap((360, 364))
        self.assertTrue(s.allowed(680, 200))
        self.assertTrue(s.allowed(20, 150))
        self.assertEqual(s.hit(680, 200), pv_id_of(s.layout()[1]))


def venv_bool(r):
    return r is not None


def pv_id_of(lay):
    return lay['preview']['id']


class PlacementAndRoundTripTests(unittest.TestCase):
    """二: independent screen reference; parameterized round trips."""

    CASES = [
        # (jpeg, frame, rot, flip_h, flip_v, zoom, pan_kind)
        ((720, 540), (1280, 960), 0, 0, 0, 1.0, 'none'),
        ((720, 540), (1280, 960), 0, 0, 0, 2.0, 'none'),
        ((720, 540), (1280, 960), 0, 0, 0, 4.0, 'none'),
        ((720, 540), (1280, 960), 0, 0, 0, 2.0, 'edge'),
        ((720, 540), (1280, 960), 1, 0, 0, 1.0, 'none'),
        ((720, 540), (1280, 960), 2, 0, 0, 1.5, 'none'),
        ((720, 540), (1280, 960), 3, 0, 0, 1.0, 'none'),
        ((720, 540), (1280, 960), 0, 1, 0, 1.0, 'none'),
        ((720, 540), (1280, 960), 0, 0, 1, 1.0, 'none'),
        ((720, 540), (1280, 960), 0, 1, 1, 2.0, 'edge'),
        ((720, 540), (1280, 960), 2, 1, 1, 3.0, 'none'),
        ((960, 720), (1280, 960), 0, 0, 0, 1.0, 'none'),
        ((960, 720), (1280, 960), 3, 0, 1, 2.0, 'edge'),
        ((540, 960), (1280, 960), 1, 0, 0, 1.0, 'none'),   # portrait JPEG (rotated)
        ((960, 540), (1920, 1080), 0, 0, 0, 1.0, 'none'),  # non-4:3 JPEG
        ((640, 426), (1280, 960), 0, 0, 0, 1.0, 'none'),   # ROI/binning odd size
        ((360, 270), (1280, 960), 0, 0, 0, 2.0, 'none'),   # binned 1/4 size
        ((800, 600), (1600, 1200), 2, 1, 0, 1.25, 'edge'),
    ]

    def _run(self, variant, mode, case, samples):
        jpeg, frame, rot, fh, fv, zoom, pan_kind = case
        s = Sim(variant)
        s.load_image(jpeg[0], jpeg[1], frame[0], frame[1], rot, fh, fv)
        if mode == 'immersive':
            s.immersive_via_tap((360, 364 if variant == 'sim' else 322))
        # set zoom and pan through the firmware state (apply_zoom + g_pan)
        s.lib.lib.p15_apply_zoom(float(zoom))
        pan = (0.0, 0.0)
        if pan_kind == 'edge':
            # large pan gets clamped by the firmware; independent ref clamps too
            pan = (400.0, -260.0)
        s.lib.lib.p15_set_pan(float(pan[0]), float(pan[1]))
        s.tick()
        v = s.view()
        ind = Q.independent_place(variant, mode, jpeg[0], jpeg[1], frame[0], frame[1],
                                  zoom, pan[0], pan[1], rot, fh, fv)
        # the firmware snapshot must equal the independent fit/clamp
        self.assertAlmostEqual(v['scale'], ind['scale'], places=6, msg=(variant, mode, case))
        self.assertAlmostEqual(v['img_left'], ind['left'], places=4, msg=(variant, mode, case))
        self.assertAlmostEqual(v['img_top'], ind['top'], places=4, msg=(variant, mode, case))
        self.assertAlmostEqual(v['pan_x'], ind['pan_x'], places=4)
        self.assertAlmostEqual(v['pan_y'], ind['pan_y'], places=4)
        # everything the firmware places at scale must stay inside the viewport
        if ind['iw'] < ind['vw'] - 1e-6 or ind['ih'] < ind['vh'] - 1e-6:
            pass  # fitted images are fully inside; zoomed edges may clip (black bars / clip)
        ok = True
        reports = []
        for (fx, fy) in samples:
            u, vv = _frame_to_image((fx, fy), jpeg, frame, rot, fh, fv)
            sx, sy, _ = _indep_fwd(variant, mode, jpeg, frame, rot, fh, fv, zoom, pan, (u, vv))
            # choose integer touch point: round to nearest pixel; the resulting
            # frame error is the rounding budget (<= 1 screen px per axis ->
            # in frame px: 1 / (scale * jpeg_w/frame_w) etc.)
            ix, iy = int(math.floor(sx + 0.5)), int(math.floor(sy + 0.5))
            if not (ind['vx'] <= ix < ind['vx'] + ind['vw'] and ind['vy'] <= iy < ind['vy'] + ind['vh']):
                continue
            allowed = s.allowed(ix, iy)
            if not allowed:
                # controls (zoom buttons, reticle chip) may cover the point; skip
                continue
            r, (cx, cy, _, _) = s.pick(ix, iy)
            if not r:
                # black bar or outside the image (bar region)
                continue
            # frame error vs the integer click
            ex, ey = cx - fx, cy - fy
            # screen position of the returned frame point, per the independent ref
            u2, v2 = _frame_to_image((cx, cy), jpeg, frame, rot, fh, fv)
            sx2, sy2, _ = _indep_fwd(variant, mode, jpeg, frame, rot, fh, fv, zoom, pan, (u2, v2))
            e_sx, e_sy = sx2 - ix, sy2 - iy
            reports.append({'frame': [fx, fy], 'tap': [ix, iy], 'picked': [cx, cy],
                            'err_frame_cont': [cx - (sx - ind['left']) / ind['scale'] * 0 + 0, 0],
                            'err_screen_from_tap': [e_sx, e_sy]})
            ok = ok and abs(e_sx) <= 1.0 and abs(e_sy) <= 1.0
        self.assertTrue(ok, (variant, mode, case, reports[:3]))
        return {'snapshot': {k: v[k] for k in ('view_y', 'view_h', 'scale', 'img_left', 'img_top', 'pan_x', 'pan_y')},
                'indep': {k: ind[k] for k in ('scale', 'left', 'top', 'pan_x', 'pan_y', 'max_px', 'max_py')},
                'samples': reports}

    def test_parameterized_round_trip(self):
        """Independent screen reference: a screen point computed from raw
        frame/jpeg/zoom/pan/orientation inputs is fed into the firmware's
        real calibration view snapshot + picker (screen -> frame) and the
        firmware's forward helper (frame -> screen through the marker),
        and compared with the independent reference.  Calibration mode keeps
        the operator's zoom/pan only after it is re-applied inside
        calibration: enter_calibration() saves and resets the view, so the
        test sets zoom/pan through the same state after entering."""
        results = {}
        max_int_frame = 0.0
        max_int_screen = 0.0
        n_int = 0
        for variant in ('sim', 'default'):
            for mode in ('normal', 'immersive'):
                for case in self.CASES:
                    jpeg, frame, rot, fh, fv, zoom, pan_kind = case
                    s = Sim(variant)
                    s.load_image(jpeg[0], jpeg[1], frame[0], frame[1], rot, fh, fv)
                    if mode == 'immersive':
                        s.immersive_via_tap((360, 364 if variant == 'sim' else 322))
                    pan = (400.0, -260.0) if pan_kind == 'edge' else (0.0, 0.0)
                    s.enter_calibration()
                    # re-apply zoom/pan inside calibration: the operator's
                    # zoom is restored and the view snapshot must be the
                    # independent reference for those inputs
                    if zoom > 1.0 or pan_kind == 'edge':
                        s.lib.lib.p15_apply_zoom(float(zoom))
                        s.lib.lib.p15_set_pan(float(pan[0]), float(pan[1]))
                        s.tick()
                    v = s.view()
                    ind = Q.independent_place(variant, mode, jpeg[0], jpeg[1], frame[0], frame[1],
                                              zoom, pan[0], pan[1], rot, fh, fv)
                    self.assertAlmostEqual(v['scale'], ind['scale'], places=5, msg=(variant, mode, case))
                    self.assertAlmostEqual(v['img_left'], ind['left'], places=3, msg=(variant, mode, case))
                    self.assertAlmostEqual(v['img_top'], ind['top'], places=3, msg=(variant, mode, case))
                    self.assertAlmostEqual(v['pan_x'], ind['pan_x'], places=3, msg=(variant, mode, case))
                    self.assertAlmostEqual(v['pan_y'], ind['pan_y'], places=3, msg=(variant, mode, case))
                    # sample frame points (centre, quadrants, corners) that are
                    # displayed inside the visible image; only integer taps are
                    # fed to the C picker (it takes integer screen coords)
                    fw, fh_ = frame
                    pts = [(fw * 0.421875, fh_ * 0.395833), (fw * 0.5, fh_ * 0.5),
                           (fw * 0.75, fh_ * 0.25), (fw * 0.25, fh_ * 0.75),
                           (fw * 0.123, fh_ * 0.456), (fw * 0.88, fh_ * 0.876)]
                    for (fx, fy) in pts:
                        u, vv = _frame_to_image((fx, fy), jpeg, frame, rot, fh, fv)
                        sx, sy, _ = _indep_fwd(variant, mode, jpeg, frame, rot, fh, fv, zoom, pan, (u, vv))
                        if not (ind['vx'] + 1 <= sx < ind['vx'] + ind['vw'] - 1 and
                                ind['vy'] + 1 <= sy < ind['vy'] + ind['vh'] - 1):
                            continue
                        if not (0.0 <= u <= jpeg[0] and 0.0 <= vv <= jpeg[1]):
                            continue
                        ix, iy = int(math.floor(sx + 0.5)), int(math.floor(sy + 0.5))
                        if not s.allowed(ix, iy):
                            continue
                        r, (cx, cy, _, _) = s.pick(ix, iy)
                        if not r:
                            continue
                        n_int += 1
                        # expected frame point for the integer tap (independent
                        # placement inverse)
                        u_t = (ix - ind['left']) / ind['scale']
                        v_t = (iy - ind['top']) / ind['scale']
                        efx, efy = _image_to_frame((u_t, v_t), jpeg, frame, rot, fh, fv)
                        err_f = max(abs(cx - efx), abs(cy - efy))
                        max_int_frame = max(max_int_frame, err_f)
                        # screen position of the picked point per independent ref
                        u2, v2 = _frame_to_image((cx, cy), jpeg, frame, rot, fh, fv)
                        sx2 = ind['left'] + u2 * ind['scale']
                        sy2 = ind['top'] + v2 * ind['scale']
                        e_s = max(abs(sx2 - ix), abs(sy2 - iy))
                        max_int_screen = max(max_int_screen, e_s)
                        self.assertLessEqual(err_f, 0.01, (variant, mode, case, fx, fy, cx, cy, efx, efy))
                        self.assertLessEqual(e_s, 1.0 + 1e-6, (variant, mode, case, ix, iy, sx2, sy2))
                        results.setdefault('%s-%s' % (variant, mode), []).append(
                            {'case': list(case[:6]), 'pan': pan_kind, 'tap': [ix, iy], 'picked': [cx, cy],
                             'model_frame': [efx, efy], 'err_frame': [cx - efx, cy - efy], 'err_screen': e_s})
        _evidence('round_trip_samples.json', {'max_int_frame_err': max_int_frame,
                                              'max_int_screen_err': max_int_screen,
                                              'n_int': n_int, 'samples': results})
        self.assertGreater(n_int, 100)

    def test_continuous_round_trip_through_c_transform(self):
        """Continuous round trip measured through the firmware's own view /
        transform snapshot: for pre-projected non-integer screen points inside
        the visible image, screen -> frame (firmware inverse via the
        calibration pick at the nearest integer tap) and frame -> screen
        (firmware forward via the calibration candidate marker) are compared
        with the independent reference.  The reference never uses the
        firmware's coordinate helpers, and the frame points for the forward
        leg are produced by the firmware's own returned frame coordinates."""
        worst_pick = 0.0
        worst_mark = 0.0
        n = 0
        for variant in ('sim', 'default'):
            for mode in ('normal', 'immersive'):
                for case in (((720, 540), (1280, 960), 0, 0, 0, 1.0, 'none'),
                             ((540, 720), (1280, 960), 3, 1, 0, 1.0, 'none'),
                             ((720, 540), (1280, 960), 2, 0, 0, 2.0, 'edge')):
                    jpeg, frame, rot, fh, fv, zoom, pan_kind = case
                    s = Sim(variant)
                    s.load_image(jpeg[0], jpeg[1], frame[0], frame[1], rot, fh, fv)
                    if mode == 'immersive':
                        s.immersive_via_tap((360, 364 if variant == 'sim' else 322))
                    s.lib.lib.p15_apply_zoom(float(zoom))
                    pan = (400.0, -260.0) if pan_kind == 'edge' else (0.0, 0.0)
                    s.lib.lib.p15_set_pan(float(pan[0]), float(pan[1]))
                    s.tick()
                    # calibration mode prints its own panel while the view
                    # composition stays the normal one (status strip + preview +
                    # dock row; immersive hides the strip and the dock).  The
                    # firmware saves the operator's zoom/pan and starts the
                    # calibration view re-centred (zoom 1, pan 0); the zoom / pan
                    # cases are covered by the pick tests that set zoom/pan
                    # inside calibration through apply_zoom + set_pan.
                    s.enter_calibration()
                    pan = (0.0, 0.0)
                    zoom_c = 1.0
                    ind = Q.independent_place(variant, mode, jpeg[0], jpeg[1], frame[0], frame[1],
                                              zoom_c, pan[0], pan[1], rot, fh, fv)
                    vv = s.view()
                    self.assertAlmostEqual(vv['scale'], ind['scale'], places=5, msg=(variant, mode, case))
                    self.assertAlmostEqual(vv['img_left'], ind['left'], places=3, msg=(variant, mode, case))
                    self.assertAlmostEqual(vv['img_top'], ind['top'], places=3, msg=(variant, mode, case))
                    # sample taps: centre of the visible viewport and several
                    # fixed offsets that land inside the image for every case
                    samples = []
                    for (dx, dy) in ((0.0, 0.0), (-0.5, 0.37), (0.41, -0.43), (-0.23, -0.31), (0.33, 0.47)):
                        sx = ind['vx'] + ind['vw'] * (0.5 + dx * 0.5)
                        sy = ind['vy'] + ind['vh'] * (0.5 + dy * 0.5)
                        samples.append((sx, sy))
                    for (sx, sy) in samples:
                        ix, iy = int(math.floor(sx + 0.5)), int(math.floor(sy + 0.5))
                        if not (ind['vx'] + 1 <= ix < ind['vx'] + ind['vw'] - 1 and
                                ind['vy'] + 1 <= iy < ind['vy'] + ind['vh'] - 1):
                            continue
                        if not s.allowed(ix, iy):
                            continue
                        r, (cx, cy, _, _) = s.pick(ix, iy)
                        if not r:
                            continue
                        # expected pick for the integer tap (independent model)
                        u_t = (ix - ind['left']) / ind['scale']
                        v_t = (iy - ind['top']) / ind['scale']
                        efx, efy = _image_to_frame((u_t, v_t), jpeg, frame, rot, fh, fv)
                        err = max(abs(cx - efx), abs(cy - efy))
                        worst_pick = max(worst_pick, err)
                        n += 1
                        # forward leg: the firmware's marker for the returned
                        # frame point against the independent screen projection
                        t, lay = s.layout()
                        dot = [o for o in t.kids[lay['preview']['id']]
                               if o['kind'] == 2 and o['w'] == 8 and o['h'] == 8 and o['vis']]
                        self.assertEqual(len(dot), 1, (variant, mode, case))
                        mark_cx = dot[0]['x'] + 4
                        mark_cy = dot[0]['y'] + 4
                        u2, v2 = _frame_to_image((cx, cy), jpeg, frame, rot, fh, fv)
                        # frame point outside the displayed image lies in a
                        # black bar / outside the image: no marker expected
                        inside = (0.0 <= u2 <= jpeg[0] and 0.0 <= v2 <= jpeg[1])
                        if not inside:
                            continue
                        sx2, sy2, _ = _indep_fwd(variant, mode, jpeg, frame, rot, fh, fv, zoom_c, pan, (u2, v2))
                        merr = max(abs(mark_cx - sx2), abs(mark_cy - sy2))
                        worst_mark = max(worst_mark, merr)
                        self.assertLessEqual(abs(mark_cx - sx2), 1.0 + 1e-6,
                                             (variant, mode, case, mark_cx, sx2))
                        self.assertLessEqual(abs(mark_cy - sy2), 1.0 + 1e-6,
                                             (variant, mode, case, mark_cy, sy2))
        self.assertGreater(n, 10)
        self.assertLessEqual(worst_pick, 0.01, worst_pick)
        _evidence('continuous_round_trip.json', {'n': n, 'max_pick_err_frame': worst_pick,
                                                 'max_marker_err_screen': worst_mark})

    def test_invisible_points_never_become_calibration_points(self):
        """Black bars, status strip, dock row, STOP block, screen outside the
        preview and controls never place a calibration point; the previous
        pick is kept and nothing is clamped into writable points."""
        for variant in ('sim', 'default'):
            s = Sim(variant)
            s.load_image(720, 540, 1280, 960)
            s.enter_calibration()
            for (x, y) in ((360, 200), (300, 300), (420, 400)):  # visible & inside image
                if s.allowed(x, y):
                    r, pt = s.pick(x, y)
                    if r:
                        break
            else:
                self.fail('no valid pick found in ' + variant)
            first = pt
            s.enter_calibration()  # re-enter: candidate = saved/previous
            # set candidate through a valid pick, then try invalid ones
            r, pt0 = s.pick(360, 300 if variant == 'sim' else 200)
            if not r:
                r, pt0 = s.pick(360, 300)
            self.assertTrue(r)
            # black bars: inside the preview rect (touch gate allows the
            # rectangle) but outside the displayed image -> the picker itself
            # must reject them and keep the previous candidate (no clamping).
            # default build: 720x540 image in a 720x540 viewport -> no black bars
            bars = [(20, 364), (40, 400), (700, 300), (680, 364)] if variant == 'sim' else []
            # chrome/outside the preview rect: refused by the touch gate
            gate_bad = [(300, 100), (360, 130), (360, 592), (300, 605), (500, 650), (700, 700),
                        (600, 40), (515, 10), (685, 78), (20, 525)] if variant == 'sim' else \
                [(300, 30), (360, 51), (360, 592), (360, 600), (500, 650)]
            rejected = []
            for (x, y) in bars:
                r, pt = s.pick(x, y)
                self.assertFalse(r, (variant, x, y))
                self.assertEqual(pt[:2], pt0[:2], (variant, x, y, 'candidate changed'))
                rejected.append((x, y))
            for (x, y) in gate_bad:
                self.assertFalse(s.allowed(x, y), (variant, x, y))
                r, pt = s.pick(x, y)
                self.assertFalse(r, (variant, x, y))
                self.assertEqual(pt[:2], pt0[:2], (variant, x, y, 'candidate changed'))
                msg = s.ui()['g_cal_msg']
                self.assertIn('Tap inside the camera image', msg)
                rejected.append((x, y))
            _evidence('invisible_points_%s.json' % variant,
                      {'valid_candidate': pt0[:2], 'black_bar_rejected': bars,
                       'gate_refused': gate_bad})

    def test_corners_of_image_and_black_bar_edges(self):
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)  # 608x456 image at (56,136)
        s.enter_calibration()
        # just inside each image corner (touch coords are pixel centres: the
        # image spans x 56..664, y 136..592 in continuous coords)
        for (x, y) in ((57, 137), (663, 137), (57, 591), (663, 591)):
            self.assertTrue(s.allowed(x, y), (x, y))
            r, pt = s.pick(x, y)
            self.assertTrue(r, (x, y))
        # black bars (left/right of the 608 px wide image) are inside the
        # preview rect so the touch gate allows them, but the pick itself
        # rejects them (never clamps into the image)
        for (x, y) in ((30, 364), (690, 364)):
            self.assertTrue(s.allowed(x, y), (x, y))
            r, _ = s.pick(x, y)
            self.assertFalse(r, (x, y))
        # outside the preview rect: the status strip (y<136) and the dock row
        # (y>=592) are refused by both the gate and the picker
        for (x, y) in ((360, 135), (360, 592)):
            self.assertFalse(s.allowed(x, y), (x, y))
            r, _ = s.pick(x, y)
            self.assertFalse(r, (x, y))


class CrossCheckTests(unittest.TestCase):
    """二: the stand-in self-check -- give it the OLD viewport (pre-fix
    origin) and the independent reference must catch the origin error."""

    def test_old_viewport_is_caught(self):
        """The pre-fix numbers: SIM normal view_y=52, view_h=584, scale=1.0,
        img_top=74 for the 720x540 JPEG in a 1280x960 frame.  The independent
        reference says scale=456/540, img_top=136.  A frame point (540, 380)
        maps to 312.4/317.2 (ref) vs 303.75/292.5 (old) -- the old viewport
        disagrees by more than 20 px on the same point."""
        jpeg, frame = (720, 540), (1280, 960)
        ind = Q.independent_place('sim', 'normal', 720, 540, 1280, 960, 1.0, 0, 0, 0, 0, 0)
        u, v = _frame_to_image((540.0, 380.0), jpeg, frame, 0, 0, 0)
        sx, sy, _ = _indep_fwd('sim', 'normal', jpeg, frame, 0, 0, 0, 1.0, (0.0, 0.0), (u, v))
        # old viewport
        old_scale, old_top = 1.0, 74.0
        osx, osy = 0 + u * old_scale, old_top + v * old_scale
        self.assertGreater(abs(sx - osx) + abs(sy - osy), 20.0)
        # and the fixed firmware agrees with the reference
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        v = s.view()
        self.assertAlmostEqual(v['scale'], ind['scale'], places=6)
        self.assertAlmostEqual(v['img_top'], ind['top'], places=4)
        self.assertAlmostEqual(v['img_left'], ind['left'], places=4)
        # independent screen point -> real click path -> returned frame point
        s.enter_calibration()
        ix, iy = int(math.floor(sx + 0.5)), int(math.floor(sy + 0.5))
        r, pt = s.pick(ix, iy)
        self.assertTrue(r)
        # frame error of the integer tap: <= 1 screen px expressed in frame px
        frame_per_screen_x = 1280.0 / 720.0 / ind['scale']
        frame_per_screen_y = 960.0 / 540.0 / ind['scale']
        self.assertLessEqual(abs(pt[0] - 540.0), 0.5 * frame_per_screen_x + 0.01)
        self.assertLessEqual(abs(pt[1] - 380.0), 0.5 * frame_per_screen_y + 0.01)

    def test_example_point_values(self):
        """Spec example: SIM normal, 1280x960 frame, 720x540 JPEG, 1x, no
        pan/rot/mirror -> viewport h 456, center (360, 364), image 608x456,
        bars 56 px each side, frame point (540, 380) -> screen ~ (312.5,
        316.5) with pixel-centre convention."""
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        v = s.view()
        self.assertAlmostEqual(v['view_w'], 720.0)
        self.assertAlmostEqual(v['view_h'], 456.0)
        self.assertAlmostEqual(v['view_y'] + v['view_h'] / 2, 364.0)
        self.assertAlmostEqual(v['view_x'] + v['view_w'] / 2, 360.0)
        self.assertAlmostEqual(v['scale'] * 720, 608.0, places=4)
        self.assertAlmostEqual(v['scale'] * 540, 456.0, places=4)
        self.assertAlmostEqual(v['img_left'], 56.0, places=4)
        self.assertAlmostEqual(720 - (v['img_left'] + v['scale'] * 720), 56.0, places=4)
        sx = v['img_left'] + 540.0 * (720.0 / 1280.0) * v['scale']
        sy = v['img_top'] + 380.0 * (540.0 / 960.0) * v['scale']
        self.assertAlmostEqual(sx, 312.5, places=4)
        self.assertAlmostEqual(sy, 316.5, places=4)
        # feed the integer screen point into the real click path
        s.enter_calibration()
        for (ix, iy) in ((313, 317), (312, 316)):
            r, pt = s.pick(ix, iy)
            self.assertTrue(r)
            self.assertLess(abs(pt[0] - 540.0), 1280.0 / 720.0 / v['scale'])
            self.assertLess(abs(pt[1] - 380.0), 960.0 / 540.0 / v['scale'])
        _evidence('example_instance.json', {'view': {k: v[k] for k in ('view_x', 'view_y', 'view_w', 'view_h', 'scale', 'img_left', 'img_top')},
                                            'screen_point_of_frame_540_380': [sx, sy]})


class StopTouchTests(unittest.TestCase):
    """二: STOP four boundaries and one pixel outside, adjacent +-, status bar,
    dock, drag-into STOP; valid press exactly once, invalid touches zero
    requests; press accepted immediately (no wait for release)."""

    def test_stop_boundaries_and_single_press(self):
        report = {}
        for mode in ('normal', 'immersive'):
            s = Sim('sim')
            s.load_image(720, 540, 1280, 960)
            if mode == 'immersive':
                s.immersive_via_tap((360, 364))
            t, lay = s.layout()
            stop_id = lay['stop']['id']
            # five points inside (corners + centre) -> hit STOP; outside points -> not
            inside = [(510, 2), (689, 2), (510, 81), (689, 81), (600, 41), (511, 3), (688, 80)]
            outside = [(509, 2), (690, 2), (510, 1), (689, 82), (509, 41), (690, 41),
                       (600, 0), (600, 82), (510, 83), (600, 83)]
            rows = []
            for (x, y) in inside + outside:
                h = s.hit(x, y)
                al = s.allowed(x, y)
                expect_hit = (x, y) in inside
                self.assertEqual(h == stop_id, expect_hit, (mode, x, y, h, stop_id))
                self.assertFalse(al, (mode, x, y))
                rows.append({'pt': [x, y], 'hit_stop': h == stop_id, 'preview_allowed': al})
            # a valid press is accepted on the press tick itself (no wait for
            # release / long press / second tap / dialog) and triggers once
            for (px, py) in inside:
                s = Sim('sim')
                s.load_image(720, 540, 1280, 960)
                if mode == 'immersive':
                    s.immersive_via_tap((360, 364))
                s.lib.lib.p15_usb_link_stop_press_calls()
                before = s.lib.lib.p15_usb_link_stop_press_calls()
                s.lib.touch([(px, py)])
                s.tick()
                ui = s.ui()
                self.assertTrue(ui['stop_trigger'], (mode, px, py, ui))
                self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1, (mode, px, py))
                self.assertEqual(ui['g_stop_label'], 'Stopping…')
                # held contact: repeated ticks do not trigger again
                for _ in range(5):
                    s.lib.advance(40000); s.tick()
                self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1, (mode, px, py))
                # release: still no second request
                s.lib.touch([]); s.tick()
                self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1)
            # invalid touches: zero requests
            for (px, py) in outside:
                s = Sim('sim')
                s.load_image(720, 540, 1280, 960)
                if mode == 'immersive':
                    s.immersive_via_tap((360, 364))
                before = s.lib.lib.p15_usb_link_stop_press_calls()
                s.lib.touch([(px, py)]); s.tick()
                s.lib.touch([]); s.tick()
                self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before, (mode, px, py))
                self.assertFalse(s.ui()['stop_trigger'])
            report[mode] = rows
        _evidence('stop_boundaries.json', report)

    def test_drag_into_stop_does_not_trigger(self):
        """A contact that starts on the preview and drags into the STOP rect
        is not a fresh press on STOP: zero requests."""
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        before = s.lib.lib.p15_usb_link_stop_press_calls()
        s.lib.touch([(400, 300)]); s.tick()
        self.assertTrue(s.ui()['preview_touch'])
        for (x, y) in ((450, 200), (520, 120), (600, 60), (600, 41)):
            s.lib.touch([(x, y)]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before)
        s.lib.touch([]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before)

    def test_drag_from_stop_out_keeps_single_trigger(self):
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        before = s.lib.lib.p15_usb_link_stop_press_calls()
        s.lib.touch([(600, 41)]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1)
        s.lib.touch([(400, 300)]); s.tick()
        s.lib.touch([(400, 310)]); s.tick()
        s.lib.touch([]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1)

    def test_status_bar_dock_and_sync_entry_not_stop(self):
        """Touches on the status strip, dock row and the Sync entry never
        produce STOP requests (valid or invalid)."""
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        before = s.lib.lib.p15_usb_link_stop_press_calls()
        for (x, y) in ((300, 100), (360, 130), (20, 525), (360, 600), (400, 650), (700, 700)):
            s.lib.touch([(x, y)]); s.tick()
            s.lib.touch([]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before)
        self.assertFalse(s.ui()['stop_trigger'])

    def test_stop_visible_and_usable_with_sync_confirm_ui(self):
        """With the Sync confirmation page open (Sync confirm UI state), the
        STOP button stays visible, on layer_top at its rect and a press is
        accepted once."""
        s = Sim('sim')
        s.load_image(720, 540, 1280, 960)
        # drive the real sync state machine into CONFIRMING via the real
        # panel open + a real single tap?  The panel open is reached through
        # the screen Sync entry button (LVGL event callback).  The host has no
        # command worker, so the prepare flow is not run here; instead put
        # the real g_sync_ctx into CONFIRMING through the exported test hook
        # and refresh the UI through sync_ui_refresh (real function).
        s.lib.lib.p15_set_sync_ctx_for_test(4, 0, 3)  # FINDER_SYNC_STATE_CONFIRMING
        s.lib.lib.p15_sync_ui_refresh_pub()
        s.tick()
        t, lay = s.layout()
        sb = lay['stop']
        self.assertTrue(sb['vis'])
        self.assertEqual((sb['x'], sb['y'], sb['w'], sb['h']), STOP)
        self.assertEqual(sb['z'], len(t.kids[2]) - 1)  # topmost on layer_top
        # the sync modal is visible but cropped below the STOP band
        sync_modal = [o for o in t.kids[1] if any(k['id'] == o['id'] for k in t.kids[1]) and o['vis'] and o['y'] >= 84][-1]
        self.assertGreaterEqual(sync_modal['y'], 84)
        before = s.lib.lib.p15_usb_link_stop_press_calls()
        s.lib.touch([(600, 41)]); s.tick()
        self.assertEqual(s.lib.lib.p15_usb_link_stop_press_calls(), before + 1)
        self.assertTrue(s.ui()['stop_trigger'])



# ---------------------------------------------------------------------------
# 三: calibration pick (real C host harness) -> existing optics store path ->
# real adapter (bridge/sharpcap_control.py) -> main-axis J2000 -> FakeMount.
# The bridge side reuses the phase 15E L1 fixture verbatim (synthetic WCS,
# in-process fake SharpCap/mount/camera/dispatcher, isolated loopback
# simulation channel).  Nothing here touches a board, serial port, real
# service, SharpCap, real device or the network.
# ---------------------------------------------------------------------------
import test_finder_ui_phase15e as p15e        # noqa: E402
import test_finder_ui_phase15a as p15a        # noqa: E402
import test_finder_ui_phase15d as p15d        # noqa: E402

CMD_OPTICS_OP = 8      # firmware ui_cmd_t enum: CMD_SET_EXP=1 ... CMD_OPTICS_OP
OPTICS_SAVE_MATCH = '"command":"optics.calibration.save"'
OPTICS_PROFILES_MATCH = '"command":"optics.profiles"'
FRAME = (1000, 800)                 # Phase15ECamera / synthetic WCS frame
DEFAULT_VIEW = (720, 540, 0, 0, 0)  # displayed JPEG (720x540), rot, flip_h, flip_v
OVERSAMPLED_VIEW = (960, 720, 0, 0, 0)
PICK_SCREEN = (313, 317)            # SIM normal, 1x, no pan: inside the image


def _iso(i, j, jpeg, frame, rot=0, flip_h=0, flip_v=0):
    """Independent (displayed) image point -> camera frame point: the
    displayed JPEG is the frame scaled to the un-oriented source size,
    mirrored in source space, then rotated clockwise by rot*90."""
    Jw, Jh = jpeg
    fw, fh = frame
    sw, sh = (Jh, Jw) if rot % 2 else (Jw, Jh)
    u, v = i * (sw / Jw), j * (sh / Jh)
    if flip_h:
        u = sw - u
    if flip_v:
        v = sh - v
    if rot == 1:
        u, v = v, sw - u
    elif rot == 2:
        u, v = sw - u, sh - v
    elif rot == 3:
        u, v = sh - v, u
    return u * (fw / sw), v * (fh / sh)


def _indep_tan(hdr, x, y):
    """Independent 3D tangent-plane (gnomonic) check of a zero-based pixel:
    (xi, eta, 1) in the native frame of CRVAL is rotated into ICRS axes by
    the East/North/line-of-sight triad, then converted to RA/Dec."""
    ra0 = math.radians(float(hdr['CRVAL1']))
    dec0 = math.radians(float(hdr['CRVAL2']))
    dx = float(x) - float(hdr['CRPIX1'])
    dy = float(y) - float(hdr['CRPIX2'])
    xi = math.radians(float(hdr['CD1_1']) * dx + float(hdr['CD1_2']) * dy)
    eta = math.radians(float(hdr['CD2_1']) * dx + float(hdr['CD2_2']) * dy)
    los = (math.cos(dec0) * math.cos(ra0), math.cos(dec0) * math.sin(ra0), math.sin(dec0))
    east = (-math.sin(ra0), math.cos(ra0), 0.0)
    north = (-math.sin(dec0) * math.cos(ra0), -math.sin(dec0) * math.sin(ra0), math.cos(dec0))
    vec = [los[k] + xi * east[k] + eta * north[k] for k in range(3)]
    ra = math.degrees(math.atan2(vec[1], vec[0])) % 360.0
    dec = math.degrees(math.atan2(vec[2], math.hypot(vec[0], vec[1])))
    return ra, dec


def _sep_arcsec(ra1, dec1, ra2, dec2):
    p1, p2 = math.radians(dec1), math.radians(dec2)
    a = (math.sin((p2 - p1) / 2.0) ** 2 +
         math.cos(p1) * math.cos(p2) * math.sin(math.radians(ra2 - ra1) / 2.0) ** 2)
    a = max(0.0, min(1.0, a))
    return math.degrees(2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))) * 3600.0


class Pipeline(object):
    """Real adapter fixture (Phase15E) + real host C harness (SIM build)."""

    def __init__(self, testcase, header=None, mount=None, job_id='sol-15e-1',
                 install_solve=True, camera=None):
        self.header = header if header is not None else p15e.make_axis_header()
        self.f = p15e.Phase15EFixture(testcase, header=self.header,
                                      calibrate=False, job_id=None,
                                      camera=camera, mount=mount)
        self.t = testcase
        self.s = Sim('sim')
        self.geom = dict(self.f.geometry)
        self.profiles_log = []      # every adapter profiles response the firmware parsed
        self.save_exchange = None   # the firmware POST and the adapter's real reply
        self.install_frame(DEFAULT_VIEW)
        self.f.job_id = job_id
        if install_solve:
            self.f.install_solve()

    def install_solve(self):
        """A fresh solve on the CURRENT frame (the fixture's camera frame
        counter advances per displayed-frame read, so a new solve gets a new
        frame identity; the calibration and WCS are unchanged)."""
        self.f.install_solve()

    # -- adapter side ------------------------------------------------------
    def profiles_doc(self):
        return self.f.adapter.command_handlers['optics.profiles']({})

    def firmware_profiles(self):
        doc = self.profiles_doc()
        self.profiles_log.append(doc)
        self.s.refresh_profiles(doc)
        return doc

    def install_frame(self, view):
        """Displayed JPEG size / orientation as the finder shows it; then the
        firmware refreshes optics.profiles from the REAL adapter response."""
        Jw, Jh, rot, fh, fv = view
        self.s.load_image_keep_profiles(Jw, Jh, FRAME[0], FRAME[1], rot, fh, fv)
        return self.firmware_profiles()

    def enter_calibration(self):
        """The real calibration_enter() (alignment page -> Optical Alignment
        then the operator taps the preview).  A pending calibration layout
        request from the SIM stop page is applied first (idle ticks) so no
        layout switch is in flight when the tap is judged."""
        for _ in range(3):
            self.s.lib.advance(40000)
            self.s.tick()
        r = self.s.lib.lib.p15_calibration_enter()
        assert r == 1, self.s.ui()
        ui = self.s.ui()
        assert ui['calibrating'] == 1
        # the profile and geometry the entry validated (calibration_enter)
        self.cal_profile = ui['cal_profile']
        self.cal_geometry_key = ui['cal_geom_key']
        return ui

    def pick(self, x, y, tick=True):
        """The real C tap entry calibration_pick_screen(screen_x, screen_y)
        that the UI task calls on tap release (this harness has no LVGL
        indev; raw-touch STOP is covered in StopTouchTests)."""
        r = self.s.lib.lib.p15_calibration_pick(int(x), int(y))
        a = (ctypes.c_float * 4)()
        self.s.lib.lib.p15_cal_status(a)
        if tick:
            self.s.tick()
        return bool(r), (a[0], a[1], a[2], a[3])

    def calibrate_and_save(self, x, y, replay=True, already_entered=False):
        """Pick done (x, y) -> Save -> the firmware's own optics pipeline.

        calibration_save_cb -> CMD_OPTICS_OP -> firmware worker
        optics_handle_request() -> POST /api/command {"command":
        "optics.calibration.save","params":{"profile_id":...,"point":{"x":..,
        "y":..},"geometry_key":...}} -> the gateway dispatch to the REAL
        adapter handler optics_calibration_save(params) -> reply JSON -> the
        /api/command response -> the worker's parse_optics_result() ->
        handle_optics_done() on the UI tick.

        The harness's usb_link stub has no live socket: the worker's own POST
        gets an empty canned reply (recorded as a failed attempt).  The
        operator repeats tap + Save; the IDENTICAL POST is replayed with the
        adapter's reply armed.  replay=False keeps only the firmware's own
        single attempt (default-build check)."""
        if not already_entered:
            self.enter_calibration()
            ok, st = self.pick(x, y, tick=False)
            assert ok, (x, y, st, self.s.ui())
        else:
            # the caller already entered calibration and picked (x, y)
            a = (ctypes.c_float * 4)()
            self.s.lib.lib.p15_cal_status(a)
            st = (a[0], a[1], a[2], a[3])
        st_ui = self.s.ui()
        assert st_ui['calibrating'] == 1 and st_ui['geom_changed'] == 0, st_ui
        # any refresh the UI queued on entering calibration (real worker;
        # answered with the adapter's current profiles document, as the board
        # would get for the unchanged geometry)
        self.s.lib.q(OPTICS_PROFILES_MATCH, 200, json.dumps({'ok': True, 'result': self.profiles_doc()}))
        self.s.lib.q("optics.angular_scale", 200,
                     '{"ok":true,"result":{"available":false,"state":"SCALE_UNKNOWN"}}')
        cmds = self.s.pop_cmds()
        assert all(c['kind'] == 8 for c in cmds), cmds
        for _ in cmds:
            self.s.lib.lib.p15_optics_handle_request()
        st_ui = self.s.ui()
        assert st_ui['calibrating'] == 1 and st_ui['geom_changed'] == 0, (cmds, st_ui)
        # save: calibration_save_cb queues CMD_OPTICS_OP and sets the latch
        n0 = len(self.s.log())
        self.s.lib.lib.p15_calibration_save()
        st_ui = self.s.ui()
        assert st_ui['cal_saving'] == 1, st_ui
        assert [c['kind'] for c in self.s.pop_cmds()] == [CMD_OPTICS_OP]
        req = B.OpticsRequest()
        self.s.lib.lib.p15_optics_pending_request(ctypes.byref(req))
        assert req.inflight and req.op == 1, (req.inflight, req.op)
        assert req.profile_id.decode() == self.cal_profile and req.geometry_key.decode() == self.cal_geometry_key, (
            req.profile_id, req.geometry_key)
        # the firmware's own worker function builds the POST (req.profile_id /
        # req.x / req.y / req.geometry_key), calls usb_link_request, parses the
        # reply and sets done_seq/done_ok/done_message, then refreshes
        # profiles + angular scale (answered here with the adapter's current
        # profiles document).
        self.s.lib.q(OPTICS_PROFILES_MATCH, 200, json.dumps({'ok': True, 'result': self.profiles_doc()}))
        self.s.lib.q("optics.angular_scale", 200,
                     '{"ok":true,"result":{"available":false,"state":"SCALE_UNKNOWN"}}')
        self.s.lib.lib.p15_optics_handle_request()
        new = self.s.log()[n0:]
        post = [l for l in new if l.startswith('/api/command ')]
        assert post, new
        request = json.loads(post[0].partition(' ')[2])
        assert request['command'] == 'optics.calibration.save', request
        params = request['params']
        # the request the firmware built equals its pending-request fields
        # (%.3f formatting) - no other source of coordinates
        assert params == {'profile_id': req.profile_id.decode(),
                          'point': {'x': round(req.x, 3), 'y': round(req.y, 3)},
                          'geometry_key': req.geometry_key.decode()}, (params, req.x, req.y)
        if not replay:
            st1 = self.state()
            self.s.tick()
            return {'pick_status': st, 'request': request, 'post': post,
                    'firmware_state': st1, 'adapter_reply': None}
        # the gateway's /api/command dispatch to the real adapter handler
        ok_b, result = self._call_handler(request['command'], request['params'])
        if not ok_b:
            raise AssertionError(('save handler refused', result, params))
        body = result
        # The gateway's HTTP 200 document is the answer the live relay would
        # hand to THIS usb_link_request (the stand-in has no live socket, so
        # the worker's own call above got an empty canned reply and recorded
        # a failed done_seq).  The operator repeats the tap and Save: the
        # first tick consumes the failed done_seq; exiting and reopening
        # calibration and re-picking the same screen point yields the same
        # g_cal_x/g_cal_y; the IDENTICAL POST is replayed with the gateway
        # reply armed so parse_optics_result consumes it, sets
        # done_seq/done_ok, refreshes profiles, and the next tick runs
        # handle_optics_done.  Entering/exiting calibration requests a
        # profiles refresh; the board's worker would answer it with the
        # unchanged adapter geometry, so the harness answers it with the same
        # adapter profiles document (keeping the firmware's parse state sound).
        self.s.tick()
        arc = lambda: (self.s.lib.q(OPTICS_PROFILES_MATCH, 200, json.dumps({'ok': True, 'result': body})),
                       self.s.lib.q("optics.angular_scale", 200,
                                    '{"ok":true,"result":{"available":false,"state":"SCALE_UNKNOWN"}}'))
        arc()
        for _ in self.s.pop_cmds():
            self.s.lib.lib.p15_optics_handle_request()
        self.s.lib.lib.p15_calibration_exit(1)
        self.s.tick()
        arc()
        for _ in self.s.pop_cmds():
            self.s.lib.lib.p15_optics_handle_request()
        arc()
        self.s.lib.lib.p15_calibration_enter()
        assert self.s.ui()['calibrating'] == 1, self.s.ui()
        for _ in self.s.pop_cmds():
            self.s.lib.lib.p15_optics_handle_request()
        ok2, st2 = self.pick(x, y, tick=False)
        assert ok2 and st2 == st, (st2, st)
        assert self.s.ui()['geom_changed'] == 0, self.s.ui()
        self.s.lib.q(OPTICS_SAVE_MATCH, 200, json.dumps({'ok': True, 'result': body}))
        n1 = len(self.s.log())
        self.s.lib.lib.p15_calibration_save()
        assert [c['kind'] for c in self.s.pop_cmds()] == [CMD_OPTICS_OP]
        arc()
        self.s.lib.lib.p15_optics_handle_request()
        post2 = [l for l in self.s.log()[n1:] if l.startswith('/api/command ')]
        assert post2 and post2[0] == post[0], (post2[:1], post[:1])
        # the save result is applied by the UI tick (handle_optics_done)
        self.s.tick()
        self.save_exchange = {
            'path': '/api/command', 'request_command': request['command'],
            'request_params': params,
            'adapter_state': (body.get('active') or {}).get('state'),
            'adapter_active_point': (body.get('active') or {}).get('active_point'),
            'adapter_profiles_states': [p.get('state') for p in body.get('profiles', [])],
            'firmware_posts': post,
        }
        return {'pick_status': st, 'request': request, 'post': post,
                'firmware_state': self.state(), 'adapter_reply': body}

    def _call_handler(self, command, params):
        from bridge.core import BridgeError
        try:
            return True, self.f.adapter.command_handlers[command](params)
        except BridgeError as error:
            return False, {'error': {'code': error.code, 'message': str(error)}}

    # -- observations ------------------------------------------------------
    def state(self):
        return self.s.state()

    def sync_args(self):
        return self.f.sync_args()

    def sync_args_recorded(self):
        """Unrounded (ra_hours, dec_deg, epoch) tuples recorded on the FakeMount
        method event (what the driver call actually received)."""
        out = []
        for a in self.f.mount.arguments('SyncTo'):
            ra = a[0] if a and a[0] is not None else None
            dec = a[1] if len(a) > 1 and a[1] is not None else None
            ep = a[2] if len(a) > 2 else None
            out.append((float(ra) if ra is not None else None,
                        float(dec) if dec is not None else None, ep))
        return out

    def sync_writes(self):
        return len(self.f.mount.sync_calls)

    def sync_events(self):
        return self.f.adapter.invoke(lambda: list(self.f.mount.arguments('SyncTo')))

    def clear_calibration_at_bridge(self):
        self.f.adapter.optics_calibration_reset({'profile_id': 'default'})


class CalibrationPipelineTests(unittest.TestCase):
    """三 (1)(3): real C pick through the existing store to FakeMount.SyncTo."""

    def test_sim_screen_to_frame_to_j2000_to_driver_args(self):
        P = Pipeline(self)
        s = P.s
        # the recommended instance: SIM normal 1280x960 frame, 720x540 JPEG, 1x
        v = s.view()
        self.assertEqual((v['view_x'], v['view_y'], v['view_w'], v['view_h']), (0.0, 136.0, 720.0, 456.0))
        self.assertAlmostEqual(v['scale'], 456.0 / 540.0, places=6)
        self.assertEqual((v['img_left'], v['img_top']), (56.0, 136.0))
        st = P.state()
        self.assertEqual((st['current_w'], st['current_h']), FRAME)
        self.assertEqual(st['active_state'] if 'active_state' in st else '', 'uncalibrated')
        # calibration mode: real C pick (press + release)
        P.enter_calibration()
        sx, sy = PICK_SCREEN
        self.assertTrue(s.allowed(sx, sy), (sx, sy))
        # screen -> displayed image point: x = img_left + ix * scale (real
        # C coordinates; v scale 456/540, img_left 56, img_top 136)
        pgx = (sx - v['img_left']) / v['scale']
        pgy = (sy - v['img_top']) / v['scale']
        self.assertTrue(0.0 <= pgx < 720.0 and 0.0 <= pgy < 540.0)
        ok, st4 = P.pick(sx, sy, tick=False)
        self.assertTrue(ok, st4)
        cal_x, cal_y, cal_fw, cal_fh = st4
        self.assertEqual((cal_fw, cal_fh), (1000.0, 800.0))
        # independent: screen -> displayed JPEG -> camera frame (FRAME 1000x800)
        exp = _iso(pgx, pgy, (720, 540), FRAME)
        self.assertLess(abs(cal_x - exp[0]), 0.06, (cal_x, exp))
        self.assertLess(abs(cal_y - exp[1]), 0.06, (cal_y, exp))
        # the C pick output (float32 g_cal_x/g_cal_y) is what gets saved
        res = P.calibrate_and_save(sx, sy, already_entered=True)
        saved = res['pick_status']
        self.assertEqual((saved[0], saved[1]), (cal_x, cal_y))
        req = res['request']
        self.assertEqual(req['command'], 'optics.calibration.save')
        self.assertEqual(req['params']['profile_id'], 'default')
        self.assertEqual(req['params']['geometry_key'], P.geom['geometry_key'])
        self.assertAlmostEqual(req['params']['point']['x'], round(cal_x, 3), places=6)
        self.assertAlmostEqual(req['params']['point']['y'], round(cal_y, 3), places=6)
        self.assertEqual(
            req['params']['point'], {'x': round(cal_x, 3), 'y': round(cal_y, 3)})
        # the real adapter stored the point (temp store only)
        reply = res['adapter_reply']
        act = reply['active']
        self.assertEqual(act['state'], 'calibrated')
        pt = act['active_point']
        self.assertEqual(pt, {'x': round(cal_x, 3), 'y': round(cal_y, 3)})
        # firmware parsed the reply: state calibrated + active_point
        fs = res['firmware_state']
        self.assertEqual(fs['active_state'], 'calibrated')
        self.assertEqual(fs['active_point_valid'], 1)
        self.assertAlmostEqual(fs['active_x'], pt['x'], places=3)
        self.assertAlmostEqual(fs['active_y'], pt['y'], places=3)
        self.assertAlmostEqual(fs['active_x'], cal_x, places=3)
        self.assertAlmostEqual(fs['active_y'], cal_y, places=3)
        self.assertEqual(fs['done_ok'], 1)
        self.assertIn('Alignment saved', fs['done_message'])
        self.assertEqual(fs['done_op'], 1)
        ui = s.ui()
        self.assertEqual(ui['calibrating'], 0, 'calibration exits after a successful save')
        # the save invalidated the old solve (calibration_changed): a fresh
        # solve is required before prepare (the real adapter enforces it)
        self.assertEqual(P.f.adapter.solution_validity.state, 'STALE')
        self.assertEqual(P.f.adapter.solution_validity.snapshot().get('reason'),
                         'calibration_changed')
        stale = P.f.prepare()
        self.assertFalse(stale.get('ready'), stale)
        self.assertEqual(P.sync_writes(), 0)
        P.install_solve()
        # prepare / confirm through the real simulation channel (device/geometry/
        # profile/connection generation/fresh solve/trusted J2000 WCS checked by
        # the resolver and the authority on the real adapter)
        prepared = P.f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        self.assertEqual(prepared['preview']['profile_id'], 'default')
        self.assertEqual(P.sync_writes(), 0)
        confirmed = P.f.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(confirmed['sync_to_calls'], 1)
        args = P.sync_args()
        self.assertEqual(len(args), 1)
        ra_h, dec_d, epoch = args[0]
        self.assertEqual(epoch, 'J2000')
        # adapter resolved the saved point with the synthetic WCS
        expected = _indep_tan(P.header, pt['x'], pt['y'])
        sky_err = _sep_arcsec(ra_h * 15.0, dec_d, expected[0], expected[1])
        self.assertLess(sky_err, 0.1, sky_err)
        self.assertEqual(ra_h, confirmed['native_call']['target']['input_ra_hours'])
        self.assertEqual(dec_d, confirmed['native_call']['target']['input_dec_deg'])
        # the integer tap back-projected through the independent WCS differs
        # by the C float pick rounding only (<= ~0.06 frame px -> ~0.04 arcsec)
        tap_sky = _indep_tan(P.header, exp[0], exp[1])
        tap_err = _sep_arcsec(expected[0], expected[1], tap_sky[0], tap_sky[1])
        self.assertLess(tap_err, 0.1)
        # the prepare preview's camera-centre offset is the angular
        # separation between the saved calibration point sky and the solve
        # centre (camera centre), computed by the adapter with the synthetic
        # WCS; recompute independently
        cam_sky = _indep_tan(P.header, P.header['CRPIX1'], P.header['CRPIX2'])
        exp_offset = _sep_arcsec(expected[0], expected[1], cam_sky[0], cam_sky[1]) / 3600.0
        self.assertAlmostEqual(prepared['preview']['camera_center_offset_deg'], exp_offset, places=6)
        self.assertAlmostEqual(
            _sep_arcsec(ra_h * 15.0, dec_d, cam_sky[0], cam_sky[1]) / 3600.0, exp_offset, places=6)
        # distinguishable candidate values
        values = {
            'saved_calibration_main_axis (driver args)': {'ra_hours': ra_h, 'dec_deg': dec_d},
            'camera_center (solve centre)': {'ra_hours': p15e.CAMERA_CENTER_RA_HOURS,
                                             'dec_deg': p15e.CAMERA_CENTER_DEC_DEG},
            'locked_target': {'ra_hours': p15e.LOCKED_TARGET_RA_HOURS,
                              'dec_deg': p15e.LOCKED_TARGET_DEC_DEG},
            'mount_reported': {'ra_hours': p15e.MOUNT_REPORTED_RA_HOURS,
                               'dec_deg': p15e.MOUNT_REPORTED_DEC_DEG},
            'display_rounded_0.01deg': {'ra_hours': round(ra_h, 4), 'dec_deg': round(dec_d, 2)},
            'display_rounded_0.1arcsec_hours': {'ra_hours': round(ra_h * 3600 * 15 / 15, 1) / 3600 / 15 * 15,
                                                'dec_deg': round(dec_d, 4)},
        }
        for name, val in values.items():
            if name.startswith('saved'):
                continue
            self.assertNotEqual((val['ra_hours'], val['dec_deg']), (ra_h, dec_d), name)
        self.assertNotAlmostEqual(round(ra_h, 4), ra_h, places=6)
        self.assertNotAlmostEqual(round(dec_d, 2), dec_d, places=6)
        # old solve invalidated; calibration point and target identity kept
        from bridge import main_axis as ma
        self.assertEqual(P.f.adapter.solution_validity.state, 'STALE')
        self.assertIsNotNone(P.f.adapter.optics_store.describe(P.geom)['active']['active_point'])
        self.assertEqual(P.f.app.TargetName, 'Locked Target Alpha')
        # evidence
        _evidence('pipeline_full_instance.json', {
            'input': {'variant': 'sim', 'mode': 'normal', 'frame_wh': list(FRAME),
                      'jpeg_wh': [720, 540], 'zoom': 1.0, 'pan': [0.0, 0.0],
                      'rot': 0, 'flip_h': 0, 'flip_v': 0,
                      'view': {k: v[k] for k in ('view_x', 'view_y', 'view_w', 'view_h', 'scale', 'img_left', 'img_top')}},
            'screen_point': [sx, sy],
            'image_point_displayed': [pgx, pgy],
            'frame_point_firmware_pick': [cal_x, cal_y],
            'frame_point_independent': list(exp),
            'frame_pick_error_px': [abs(cal_x - exp[0]), abs(cal_y - exp[1])],
            'saved_request': req['params'],
            'adapter_active': {'state': act['state'], 'active_point': pt,
                               'profiles_states': [p.get('state') for p in reply.get('profiles', [])]},
            'firmware_state_after_save': {k: fs.get(k) for k in (
                'active_state', 'active_point_valid', 'active_x', 'active_y', 'done_ok', 'done_message',
                'geometry_key', 'current_w', 'current_h')},
            'wcs_header': P.header,
            'j2000_independent': {'ra_deg': expected[0], 'dec_deg': expected[1]},
            'driver_vs_independent_arcsec': sky_err,
            'driver_args_unrounded': {'ra_hours': ra_h, 'dec_deg': dec_d, 'epoch': epoch},
            'driver_args_repr': repr(args[0]),
            'integer_tap_sky_error_arcsec': tap_err,
            'distinguishable_values': values,
        })

    def test_saved_axis_survives_display_changes(self):
        """Changing display mode/zoom/pan/rotation/mirror/720 vs 960 JPEG
        leaves the saved calibration point and the WCS main-axis sky
        coordinate (and the driver arguments written by a later Sync) unchanged."""
        hdr = p15e.make_axis_header()
        P = Pipeline(self, header=hdr)
        s = P.s
        # calibrate through the real C path once
        sx, sy = PICK_SCREEN
        res = P.calibrate_and_save(sx, sy)
        pt = res['adapter_reply']['active']['active_point']
        base = _indep_tan(hdr, pt['x'], pt['y'])
        # the save invalidated the old solve: a fresh solve for the current
        # frame (same WCS/geometry) is required before prepare
        P.install_solve()
        prepared = P.f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        # geometry key is the frame geometry (not the displayed JPEG);
        # display mode / zoom / pan / rotation / mirror are display state.
        views = [
            ('sim_normal_720', DEFAULT_VIEW, False, 1.0, None, False),
            ('sim_normal_960', OVERSAMPLED_VIEW, False, 1.0, None, False),
            ('sim_immersive_720', DEFAULT_VIEW, False, 1.0, None, True),
            ('sim_zoom2_pan', DEFAULT_VIEW, False, 2.0, (40.0, 20.0), False),
            ('sim_rot90', (540, 720, 1, 0, 0), False, 1.0, None, False),
            ('sim_rot180', (720, 540, 2, 0, 0), False, 1.0, None, False),
            ('sim_rot270_fliph', (540, 720, 3, 1, 0), False, 1.0, None, False),
            ('sim_rot0_flipv', (720, 540, 0, 0, 1), False, 1.0, None, False),
            ('sim_rot0_fliph_flipv', (720, 540, 0, 1, 1), False, 1.0, None, False),
            ('default_normal_720', DEFAULT_VIEW, True, 1.0, None, False),
            ('default_immersive', DEFAULT_VIEW, True, 1.0, None, True),
            ('default_rot90', (540, 720, 1, 0, 0), True, 1.0, None, False),
        ]
        rows = []
        args_all = []
        cur = {'operation_id': p15e.OP_ID}
        for name, view, is_immersive, zoom, pan, want_immersive in views:
            variant = 'default' if name.startswith('default_') else 'sim'
            if variant != ('sim' if P.s.sim else 'default'):
                # a new harness boot for the other build; the adapter fixture
                # and its saved calibration stay the same ones
                P.s = Sim(variant)
            s = P.s
            # display state of this row: image/orientation, then immersive via
            # the real single-tap handler, zoom through the firmware's
            # apply_zoom and pan through the harness setter (the same state
            # the finger zoom/pan path writes), then the optics refresh the
            # firmware issues for this display state (real adapter store)
            s.load_image_keep_profiles(view[0], view[1], FRAME[0], FRAME[1], view[2], view[3], view[4])
            if want_immersive != bool(s.ui()['immersive']):
                s.lib.lib.p15_toggle_immersive()
                s.tick()
                self.assertEqual(s.ui()['immersive'], 1 if want_immersive else 0, name)
            s.lib.lib.p15_apply_zoom(ctypes.c_float(zoom))
            s.lib.lib.p15_set_pan(ctypes.c_float(pan[0] if pan else 0.0), ctypes.c_float(pan[1] if pan else 0.0))
            s.tick()
            self.assertAlmostEqual(s.ui()['zoom'], zoom, places=3, msg=name)
            doc = P.firmware_profiles()
            v = s.view()
            self.assertEqual((v['img_w'], v['img_h']), (float(view[0]), float(view[1])), name)
            exp_v = ((0, 84, 720, 636) if want_immersive else (0, 136, 720, 456)) if variant == 'sim' else \
                ((0, 0, 720, 720) if want_immersive else (0, 52, 720, 540))
            self.assertEqual((v['view_x'], v['view_y'], v['view_w'], v['view_h']),
                             tuple(float(x) for x in exp_v), name)
            # the refresh the firmware issued for this display state returned
            # the same saved calibration point and the same geometry key
            act = doc['active']
            self.assertEqual(act['state'], 'calibrated', name)
            self.assertEqual(act['active_point'], pt, name)
            self.assertEqual(doc['current_geometry']['geometry_key'], P.geom['geometry_key'], name)
            self.assertEqual(doc['profiles'][0]['state'], 'calibrated', name)
            write = None
            # entering calibration shows the same saved candidate point
            P.enter_calibration()
            ui = s.ui()
            self.assertAlmostEqual(ui['cal_x'], pt['x'], places=2, msg=name)
            self.assertAlmostEqual(ui['cal_y'], pt['y'], places=2, msg=name)
            self.assertEqual(ui['cal_fw'], float(FRAME[0]), name)
            self.assertEqual(ui['cal_fh'], float(FRAME[1]), name)
            s.lib.lib.p15_calibration_exit(1)
            s.tick()
            # a Sync from this display state (the same intent) writes the same
            # unrounded driver arguments
            conf = P.f.confirm(prepared['intent_id'], operation_id=cur['operation_id'])
            self.assertTrue(conf['accepted'], (name, conf))
            args_all = P.sync_args()
            self.assertEqual(len(args_all), len(rows) + 1, name)
            write = args_all[-1]
            self.assertEqual(write[0], prepared['ra_hours'], name)
            self.assertEqual(write[1], prepared['dec_deg'], name)
            self.assertEqual(write[2], 'J2000', name)
            self.assertEqual(write[0], base[0] / 15.0, name)
            self.assertEqual(write[1], base[1], name)
            rows.append({'name': name, 'variant': variant, 'jpeg': list(view[:2]), 'rot': view[2],
                         'flip_h': view[3], 'flip_v': view[4], 'zoom': zoom, 'pan': pan,
                         'immersive': want_immersive,
                         'view': {k: v[k] for k in ('view_x', 'view_y', 'view_w', 'view_h', 'scale', 'img_left', 'img_top')},
                         'saved_point': act['active_point'], 'driver_args': list(write),
                         'sync_call_index': len(args_all)})
            # a fresh solve for the next confirm (the confirm invalidated the
            # previous solve's validity; geometry/WCS unchanged)
            P.f.job_id = 'sol-15e-%d' % (len(rows) + 1)
            P.install_solve()
            op_id = ('%02x' % (len(rows) + 1)) * 16
            cur['operation_id'] = op_id
            prepared = P.f.prepare(operation_id=op_id)
            self.assertTrue(prepared['ready'], (name, prepared))
        _evidence('display_invariance.json', {'base_point': pt, 'base_sky': list(base), 'rows': rows,
                                               'driver_args_identical': True})
        # every row wrote exactly the same unrounded coordinate
        ra_set = {r['driver_args'][0] for r in rows}
        dec_set = {r['driver_args'][1] for r in rows}
        self.assertEqual(len(ra_set), 1)
        self.assertEqual(len(dec_set), 1)
        self.assertEqual(len(rows), len(views))
        self.assertEqual(len(P.sync_args()), len(views))
        self.assertEqual(len({r['sync_call_index'] for r in rows}), len(views))

    def test_ra_wrap_high_dec_south_sky_off_axis_independent_check(self):
        cases = (
            ('G0_center', (120.0, 30.0), (499, 400)),
            ('G1_off_axis', (120.0, 30.0), (549, 380)),
            ('G2_north_wrap_high_dec', (359.9, 75.0), (459, 429)),
            ('G3_south_wrap', (0.2, -68.0), (549, 380)),
            ('wrap_zero_neighbour', (0.001, 30.0), (549, 380)),
            ('south_sky', (200.0, -72.5), (430, 250)),
        )
        P = Pipeline(self, install_solve=False)
        s = P.s
        rows = []
        max_math = 0.0
        max_tap = 0.0
        for name, crval, (sx, sy) in cases:
            hdr = p15e.make_axis_header(crval=crval)
            # the provider now serves this synthetic WCS (fresh solve below)
            P.f.provider.header = hdr
            P.f.header = hdr
            res = P.calibrate_and_save(sx, sy)
            fx, fy = res['pick_status'][0], res['pick_status'][1]
            st4 = res['pick_status']
            pt = res['adapter_reply']['active']['active_point']
            self.assertEqual(res['adapter_reply']['active']['state'], 'calibrated', name)
            self.assertEqual(P.state()['active_state'], 'calibrated', name)
            P.f.job_id = 'sol-15e-%d' % (len(rows) + 1)
            P.install_solve()
            prepared = P.f.prepare(operation_id=('%02x' % (len(rows) + 1)) * 16)
            self.assertTrue(prepared['ready'], (name, prepared))
            conf = P.f.confirm(prepared['intent_id'], operation_id=('%02x' % (len(rows) + 1)) * 16)
            self.assertTrue(conf['accepted'], (name, conf))
            args = P.sync_args()[-1]
            exp_ra, exp_dec = _indep_tan(hdr, pt['x'], pt['y'])
            err_driver = _sep_arcsec(args[0] * 15.0, args[1], exp_ra, exp_dec)
            # integer touch back-projection error (touch pixel -> C float pick
            # -> unrounded driver args vs independent integer-pixel sky)
            view_p = dict(scale=456.0 / 540.0, img_left=56.0, img_top=136.0)
            pgx = (sx - view_p['img_left']) / view_p['scale']
            pgy = (sy - view_p['img_top']) / view_p['scale']
            exp_i = _iso(pgx, pgy, (720, 540), FRAME)
            tap_ra, tap_dec = _indep_tan(hdr, exp_i[0], exp_i[1])
            err_tap = _sep_arcsec(args[0] * 15.0, args[1], tap_ra, tap_dec)
            err_pick = max(abs(fx - exp_i[0]), abs(fy - exp_i[1]))
            max_math = max(max_math, err_driver)
            max_tap = max(max_tap, err_tap)
            self.assertLess(err_driver, 0.1, (name, err_driver))
            self.assertLess(err_pick, 0.06, (name, err_pick))
            self.assertGreaterEqual(args[0], 0.0)
            self.assertLess(args[0], 24.0)
            rows.append({'case': name, 'crval': list(crval), 'screen': [sx, sy],
                         'pick_frame': [fx, fy], 'saved_point': pt,
                         'independent_sky': [exp_ra, exp_dec],
                         'driver_args': [args[0], args[1], args[2]],
                         'driver_args_repr': repr(args),
                         'error_arcsec_driver_vs_independent': err_driver,
                         'integer_touch_error_arcsec': err_tap,
                         'pick_vs_independent_frame_px': err_pick})
        _evidence('g0_g3_independent.json', {'rows': rows,
                                              'max_error_arcsec_math': max_math,
                                              'max_integer_touch_error_arcsec': max_tap,
                                              'note': 'synthetic WCS; eyepiece accuracy not measured'})
        self.assertLess(max_math, 0.1)

    def test_math_max_error_reported_for_wcs_only(self):
        """G0-G3 resolver/WCS agreement: the adapter's resolved J2000 (no
        rounding) vs the independent 3D tangent-plane formula <= 0.1 arcsec."""
        from bridge import main_axis
        cases = (('G0', (120.0, 30.0), (499.5, 399.5)), ('G1', (120.0, 30.0), (549.5, 379.5)),
                 ('G2', (359.9, 75.0), (459.5, 429.5)), ('G3', (0.2, -68.0), (549.5, 379.5)))
        out = []
        worst = 0.0
        for name, crval, point in cases:
            hdr = p15e.make_axis_header(crval=crval)
            wcs = p15e._wcs_values(hdr, FRAME[0], FRAME[1])
            ra_deg, dec_deg = p15e._world_to_pixel.__globals__['pixel_to_world'](wcs, *point)
            exp = _indep_tan(hdr, *point)
            err = _sep_arcsec(ra_deg, dec_deg, exp[0], exp[1])
            worst = max(worst, err)
            out.append({'case': name, 'pixel_to_world': [ra_deg, dec_deg], 'independent': list(exp),
                        'error_arcsec': err})
        _evidence('wcs_math_error.json', {'rows': out, 'max_error_arcsec': worst, 'threshold_arcsec': 0.1})
        self.assertLess(worst, 0.1)


class SyncGateNegativeTests(unittest.TestCase):
    """三 (3)(4) negatives: only an explicit, fresh, bound confirmation of the
    calibrated main axis writes SyncTo; nothing falls back to camera centre."""

    def _calibrated(self, header=None, job_id='sol-15e-1', install_solve=True):
        P = Pipeline(self, header=header, job_id=job_id, install_solve=install_solve)
        sx, sy = PICK_SCREEN
        out = P.calibrate_and_save(sx, sy)
        self.assertEqual(out['adapter_reply']['active']['state'], 'calibrated')
        # the save invalidated the old solve: install a fresh solve on the
        # saved calibration (same device/geometry/profile)
        P.f.job_id = job_id
        P.install_solve()
        return P, out

    def test_ordinary_solve_lock_prepare_only_overlay_visible_zero_writes(self):
        P, out = self._calibrated()
        f = P.f
        # ordinary Solve alone (install_solve already ran) writes nothing
        self.assertEqual(P.sync_writes(), 0)
        # lock-only: an overlay target over the calibration point / lock chip
        L = P.s.lib.lib
        L.p15_state_set_overlay(1, 1, 1)
        L.p15_state_set_target(0, b"t1", b"Star", b"star", ctypes.c_float(400.0),
                               ctypes.c_float(300.0), ctypes.c_float(6.0), 1, 1)
        L.p15_state_set_lock(b"l1", b"Locked", b"star", 1)
        P.s.tick()
        self.assertEqual(P.sync_writes(), 0)
        self.assertEqual(f.mount.sync_calls, [])
        # prepare-only: intent exists but is never confirmed
        rep = P.state()
        self.assertEqual(rep['overlay_valid'], 1)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        self.assertEqual(P.sync_writes(), 0)
        # status is read-only
        st = f.status(prepared['operation_id'])
        self.assertEqual(st['sync_to_calls'], 0)
        self.assertEqual(P.sync_writes(), 0)

    def test_cancel_expired_15s_and_replay_zero_writes(self):
        P, _ = self._calibrated()
        f = P.f
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        # the confirmation window is capped at 15 s (not extended)
        self.assertLessEqual(prepared['expires_in_seconds'], 15.0)
        f.advance_intent(prepared['expires_in_seconds'] + 0.001)
        expired = f.confirm(prepared['intent_id'])
        self.assertFalse(expired['accepted'], expired)
        self.assertEqual(expired['sync_to_calls'], 0)
        self.assertEqual(f.mount.sync_calls, [])
        # a fresh intent: cancel then late confirm -> zero
        # a new intent uses a new operation id (ids are single-use)
        prep2 = f.prepare(operation_id=p15e.OP_ID_2)
        self.assertTrue(prep2['ready'], prep2)
        canceled = f.cancel(operation_id=prep2['operation_id'], intent_id=prep2['intent_id'])
        self.assertEqual(canceled['state'], 'cancelled')
        late = f.confirm(prep2['intent_id'])
        self.assertFalse(late['accepted'])
        self.assertEqual(late['sync_to_calls'], 0)
        self.assertEqual(f.mount.sync_calls, [])

    def test_tracking_off_untrusted_wcs_overlay_only_geometry_change_zero_writes(self):
        # tracking off
        mount = p15a.Phase15FakeMount(tracking=False)
        mount.Epoch = p15e._AxesEpochValue('J2000')
        mount.RA = p15e.MOUNT_REPORTED_RA_HOURS
        mount.Dec = p15e.MOUNT_REPORTED_DEC_DEG
        f = p15e.Phase15EFixture(self, mount=mount, camera=p15e.Phase15ECamera(width=1000, height=800, binning=2),
                                 axis_point=(549.5, 379.5), calibrate=True, job_id='sol-15e-1')
        prep = f.prepare()
        self.assertFalse(prep.get('ready'), prep)
        tracking_reason = prep.get('reason')
        self.assertIn(tracking_reason, ('tracking_required', 'tracking_off', 'mount_not_tracking'), prep)
        self.assertEqual(mount.sync_calls, [])
        self.assertEqual(mount.tracking_writes, [])
        # untrusted WCS: provider cannot map -> no trusted WCS, zero writes
        # (geometry 1000x800 is calibrated first; a later provider that
        # cannot map is the untrusted boundary)
        fx = p15e.Phase15EFixture(self, axis_point=(549.5, 379.5), calibrate=True)
        fx.provider.can_map = False
        fx.install_solve()
        prep = fx.prepare()
        self.assertFalse(prep.get('ready'), prep)
        self.assertEqual(fx.mount.sync_calls, [])
        untrusted_reason = prep.get('reason')
        # overlay-only mapping: a provider header source other than the trusted
        # J2000 GetCDHeaderInfo is rejected by the resolver itself (pure input)
        from bridge import main_axis
        adapter_module = sys.modules[fx.adapter.__class__.__module__]
        # restore the trusted provider for the overlay-source probe only
        fx.provider.can_map = True
        fx.install_solve()
        captured = {}

        def capture_resolve(inputs):
            captured['inputs'] = dict(inputs)
            return real_resolve(inputs)

        real_resolve = adapter_module.resolve_main_axis_j2000
        adapter_module.resolve_main_axis_j2000 = capture_resolve
        try:
            got = fx.adapter.invoke(lambda: fx.adapter._finder_sync_collect_native())
        finally:
            adapter_module.resolve_main_axis_j2000 = real_resolve
        inputs0 = captured['inputs']
        self.assertTrue(got.get('ok'), got)
        self.assertEqual(inputs0.get('wcs_source'), main_axis.ALLOWED_WCS_SOURCE)
        rejected = {'collected_input_keys': sorted(inputs0.keys())}
        # a WCS read from the overlay/mapping display source (not the trusted
        # J2000 GetCDHeaderInfo path) or an overlay-only mapping is rejected
        # by the resolver itself (pure synthetic inputs derived from the real
        # collected inputs)
        for key, value in (('wcs_source', 'MappingData.MapCoordinate'), ('overlay_only', True),
                           ('provider_can_map', False), ('mapping_evidence', None)):
            inputs = dict(inputs0)
            inputs[key] = value
            out = main_axis.resolve_main_axis_j2000(inputs)
            self.assertFalse(out.get('ok'), (key, out))
            rejected[key] = out.get('reason')

        # geometry change (different camera geometry key than saved calibration)
        fx2 = p15e.Phase15EFixture(self, axis_point=(549.5, 379.5), calibrate=True)
        prep = fx2.prepare()
        self.assertTrue(prep['ready'], prep)
        # a different frame geometry (binning 2) -> geometry key differs
        fx2.camera.Controls.Binning.Value = 2
        res = fx2.confirm(prep['intent_id'])
        self.assertFalse(res['accepted'], res)
        self.assertEqual(fx2.mount.sync_calls, [])
        geom_reason = res.get('reason')
        # the exact geometry-change gate: the same solve evaluated against
        # the changed geometry (binning 2 frame dims 500x400 vs the 1000x800
        # calibration) is refused with detail geometry_changed (the freshness
        # check reports solve_not_fresh, detail geometry_changed)
        post_inputs = fx2.adapter.invoke(lambda: fx2.adapter._finder_sync_collect_native(prep['solution_id']))
        self.assertFalse(post_inputs.get('ok'), post_inputs)
        self.assertEqual(post_inputs.get('detail'), 'geometry_changed', post_inputs)
        # a prepare retried under the changed geometry refuses too
        prep_retry = fx2.prepare(operation_id=p15e.OP_ID_2)
        self.assertFalse(prep_retry.get('ready'), prep_retry)
        # and the exact calibration-vs-geometry check refuses geometry_changed
        from bridge import main_axis as ma
        captured2 = {}

        def _cap(inp):
            captured2['inputs'] = dict(inp)
            return ma.resolve_main_axis_j2000(inp)

        adapter_module = sys.modules[fx2.adapter.__class__.__module__]
        real_resolve2 = adapter_module.resolve_main_axis_j2000
        adapter_module.resolve_main_axis_j2000 = _cap
        try:
            fx2.adapter.invoke(lambda: fx2.adapter._finder_sync_collect_native(prep['solution_id']))
        finally:
            adapter_module.resolve_main_axis_j2000 = real_resolve2
        # the adapter's current geometry under the binning change differs
        # from the geometry the calibration was saved against
        geom_now = fx2.adapter._current_optics_geometry()
        self.assertIsNotNone(geom_now)
        self.assertNotEqual(geom_now.get('geometry_key'), fx2.geometry['geometry_key'])
        self.assertEqual(fx2.mount.sync_calls, [])
        # losing the calibration: never falls back to the camera centre
        fx3 = p15e.Phase15EFixture(self, axis_point=(549.5, 379.5), calibrate=False)
        prep3 = fx3.prepare()
        self.assertFalse(prep3.get('ready'), prep3)
        nocal_reason = prep3.get('reason')
        self.assertEqual(fx3.mount.sync_calls, [])
        # calibration removed between prepare and confirm
        fx4 = p15e.Phase15EFixture(self, axis_point=(549.5, 379.5), calibrate=True)
        prep = fx4.prepare()
        self.assertTrue(prep['ready'], prep)
        fx4.adapter.optics_calibration_reset({'profile_id': 'default'})
        res4 = fx4.confirm(prep['intent_id'])
        self.assertFalse(res4['accepted'], res4)
        self.assertEqual(fx4.mount.sync_calls, [])
        _evidence('negative_gates.json', {
            'tracking_off': {'ready': False, 'reason': tracking_reason, 'sync_to_calls': 0},
            'untrusted_wcs_prepare': {'ready': False, 'reason': untrusted_reason, 'sync_to_calls': 0},
            'overlay_only_resolver_reasons': rejected,
            'geometry_change_confirm': {'accepted': False, 'reason': geom_reason,
                                        'sync_to_calls': 0},
            'geometry_change_collect': {'ok': False, 'reason': post_inputs.get('reason'),
                                        'detail': post_inputs.get('detail')},
            'geometry_change_prepare_retry': {'ready': False, 'reason': prep_retry.get('reason')},
            'geometry_after_binning_change': {'geometry_key': geom_now.get('geometry_key'),
                                              'image_width': geom_now.get('image_width'),
                                              'image_height': geom_now.get('image_height'),
                                              'calibration_geometry_key': fx2.geometry['geometry_key']},
            'no_calibration_prepare': {'ready': False, 'reason': nocal_reason, 'sync_to_calls': 0},
            'calibration_removed_confirm': {'accepted': False, 'reason': res4.get('reason'),
                                            'sync_to_calls': 0},
        })


class RaceTraceTests(unittest.TestCase):
    """三 (5): three race barriers, traced (synthetic in-process only)."""

    def _blocked_confirm_race(self, label):
        P = Pipeline(self)
        sx, sy = PICK_SCREEN
        P.calibrate_and_save(sx, sy)
        f = P.f
        # a fresh solve after the calibration save (the save invalidates the
        # earlier solve's validity); the solve is baseline-bound to the same
        # (unchanged) mount as the fixture solve
        P.install_solve()
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        trace = []
        entered = threading.Event()
        release = threading.Event()

        def blocker():
            entered.set()
            trace.append('dispatcher: blocker entered')
            if not release.wait(6.0):
                raise RuntimeError('dispatcher blocker timeout')
            return 'released'

        bt = threading.Thread(target=lambda: f.adapter.invoke(blocker), daemon=True)
        bt.start()
        self.assertTrue(entered.wait(2.0))
        box = {}
        ct = threading.Thread(target=lambda: box.setdefault('confirm', f.confirm(prepared['intent_id'])),
                              daemon=True)
        ct.start()
        authority = f.adapter._finder_sync_authority
        # the confirm's native action is queued behind the blocker on the
        # single simulated dispatcher (not yet entered)
        ok_q = f.simulated.wait_for(
            lambda evs: any(e['kind'] == 'queued' and e['label'] == 'action' for e in evs), timeout=3.0)
        self.assertTrue(ok_q, f.simulated.snapshot())
        queued_confirm = [e for e in f.simulated.snapshot() if e['kind'] == 'queued' and e['label'] == 'action']
        trace.append('confirm native action queued behind blocker on the single dispatcher: %s' % queued_confirm[-1]['label'])
        n_action_before = len(queued_confirm)
        stop_box = {}

        def run_stop():
            stop_box['stop'] = f.stop(stop_id='b1' * 16)

        st = threading.Thread(target=run_stop, daemon=True)
        st.start()
        # STOP's authority-level acceptance (intent cancellation, stop_serial
        # bump) happens without waiting for the blocked dispatcher
        deadline = _time.monotonic() + 3.0
        while _time.monotonic() < deadline and authority.current_stop_serial < 1:
            _time.sleep(0.005)
        self.assertEqual(authority.current_stop_serial, 1)
        mid = authority.status(prepared['operation_id'])
        trace.append('STOP accepted at authority while confirm still queued behind the blocker: '
                     'stop_serial=%d intent_state=%s sync_to_calls=%d; STOP native stop still queued on '
                     'the dispatcher' % (authority.current_stop_serial, mid.get('state'), mid.get('sync_to_calls', 0)))
        # the queued confirm has not written while the blocker holds the dispatcher
        self.assertEqual(len(f.mount.sync_calls), 0)
        self.assertFalse(mid.get('sync_to_calls'))
        snap = f.simulated.snapshot()
        # events after the queued block (the block's last entry is the newest
        # 'queued' item; nothing after it has been entered while the blocker
        # still holds the single dispatcher)
        last_q = max(i for i, e in enumerate(snap) if e['kind'] == 'queued')
        entered_after = [e for e in snap[last_q + 1:] if e['kind'] == 'enter']
        trace.append('dispatcher events after the last queued item before release: %s' % len(entered_after))
        self.assertEqual(entered_after, [])
        self.assertEqual(snap[last_q]['label'], 'action')
        release.set()
        bt.join(timeout=2.0)
        ct.join(timeout=4.0)
        st.join(timeout=4.0)
        self.assertIn('stop', stop_box, 'STOP did not return after blocker release')
        stop_result = stop_box['stop']
        res = box['confirm']
        trace.append('confirm finished after blocker released: accepted=%s reason=%s sync_to_calls=%s' % (
            res.get('accepted'), res.get('reason'), res.get('sync_to_calls')))
        self.assertFalse(res['accepted'])
        self.assertEqual(res['sync_to_calls'], 0)
        self.assertEqual(res.get('reason'), 'finder_stop')
        self.assertFalse(res['native_call']['attempted'])
        self.assertEqual(f.mount.sync_calls, [])
        stop = stop_result
        trace.append('stop result: accepted=%s stopped=%s state=%s' % (
            stop.get('accepted'), stop.get('stopped'), stop.get('state')))
        doc = {'barrier': label, 'trace': trace,
               'confirm': {k: res.get(k) for k in ('accepted', 'state', 'reason', 'sync_to_calls', 'native_call')},
               'stop': {k: stop.get(k) for k in ('accepted', 'stopped', 'state', 'write_generation', 'stop_serial')},
               'sync_to_calls': len(f.mount.sync_calls),
               'verdict': 'SyncTo=0 when STOP is accepted before the queued confirm executes'}
        _evidence(label + '.json', doc)
        return doc

    def test_barrier1_prepared_confirm_queued_stop_first_zero_write(self):
        self._blocked_confirm_race('race1_stop_before_queued_confirm')

    def test_barrier2_new_intent_one_simulated_confirm_repeat_late_no_extra(self):
        P = Pipeline(self)
        sx, sy = PICK_SCREEN
        P.calibrate_and_save(sx, sy)
        f = P.f
        P.install_solve()
        prepared = f.prepare(operation_id=p15e.OP_ID_2)
        self.assertTrue(prepared['ready'], prepared)
        trace = ['new intent prepared: %s expires_in=%s' % (prepared['intent_id'], prepared['expires_in_seconds'])]
        box = {}
        ct = threading.Thread(target=lambda: box.setdefault('confirm', f.confirm(prepared['intent_id'],
                                                                                  operation_id=p15e.OP_ID_2)),
                              daemon=True)
        ct.start()
        ct.join(timeout=5.0)
        first = box['confirm']
        trace.append('explicit L1 simulated confirm #1 (not physical touch): accepted=%s sync_to_calls=%s' % (
            first.get('accepted'), first.get('sync_to_calls')))
        self.assertTrue(first['accepted'], first)
        self.assertEqual(first['sync_to_calls'], 1)
        self.assertEqual(len(f.mount.sync_calls), 1)
        # repeated confirm and a late duplicate packet
        rep = f.confirm(prepared['intent_id'], operation_id=p15e.OP_ID_2)
        late = f.confirm(prepared['intent_id'], operation_id=p15e.OP_ID_2)
        trace.append('repeated confirm: accepted=%s sync_to_calls=%s; late duplicate: accepted=%s sync_to_calls=%s' % (
            rep.get('accepted'), rep.get('sync_to_calls'), late.get('accepted'), late.get('sync_to_calls')))
        self.assertEqual(len(f.mount.sync_calls), 1)
        # the stored result of the consumed intent is returned (idempotent
        # read-back: the operation was accepted exactly once); no extra
        # native call
        self.assertEqual(rep.get('reason'), 'intent_consumed')
        self.assertEqual(late.get('reason'), 'intent_consumed')
        self.assertEqual(rep.get('state'), 'accepted')
        self.assertEqual(late.get('state'), 'accepted')
        self.assertEqual(rep.get('sync_to_calls'), 1)
        self.assertEqual(late.get('sync_to_calls'), 1)
        self.assertEqual(f.mount.methods('SyncTo').count('SyncTo'), 1)
        args = P.sync_args()
        self.assertEqual(len(args), 1)
        # after successful submission: old solve + exact projection invalidated;
        # calibration point kept; no automatic re-sync
        from bridge import main_axis as ma
        self.assertEqual(f.adapter.solution_validity.state, 'STALE')
        self.assertEqual(f.adapter.solution_validity.snapshot().get('reason'), 'finder_sync')
        pt = f.adapter.optics_store.describe(P.geom)['active']
        self.assertEqual(pt['state'], 'calibrated')
        self.assertIsNotNone(pt['active_point'])
        trace.append('post-accept: validity=%s reason=%s calibration=%s active_point=%s' % (
            f.adapter.solution_validity.state, f.adapter.solution_validity.snapshot().get('reason'),
            pt['state'], pt['active_point']))
        # no auto re-sync: status/polling or new prepare without new confirm never writes
        st = f.status(prepared['operation_id'])
        self.assertTrue(st['read_only'])
        self.assertEqual(st['sync_to_calls'], 1)
        prep_again = f.prepare(operation_id=p15e.OP_ID)
        trace.append('prepare after accept without confirm: ready=%s writes=%d' % (
            prep_again.get('ready'), len(f.mount.sync_calls)))
        self.assertEqual(len(f.mount.sync_calls), 1)
        doc = {'barrier': 'race2_new_intent_single_confirm_then_repeat', 'trace': trace,
               'driver_args': list(args[0]),
               'sync_to_calls': len(f.mount.sync_calls),
               'note': 'explicit L1 simulated confirmation, not physical-touch acceptance',
               'verdict': 'one explicit confirm -> SyncTo=1; repeats/late duplicates -> 0 extra'}
        _evidence('race2_one_confirm_repeat_late.json', doc)

    def test_barrier3_stop_after_syncto_entered_reports_both_no_revocation(self):
        mount = p15e.BlockingSyncMount(tracking=True, slewing=False)
        mount.Epoch = p15e._AxesEpochValue('J2000')
        mount.RA = p15e.MOUNT_REPORTED_RA_HOURS
        mount.Dec = p15e.MOUNT_REPORTED_DEC_DEG
        P = Pipeline(self, mount=mount)
        sx, sy = PICK_SCREEN
        P.calibrate_and_save(sx, sy)
        f = P.f
        self.assertIs(f.app.Mounts.SelectedMount, mount)
        self.assertIsInstance(mount, p15e.BlockingSyncMount)
        P.install_solve()
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        trace = []
        box = {}
        ct = threading.Thread(target=lambda: box.setdefault('confirm', f.confirm(prepared['intent_id'])),
                              daemon=True)
        ct.start()
        self.assertTrue(mount.sync_entered.wait(3.0))
        trace.append('confirm entered driver SyncTo (blocked inside; recorded event args present=%d): calls=%d' % (
            len(mount.arguments('SyncTo')), len(mount.sync_calls)))
        self.assertEqual(len(mount.sync_calls), 1)
        authority = f.adapter._finder_sync_authority
        # the STOP arrives on its own thread (the board relay is independent
        # of the blocked simulated dispatcher); the authority must accept it
        # while SyncTo is still inside the driver
        stop_box = {}
        st = threading.Thread(target=lambda: stop_box.setdefault('stop', f.stop(stop_id='b2' * 16)),
                              daemon=True)
        st.start()
        deadline = _time.monotonic() + 3.0
        while _time.monotonic() < deadline and authority.current_stop_serial < 1:
            _time.sleep(0.005)
        self.assertEqual(authority.current_stop_serial, 1, stop_box)
        stop_result = None
        mid = authority.status(prepared['operation_id'])
        trace.append('STOP accepted while SyncTo inside driver: state=%s sync_to_calls=%d stop_serial=%d' % (
            mid.get('state'), mid.get('sync_to_calls'), authority.current_stop_serial))
        self.assertEqual(mid['state'], 'submitting')
        self.assertEqual(mid['sync_to_calls'], 1)
        mount.sync_release.set()
        ct.join(timeout=4.0)
        st.join(timeout=4.0)
        self.assertIn('stop', stop_box, 'STOP did not return after SyncTo was released')
        stop_result = stop_box['stop']
        sync_result = box['confirm']
        trace.append('SyncTo returned: sync accepted=%s state=%s sync_to_calls=%s' % (
            sync_result.get('accepted'), sync_result.get('state'), sync_result.get('sync_to_calls')))
        trace.append('stop result: accepted=%s stopped=%s state=%s submitted_sync_not_revoked=%s pending_sync_cancelled=%s' % (
            stop_result.get('accepted'), stop_result.get('stopped'), stop_result.get('state'),
            stop_result.get('submitted_sync_not_revoked'), stop_result.get('pending_sync_cancelled')))
        self.assertTrue(sync_result['accepted'], sync_result)
        self.assertEqual(sync_result['sync_to_calls'], 1)
        self.assertTrue(stop_result['accepted'], stop_result)
        self.assertEqual(stop_result['submitted_sync_not_revoked'], 1)
        self.assertFalse(stop_result['pending_sync_cancelled'])
        self.assertEqual(len(mount.sync_calls), 1)
        # calibration kept, solve invalidated after submission
        pt = f.adapter.optics_store.describe(P.geom)['active']
        self.assertEqual(pt['state'], 'calibrated')
        self.assertEqual(f.adapter.solution_validity.state, 'STALE')
        driver_args_recorded = [[float(a[0]), float(a[1]), a[2]] for a in P.sync_events()]
        self.assertEqual(driver_args_recorded, [[prepared['ra_hours'], prepared['dec_deg'], 'J2000']])
        doc = {'barrier': 'race3_stop_after_syncto_entered', 'trace': trace,
               'sync': {k: sync_result.get(k) for k in ('accepted', 'state', 'sync_to_calls', 'reason')},
               'stop': {k: stop_result.get(k) for k in ('accepted', 'stopped', 'state', 'reason',
                                                        'submitted_sync_not_revoked', 'pending_sync_cancelled')},
               'driver_args': driver_args_recorded,
               'driver_args_note': 'FakeMount method-event record of the entered SyncTo call (RightAscension, '
                                   'Declination, Epoch as passed to the driver)',
               'sync_to_calls': len(mount.sync_calls),
               'stop_calls': mount.stop_calls,
               'revocation_claim': False, 'compensating_write': False,
               'verdict': 'both results reported; STOP does not revoke/undo entered SyncTo; no compensating write'}
        _evidence('race3_stop_after_syncto_entered.json', doc)

    def test_unknown_driver_result_invalidates_keeps_calibration_no_auto_retry(self):
        # see tests/test_finder_ui_phase15e.py RaisingSyncMount: a FakeMount
        # whose SyncTo records the entry then raises (the driver result is
        # unknown after the adapter's commit/mark_submitting boundary)
        mount = p15e.RaisingSyncMount(tracking=True, slewing=False)
        mount.Epoch = p15e._AxesEpochValue('J2000')
        mount.RA = p15e.MOUNT_REPORTED_RA_HOURS
        mount.Dec = p15e.MOUNT_REPORTED_DEC_DEG
        P = Pipeline(self, mount=mount)
        sx, sy = PICK_SCREEN
        P.calibrate_and_save(sx, sy)
        f = P.f
        self.assertIs(f.app.Mounts.SelectedMount, mount)
        self.assertIsInstance(mount, p15e.RaisingSyncMount)
        P.install_solve()
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        res = f.confirm(prepared['intent_id'])
        self.assertFalse(res['accepted'], res)
        self.assertEqual(res['state'], 'unconfirmed')
        self.assertTrue(res.get('unconfirmed'))
        self.assertEqual(res['sync_to_calls'], 1)
        self.assertEqual(len(mount.sync_calls), 1)
        # after an unknown result: old solve + exact projection invalidated,
        # calibration point kept, no automatic retry
        self.assertEqual(f.adapter.solution_validity.state, 'STALE')
        self.assertEqual(f.adapter.solution_validity.snapshot().get('reason'), 'finder_sync')
        pt = f.adapter.optics_store.describe(P.geom)['active']
        self.assertEqual(pt['state'], 'calibrated')
        self.assertIsNotNone(pt['active_point'])
        rep = f.confirm(prepared['intent_id'])
        st = f.status(prepared['operation_id'])
        self.assertEqual(len(mount.sync_calls), 1)
        self.assertEqual(st['sync_to_calls'], 1)
        self.assertIsNotNone(rep)
        _evidence('unknown_driver_result.json', {
            'confirm': {k: res.get(k) for k in ('accepted', 'state', 'unconfirmed', 'reason', 'sync_to_calls', 'message')},
            'repeat': {k: rep.get(k) for k in ('accepted', 'state', 'reason', 'sync_to_calls')},
            'status': {k: st.get(k) for k in ('state', 'accepted', 'unconfirmed', 'sync_to_calls')},
            'sync_to_calls': len(mount.sync_calls),
            'solve_state': f.adapter.solution_validity.state,
            'solve_reason': f.adapter.solution_validity.snapshot().get('reason'),
            'calibration_state': pt['state'], 'calibration_point_kept': pt['active_point'] is not None,
            'auto_retry': False,
            'note': 'RaisingSyncMount from the Phase 15E suite: SyncTo records the call then raises',
        })


class LegacyPreFixTests(unittest.TestCase):
    def test_old_viewport_would_miss_the_pick(self):
        P = Pipeline(self)
        sx, sy = PICK_SCREEN
        P.enter_calibration()
        ok, st4 = P.pick(sx, sy)
        self.assertTrue(ok)
        fx, fy = st4[0], st4[1]
        good_scale = 456.0 / 540.0
        good = _iso((sx - 56.0) / good_scale, (sy - 136.0) / good_scale, (720, 540), FRAME)
        # the pre-fix SIM-normal viewport (y 52, h 584, centred): scale 584/540,
        # img_left 0 -> the same touch maps to a different frame point
        old_scale = 584.0 / 540.0
        old_u = sx / old_scale
        old_v = (sy - 52.0) / old_scale
        old = _iso(old_u, old_v, (720, 540), FRAME)
        self.assertEqual(st4[2], float(FRAME[0]))
        self.assertEqual(st4[3], float(FRAME[1]))
        self.assertLess(abs(fx - good[0]), 0.06)
        self.assertLess(abs(fy - good[1]), 0.06)
        self.assertGreater(abs(fx - old[0]) + abs(fy - old[1]), 20.0)
        _evidence('legacy_viewport_caught.json', {
            'screen': [sx, sy], 'pick': [fx, fy], 'correct_frame': list(good),
            'old_viewport_frame': list(old),
            'miss_px': [abs(fx - old[0]), abs(fy - old[1])]})


if __name__ == '__main__':
    unittest.main()
