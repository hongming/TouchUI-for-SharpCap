"""Phase 06 Optical Axis Calibration host + firmware checks.

Covers the camera-frame optical axis calibration math (host C test), firmware
UI/command wiring, host-authoritative profile store and allowlist boundaries,
and preview geometry headers. No real camera/telescope motion is commanded.
"""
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


@unittest.skipUnless((MAIN / "finder_calibration.c").is_file(), "firmware tree not present")
class Phase06HostCFiles(unittest.TestCase):
    def test_calibration_coordinate_math(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_cal"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                   str(MAIN / "finder_orientation.c"), str(MAIN / "finder_coords.c"),
                   str(MAIN / "finder_calibration.c"),
                   str(FW / "host_tests" / "test_finder_calibration.c"), "-lm",
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_calibration: all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase06StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_settings_entry_and_essential_guide(self):
        main_c = self.read("main.c")
        settings = self.section(main_c, "static void build_settings_modal",
                                "static void build_overlay_modal")
        self.assertIn("Optical Alignment...", settings)
        self.assertIn("alignment_page_open_cb", settings)
        modal = self.section(main_c, "static void build_alignment_modal",
                             "static void build_sleep_overlay")
        for text in ("Optical Alignment", "1. Center a bright star in the eyepiece.",
                     "2. Tap the same star on the preview.",
                     "3. Fine-tune the crosshair with arrows or zoom.",
                     "4. Save alignment.", "Calibrate", "Reset alignment",
                     "Reset alignment", "flexure", "No telescope or camera motion"):
            self.assertIn(text, modal)
        self.assertIn("alignment_calibrate_cb", modal)
        self.assertIn("alignment_reset_cb", modal)
        self.assertIn("g_align_prev_btn", modal)
        self.assertIn("g_align_next_btn", modal)
        # Alignment page participates in modal/preview-pause safety.
        m = self.section(main_c, "static bool modal_any_open",
                         "static const uint16_t k_autooff_values")
        self.assertIn("g_alignment_modal", m)
        self.assertIn("g_cal_panel", self.read("main.c"))

    def test_calibration_mode_is_explicit_and_software_only(self):
        main_c = self.read("main.c")
        callbacks = self.section(main_c,
                                 "/* ---------- Phase 06: alignment page + calibration mode (UI thread) ---------- */",
                                 "static void build_alignment_modal")
        self.assertIn("g_calibrating = true;", callbacks)
        self.assertIn("g_modal_open = false;", callbacks)
        self.assertIn("g_preview_pause = false;", callbacks)
        self.assertIn("apply_zoom(1.0f);", callbacks)
        enter = self.section(callbacks, "static bool calibration_enter(void)",
                             "static void calibration_exit")
        # Only an explicit entered mode allows candidate selection.
        self.assertIn("prof.state, \"calibrated\"", enter)
        self.assertIn("finder_cal_center(", enter)
        self.assertIn("g_cal_profile_id", enter)
        self.assertIn("g_cal_geometry_key", enter)
        self.assertNotIn("gateway_command", enter)
        self.assertNotIn("optics_submit_request", enter)
        cancel = self.section(callbacks, "static void calibration_cancel_cb",
                              "static void calibration_save_cb")
        self.assertIn("calibration_exit(true)", cancel)
        self.assertNotIn("optics_submit_request", cancel)
        self.assertNotIn("gateway_command", cancel)
        self.assertNotIn("send_ui_cmd", cancel)
        save = self.section(callbacks, "static void calibration_save_cb",
                            "static void alignment_page_open_cb")
        self.assertIn("OPTICS_OP_SAVE", save)
        self.assertIn("g_cal_x, g_cal_y", save)
        self.assertIn("g_cal_geometry_key", save)
        self.assertIn("strcmp(st.geometry_key, g_cal_geometry_key) != 0", save)
        self.assertNotIn("gateway_command", save)
        center = self.section(callbacks, "static void calibration_center_cb",
                              "static void calibration_cancel_cb")
        self.assertIn("finder_cal_center", center)
        self.assertIn("not saved", center)
        self.assertNotIn("optics_submit_request", center)
        # Tap selection only happens in explicit calibration mode.
        tap = self.section(main_c, "static void handle_tap_event",
                           "static void build_settings_modal")
        self.assertIn("g_calibrating", tap)
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("calibration_pick_screen(ex, ey)", upd)
        block = self.section(upd, "if (g_calibrating) {", "finder_tap_reset(&g_tap);")
        self.assertIn("calibration_pick_screen(ex, ey)", block)
        # Long-press sleep and exp/gain open are disabled while calibrating.
        self.assertIn("!g_calibrating", upd)
        open_param = self.section(main_c, "static void open_param", "static void exp_open_cb")
        self.assertIn("if (g_calibrating)", open_param)

    def test_calibration_controls_and_candidate_marker(self):
        main_c = self.read("main.c")
        ctl = self.section(main_c, "static void build_calibration_controls",
                           "static void build_ui")
        for label in ('"<"', '"^"', '"v"', '">"', '"To center"', '"Save"', '"Cancel"'):
            self.assertIn(label, ctl)
        self.assertIn("calibration_fine_cb", ctl)
        self.assertIn("calibration_center_cb", ctl)
        self.assertIn("calibration_save_cb", ctl)
        self.assertIn("calibration_cancel_cb", ctl)
        self.assertIn("Center bright star in eyepiece", ctl)
        self.assertIn("LV_OBJ_FLAG_HIDDEN", ctl)
        marker = self.section(main_c, "static void refresh_calibration_ui",
                              "static void handle_optics_done")
        self.assertIn("finder_cal_frame_to_screen(view, tr, g_cal_x, g_cal_y", marker)
        self.assertIn("Geometry changed", marker)
        self.assertIn("set_button_enabled(g_cal_save_btn", marker)
        self.assertIn("hide_calibration_marker", marker)
        build = self.section(main_c, "static void build_ui", "static void update_ui")
        for name in ("g_cal_ring", "g_cal_dot", "g_cal_h1", "g_cal_h2",
                     "g_cal_v1", "g_cal_v2", "build_calibration_controls", "build_alignment_modal"):
            self.assertIn(name, build)
        theme = self.section(main_c, "static void apply_theme_static",
                             "static void apply_theme(uint8_t")
        self.assertIn("g_cal_ring", theme)
        self.assertIn("p->accent", theme)
        self.assertIn("g_alignment_modal", theme)
        # Reticle is hidden while calibration candidate is displayed.
        ret = self.section(main_c, "static void refresh_reticle_ui",
                           "static void hide_calibration_marker")
        self.assertIn("if (g_calibrating) {\n        ring_geometry_clear();", ret)
        self.assertIn("refresh_reticle_hint(snap, mode);", ret)

    def test_no_motion_commands_and_camera_frame_storage(self):
        main_c = self.read("main.c")
        host = self.section(main_c, "/* ---------- Phase 06: optical equipment profiles / alignment ---------- */",
                            "/* ---------- worker: commands ---------- */")
        for command in ("optics.profiles", "optics.calibration.save",
                        "optics.calibration.reset", "optics.profile.select"):
            self.assertIn(command, host)
        for forbidden in ("mount.goto", "mount.sync", "mount.jog", "mount.stop",
                          "mount.tracking", "camera.set", "camera.format",
                          "focuser.move", "capture.start", "mount.unpark"):
            self.assertNotIn(forbidden, host)
        callbacks = self.section(main_c,
                                 "/* ---------- Phase 06: alignment page + calibration mode (UI thread) ---------- */",
                                 "static void build_alignment_modal")
        for forbidden in ("mount.", "camera.", "focuser.", "capture.", "live_preview"):
            self.assertNotIn(forbidden, callbacks)
        # Candidate coordinates are sent in camera-frame pixels with geometry key.
        self.assertIn('"point\\":{\\"x\\":%.3f,\\"y\\":%.3f}', host)
        self.assertIn('"geometry_key\\"', host)
        # Preview frame header parsing for camera frame dimensions.
        meta = self.section(main_c, "static void parse_preview_meta",
                            "static void preview_note_frame")
        self.assertIn("X-Camera-Frame-Width", meta)
        self.assertIn("X-Camera-Frame-Height", meta)
        view_helper = self.section(main_c, "static bool build_finder_view_from_snap",
                                   "static void calibration_set_dock")
        self.assertIn("view->optical_axis_set = snap->optics.active_point_valid;", view_helper)
        self.assertIn("view->optical_axis_x = snap->optics.active_x;", view_helper)
        # Secret/auth material is never part of calibration/profile code/config.
        for forbidden in ("token", "pairing", "password", "pair_code"):
            self.assertNotIn(forbidden, host.lower())
            self.assertNotIn(forbidden, callbacks.lower())
        # Existing secret-presence guard only; no auth material is logged or
        # embedded in the optics protocol.
        self.assertIn("usb_link_has_secret()", host)
        self.assertNotIn("ESP_LOG", host)

    def test_profile_switching_reset_and_geometry_change_guard(self):
        main_c = self.read("main.c")
        callbacks = self.section(main_c,
                                 "/* ---------- Phase 06: alignment page + calibration mode (UI thread) ---------- */",
                                 "static void build_alignment_modal")
        step = self.section(callbacks, "static void alignment_step_profile",
                            "static void alignment_prev_cb")
        self.assertIn("OPTICS_OP_SELECT", step)
        self.assertIn("s_optics_profiles[idx].id", step)
        reset = callbacks[callbacks.index("static void alignment_reset_cb"):]
        self.assertIn("g_align_reset_armed", reset)
        self.assertIn("Reset alignment again", reset)
        self.assertIn("OPTICS_OP_RESET", reset)
        self.assertIn("g_align_reset_arm_tick", reset)
        enter = self.section(callbacks, "static bool calibration_enter(void)",
                             "static void calibration_exit")
        self.assertIn("strcmp(prof.state, \"calibrated\")", enter)
        self.assertIn("finder_cal_center", enter)

    def test_host_profiles_allowlist_and_config_separation(self):
        from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
        from bridge.optics_profiles import (COORDINATE_SYSTEM, OpticsProfileError,
                                            OpticsProfileStore, default_config_path)
        from bridge.usb_link import DEVICE_ALLOWED_COMMANDS
        optics = {'optics.profiles', 'optics.profile.select',
                  'optics.calibration.save', 'optics.calibration.reset'}
        self.assertTrue(optics.issubset(set(CONTROL_ADAPTER_COMMANDS)))
        self.assertTrue(optics.issubset(set(CONTROL_ALLOWED_COMMANDS)))
        self.assertTrue(optics.issubset(set(DEVICE_ALLOWED_COMMANDS)))
        for forbidden in ('mount.goto', 'mount.sync', 'mount.jog', 'mount.stop',
                          'mount.tracking.set', 'focuser.move', 'capture.start'):
            self.assertNotIn(forbidden, DEVICE_ALLOWED_COMMANDS)
        self.assertEqual(COORDINATE_SYSTEM, 'camera_frame_px_v1')
        path = default_config_path()
        if path is not None:
            self.assertTrue(str(path).endswith('optics_profiles.json'))
            self.assertNotIn('token', str(path).lower())


if __name__ == "__main__":
    unittest.main()
