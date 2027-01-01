"""Phase 02 night mode static + host unit checks.

Covers the red-monochrome preview conversion (host C tests), theme palettes,
startup backlight ordering, sleep/wake guard wiring and NVS persistence of
theme/brightness. Skipped when the firmware tree is not present.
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


@unittest.skipUnless((MAIN / "finder_red_preview.c").is_file(), "firmware tree not present")
class RedPreviewTests(unittest.TestCase):
    def test_host_unit_tests(self):
        cc = None
        for name in ("cc", "clang", "gcc"):
            cc = shutil.which(name)
            if cc:
                break
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_finder_red_preview"
            cmd = [
                cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                str(FW / "host_tests" / "test_finder_red_preview.c"),
                str(MAIN / "finder_red_preview.c"),
                "-o", str(exe),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "finder_prefs_core.h").is_file(), "firmware tree not present")
class NightModeStaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def test_four_themes_and_defaults(self):
        core = self.read("finder_prefs_core.h")
        for name in ("DAY", "DUSK", "NIGHT", "DEEP_NIGHT"):
            self.assertIn("#define FINDER_PREFS_THEME_%s" % name, core)
        self.assertIn("#define FINDER_PREFS_SCHEMA_VERSION 9u", core)
        self.assertIn("#define FINDER_PREFS_BRIGHTNESS_DAY        60u", core)
        self.assertIn("#define FINDER_PREFS_BRIGHTNESS_DUSK       60u", core)
        self.assertIn("#define FINDER_PREFS_BRIGHTNESS_NIGHT      60u", core)
        self.assertIn("#define FINDER_PREFS_BRIGHTNESS_DEEP_NIGHT 60u", core)
        self.assertIn("#define FINDER_PREFS_BRIGHTNESS_MIN     10u", core)

    def test_night_palettes_are_pure_red_on_black(self):
        main_c = self.read("main.c")
        for theme in ("FINDER_PREFS_THEME_NIGHT", "FINDER_PREFS_THEME_DEEP_NIGHT"):
            start = main_c.index("[%s] = {" % theme)
            end = main_c.index("},", start)
            block = main_c[start:end]
            colors = [int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{6})", block)]
            self.assertGreaterEqual(len(colors), 10, theme)
            for c in colors:
                self.assertEqual(c & 0x00FFFF, 0, "%s color 0x%06x is not pure red" % (theme, c))

    def test_red_and_orientation_combined_single_pass_keeps_double_buffers(self):
        main_c = self.read("main.c")
        preview = main_c[main_c.index("static void preview_task"): main_c.index("static void update_ui")]
        # Phase 14R5: night red conversion and orientation are one traversal
        # from the scratch/decode buffer into the inactive display buffer,
        # before the locked swap to LVGL.
        self.assertIn("finder_transform_rgb565", preview)
        self.assertIn("finder_image_transform_identity", preview)
        self.assertLess(preview.index("finder_transform_rgb565"),
                        preview.index("lv_image_set_src"))
        # Two displayed double buffers plus one decode/transform scratch buffer;
        # no other full-frame heap buffers.  Day identity decodes directly into
        # the inactive display buffer (never the one LVGL is reading).
        self.assertEqual(main_c.count("heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES"), 3)
        self.assertIn("g_decode_buf = heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES", main_c)
        self.assertIn("uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;", main_c)
        self.assertIn("g_displayed_buf = dst;", main_c)
        self.assertIn("g_displayed_buf", main_c)
        self.assertNotIn("g_use_a", main_c)
        # Host/static equivalence of old red+orient vs combined transform.
        transform = self.read("finder_image_transform.c")
        self.assertIn("red_gain_percent", transform)
        self.assertIn("finder_red_luminance_rgb565", transform)
        red = self.read("finder_red_preview.c")
        self.assertIn("<< 11", red)
        self.assertIn("G=0, B=0", red)

    def test_startup_backlight_is_dark_until_ready(self):
        main_c = self.read("main.c")
        self.assertNotIn("bsp_display_backlight_on", main_c)
        start = main_c.index("void app_main(void)")
        app = main_c[start:]
        self.assertIn("bsp_display_start()", app)
        self.assertLess(app.index("bsp_display_start()"), app.index("bsp_display_brightness_set(0)"))
        self.assertLess(app.index("bsp_display_brightness_set(0)"), app.index("finder_prefs_init()"))
        self.assertLess(app.index("finder_prefs_init()"), app.index("build_ui()"))
        self.assertIn("g_boot_backlight_pending", main_c)
        self.assertIn("g_first_frame_ready", main_c)
        # BSP backlight log is demoted (slider drags must not spam the UART).
        bsp = (FW / "components" / "esp32_p4_wifi6_touch_lcd_4b" /
               "esp32_p4_wifi6_touch_lcd_4b.c").read_text(encoding="utf-8")
        self.assertIn('ESP_LOGD(TAG, "Setting LCD backlight', bsp)

    def test_sleep_wake_guard_and_auto_off(self):
        main_c = self.read("main.c")
        cfg = self.read("finder_config.h")
        self.assertIn('#define FINDER_AUTOOFF_TIMEOUTS_S  {0, 15, 30, 60}', cfg)
        self.assertIn('#define FINDER_LONG_PRESS_MS       1000', cfg)
        self.assertIn("g_wake_swallow", main_c)
        self.assertIn("g_sleep_need_release", main_c)
        self.assertIn("lv_layer_top()", main_c)
        self.assertIn("screen_sleep()", main_c)
        self.assertIn("screen_wake()", main_c)
        # Sleep must only blank backlight / pause preview; no camera or host writes.
        sleep = main_c[main_c.index("static void screen_sleep"): main_c.index("static void screen_wake")]
        self.assertNotIn("gateway_command", sleep)
        self.assertNotIn("usb_link_request", sleep)
        self.assertIn("bsp_display_brightness_set(0)", sleep)
        # Preview pauses while the screen is off and refreshes on wake.
        preview = main_c[main_c.index("static void preview_task"): main_c.index("static void update_ui")]
        self.assertIn("if (!g_screen_on)", preview)
        self.assertIn("g_wake_refresh", preview)

    def test_theme_controls_and_persistence_wiring(self):
        main_c = self.read("main.c")
        for text in ('"Day"', '"Dusk"', '"Night"', '"Deep Night"', '"OFF"', '"15s"', '"30s"', '"60s"'):
            self.assertIn(text, main_c)
        self.assertIn("finder_prefs_update", main_c)
        self.assertIn("apply_theme", main_c)
        self.assertIn("apply_brightness", main_c)
        self.assertIn("lv_slider_create", main_c)
        # Theme change goes through the central palette/static restyle.
        self.assertIn("apply_theme_static()", main_c)
        # No white/green/blue literal remains in the old COL_* constants.
        self.assertNotIn("COL_BTN_ACTIVE", main_c)


if __name__ == "__main__":
    unittest.main()
