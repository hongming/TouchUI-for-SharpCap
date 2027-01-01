"""Phase 04 Reticle, Overlay and Solve Validity host + static checks.

Compiles and runs the pure-C host tests for the unified coordinate transform,
smart overlay layout and preview freshness model, then verifies that the
firmware UI/worker code and the Python bridge wire those pieces together
without weakening USB/solve safety boundaries. Skipped when the firmware tree
is not present.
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


@unittest.skipUnless((MAIN / "finder_coords.c").is_file(), "firmware tree not present")
class Phase04HostCFiles(unittest.TestCase):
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

    def test_unified_coordinate_transform_round_trips(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c", MAIN / "finder_coords.c", FW / "host_tests" / "test_finder_coords.c"],
            "finder_coords: all checks passed")

    def test_smart_overlay_density_priority_and_collision(self):
        self.compile_and_run(
            [MAIN / "finder_orientation.c", MAIN / "finder_coords.c", MAIN / "finder_overlay.c",
             FW / "host_tests" / "test_finder_overlay.c"],
            "finder_overlay: all checks passed")

    def test_preview_freshness_model(self):
        self.compile_and_run(
            [MAIN / "finder_freshness.c", FW / "host_tests" / "test_finder_freshness.c"],
            "finder_freshness: all checks passed")


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase04StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    # ---- reticle ---------------------------------------------------------

    def test_reticle_modes_default_and_phase06_axis_seam(self):
        prefs = self.read("finder_prefs_core.h")
        # Phase 07R replaced the Phase 04 fixed-pixel modes with the angular
        # reticle modes (OFF / CROSSHAIR / TELRAD / PRECISION).
        for name in ("RETICLE_OFF", "RETICLE_CROSSHAIR", "RETICLE_TELRAD",
                     "RETICLE_PRECISION"):
            self.assertIn(name, prefs)
        self.assertIn("#define FINDER_PREFS_SCHEMA_VERSION 9u", prefs)
        self.assertRegex(prefs, r"FINDER_PREFS_DEFAULT_RETICLE\s+FINDER_PREFS_RETICLE_CROSSHAIR")
        main_c = self.read("main.c")
        # Phase 06 wires the saved optical-axis point into the reticle seam.
        self.assertIn("view->optical_axis_set = snap->optics.active_point_valid;", main_c)
        self.assertIn("view->optical_axis_x = snap->optics.active_x;", main_c)
        self.assertIn("view->optical_axis_y = snap->optics.active_y;", main_c)

    def test_reticle_is_thin_centred_hollow_and_theme_bound(self):
        cfg = self.read("finder_config.h")
        self.assertRegex(cfg, r"#define\s+RETICLE_THICKNESS\s+2\b")
        self.assertRegex(cfg, r"#define\s+RETICLE_CROSS_GAP\s+([1-9]\d*)")
        self.assertRegex(cfg, r"#define\s+RETICLE_CENTER_GAP\s+([1-9]\d*)")
        self.assertRegex(cfg, r"#define\s+FINDER_RETICLE_RING_POINTS\s+(\d+)")
        main_c = self.read("main.c")
        ret = self.section(main_c, "static void refresh_reticle_ui",
                           "static void hide_calibration_marker")
        # Bound to optical-axis frame coordinate through the unified transform.
        self.assertIn("finder_coords_optical_axis", ret)
        self.assertIn("finder_coords_frame_to_screen", ret)
        # Arms start at +/-gap, leaving the centre empty.
        arms = self.section(main_c, "static void ret_place_arms", "static void refresh_reticle_ui")
        self.assertIn("ret_place_arms(", ret)
        self.assertIn("cx - gap - arm", arms)
        self.assertIn("cx + gap", arms)
        self.assertIn("cy - gap - arm", arms)
        self.assertIn("cy + gap", arms)
        self.assertIn("RETICLE_CENTER_GAP", ret)
        # Angular rings reuse the clipping transform and pure ring helper in
        # the cached ring geometry computation called from refresh_reticle_ui.
        geom = self.section(main_c, "static void ring_geometry_compute",
                            "static void refresh_reticle_ui")
        self.assertIn("ring_geometry_compute(mode", ret)
        self.assertIn("finder_reticle_ring_specs", geom)
        self.assertIn("finder_fov_polyline_to_screen", geom)
        # Reticle objects live in the preview overlay and follow the theme.
        build = self.section(main_c, "static void build_ui", "static void update_ui")
        self.assertIn("g_reticle_layer", build)
        self.assertIn("g_ret_h1", main_c)
        self.assertIn("p->reticle", build)
        self.assertIn("p->ring", build)
        theme = self.section(main_c, "static void apply_theme_static", "static void apply_theme(uint8_t")
        self.assertIn("rets[4]", theme)
        self.assertIn("p->reticle", theme)
        self.assertIn("p->ring", theme)
        pal = self.section(main_c, "static const theme_palette_t k_themes",
                           "enum { LBL_TEXT")
        # Night / Deep Night reticle and ring stay pure red (G = B = 0).
        for night in ("0xff0000,", "0xc00000,", "0x800000,", "0x700000,"):
            self.assertIn(night, pal)

    def test_reticle_follows_pan_zoom_and_immersive_does_not_hide_it(self):
        main_c = self.read("main.c")
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("/* ---- preview transform (unified finder_coords pipeline) ---- */", upd)
        self.assertIn("build_finder_view_from_snap(&snap, &view, &tr)", upd)
        helper = self.section(main_c, "static bool build_finder_view_from_snap",
                              "static void calibration_set_dock")
        self.assertIn("view->zoom = g_zoom;", helper)
        self.assertIn("view->pan_x = g_pan_x;", helper)
        self.assertIn("finder_coords_clamp_pan", helper)
        self.assertIn("finder_coords_compute", helper)
        self.assertIn("refresh_reticle_ui(prefs.reticle_mode, &snap, &view, &tr)", upd)
        # Immersive mode changes the view rect; it does not disable the reticle.
        toggle = self.section(main_c, "static void toggle_immersive", "static bool preview_point_allowed")
        self.assertNotIn("g_ret_", toggle)
        self.assertNotIn("reticle_mode", toggle)
        # Phase 07R: reticle cycling moved out of Settings to the compact
        # preview RETICLE button; Settings keeps only a hint line.
        settings = self.section(main_c, "static void build_settings_modal", "static void build_overlay_modal")
        self.assertIn("short-press RETICLE", settings)
        self.assertNotIn("g_reticle_btns", settings)
        self.assertNotIn("reticle_btn_cb", settings)
        self.assertIn('make_button(g_preview, "RETICLE"', main_c)
        self.assertIn("reticle_cycle_cb", main_c)

    # ---- smart overlay + secondary overlay page --------------------------

    def test_overlay_density_mag_moved_to_secondary_page(self):
        main_c = self.read("main.c")
        settings = self.section(main_c, "static void build_settings_modal", "static void build_overlay_modal")
        overlay_page = self.section(main_c, "static void build_overlay_modal", "static void build_param_modal")
        # Density and magnitude controls live on the secondary page now.
        self.assertIn("Overlay settings...", settings)
        self.assertIn("overlay_page_open_cb", settings)
        self.assertNotIn("overlay_density_cb", settings)
        self.assertNotIn("mag_down_cb", settings)
        self.assertIn('"Overlay settings"', overlay_page)
        self.assertIn("overlay_page_back_cb", overlay_page)
        for label in ('"Minimal"', '"Normal"', '"Explore"'):
            self.assertIn(label, overlay_page)
        self.assertIn("Magnitude limit", overlay_page)
        self.assertIn("g_overlay_density_btns", overlay_page)
        self.assertIn("g_mag_label", overlay_page)
        # Secondary page participates in modal state and preview pause.
        modal = self.section(main_c, "static bool modal_any_open", "static const uint16_t k_autooff_values")
        self.assertIn("g_overlay_modal", modal)
        self.assertIn("g_preview_pause = true;", self.section(
            main_c, "static void overlay_page_open_cb", "static void overlay_page_back_cb"))

    def test_overlay_uses_unified_layout_with_density_cap(self):
        main_c = self.read("main.c")
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("finder_overlay_layout_avoiding(&view, in, n, prefs.overlay_density",
                      upd)
        self.assertIn("lock_keepouts", upd)
        self.assertIn("validity_fresh", upd)
        self.assertIn("SOLVE_VAL_FRESH", upd)
        # Always request up to the protocol max after dropping off-screen in C;
        # density cap happens on device.
        refresh = self.section(main_c, "static void refresh_overlay", "/* ---------- worker: commands")
        self.assertIn("int limit = MAX_TARGETS;", refresh)
        self.assertIn('"priority_rank"', refresh)
        self.assertIn('"mag"', refresh)
        build = self.section(main_c, "static void build_ui", "static void update_ui")
        self.assertIn("OVERLAY_MARKER_SIZE", build)
        self.assertIn("OVERLAY_MARKER_BORDER", build)
        cfg = self.read("finder_config.h")
        self.assertRegex(cfg, r"#define\s+OVERLAY_MARKER_BORDER\s+1\b")

    # ---- solve validity + preview freshness firmware wiring --------------

    def test_solve_validity_states_and_invalidation_epoch(self):
        main_c = self.read("main.c")
        for name in ("SOLVE_VAL_NO_SOLUTION", "SOLVE_VAL_FRESH", "SOLVE_VAL_STALE",
                     "SOLVE_VAL_UNKNOWN", "SOLVE_VAL_SOLVING", "SOLVE_VAL_FAILED"):
            self.assertIn(name, main_c)
        solve = self.section(main_c, "case CMD_SOLVE:", "case CMD_OVERLAY_TOGGLE:")
        self.assertIn("s_overlay_epoch++", solve)
        self.assertIn("s_state.overlay_valid = false;", solve)
        self.assertIn("SOLVE_VAL_SOLVING", solve)
        self.assertIn("s_state.target_n = 0;", solve)
        refresh = self.section(main_c, "static void refresh_overlay", "/* ---------- worker: commands")
        self.assertIn("if (epoch != s_overlay_epoch)", refresh)
        self.assertIn("cJSON_IsTrue(stale)", refresh)
        self.assertIn("vstate != SOLVE_VAL_FRESH", refresh)
        self.assertIn("s_state.overlay_valid = false;", refresh)
        apply = self.section(main_c, "static void apply_validity_json", "static bool parse_solve_coords")
        self.assertIn("state != SOLVE_VAL_FRESH", apply)
        self.assertIn("s_state.target_n = 0;", apply)
        self.assertIn("field_motion_verified", apply)
        poll = self.section(main_c, "static void poll_validity_once", "static void refresh_overlay")
        self.assertIn("apply_validity_json(validity, true)", poll)
        self.assertIn("VALIDITY_POLL_MS", self.read("finder_config.h"))
        tasks = self.section(main_c, "static void cmd_task", "static uint8_t *decode_jpeg")
        self.assertIn("poll_validity_once();", tasks)
        self.assertIn("solution_state != SOLVE_VAL_FRESH", tasks)

    def test_status_bar_and_about_never_show_stale_solution_as_live(self):
        main_c = self.read("main.c")
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        status = self.section(upd, "uint8_t right_role = LBL_ACCENT;", "lv_label_set_text(g_status_right, right);")
        self.assertIn("Stale %s: re-solve", status)
        self.assertIn("Unverified: re-solve", status)
        self.assertIn("Solve failed", status)
        self.assertIn("No solve", status)
        about = self.section(main_c, "static void refresh_about_status", "static void update_ui")
        self.assertIn("historical, field motion unverified", about)
        self.assertIn("solution_solved_at", about)
        self.assertIn("solution_reason", about)
        self.assertIn("PC frame age", about)
        # No fabricated end-to-end latency wording anywhere.
        self.assertNotIn("latency", main_c.lower())
        self.assertNotIn("end-to-end", main_c.lower())

    def test_preview_freshness_parses_read_only_metadata(self):
        main_c = self.read("main.c")
        meta = self.section(main_c, "static void parse_preview_meta", "static void preview_note_frame")
        for header in ("X-Frame-End-Utc", "X-Live-State", "X-Frame-Age-Ms",
                       "X-Exposure-Ms", "X-Live-Reused"):
            self.assertIn(header, meta)
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ----------")
        self.assertIn("parse_preview_meta(resp.body, &meta)", preview)
        self.assertIn("preview_note_frame(&meta,", preview)
        note = self.section(main_c, "static void preview_note_frame", "static void preview_task")
        self.assertIn("finder_freshness_note_frame", note)
        self.assertIn("finder_freshness_note_usb_rx", note)
        # USB receive clock comes from the link layer (any valid USB payload).
        copy = self.section(main_c, "static void freshness_copy", "static void refresh_about_status")
        self.assertIn("usb_link_last_rx_ms", copy)
        upd = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("FINDER_PREVIEW_STALLED", upd)
        self.assertIn("Preview stalled: no new frame", upd)
        self.assertNotIn("Preview stalled", self.section(main_c, "static void screen_sleep", "static bool preview_point_allowed"))
        fresh = self.read("finder_freshness.c")
        self.assertIn("FINDER_PREVIEW_WAITING", fresh)
        self.assertIn("FINDER_PREVIEW_USB_SILENCE_MS", fresh)


if __name__ == "__main__":
    unittest.main()
