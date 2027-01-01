"""Phase 07R Angular Reticle & UI Simplification firmware/host checks.

Compiles and runs pure-C host tests for the angular reticle specs/math and
the unified orientation/coords/clipping placement pipeline, then statically
verifies the firmware mode cycle, persistence/restore, theme/night drawing,
scale gating, performance rules and removal of eyepiece workflow UI.
Skips when the firmware tree is absent.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
MAIN = FW / "main"


def _compiler():
    for name in ("cc", "clang", "gcc"):
        found = shutil.which(name)
        if found:
            return found
    return None


@unittest.skipUnless((MAIN / "finder_reticle.c").is_file(),
                     "firmware tree not present")
class Phase07RHostCFiles(unittest.TestCase):
    def compile_and_run(self, sources, expected):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_bin"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN)]
            cmd.extend(str(s) for s in sources)
            cmd.extend(["-lm", "-o", str(exe)])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn(expected, run.stdout)

    def test_angular_reticle_specs_math_and_circle_sampling(self):
        self.compile_and_run(
            [MAIN / "finder_reticle.c",
             FW / "host_tests" / "test_finder_reticle.c"],
            "finder_reticle: all checks passed")

    def test_angular_ring_placement_through_unified_transform_and_clipping(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c", MAIN / "finder_coords.c",
             MAIN / "finder_fov.c", MAIN / "finder_reticle.c",
             FW / "host_tests" / "test_finder_angular_reticle.c"],
            "finder_angular_reticle: all checks passed")

    def test_prefs_schema8_migration_and_restore(self):
        self.compile_and_run(
            [MAIN / "finder_prefs_core.c",
             FW / "host_tests" / "test_finder_prefs_core.c"],
            "finder_prefs_core: all checks passed")


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase07RStaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    # ---- four modes, touch cycle and transient feedback ------------------

    def test_four_modes_diameters_defaults_and_schema(self):
        prefs = self.read("finder_prefs_core.h")
        for line in ("#define FINDER_PREFS_SCHEMA_VERSION 9u",
                     "#define FINDER_PREFS_BLOB_SIZE      20u",
                     "#define FINDER_PREFS_RETICLE_OFF        0u",
                     "#define FINDER_PREFS_RETICLE_CROSSHAIR  1u",
                     "#define FINDER_PREFS_RETICLE_TELRAD     2u",
                     "#define FINDER_PREFS_RETICLE_PRECISION  3u",
                     "#define FINDER_PREFS_RETICLE_MAX        FINDER_PREFS_RETICLE_PRECISION",
                     "#define FINDER_PREFS_DEFAULT_RETICLE    FINDER_PREFS_RETICLE_CROSSHAIR"):
            self.assertIn(line, prefs)
        self.assertNotIn("OPEN_CROSSHAIR", prefs)
        self.assertNotIn("CENTER_CIRCLE", prefs)
        ret = self.read("finder_reticle.h")
        self.assertIn("diameter_deg", ret)
        self.assertIn("radius_deg", ret)
        self.assertIn("radius_arcmin", ret)
        self.assertNotIn("fov_value", ret)
        src = self.read("finder_reticle.c")
        for name, value in (("0.5f", "2.0f"), ("0.25f", "1.0f")):
            self.assertIn(name, src)
        for diameter in ("0.5f, 0.25f, 15.0f", "2.0f, 1.0f, 60.0f",
                         "4.0f, 2.0f, 120.0f", "0.25f, 0.125f, 7.5f",
                         "1.0f, 0.5f, 30.0f"):
            self.assertIn(diameter, src)
        self.assertIn("(diameter_deg * 3600.0f) / (2.0f * arcsec_per_px)", src)

    def test_short_press_cycle_feedback_and_no_settings_detour(self):
        main_c = self.read("main.c")
        fb = self.section(main_c, "static const char *reticle_feedback_text",
                          "static void reticle_cycle_cb")
        for text in ('return "Reticle off";', 'return "Crosshair";',
                     '"Telrad 0.5\\xC2\\xB0 / 2\\xC2\\xB0 / 4\\xC2\\xB0"',
                     '"Precision 0.25\\xC2\\xB0 / 0.5\\xC2\\xB0 / 1\\xC2\\xB0"'):
            self.assertIn(text, fb)
        cb = self.section(main_c, "static void reticle_cycle_cb",
                          "static void bright_slider_cb")
        self.assertIn("if (g_calibrating)", cb)
        self.assertIn("p.reticle_mode <= FINDER_PREFS_RETICLE_MAX", cb)
        self.assertIn("(mode + 1u) % (FINDER_PREFS_RETICLE_MAX + 1u)", cb)
        # Persists through the existing debounced prefs path; no modal, no
        # flash write, no extra permanent Dock button, no confirmation.
        self.assertIn("finder_prefs_update(&p)", cb)
        self.assertNotIn("g_modal", cb)
        self.assertNotIn("finder_prefs_flush", cb)
        self.assertNotIn("nvs_", cb)
        self.assertIn("g_reticle_feedback_until_tick = lv_tick_get() + FINDER_RETICLE_FEEDBACK_MS",
                      cb)
        self.assertIn("reticle_cycle_cb", main_c)
        build = self.section(main_c, "static void build_ui",
                             "static void update_ui")
        self.assertIn('make_button(g_preview, "RETICLE", FINDER_RETICLE_BTN_X',
                      build)
        self.assertIn("FINDER_RETICLE_BTN_H, reticle_cycle_cb", build)
        self.assertIn("g_reticle_hint_label = lv_label_create(g_preview)", build)
        self.assertIn("LV_OBJ_FLAG_HIDDEN", build)
        # No permanent menu/dedicated dock button: dock still has three
        # buttons (Solve / Overlay / Settings) and Settings has no reticle
        # button row, only a short instruction line.
        dock = self.section(build, "/* bottom dock", "static const char *solution_state_name")
        self.assertEqual(dock.count('make_button(g_dock, "'), 3)
        settings = self.section(main_c, "static void build_settings_modal",
                                "static void build_overlay_modal")
        self.assertIn("short-press RETICLE on preview", settings)
        self.assertNotIn("g_reticle_btns", settings)
        self.assertNotIn("reticle_btn_cb", settings)
        # Calibration entry is preserved in Settings.
        self.assertIn("Optical Alignment...", settings)
        self.assertIn("alignment_page_open_cb", settings)

    def test_feedback_auto_hides_and_hint_reports_scale_state(self):
        main_c = self.read("main.c")
        hint = self.section(main_c, "static void refresh_reticle_hint",
                            "static void ret_place_arms")
        self.assertIn("(int32_t)(lv_tick_get() - g_reticle_feedback_until_tick) < 0",
                      hint)
        self.assertIn("g_reticle_feedback", hint)
        self.assertIn('"Scale unavailable"', hint)
        self.assertIn('"Solve for scale"', hint)
        self.assertIn('text = "Estimated scale";', hint)
        self.assertIn("mode != FINDER_PREFS_RETICLE_OFF", hint)
        self.assertIn("lv_obj_add_flag(g_reticle_hint_label, LV_OBJ_FLAG_HIDDEN)",
                      hint)
        # Rapid mode switching only updates prefs in RAM + feedback; no
        # modal and no expensive per-mode setup.
        cb = self.section(main_c, "static void reticle_cycle_cb",
                          "static void bright_slider_cb")
        self.assertNotIn("lv_obj_create", cb)
        self.assertNotIn("lv_timer_create", cb)

    # ---- scale gating, fallback, rings and labels ------------------------

    def test_scale_source_states_and_unknown_fallback(self):
        main_c = self.read("main.c")
        ret = self.section(main_c, "static void refresh_reticle_ui",
                           "static void freshness_copy")
        self.assertIn("FINDER_PREFS_RETICLE_TELRAD", ret)
        self.assertIn("FINDER_PREFS_RETICLE_PRECISION", ret)
        self.assertIn("snap->angular_scale.parsed", ret)
        self.assertIn("snap->angular_scale.available", ret)
        self.assertIn("snap->angular_scale.pixel_scale_arcsec > 0.0f", ret)
        self.assertIn("snap->angular_scale.state != ANG_SCALE_UNKNOWN", ret)
        # Unknown scale keeps the chosen mode, clears rings and shows the
        # plain hollow crosshair fallback (no fake angular rings).
        self.assertIn("ring_geometry_clear();", ret)
        self.assertIn("ret_place_arms(cx, cy, RETICLE_CROSS_GAP, RETICLE_CROSS_ARM)",
                      ret)
        self.assertIn("refresh_reticle_hint(snap, mode);", ret)
        # OFF clears rings/arms and leaves overlay state untouched.
        self.assertIn("if (mode == FINDER_PREFS_RETICLE_OFF", ret)
        self.assertNotIn("overlay_enabled", ret)
        self.assertNotIn("target_n", ret)
        # Ring mode also draws the hollow center marker at the same axis.
        self.assertIn("ret_place_arms(cx, cy, RETICLE_CENTER_GAP, RETICLE_CENTER_ARM)",
                      ret)
        # Calibration mode hides the reticle/rings.
        self.assertIn("if (g_calibrating)", ret)
        parse = self.section(main_c, "static bool parse_angular_scale_result",
                             "static void refresh_angular_scale")
        for state in ('"SCALE_SOLVED"', '"SCALE_CACHED"',
                      '"SCALE_ESTIMATED"', '"pixel_scale_arcsec_per_px"'):
            self.assertIn(state, parse)
        self.assertIn("parsed.estimated", parse)
        self.assertIn("parsed.cached", parse)
        # Transport failure preserves last local verified scale (never fresh
        # coordinates); malformed response clears with invalid_response.
        refresh = self.section(main_c, "static void refresh_angular_scale",
                               "static bool parse_optics_result")
        self.assertIn("Keep the last verified local scale", refresh)
        self.assertIn('gateway_command("optics.angular_scale"', refresh)
        self.assertIn('snprintf(parsed.reason, sizeof(parsed.reason), "invalid_response");',
                      parse)
        # Only ringing/axis/transform inputs are in the recompute cache key.
        key = self.section(main_c, "typedef struct {\n    uint8_t mode;",
                           "static ring_geo_key_t g_ring_geo_key")
        for field in ("mode", "scale_state", "scale_estimated", "scale_arcsec",
                      "axis_x, axis_y", "frame_w, frame_h", "img_w, img_h",
                      "view_x, view_y, view_w, view_h", "zoom, pan_x, pan_y",
                      "tr_scale", "rot", "flip_h, flip_v"):
            self.assertIn(field, key)
        self.assertIn("if (!g_ring_geo_valid || !ring_geo_key_equal(&key, &g_ring_geo_key))",
                      ret)
        self.assertIn("g_ring_geo_key = key;", ret)
        self.assertIn("ring_geometry_compute(mode, &snap->angular_scale, view, tr);",
                      ret)
        self.assertNotIn("solution_state", ret)

    def test_true_sky_radius_projection_clipping_and_center(self):
        main_c = self.read("main.c")
        geom = self.section(main_c, "static void ring_geometry_compute",
                            "static void refresh_reticle_hint")
        # Center is the Phase 06 optical axis in camera frame (image center
        # only when uncalibrated), never the screen/preview JPEG center.
        self.assertIn("finder_coords_optical_axis(view, &ax, &ay)", geom)
        self.assertIn("finder_reticle_radius_px(specs[r].diameter_deg",
                      geom)
        self.assertIn("scale->pixel_scale_arcsec", geom)
        self.assertIn("finder_reticle_circle_points(ax, ay, radius_px", geom)
        self.assertIn("FINDER_RETICLE_RING_POINTS", geom)
        self.assertIn("finder_fov_polyline_to_screen", geom)
        self.assertIn("view, tr", geom)
        # Huge/off-screen rings emit no segments and are skipped.
        self.assertIn("if (n <= 0 || !vis)", geom)
        self.assertIn("lv_obj_add_flag(lbl, LV_OBJ_FLAG_HIDDEN)", geom)
        # Labels are clipped to the visible image rectangle (never black
        # bars/status/dock) and lower-priority labels hide on overlap.
        self.assertIn("tr->img_left", geom)
        self.assertIn("tr->img_top", geom)
        self.assertIn("finder_reticle_label_box(", geom)
        self.assertIn("finder_reticle_rects_overlap(", geom)
        self.assertIn("overlap = true", geom)
        self.assertIn("if (!inside || overlap)", geom)
        self.assertIn("placed[", geom)
        self.assertIn("specs[r].label", geom)
        # Diameter labels / label brightness use ring colour, estimated uses
        # accent; label priority is inner -> outer.
        self.assertIn("g_ring_estimated ? c->accent : c->ring", geom)
        self.assertIn("for (int r = 0; r < ring_n; r++)", geom)
        self.assertIn("g_ring_segment_count", geom)
        # Ring layer draw is thin lines, no fill, theme-bound.
        draw = self.section(main_c, "static void reticle_layer_draw_cb",
                            "static void update_ui")
        self.assertIn("dsc.width = 2;", draw)
        self.assertIn("lv_draw_line(layer, &dsc)", draw)
        self.assertIn("g_ring_estimated ? c->accent : c->ring", draw)
        self.assertIn("dsc.round_start = 0;", draw)
        self.assertIn("dsc.round_end = 0;", draw)
        self.assertIn("dsc.raw_end = 1;", draw)
        self.assertIn("layer->_clip_area", draw)
        self.assertNotIn("lv_draw_rect", draw)
        self.assertNotIn("lv_anim", draw)
        # Adaptive sampling and partial dirty-box invalidation avoid the old
        # fixed 128-sample + full-layer redraw cost on every zoom/pan tick.
        self.assertIn("finder_reticle_sample_count(radius_px)", geom)
        self.assertIn("ring_layer_invalidate_bbox(true, &box)", geom)
        self.assertIn("ring_layer_invalidate_bbox(false, NULL)", geom)
        self.assertNotIn("lv_obj_invalidate(g_reticle_layer)", geom)
        # Center marker always stays visible when the axis is in view, even
        # if all rings are off-screen; arms are hollow around the axis.
        ret = self.section(main_c, "static void refresh_reticle_ui",
                           "static void freshness_copy")
        self.assertIn("bool center_visible = finder_coords_frame_to_screen(view, tr, ax, ay, &sx, &sy)",
                      ret)
        self.assertIn("if (center_visible)", ret)
        arms = self.section(main_c, "static void ret_place_arms",
                            "static void refresh_reticle_ui")
        self.assertIn("cx - gap - arm", arms)
        self.assertIn("cx + gap", arms)
        self.assertIn("cy - gap - arm", arms)
        self.assertIn("cy + gap", arms)


    def _default_build_main(self, main_c):
        """main.c as the default build sees it: the SIM-only
        (FINDER_SIM_STOP_ENABLED) bodies are dropped, #else branches kept."""
        lines = main_c.splitlines(True)
        out = []
        i = 0
        in_comment = False
        while i < len(lines):
            ln = lines[i]
            st = ln.strip()
            # track multi-line /* */ comments so commented directives are ignored
            if not in_comment and st == '#if FINDER_SIM_STOP_ENABLED':
                depth = 1
                i += 1
                while i < len(lines) and depth > 0:
                    t = lines[i].strip()
                    if t.startswith('#if'):
                        depth += 1
                    elif t.startswith('#endif'):
                        depth -= 1
                        if depth == 0:
                            i += 1
                            break
                    elif t == '#else' and depth == 1:
                        depth = 0
                    elif depth == 0:
                        out.append(lines[i])
                    i += 1
                continue
            if not in_comment and '/*' in ln and '*/' not in ln.split('/*', 1)[1]:
                in_comment = True
            elif in_comment and '*/' in ln:
                in_comment = False
            out.append(ln)
            i += 1
        return ''.join(out)

    def test_performance_no_new_buffers_tasks_or_per_frame_work(self):
        main_c = self.read("main.c")
        cfg = self.read("finder_config.h")
        # Reuses the existing preview buffers; no new full-frame image buffer.
        self.assertEqual(main_c.count(
            "heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES"), 3)
        self.assertIn("FINDER_RETICLE_RING_POINTS   128", cfg)
        self.assertIn("FINDER_RETICLE_MAX_SEGMENTS  (FINDER_RETICLE_RING_POINTS * 3)",
                      cfg)
        # No new FreeRTOS task or LVGL timer for rings/labels.  The preview
        # task keeps its existing 12 KiB stack but is created with
        # xTaskCreateWithCaps in PSRAM (Phase 14 hardware fix), so count both
        # creation APIs together: still only cmd + preview tasks.
        # Default build view (the SIM-only STOP key-scan task and blocks are
        # compiled out when CONFIG_TOUCHUI_FINDER_SIM_STOP is n).
        default_c = self._default_build_main(main_c)
        task_creates = default_c.count("xTaskCreate(") + default_c.count("xTaskCreateWithCaps(")
        self.assertEqual(task_creates, 2)
        self.assertEqual(default_c.count("lv_timer_create("), 1)
        # Hidden/visible arm placement is state-aware; refresh does not hide
        # and re-show all four arms on every 40 ms tick.
        ret = self.section(main_c, "static void refresh_reticle_ui",
                           "static void freshness_copy")
        self.assertNotIn("ret_place(g_ret_h1, 0, 0, 1, 1, false);", ret)
        # Ring geometry/segments/labels are preallocated; the draw callback
        # only iterates cached segments inside update_ui's LVGL lock.
        self.assertIn("static finder_fov_segment_t g_ring_segments[FINDER_RETICLE_MAX_SEGMENTS];",
                      main_c)
        self.assertIn("static float fx[FINDER_RETICLE_RING_POINTS];", main_c)
        geom = self.section(main_c, "static void ring_geometry_compute",
                            "static void refresh_reticle_hint")
        self.assertNotIn("lv_obj_create", geom)
        self.assertNotIn("lv_obj_delete", geom)
        self.assertNotIn("malloc", geom)
        self.assertNotIn("wcs", geom.lower())

    # ---- removal of eyepiece workflow UI on the device -------------------

    def test_default_ui_and_workflow_have_no_eyepiece_fov_simulation(self):
        main_c = self.read("main.c")
        cfg = self.read("finder_config.h")
        for removed in (
                "optics.eyepiece.select", "optics.fov", "OPTICS_OP_EYEPIECE",
                "eyepiece_id", "parse_active_optics", "parse_fov_result",
                "refresh_optics_fov", "refresh_eyepiece_ui", "refresh_fov_ui",
                "fov_overlay_clear", "g_hud_panel", "g_fov_layer",
                "g_fov_n_label", "g_fov_e_label", "g_ret_ring",
                "g_reticle_btns", "Eyepiece & View", "Quick eyepieces",
                "FOV overlay", "True FOV", "Exit pupil", "AFOV"):
            self.assertNotIn(removed, main_c)
        for removed in ("FINDER_HUD_", "FINDER_OPTICS_QUICK_MAX",
                        "FINDER_OPTICS_MAX_EYEPIECES", "FINDER_FOV_MAX_POINTS",
                        "RETICLE_RING_DIAM", "RETICLE_OPEN_GAP"):
            self.assertNotIn(removed, cfg)
        # Default startup polls only Phase 06 profiles/calibration and the
        # angular scale; it never asks for eyepiece metrics or selects one.
        for command in ('"optics.profiles"', '"optics.angular_scale"'):
            self.assertIn(command, main_c)
        self.assertNotIn('"optics.eyepiece', main_c)
        parse = self.section(main_c, "static bool parse_optics_result",
                             "static void refresh_optics_profiles")
        for key in ('"eyepiece"', '"eyepieces"', '"active_eyepiece',
                    '"tfov', '"magnification"', '"exit_pupil'):
            self.assertNotIn(key, parse)
        # Host Phase 07 eyepiece math and persisted config support stay
        # intact for optional future use, separate from the device UI.
        root = ROOT
        eyepiece = (root / "bridge" / "eyepiece_fov.py").read_text(encoding="utf-8")
        for fn in ("compute_eyepiece_metrics", "build_fov_response",
                   "build_angular_scale_response"):
            self.assertIn("def %s" % fn, eyepiece)
        profiles = (root / "bridge" / "optics_profiles.py").read_text(encoding="utf-8")
        self.assertIn("def select_eyepiece", profiles)
        self.assertIn("eyepieces", profiles)

    # ---- themes, orientation page and existing interactions --------------

    def test_four_themes_keep_night_red_only_and_ring_below_text(self):
        main_c = self.read("main.c")
        pal = self.section(main_c, "static const theme_palette_t k_themes",
                           "enum { LBL_TEXT")
        rows = {}
        for name in ("DAY", "DUSK", "NIGHT", "DEEP_NIGHT"):
            start = pal.index("[FINDER_PREFS_THEME_%s] = {" % name)
            end = pal.index("},", start)
            vals = [int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{6})",
                                                  pal[start:end])]
            rows[name] = vals
            self.assertEqual(len(vals), 17, name)
        for name in ("NIGHT", "DEEP_NIGHT"):
            for value in rows[name]:
                self.assertEqual(value & 0x00FFFF, 0, "%s 0x%06x" % (name, value))
        for name, vals in rows.items():
            text_luma = max((vals[5] >> 16) & 0xFF, (vals[5] >> 8) & 0xFF,
                            vals[5] & 0xFF)
            ring_luma = max((vals[16] >> 16) & 0xFF, (vals[16] >> 8) & 0xFF,
                            vals[16] & 0xFF)
            self.assertLess(ring_luma, text_luma, name)
        theme = self.section(main_c, "static void apply_theme_static",
                             "static void apply_theme(uint8_t")
        self.assertIn("g_ring_labels[i]", theme)
        self.assertIn("g_ring_estimated ? p->accent : p->ring", theme)
        self.assertIn("lv_obj_invalidate(g_reticle_layer)", theme)
        self.assertIn("lv_obj_t *rets[4]", theme)
        self.assertIn("p->reticle", theme)
        # Immersive hides only the compact chip; reticle stays active.
        toggle = self.section(main_c, "static void toggle_immersive",
                              "static bool preview_point_allowed")
        self.assertIn("lv_obj_add_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN)",
                      toggle)
        self.assertIn("lv_obj_remove_flag(g_reticle_btn, LV_OBJ_FLAG_HIDDEN)",
                      toggle)
        self.assertNotIn("reticle_mode", toggle)
        self.assertNotIn("g_ring_segments", toggle)
        allowed = self.section(main_c, "static bool preview_point_allowed",
                               "static void handle_tap_event")
        self.assertIn("FINDER_RETICLE_BTN_X", allowed)
        self.assertIn("FINDER_RETICLE_BTN_Y", allowed)
        self.assertIn("FINDER_RETICLE_BTN_W", allowed)
        self.assertIn("FINDER_RETICLE_BTN_H", allowed)
        # Existing double-tap/pinch/zoom/pan state machine is preserved.
        upd = self.section(main_c, "static void update_ui",
                           "static void usb_device_init")
        for marker in ("g_pinch_active", "g_drag_active", "finder_tap_tick",
                       "handle_tap_event", "apply_zoom"):
            self.assertIn(marker, upd)

    def test_orientation_page_keeps_phase07_controls_and_shows_axis_scale(self):
        main_c = self.read("main.c")
        build = self.section(main_c, "static void build_view_modal",
                             "static void build_sleep_overlay")
        for text in ('"Image Orientation"', '"Image orientation (display only)"',
                     '"0 deg"', '"90 deg"', '"180 deg"', '"270 deg"',
                     '"Horizontal flip: OFF"', '"Vertical flip: OFF"',
                     'calibrated optical axis', 'uncalibrated profiles'):
            self.assertIn(text, build)
        modal = self.section(main_c, "static void refresh_view_modal_ui",
                             "static void reticle_layer_draw_cb")
        for text in ("Optical axis: calibrated", "not calibrated - using image center",
                     "recalibration required", "Angular scale: Solved WCS",
                     "Angular scale: Cached WCS", "Angular scale: Estimated",
                     "Solve for scale", "camera/frame unavailable"):
            self.assertIn(text, modal)
        settings = self.section(main_c, "static void build_settings_modal",
                                "static void build_overlay_modal")
        self.assertIn('"Image Orientation..."', settings)
        self.assertIn("view_page_open_cb", settings)
        # Rotation/flip controls persist through existing debounced prefs and
        # never invalidate angular scale (display-only transform).
        block = self.section(main_c, "static void orientation_changed_refresh",
                             "static void build_view_modal")
        for cb in ("rot_btn_cb", "flip_h_cb", "flip_v_cb"):
            self.assertIn("static void %s" % cb, block)
        self.assertIn("finder_prefs_update(&p)", block)
        self.assertIn("s_preview_force_gen++", block)
        self.assertNotIn("angular_scale", block)
        self.assertNotIn("optics.calibration", block)


if __name__ == "__main__":
    unittest.main()
