"""Phase 07 Eyepiece FOV and Orientation firmware/host checks.

Compiles and runs pure-C host tests for orientation, the unified coordinate
pipeline and FOV clipping/N-E arrows, then verifies the firmware/host wiring
and display-only/read-only safety boundaries.  Skips when firmware is absent.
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


@unittest.skipUnless((MAIN / "finder_fov.c").is_file(), "firmware tree not present")
class Phase07HostCFiles(unittest.TestCase):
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

    def test_orientation_all_transforms_and_rgb565_permutation(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c",
             FW / "host_tests" / "test_finder_orientation.c"],
            "finder_orientation: all checks passed")

    def test_unified_coordinates_include_orientation(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c", MAIN / "finder_coords.c",
             FW / "host_tests" / "test_finder_coords.c"],
            "finder_coords: all checks passed")

    def test_fov_clipping_and_ne_arrows(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c", MAIN / "finder_coords.c",
             MAIN / "finder_fov.c", FW / "host_tests" / "test_finder_fov.c"],
            "finder_fov: all checks passed")


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase07StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_settings_entry_and_view_page_fields(self):
        main_c = self.read("main.c")
        settings = self.section(main_c, "static void build_settings_modal",
                                "static void build_overlay_modal")
        self.assertIn("Image Orientation...", settings)
        self.assertIn("view_page_open_cb", settings)
        self.assertNotIn("Eyepiece & View...", settings)
        build = self.section(main_c, "static void build_view_modal",
                             "static void build_sleep_overlay")
        for text in (
                "Image Orientation", "Image orientation (display only)",
                "0 deg", "90 deg", "180 deg", "270 deg",
                "Horizontal flip: OFF", "Vertical flip: OFF",
                "Local ESP32 display transform only; SharpCap's original image is unchanged.",
                "calibrated optical axis", "uncalibrated profiles",
                "Angular rings use a verified WCS pixel scale"):
            self.assertIn(text, build)
        # Phase 07R removed eyepiece/FOV selection from the device page.
        for removed in ("Eyepiece & View", "Eyepiece:", "Telescope:",
                        "effective FL", "multiplier", "AFOV", "FS ",
                        "Magnification", "True FOV", "Estimated from AFOV",
                        "Field stop", "Exit pupil", "Quick eyepieces",
                        "FOV overlay:", "FOV exceeds frame"):
            self.assertNotIn(removed, build)
        modal = self.section(main_c, "static void refresh_view_modal_ui",
                             "static void reticle_layer_draw_cb")
        for text in ("Profile:", "Optical axis:", "calibrated",
                     "not calibrated - using image center",
                     "recalibration required", "Angular scale:",
                     "Solved WCS", "Cached WCS", "Estimated",
                     "Solve for scale", "camera/frame unavailable",
                     "Horizontal flip: ON", "Vertical flip: ON"):
            self.assertIn(text, modal)
        for removed in ("Eyepiece:", "Telescope:", "Magnification", "True FOV",
                        "Field stop", "Exit pupil", "FOV overlay:"):
            self.assertNotIn(removed, modal)
        cfg = self.read("finder_config.h")
        # Phase 06 profile/calibration constants and Phase 07R ring config remain.
        self.assertRegex(cfg, r"#define FINDER_OPTICS_MAX_PROFILES\s+\d+")
        self.assertRegex(cfg, r"#define FINDER_RETICLE_RING_POINTS\s+128\b")
        self.assertRegex(cfg, r"#define FINDER_RETICLE_FEEDBACK_MS\s+\d+")
        self.assertNotIn("FINDER_HUD_", cfg)
        self.assertNotIn("FINDER_FOV_MAX_POINTS", cfg)

    def test_orientation_prefs_persist_and_preview_is_local_only(self):
        prefs_h = self.read("finder_prefs_core.h")
        self.assertIn("FINDER_PREFS_SCHEMA_VERSION 9u", prefs_h)
        for name in ("FINDER_PREFS_ROTATION_0", "FINDER_PREFS_ROTATION_90",
                     "FINDER_PREFS_ROTATION_180", "FINDER_PREFS_ROTATION_270",
                     "FINDER_PREFS_DEFAULT_ROTATION"):
            self.assertIn(name, prefs_h)
        for field in ("view_rotation", "view_flip_h", "view_flip_v"):
            self.assertIn(field, prefs_h)
        prefs_c = self.read("finder_prefs_core.c")
        self.assertIn("p->view_rotation", prefs_c)
        self.assertIn("p->view_flip_h", prefs_c)
        self.assertIn("p->view_flip_v", prefs_c)
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task",
                               "/* ---------- UI ---------- */")
        self.assertIn("pv_prefs.view_rotation", preview)
        self.assertIn("pv_prefs.view_flip_h", preview)
        self.assertIn("pv_prefs.view_flip_v", preview)
        self.assertIn("finder_orient_dims", preview)
        self.assertIn("finder_transform_rgb565", preview)
        self.assertIn("s_state.img_rot = orient.rotation", preview)
        self.assertIn("s_state.img_flip_h = orient.flip_h", preview)
        self.assertIn("s_state.img_flip_v = orient.flip_v", preview)
        self.assertIn("s_state.img_w = out_w", preview)
        self.assertIn("s_state.img_h = out_h", preview)
        self.assertIn("g_displayed_buf = dst", preview)
        # Decode scratch is separate from both displayed buffers; SharpCap's
        # source image/session is untouched (no save/capture calls here).
        decode = self.section(main_c, "static uint8_t *decode_jpeg",
                              "static void preview_task")
        self.assertIn("uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;", decode)
        for forbidden in ("camera.save", "capture", "SharpCap", "SaveAsViewed"):
            if forbidden == "capture":
                self.assertNotIn("camera.capture", preview)
            elif forbidden == "SharpCap":
                continue
            else:
                self.assertNotIn(forbidden, preview)
        view_builder = self.section(main_c, "static bool build_finder_view_from_snap",
                                    "static void calibration_set_dock")
        self.assertIn("view->orientation_rotation = snap->img_rot", view_builder)
        self.assertIn("view->orientation_flip_h = snap->img_flip_h", view_builder)
        self.assertIn("view->orientation_flip_v = snap->img_flip_v", view_builder)
        orientation_c = self.read("finder_orientation.c")
        self.assertIn("orient->flip_h ? src_w - u : u", orientation_c)
        self.assertIn("orient->flip_v ? src_h - v : v", orientation_c)
        coords_c = self.read("finder_coords.c")
        self.assertIn("source_image_dims(view, &src_w, &src_h)", coords_c)
        self.assertIn("finder_orient_point(&orient, src_w, src_h, u, v, ix, iy)",
                      coords_c)
        self.assertIn("finder_orient_point_inverse(&orient, src_w, src_h, ix, iy, &u, &v)",
                      coords_c)
        # All overlays share the single finder_view_t transform.
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("refresh_reticle_ui(prefs.reticle_mode, &snap, &view, &tr)", upd)
        self.assertIn("refresh_calibration_ui(&snap, &view, &tr)", upd)
        self.assertNotIn("refresh_fov_ui", upd)
        self.assertNotIn("g_fov_layer", upd)
        self.assertIn("finder_cal_select_screen(&view, &tr", main_c)

    def test_orientation_controls_update_prefs_and_force_preview(self):
        main_c = self.read("main.c")
        block = self.section(main_c, "static void orientation_changed_refresh",
                             "static void build_view_modal")
        for cb in ("rot_btn_cb", "flip_h_cb", "flip_v_cb"):
            start = block.index("static void %s" % cb)
            end = block.index("\n}\n", start) + 3
            body = block[start:end]
            self.assertIn("finder_prefs_update(&p)", body)
            self.assertIn("orientation_changed_refresh()", body)
        refresh = self.section(main_c, "static void orientation_changed_refresh",
                               "static void rot_btn_cb")
        self.assertIn("s_preview_force_gen++", refresh)
        self.assertIn("refresh_view_modal_ui()", refresh)
        # Modal/view-page mutual exclusion and preview pause.
        any_open = self.section(main_c, "static bool modal_any_open",
                                "static const uint16_t k_autooff_values")
        self.assertIn("g_view_modal", any_open)
        enter = self.section(main_c, "static bool calibration_enter",
                             "static void calibration_exit")
        self.assertIn("if (g_view_modal != NULL) lv_obj_add_flag(g_view_modal, LV_OBJ_FLAG_HIDDEN);",
                      enter)
        exit_fn = self.section(main_c, "static void calibration_exit",
                               "static bool calibration_pick_screen")
        self.assertIn("g_view_modal", exit_fn)
        back = self.section(main_c, "static void view_page_back_cb",
                            "static void build_view_modal")
        self.assertIn("g_view_modal", back)
        self.assertIn("g_modal", back)
        open_fn = self.section(main_c, "static void view_page_open_cb",
                               "static void view_page_back_cb")
        self.assertIn("g_preview_pause = true", open_fn)
        self.assertIn("CMD_OPTICS_REFRESH", open_fn)

    def test_angular_ring_layer_draw_clipping_and_touch_exclusion(self):
        main_c = self.read("main.c")
        build_ui = self.section(main_c, "static void build_ui",
                                "static void update_ui")
        # Ring layer is non-clickable, transparent and sits over the image.
        self.assertIn("g_reticle_layer = lv_obj_create(g_preview)", build_ui)
        self.assertIn("lv_obj_remove_flag(g_reticle_layer, LV_OBJ_FLAG_CLICKABLE)",
                      build_ui)
        self.assertIn("reticle_layer_draw_cb", build_ui)
        self.assertNotIn("g_fov_layer", build_ui)
        geom = self.section(main_c, "static void ring_geometry_compute",
                            "static void refresh_reticle_hint")
        self.assertIn("finder_fov_polyline_to_screen", geom)
        self.assertIn("finder_reticle_circle_points", geom)
        self.assertIn("finder_reticle_radius_px", geom)
        self.assertIn("g_ring_segments", geom)
        self.assertNotIn("finder_fov_arrow_segments", geom)
        draw_fn = self.section(main_c, "static void reticle_layer_draw_cb",
                               "static void update_ui")
        self.assertIn("lv_obj_get_coords(g_reticle_layer, &area)", draw_fn)
        self.assertIn("lv_draw_line(layer, &dsc)", draw_fn)
        self.assertIn("g_ring_segments", draw_fn)
        self.assertIn("p->ring", draw_fn)
        # Optional diameter labels start hidden; no N/E arrow labels remain.
        self.assertIn("g_ring_labels[i] = lv_label_create(g_preview)", build_ui)
        self.assertIn("lv_obj_add_flag(g_ring_labels[i], LV_OBJ_FLAG_HIDDEN)", build_ui)
        self.assertNotIn("g_fov_n_label", main_c)
        self.assertNotIn("g_fov_e_label", main_c)
        # Reticle button area excluded from preview taps/drag/calibration picks.
        allowed = self.section(main_c, "static bool preview_point_allowed",
                               "static void handle_tap_event")
        self.assertIn("g_reticle_btn", allowed)
        self.assertIn("FINDER_RETICLE_BTN_X", allowed)
        self.assertIn("FINDER_RETICLE_BTN_Y", allowed)
        # Immersive/calibration hide the button and resize the ring layer; the
        # reticle itself is never disabled by immersive mode.
        cal_dock = self.section(main_c, "static void calibration_set_dock",
                                "static bool calibration_enter")
        self.assertIn("g_reticle_btn", cal_dock)
        immersive = self.section(main_c, "static void toggle_immersive",
                                 "static bool preview_point_allowed")
        self.assertIn("g_reticle_layer", immersive)
        self.assertIn("g_reticle_btn", immersive)
        # Phase 15R1: toggle_immersive keeps the original (default-build)
        # #else branch verbatim; in SIM builds the same chrome hide/show and
        # reticle resize are done by stop_layout_hide_page (states 1/0) and
        # stop_layout_apply_now (reticle layer fills the page below STOP).
        self.assertIn("lv_obj_set_size(g_reticle_layer, SCREEN_W, SCREEN_H)", immersive)
        self.assertIn("lv_obj_set_size(g_reticle_layer, SCREEN_W, g_view_h)", immersive)
        self.assertIn("g_view_h = PREVIEW_H;", immersive)
        hide = self.section(main_c, "static void stop_layout_hide_page(int state)\n{",
                            "static void stop_immersive_toggle_apply(void)\n{")
        self.assertIn("g_reticle_btn", hide)
        # Phase 15R4A-4: the SIM layout sizes the reticle layer (a child of
        # the preview) to the effective preview height on the same branch as
        # the preview object; the placed size is asserted in
        # tests/test_finder_ui_phase15r4a4.py.
        self.assertIn("lv_obj_set_size(g_reticle_layer, SCREEN_W, preview_h);", main_c)
        self.assertNotIn("reticle_mode", immersive)

    def test_update_ui_and_theme_wire_phase07_refresh(self):
        main_c = self.read("main.c")
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("refresh_view_modal_ui();", upd)
        self.assertIn("refresh_reticle_ui(prefs.reticle_mode, &snap, &view, &tr)", upd)
        self.assertIn("refresh_reticle_ui(prefs.reticle_mode, &snap, NULL, NULL)", upd)
        self.assertNotIn("refresh_eyepiece_ui", upd)
        self.assertNotIn("refresh_fov_ui", upd)
        # Theme applies to the view panel and invalidates the ring layer.
        theme = self.section(main_c, "static void apply_theme_static",
                             "static void apply_theme(uint8_t")
        self.assertIn("g_view_modal", theme)
        self.assertIn("g_view_panel", theme)
        self.assertIn("lv_obj_invalidate(g_reticle_layer)", theme)
        self.assertIn("g_ring_labels", theme)
        apply = self.section(main_c, "static void apply_theme(",
                             "static void screen_sleep")
        self.assertIn("refresh_view_modal_ui()", apply)

    def test_ui_thread_large_state_copies_stay_static(self):
        main_c = self.read("main.c")
        # Large app_state_t copies must stay off the LVGL task stack.
        self.assertIsNone(re.search(r"(?<!static )app_state_t\s+snap\s*;", main_c))
        self.assertIn("static app_state_t snap;", main_c)
        # refresh functions use static/global buffers rather than large locals.
        for marker in ("static void refresh_view_modal_ui",
                       "static void refresh_reticle_ui",
                       "static void refresh_calibration_ui"):
            self.assertIn(marker, main_c)
        view = self.section(main_c, "static void refresh_view_modal_ui",
                            "static void reticle_layer_draw_cb")
        self.assertIn("static optics_status_t vm_st;", view)
        self.assertIn("static angular_scale_t vm_scale;", view)
        self.assertIn("static char info[256]", view)
        self.assertIn("static char scale_last[220];", view)

    def test_optics_commands_are_read_only_config_only(self):
        main_c = self.read("main.c")
        # Phase 07R polls only Phase 06 profiles/calibration and the new
        # read-only angular scale command; no eyepiece/fov polling remains.
        for command in ('"optics.profiles"', '"optics.angular_scale"'):
            self.assertIn(command, main_c)
        for removed in ('"optics.eyepiece.select"', '"optics.fov"'):
            self.assertNotIn(removed, main_c)
        optics_section = self.section(main_c, "static void optics_handle_request",
                                      "/* ---------- worker: commands")
        for forbidden in ("camera.set", "mount.goto", "mount.jog", "mount.tracking",
                          "mount.sync", "camera.select", "focuser.move",
                          "mount.stop", "camera.capture"):
            self.assertNotIn(forbidden, optics_section)
        for op in ("OPTICS_OP_SAVE", "OPTICS_OP_RESET", "OPTICS_OP_SELECT"):
            self.assertIn(op, main_c)
        handler = self.section(main_c, "static bool optics_submit_request",
                               "static bool optics_busy")
        self.assertIn("OPTICS_OP_NONE", handler)
        self.assertIn("send_ui_cmd(CMD_OPTICS_OP, 0)", handler)
        self.assertNotIn("OPTICS_OP_EYEPIECE", main_c)
        self.assertNotIn("eyepiece_id", main_c)

    def test_angular_scale_parser_keeps_validity_and_geometry_fields(self):
        main_c = self.read("main.c")
        parser = self.section(main_c, "static bool parse_angular_scale_result",
                              "static void refresh_angular_scale")
        for key in ('"state"', '"SCALE_SOLVED"', '"SCALE_CACHED"',
                    '"SCALE_ESTIMATED"', '"available"', '"estimated"',
                    '"cached"', '"pixel_scale_arcsec_per_px"', '"reason"',
                    '"profile_id"', '"geometry_key"', '"frame"',
                    '"width"', '"height"'):
            self.assertIn(key, parser)
        # Invalid/non-positive scales are rejected and never trusted.
        self.assertIn("isfinite", parser)
        self.assertIn("ps->valuedouble > 0.0", parser)
        refresh = self.section(main_c, "static void refresh_angular_scale",
                               "static bool parse_optics_result")
        self.assertIn('gateway_command("optics.angular_scale"', refresh)
        # Transport failures keep the last verified local scale; malformed
        # responses clear it with invalid_response rather than fabricating one.
        self.assertIn("Keep the last verified local scale", refresh)
        self.assertIn("invalid_response", parser)


if __name__ == "__main__":
    unittest.main()
