"""Phase 03 Finder UI redesign host + static checks.

Runs the host C unit tests for the single/double tap recognizer and checks the
new 720x540 Finder layout, parameter panel readback/staleness guards,
immersive mode and gesture/button exclusion wiring. Skipped when the firmware
tree is not present.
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


@unittest.skipUnless((MAIN / "finder_tap.c").is_file(), "firmware tree not present")
class TapRecognizerTests(unittest.TestCase):
    def test_gain_preset_builder_host_unit_tests(self):
        cc = None
        for name in ("cc", "clang", "gcc"):
            cc = shutil.which(name)
            if cc:
                break
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_finder_gain"
            cmd = [
                cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                str(FW / "host_tests" / "test_finder_gain.c"),
                str(MAIN / "finder_gain.c"),
                "-lm", "-o", str(exe),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("all checks passed", run.stdout)

    def test_host_unit_tests(self):
        cc = None
        for name in ("cc", "clang", "gcc"):
            cc = shutil.which(name)
            if cc:
                break
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_finder_tap"
            cmd = [
                cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                str(FW / "host_tests" / "test_finder_tap.c"),
                str(MAIN / "finder_tap.c"),
                "-o", str(exe),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase03StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_layout_constants_and_4_3_preview(self):
        cfg = self.read("finder_config.h")
        m = re.search(r"#define\s+STATUS_H\s+(\d+)", cfg)
        self.assertIsNotNone(m)
        status_h = int(m.group(1))
        self.assertGreaterEqual(status_h, 48)
        self.assertLessEqual(status_h, 56)
        self.assertRegex(cfg, r"#define\s+PREVIEW_H\s+540\b")
        self.assertRegex(cfg, r"#define\s+DOCK_Y\s+\(STATUS_H\s*\+\s*PREVIEW_H\)")
        self.assertRegex(cfg, r"#define\s+SCREEN_W\s+720\b")
        self.assertRegex(cfg, r"#define\s+SCREEN_H\s+720\b")
        btn_h = int(re.search(r"#define\s+FINDER_MAIN_BTN_H\s+(\d+)", cfg).group(1))
        self.assertGreaterEqual(btn_h, 80)
        self.assertLessEqual(btn_h, 96)
        main_c = self.read("main.c")
        build_ui = self.section(main_c, "static void build_ui(void)", "static void update_ui")
        # Preview area is exactly 720x540 in default mode (4:3).
        self.assertIn("lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H)", build_ui)
        self.assertIn("lv_obj_set_pos(g_preview, 0, STATUS_H)", build_ui)

    def test_dock_buttons_no_fake_reticle_and_no_permanent_presets(self):
        cfg = self.read("finder_config.h")
        main_c = self.read("main.c")
        self.assertIn('make_button(g_dock, "Solve"', main_c)
        self.assertIn('make_button(g_dock, "Overlay"', main_c)
        self.assertIn('make_button(g_dock, "Settings"', main_c)
        build_ui = self.section(main_c, "static void build_ui(void)", "static void update_ui")
        # Phase 07R reuses a compact preview RETICLE chip (short-press mode
        # cycle); it is deliberately not a fourth permanent Dock button.
        self.assertIn('make_button(g_preview, "RETICLE"', build_ui)
        for line in build_ui.splitlines():
            if "make_button" in line:
                self.assertNotIn("g_exp_btns", line)
                self.assertNotIn("g_gain_btns", line)
        # Preset buttons exist only inside the modal panel builder.
        param_modal = self.section(main_c, "static void build_param_modal", "static void build_sleep_overlay")
        self.assertEqual(main_c.count("g_exp_btns[i] = make_button"), 1)
        self.assertIn("g_exp_btns[i] = make_button", param_modal)
        self.assertEqual(main_c.count("g_gain_btns[i] = make_button"), 1)
        self.assertIn("g_gain_btns[i] = make_button", param_modal)
        # Buttons fit inside the 720 px dock row without overlap.
        rects = re.findall(
            r'make_button\(g_dock,\s*"[^"]+",\s*(\d+),\s*FINDER_MAIN_BTN_Y,\s*(\d+)', main_c)
        self.assertEqual(len(rects), 3)
        prev_end = -1
        for x, w in ((int(x), int(w)) for x, w in rects):
            self.assertGreaterEqual(x, prev_end + 4)
            prev_end = x + w
        self.assertLessEqual(prev_end, 720 - 4)
        self.assertIn("FINDER_RETICLE_BTN_W", cfg)

    def test_exposure_presets_and_gain_presets(self):
        cfg = self.read("finder_config.h")
        m = re.search(r"#define\s+FINDER_EXP_PRESETS\s+\{([^}]*)\}", cfg)
        self.assertIsNotNone(m)
        vals = [float(v.strip().rstrip("f")) for v in m.group(1).split(",") if v.strip()]
        self.assertEqual(vals, [1, 10, 50, 100, 200, 500, 1000, 2000, 3000, 5000])
        self.assertRegex(cfg, r"#define\s+MAX_PRESETS\s+10\b")
        self.assertEqual(vals[-1] / 1000, 5)
        gain_h = self.read("finder_gain.h")
        gm = re.search(r"#define\s+FINDER_GAIN_PRESETS\s+\{([^}]*)\}", gain_h)
        self.assertIsNotNone(gm)
        gvals = [float(v.strip().rstrip("f")) for v in gm.group(1).split(",") if v.strip()]
        # Legacy 100-step stops remain, extended upward to 1000 with coarser
        # anchors above; the live builder always adds camera min/max.
        self.assertEqual(gvals[:11], [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000])
        self.assertEqual(gvals[-1], 5000)
        self.assertRegex(gain_h, r"#define\s+MAX_GAIN_PRESETS\s+15\b")
        self.assertIn('#include "finder_gain.h"', cfg)

    def test_top_status_exposes_live_exp_gain_and_solve_age(self):
        main_c = self.read("main.c")
        build_ui = self.section(main_c, "static void build_ui(void)", "static void update_ui")
        self.assertIn("exp_open_cb", build_ui)
        self.assertIn("gain_open_cb", build_ui)
        self.assertIn("g_status_right", build_ui)
        self.assertIn('"EXP %s"', main_c)
        self.assertIn('"GAIN %s"', main_c)
        self.assertIn("format_gain_value", main_c)
        self.assertIn("solve_done_ms", main_c)
        self.assertIn('"No solve"', main_c)
        self.assertIn('"Solve failed"', main_c)
        # Right-hand status is right aligned and confined to the status bar.
        self.assertIn("FINDER_SOLVE_TEXT_X", main_c)
        self.assertIn("LV_TEXT_ALIGN_RIGHT", build_ui)

    def test_param_panel_readback_filtering_and_close_does_not_write(self):
        main_c = self.read("main.c")
        parse = self.section(main_c, "static bool parse_camera_result",
                             "static bool refresh_camera")
        self.assertIn('cJSON_GetObjectItem(controls, "Exposure")', parse)
        self.assertIn('cJSON_GetObjectItem(controls, "Gain")', parse)
        self.assertIn("FINDER_EXP_PRESETS", parse)
        self.assertIn("candidates[i] >= min_v", parse)
        self.assertIn("candidates[i] <= max_v", parse)
        self.assertIn("finder_gain_build_presets(min_v, max_v", parse)
        self.assertIn("MAX_GAIN_PRESETS", parse)
        self.assertIn("gain_range_known", parse)
        self.assertIn("s_state.gain_min = min_v", parse)
        self.assertIn("s_state.gain_max = max_v", parse)
        refresh = self.section(main_c, "static void refresh_param_ui",
                               "static bool modal_any_open")
        self.assertIn('"Current: %s"', refresh)
        self.assertIn('"Current: --"', refresh)
        self.assertIn("exp_preset_matches", refresh)
        self.assertIn("btn_active", refresh)
        self.assertIn("LV_OBJ_FLAG_HIDDEN", refresh)
        # Never optimistically write the preset into state on click.
        set_exp = self.section(main_c, "case CMD_SET_EXP", "case CMD_SET_GAIN")
        set_gain = self.section(main_c, "case CMD_SET_GAIN", "case CMD_SOLVE")
        for block in (set_exp, set_gain):
            self.assertIn("parse_camera_result", block)
            self.assertIn("refresh_camera", block)
            self.assertIn("no readback", block)
            self.assertNotRegex(block, r"s_state\.(exp|gain)_value\s*=")
        self.assertIn("cmd->gen == s_exp_req_gen", set_exp)
        self.assertIn("cmd->gen == s_gain_req_gen", set_gain)
        click = self.section(main_c, "static void exp_click_cb", "static void solve_click_cb")
        self.assertIn("++s_exp_req_gen", click)
        self.assertIn("++s_gain_req_gen", click)
        self.assertIn("send_ui_cmd_gen", click)
        # Closing the panel only hides it and clears state; it never writes.
        close = self.section(main_c, "static void param_close_cb", "static void toggle_immersive")
        self.assertIn("LV_OBJ_FLAG_HIDDEN", close)
        for forbidden in ("send_ui_cmd", "gateway_command", "usb_link", "camera.set"):
            self.assertNotIn(forbidden, close)
        open_fn = self.section(main_c, "static void open_param", "static void exp_open_cb")
        for forbidden in ("send_ui_cmd", "gateway_command", "usb_link", "camera.set"):
            self.assertNotIn(forbidden, open_fn)

    def test_immersive_single_tap_and_double_tap_zoom(self):
        main_c = self.read("main.c")
        cfg = self.read("finder_config.h")
        self.assertRegex(cfg, r"#define\s+FINDER_DOUBLE_TAP_GAP_MS\s+350\b")
        self.assertRegex(cfg, r"#define\s+FINDER_DOUBLE_TAP_DIST_PX\s+\d+")
        self.assertRegex(cfg, r"#define\s+FINDER_TAP_MAX_MS\s+\d+")
        self.assertRegex(cfg, r"#define\s+FINDER_TAP_MAX_MOVE_PX\s+\d+")
        toggle = self.section(main_c, "static void toggle_immersive", "static bool preview_point_allowed")
        self.assertIn("g_view_h = SCREEN_H", toggle)
        self.assertIn("g_status_bar", toggle)
        self.assertIn("g_dock", toggle)
        self.assertIn("g_zoom_in_btn", toggle)
        self.assertIn("g_zoom_out_btn", toggle)
        self.assertIn("lv_obj_set_size(g_preview, SCREEN_W, SCREEN_H)", toggle)
        self.assertIn("lv_obj_set_size(g_preview, SCREEN_W, PREVIEW_H)", toggle)
        tap = self.section(main_c, "static void handle_tap_event", "static void build_settings_modal")
        self.assertIn("FINDER_TAP_SINGLE", tap)
        self.assertIn("toggle_immersive()", tap)
        self.assertIn("FINDER_TAP_DOUBLE", tap)
        self.assertIn("FINDER_DOUBLE_TAP_ZOOM", tap)
        self.assertIn("g_pan_x = 0.0f", tap)
        self.assertIn("g_pan_y = 0.0f", tap)
        handle = self.section(main_c, "static void handle_tap_event", "static void build_settings_modal")
        self.assertNotIn("gateway_command", handle)
        self.assertNotIn("send_ui_cmd", handle)

    def test_gesture_state_machine_guards(self):
        main_c = self.read("main.c")
        cfg = self.read("finder_config.h")
        self.assertRegex(cfg, r"#define\s+FINDER_DRAG_THRESHOLD_PX\s+\d+")
        self.assertRegex(cfg, r"#define\s+FINDER_ZOOM_MIN\s+1\.0f")
        self.assertRegex(cfg, r"#define\s+FINDER_ZOOM_MAX\s+4\.0f")
        self.assertIn("finder_tap_init(&g_tap, FINDER_DOUBLE_TAP_GAP_MS", main_c)
        self.assertIn("finder_tap_press", main_c)
        self.assertIn("finder_tap_release", main_c)
        self.assertIn("finder_tap_tick", main_c)
        update = self.section(main_c, "static void update_ui", "static void usb_device_init")
        # Touch start on buttons/status/modal never enters image gestures.
        self.assertIn("g_preview_touch = preview_point_allowed(rx, ry)", update)
        self.assertIn("if (g_preview_touch && !g_calibrating)", update)
        # Pinch-to-single stays blocked until all fingers lift (no ghost tap).
        self.assertIn("g_pinch_to_single = true", update)
        self.assertIn("!had_pinch && !pinch_single", update)
        # Tap requires short duration and small movement; drag cancels pending tap.
        self.assertIn("duration < FINDER_TAP_MAX_MS", update)
        self.assertIn("FINDER_TAP_MAX_MOVE_PX", update)
        self.assertIn("finder_tap_reset(&g_tap)", update)
        # Phase 15R4A-4: the preview point gate is defined after its SIM point
        # helpers; the default build keeps the STATUS_H..DOCK_Y band (by mode)
        # and the SIM branch uses the layout's effective viewport instead.
        fwd = main_c.index("static bool preview_point_allowed(int x, int y);")
        allowed = self.section(main_c, "static bool preview_point_allowed(int x, int y)\n{", "static void handle_tap_event")
        self.assertIn("if (g_modal_open)", allowed)
        self.assertIn("return false", allowed)
        self.assertIn("if (y < (g_immersive ? 0 : STATUS_H) || y >= (g_immersive ? SCREEN_H : DOCK_Y)) {", allowed)
        # Long press sleep ignores the EXP/GAIN controls.
        self.assertIn("status_point_on_control(rx, ry)", update)
        # Pinch still uses two raw GT911 points and clamped zoom.
        self.assertIn("bsp_touch_raw_point(1", update)
        self.assertIn("apply_zoom(g_pinch_base_zoom * dist / g_pinch_base_dist)", update)


    def test_gain_is_numeric_and_panels_hide_other_kind(self):
        main_c = self.read("main.c")
        # Gain has no time/unit suffix anywhere: dedicated numeric formatter.
        start = main_c.index("static void format_gain_value(char *buf, size_t n, float value)\n{")
        helper = main_c[start:main_c.index("\n}", start)]
        self.assertIn('"%.0f"', helper)
        self.assertNotIn(' ms', helper)
        self.assertNotIn(' s"', helper)
        update = self.section(main_c, "static void update_ui", "static void usb_device_init")
        self.assertIn("format_gain_value(gval", update)
        self.assertIn('"GAIN %s"', update)
        self.assertNotIn('"GAIN %.0f"', main_c)
        self.assertNotIn("lv_label_set_text_fmt(g_gain", main_c)
        # Exposure and Gain presets live in the same modal panel: each refresh
        # must explicitly hide the other group's buttons (no leftover time
        # presets in the Gain panel and no gain numbers in Exposure).
        refresh = self.section(main_c, "static void refresh_param_ui",
                               "static bool modal_any_open")
        exp_part, gain_part = refresh.split("} else if (g_param_kind == 2) {", 1)
        self.assertIn("lv_obj_add_flag(g_gain_btns[i], LV_OBJ_FLAG_HIDDEN)", exp_part)
        self.assertIn("lv_obj_add_flag(g_exp_btns[i], LV_OBJ_FLAG_HIDDEN)", gain_part)
        self.assertIn("format_gain_value", gain_part)
        self.assertIn("Current: %s", gain_part)
        # Gain panel never formats presets with the exposure formatter.
        self.assertNotIn("format_exp", gain_part)

    def test_exposure_command_latency_path(self):
        main_c = self.read("main.c")
        # Preview polling pauses while the opaque EXP/GAIN or Settings modal is
        # open so camera.set gets the USB link immediately instead of waiting
        # behind an in-flight preview frame request.
        preview = self.section(main_c, "static void preview_task", "static void update_ui")
        pause_pos = preview.index("if (g_preview_pause)")
        self.assertLess(pause_pos, preview.index("if (s_ui_pending)"))
        self.assertLess(pause_pos, preview.index("usb_link_request(\"GET\""))
        open_fn = self.section(main_c, "static void open_param", "static void exp_open_cb")
        self.assertIn("g_preview_pause = true", open_fn)
        settings_open = self.section(main_c, "static void settings_open_cb",
                                     "static void modal_close_cb")
        self.assertIn("g_preview_pause = true", settings_open)
        close_param = self.section(main_c, "static void param_close_cb", "static void toggle_immersive")
        self.assertIn("g_preview_pause", close_param)
        close_settings = self.section(main_c, "static void modal_close_cb", "static void overlay_density_cb")
        self.assertIn("g_preview_pause", close_settings)
        # Queued user commands are handled before periodic camera/overlay work,
        # and a set does not trigger a redundant camera.get.
        cmd_task = self.section(main_c, "static void cmd_task", "static void preview_task")
        self.assertIn("last_camera = xTaskGetTickCount()", cmd_task)
        self.assertIn("uxQueueMessagesWaiting(s_cmd_queue) > 0", cmd_task)
        set_exp = self.section(main_c, "case CMD_SET_EXP", "case CMD_SET_GAIN")
        set_gain = self.section(main_c, "case CMD_SET_GAIN", "case CMD_SOLVE")
        for block, gen in ((set_exp, "s_exp_req_gen"), (set_gain, "s_gain_req_gen")):
            self.assertLess(block.index("cmd->gen != %s" % gen), block.index("gateway_command"))
        # Immediate pending feedback when a preset is tapped.
        click = self.section(main_c, "static void exp_click_cb", "static void solve_click_cb")
        self.assertIn('state_set_message("Setting exposure...")', click)
        self.assertIn('state_set_message("Setting gain...")', click)
        self.assertLess(click.index('state_set_message("Setting exposure...")'),
                        click.index("send_ui_cmd_gen(CMD_SET_EXP"))
        self.assertLess(click.index('state_set_message("Setting gain...")'),
                        click.index("send_ui_cmd_gen(CMD_SET_GAIN"))

    def test_settings_page_items(self):
        main_c = self.read("main.c")
        modal = self.section(main_c, "static void build_settings_modal",
                             "static void build_overlay_modal")
        for text in ('"Settings"', '"Theme"', '"Brightness"', '"Screen timeout"',
                     '"Overlay"', '"Reset view"', '"About"', '"Firmware %s"'):
            self.assertIn(text, modal)
        self.assertIn("FINDER_PRODUCT_NAME", modal)
        self.assertIn("FINDER_FIRMWARE_VERSION", modal)
        self.assertIn("FINDER_FIRMWARE_ID", modal)
        # No unimplemented future features on the settings page.
        for forbidden in ("Fill", "Plate Solve", "Calibration", "OTA", "WiFi"):
            self.assertNotIn(forbidden, modal)
        reset = self.section(main_c, "static void reset_view_cb", "static void open_param")
        self.assertIn("apply_zoom(1.0f)", reset)
        self.assertIn("g_pan_x = 0.0f", reset)
        self.assertNotIn("gateway_command", reset)
        self.assertNotIn("send_ui_cmd", reset)

    def test_sleep_wake_and_gestures_do_not_issue_commands(self):
        main_c = self.read("main.c")
        sleep = self.section(main_c, "static void screen_sleep", "static void screen_wake")
        wake = self.section(main_c, "static void screen_wake", "static bool status_point_on_control")
        for block in (sleep, wake):
            self.assertNotIn("gateway_command", block)
            self.assertNotIn("send_ui_cmd", block)
            self.assertNotIn("usb_link", block)
        toggle = self.section(main_c, "static void toggle_immersive", "static bool preview_point_allowed")
        self.assertNotIn("gateway_command", toggle)
        self.assertNotIn("send_ui_cmd", toggle)

    def test_cmake_builds_tap_module(self):
        cmake = self.read("CMakeLists.txt")
        self.assertIn('"finder_tap.c"', cmake)


if __name__ == "__main__":
    unittest.main()
