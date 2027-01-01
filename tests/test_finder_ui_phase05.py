"""Phase 05 performance diagnostics/optimization static checks."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
MAIN = FW / "main"


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderPhase05StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_build_options_and_default_profile(self):
        kconfig = self.read("Kconfig.projbuild")
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PERF_DIAG[\s\S]*?default n")
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PREVIEW_MAX_EDGE[\s\S]*?range 640 960[\s\S]*?default 720")
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY[\s\S]*?default 72")
        # 960 remains an available high-detail option.
        self.assertIn("960", kconfig)
        cfg = self.read("finder_config.h")
        self.assertIn("#define FINDER_PERF_DIAG_ENABLED CONFIG_TOUCHUI_FINDER_PERF_DIAG", cfg)
        self.assertIn("#define PREVIEW_MAX_EDGE         CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE", cfg)
        self.assertIn("#define PREVIEW_JPEG_QUALITY     CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY", cfg)
        self.assertIn("#define PREVIEW_FRAME_RETRY_MAX_MS 2400", cfg)
        self.assertIn("#define PREVIEW_SESSION_RETRY_MAX_MS 5000", cfg)
        app_log = self.read("app_log.h")
        self.assertIn('FINDER_TAG_PERF    "finder.perf"', app_log)

    def test_perf_diag_is_opt_in_and_covers_required_metrics(self):
        main_c = self.read("main.c")
        perf = self.section(main_c, "/* ---------- opt-in performance diagnostics", "/* ---------- worker: commands")
        self.assertIn("#if FINDER_PERF_DIAG_ENABLED", perf)
        self.assertIn("esp_timer_get_time", perf)
        log = self.section(main_c, "static void perf_preview_maybe_report", "static void perf_cmd_reset")
        for field in ("req=", "new=", "reused=", "repeat=", "jpeg_avg=", "bin_kbs=",
                      "rtt_avg=", "dec_avg=", "red_avg=", "lock_avg=", "swap_avg=",
                      "stack=", "heap_int=", "heap_psram="):
            self.assertIn(field, log)
        cmd_log = self.section(main_c, "static void perf_cmd_maybe_report", "#endif /* FINDER_PERF_DIAG_ENABLED */")
        for field in ("cmds=", "wait_avg=", "wait_max=", "exec_avg=", "exec_max=",
                      "cam=", "ovl=", "valid=", "solve=", "heap_int="):
            self.assertIn(field, cmd_log)
        # Per-frame/per-command logging only runs in the guarded task blocks.
        for marker in ("perf_preview_note_request(s_perf_pv", "perf_cmd_note_command(s_perf_cmd"):
            idx = main_c.index(marker)
            prefix = main_c[:idx]
            self.assertIn("#if FINDER_PERF_DIAG_ENABLED", prefix[-800:])
        # No high-rate perf logs outside the compile-time guard.
        guarded_calls = [m.start() for m in re.finditer(r"ESP_LOGI\(FINDER_TAG_PERF", main_c)]
        self.assertGreaterEqual(len(guarded_calls), 3)
        for pos in guarded_calls:
            before = main_c[:pos]
            self.assertGreater(before.rfind("#if FINDER_PERF_DIAG_ENABLED"),
                               before.rfind("#endif /* FINDER_PERF_DIAG_ENABLED */"))

    def test_duplicate_frame_meta_only_path_skips_decode_and_lvgl(self):
        main_c = self.read("main.c")
        meta = self.section(main_c, "static void parse_preview_meta", "static void preview_note_frame")
        self.assertIn("X-Frame-Repeat", meta)
        self.assertIn("out->repeat = true", meta)
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        block = self.section(preview, "if (s_jpeg_len == 0) {", "int w = 0, h = 0;")
        self.assertIn("if (meta.repeat)", block)
        self.assertIn("preview_note_frame(&meta", block)
        self.assertIn("continue;", block)
        self.assertNotIn("decode_jpeg", block)
        self.assertNotIn("bsp_display_lock", block)
        self.assertNotIn("lv_image_set_src", block)
        # Freshness/meta parse happens before the zero-length check.
        self.assertLess(preview.index("parse_preview_meta(resp.body, &meta)"),
                        preview.index("if (s_jpeg_len == 0) {"))

    def test_preview_retry_backoff_and_overlay_gating(self):
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        self.assertIn("frame_err_streak", preview)
        self.assertIn("session_err_streak", preview)
        self.assertIn("PREVIEW_FRAME_RETRY_MAX_MS", preview)
        self.assertIn("PREVIEW_SESSION_RETRY_MAX_MS", preview)
        self.assertIn("frame_err_streak = 0;", preview)
        self.assertIn("session_err_streak = 0;", preview)
        tasks = self.section(main_c, "static void cmd_task", "/* ---------- worker: preview ---------- */")
        self.assertIn("bool can_overlay = overlay && g_screen_on && !g_preview_pause && !g_calibrating;", tasks)
        self.assertIn("can_overlay && last_overlay == 0", tasks)
        self.assertIn("can_overlay && (now - last_overlay)", tasks)

    def test_preview_start_requests_continuous_auto_stretch(self):
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        # The finder preview explicitly asks SharpCap to keep continuous auto
        # stretch active so the field screen shows faint objects; default
        # browser preview calls are unchanged.
        self.assertIn(r'\"auto_stretch\":true', preview)
        self.assertIn('gateway_command("live_preview.start"', preview)

    def test_preview_session_config_mismatch_is_replaced(self):
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        block = preview
        self.assertIn('cJSON_GetObjectItem(result, "max_edge")', block)
        self.assertIn('cJSON_GetObjectItem(result, "jpeg_quality")', block)
        self.assertIn("got_edge->valueint != PREVIEW_MAX_EDGE", block)
        self.assertIn("got_q->valueint != PREVIEW_JPEG_QUALITY", block)
        mismatch = self.section(preview, "if (mismatch)", "} else {")
        self.assertIn("live_preview.stop", mismatch)
        self.assertIn("PREVIEW_RENEW_DELAY_MS", mismatch)

    def test_local_render_invalidation_forces_full_frame(self):
        # A metadata-only repeat frame must not leave a stale local render
        # after a theme switch, wake, or new session: the firmware requests a
        # full frame and the relay honors X-Preview-Force-Full.
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        self.assertIn("req_force_gen = s_preview_force_gen", preview)
        self.assertIn("force_full = (req_force_gen != preview_rendered_gen)", preview)
        self.assertIn("force_full, &resp, PREVIEW_FRAME_TIMEOUT_MS,", preview)
        self.assertIn("&perf_link_pv", preview)
        self.assertIn("preview_rendered_gen = req_force_gen;", preview)
        self.assertIn("s_preview_force_gen++;", preview)
        theme = self.section(main_c, "static void apply_theme", "static void screen_sleep")
        self.assertIn("s_preview_force_gen++;", theme)
        wake = self.section(main_c, "static void screen_wake", "static bool status_point_on_control")
        self.assertIn("s_preview_force_gen++;", wake)
        usb_h = self.read("usb_link.h")
        self.assertIn("bool force_full", usb_h)
        usb_c = self.read("usb_link.c")
        self.assertIn("X-Preview-Force-Full", usb_c)
        # Repeat meta handling still skips decode/swap only when it is not a
        # forced refresh and never marks the render generation as updated.
        self.assertLess(preview.index("if (s_jpeg_len == 0) {"),
                        preview.index("preview_rendered_gen = req_force_gen;"))
        usb = (ROOT / "bridge" / "usb_link.py").read_text(encoding="utf-8")
        self.assertIn("'x-preview-force-full'", usb)
        self.assertIn("force_full = False", usb)
        self.assertIn("repeat = (not force_full) and self._last_bin_digest == digest", usb)

    def test_no_security_or_buffer_ownership_weakened(self):
        # The relay duplicate optimization still signs every BIN frame with the
        # paired device secret and only omits the already-received image body.
        usb = (ROOT / "bridge" / "usb_link.py").read_text(encoding="utf-8")
        self.assertIn("repeat = (not force_full) and self._last_bin_digest == digest", usb)
        self.assertIn("self._send_frame(FRAME_BIN, seq, frame_body, secret=record['secret'])", usb)
        self.assertIn("self._last_bin_digest = None", usb)
        # Firmware still uses double-buffer ownership and only swaps the
        # displayed buffer after decode (and the Phase 07 local orientation
        # pass) completes; decoding now lands in a dedicated scratch buffer so
        # rotations cannot overwrite the buffer LVGL is reading.
        main_c = self.read("main.c")
        self.assertIn("uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;", main_c)
        self.assertIn("g_displayed_buf = dst;", main_c)
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        self.assertIn("uint8_t *dst = (g_displayed_buf == g_img_buf_a) ? g_img_buf_b : g_img_buf_a;", preview)
        self.assertIn("finder_transform_rgb565", preview)
        self.assertLess(preview.index("finder_transform_rgb565"), preview.index("g_displayed_buf = dst;"))
        # Probe never writes camera controls: only preview/camera read commands.
        probe = (ROOT / "tools" / "finder_perf_probe.py").read_text(encoding="utf-8")
        for command in ("'camera.set'", "'live_preview.start'", "'live_preview.frame'", "'live_preview.stop'"):
            if command in ("'camera.set'",):
                self.assertNotIn(command, probe)
        self.assertNotIn("print(self.token", probe)
        self.assertNotIn("print(token", probe)


if __name__ == "__main__":
    unittest.main()
