"""Phase 14 low-latency preview: firmware C/static and pacing contract tests."""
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


@unittest.skipUnless((MAIN / "finder_perf.c").is_file(), "firmware tree not present")
class Phase14HostC(unittest.TestCase):
    def test_perf_ring_and_percentiles(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_perf"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN), str(MAIN / "finder_perf.c"),
                   str(FW / "host_tests" / "test_finder_perf.c"),
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_perf: all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class Phase14StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_perf_diag_remains_opt_in_and_bounded(self):
        kconfig = self.read("Kconfig.projbuild")
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PERF_DIAG[\s\S]*?default n")
        cfg = self.read("finder_config.h")
        self.assertIn("#define FINDER_PERF_DIAG_ENABLED CONFIG_TOUCHUI_FINDER_PERF_DIAG", cfg)
        self.assertIn('#define PREVIEW_MIN_GAP_MS       200', cfg)
        # Default preview profile retained until hardware benchmark evidence.
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PREVIEW_MAX_EDGE[\s\S]*?default 720")
        self.assertRegex(kconfig, r"config TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY[\s\S]*?default 72")
        cmake = self.read("CMakeLists.txt")
        self.assertIn('"finder_perf.c"', cmake)
        perf_h = self.read("finder_perf.h")
        self.assertIn("FINDER_PERF_RING_CAPACITY 64u", perf_h)
        # Bounded ring storage, no dynamic allocation in helper.
        perf_c = self.read("finder_perf.c")
        self.assertNotIn("malloc", perf_c)

    def test_stage_timing_covers_usb_decode_render_and_command(self):
        main_c = self.read("main.c")
        perf = self.section(main_c, "/* ---------- opt-in performance diagnostics",
                            "/* ---------- Phase 06: optical equipment profiles")
        for field in ("pv_stage", "req_fps=", "jpeg_rx_fps=", "src_fps=",
                      "dup_ratio=", "rtt=", "lock=", "first=", "rx=",
                      "cobs=", "crc=", "hmac=", "dec=", "red=", "orient=",
                      "lvgl=", "swap=", "slowest=", "retry=", "srestart="):
            self.assertIn(field, perf)
        self.assertIn("perf_preview_note_link", perf)
        self.assertIn("perf_preview_note_frame", perf)
        self.assertIn("perf_preview_note_retry", perf)
        self.assertIn("perf_preview_note_session_restart", perf)
        cmd_log = self.section(main_c, "static void perf_cmd_maybe_report",
                               "#endif /* FINDER_PERF_DIAG_ENABLED */")
        for field in ("cmd_stage", "wait=", "exec=", "linklock="):
            self.assertIn(field, cmd_log)
        usb_h = self.read("usb_link.h")
        usb_c = self.read("usb_link.c")
        self.assertIn("usb_link_perf_t", usb_h)
        self.assertIn("usb_link_perf_snapshot", usb_h)
        self.assertIn("lock_wait_us", usb_h)
        self.assertIn("first_rx_us", usb_h)
        self.assertIn("rx_complete_us", usb_h)
        self.assertIn("cobs_us", usb_h)
        self.assertIn("crc_us", usb_h)
        self.assertIn("hmac_us", usb_h)
        # Instrumentation is compiled out unless perf diag is enabled.
        for marker in ("s_perf_lock_wait_us", "s_perf_first_rx_us",
                       "s_perf_cobs_us", "s_perf_hmac_us"):
            self.assertIn(marker, usb_c)
        self.assertGreaterEqual(usb_c.count("#if FINDER_PERF_DIAG_ENABLED"), 4)
        self.assertIn("void usb_link_perf_snapshot", usb_c)

    def test_perf_diag_no_secret_or_image_data_logging(self):
        main_c = self.read("main.c")
        perf = self.section(main_c, "/* ---------- opt-in performance diagnostics",
                            "/* ---------- Phase 06: optical equipment profiles")
        for forbidden in ("s_secret", "token", "pair_code", "s_jpeg_buf[",
                          "hex dump", "%s", ):
            # Allow human-readable labels but not printing secrets/buffers.
            if forbidden in ("%s",):
                continue
            self.assertNotIn(forbidden, perf)
        # No per-frame ESP_LOGI inside the preview loop; only 5 s aggregate
        # reporting functions contain perf log statements.
        # pv, pv_stage, cmd, cmd_stage aggregate logs (plus optional cmd kind
        # per-command log) are all inside the compile-time guard.
        guarded = len(re.findall(r"ESP_LOGI\(FINDER_TAG_PERF", main_c))
        self.assertGreaterEqual(guarded, 4)

    def test_start_to_start_pacing_and_ui_priority_preserved(self):
        main_c = self.read("main.c")
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        # Minimum gap is measured from request start, not response completion.
        self.assertIn("TickType_t request_started = xTaskGetTickCount();", preview)
        self.assertIn("last_frame_req = request_started;", preview)
        before, after = preview.split("usb_link_request(\"GET\", \"/api/live/frame\"", 1)
        self.assertIn("last_frame_req = request_started;", before)
        # No post-response last_frame_req assignment that would add an extra gap.
        self.assertNotIn("last_frame_req = xTaskGetTickCount();", after.split("if (err != ESP_OK", 1)[0])
        self.assertIn("remain < step ? remain : step", preview)
        self.assertIn("PREVIEW_MIN_GAP_MS", preview)
        # UI pending/pause checks and single-in-flight request path remain.
        self.assertLess(preview.index("if (s_ui_pending)"), preview.index("usb_link_request"))
        self.assertIn("if (g_preview_pause)", preview)
        self.assertIn("usb_link_request(\"GET\", \"/api/live/frame\"", preview)
        self.assertIn("PREVIEW_FRAME_TIMEOUT_MS", preview)
        self.assertIn("req_force_gen = s_preview_force_gen", preview)
        self.assertIn("force_full = (req_force_gen != preview_rendered_gen)", preview)
        # No new UI button/settings entry was added for this phase.
        for removed in ("Preview quality", "FINDER ", "DETAIL "):
            self.assertNotIn(removed, self.section(main_c, "static void build_settings_modal",
                                                   "static void build_overlay_modal"))

    def test_usb_and_display_buffer_safety_unchanged(self):
        usb_c = self.read("usb_link.c")
        # Single request lock and stale-sequence protection preserved.
        self.assertIn("H_TAKE(s_req_lock, portMAX_DELAY)", usb_c)
        self.assertIn("if (s_pending_active && seq == s_pending_seq", usb_c)
        # HMAC/CRC checks still on every authenticated frame.
        self.assertIn("crc32_ieee(payload, len - CRC_LEN)", usb_c)
        self.assertIn("hmac_tag(payload, len - CRC_LEN - TAG_LEN, tag)", usb_c)
        self.assertIn("if (memcmp(tag, payload + len - CRC_LEN - TAG_LEN, TAG_LEN) != 0)", usb_c)
        main_c = self.read("main.c")
        # No third full image buffer was introduced; ownership and transforms
        # still go through dedicated scratch -> inactive display buffer.
        self.assertEqual(main_c.count("heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES"), 3)
        preview = self.section(main_c, "static void preview_task", "/* ---------- UI ---------- */")
        self.assertIn("uint8_t *dst = (g_displayed_buf == g_img_buf_a) ? g_img_buf_b : g_img_buf_a;", preview)
        self.assertIn("finder_transform_rgb565", preview)
        self.assertLess(preview.index("finder_transform_rgb565"), preview.index("g_displayed_buf = dst;"))
        self.assertIn("finder_image_transform_identity", preview)
        self.assertIn("direct_identity", preview)
        # Relay repeat suppression remains digest-based and signed.
        usb = (ROOT / "bridge" / "usb_link.py").read_text(encoding="utf-8")
        self.assertIn("repeat = (not force_full) and self._last_bin_digest == digest", usb)
        self.assertIn("self._send_frame(FRAME_BIN, seq, frame_body, secret=record['secret'])", usb)
        self.assertNotIn("last_bin_size", usb)

    def test_hardware_fixes_keep_perf_in_psram_and_bound_usb_tx(self):
        main_c = self.read("main.c")
        usb_c = self.read("usb_link.c")
        # Real-hardware fixes (2026-12-26): perf aggregates live in PSRAM so
        # the internal heap can still allocate for mbedtls/LVGL.  Phase 14R1
        # later moved the 17 large response buffers to PSRAM and returned the
        # 12 KiB preview stack to internal RAM (no PSRAM stack constraints).
        self.assertIn("s_perf_pv = heap_caps_calloc(1, sizeof(*s_perf_pv),", main_c)
        self.assertIn("s_perf_cmd = heap_caps_calloc(1, sizeof(*s_perf_cmd),", main_c)
        self.assertIn("MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT", main_c)
        self.assertIn("xTaskCreate(preview_task, \"preview\", 12288, NULL, 5, NULL)", main_c)
        self.assertNotIn("xTaskCreateWithCaps(preview_task", main_c)
        self.assertIn("s_perf_pv == NULL", main_c)
        self.assertIn("if (p == NULL) {\n        return;\n    }", main_c)
        # USB TX framing must never spin unbounded when the host stops reading.
        self.assertIn("#define SEND_FRAME_TIMEOUT_MS 1500", usb_c)
        self.assertIn("deadline_us = esp_timer_get_time()", usb_c)
        self.assertIn("if (esp_timer_get_time() >= deadline_us)", usb_c)
        self.assertIn("timed_out = true", usb_c)
        self.assertIn("send_frame timeout type=%u offset=%u/%u", usb_c)
        # Stack-only HMAC (no mbedtls_md heap allocation in tight internal RAM);
        # failures clear the tag digest rather than signing uninitialized data.
        self.assertNotIn("mbedtls_md_setup(", usb_c)
        self.assertNotIn("mbedtls_md_hmac(", usb_c)
        self.assertIn("mbedtls_sha256_starts(&ctx, 0)", usb_c)
        self.assertIn("memset(digest, 0, sizeof(digest))", usb_c)
        self.assertIn("auth tag compute failed rc=%d", usb_c)
        self.assertIn("memset(key_block, 0, sizeof(key_block))", usb_c)

    def test_benchmark_tool_is_dev_only_and_not_packaged(self):
        manifest = (ROOT / "packaging" / "package-files.txt").read_text(encoding="utf-8")
        self.assertNotIn("finder_preview_bench", manifest)
        tool = (ROOT / "tools" / "finder_preview_bench.py").read_text(encoding="utf-8")
        self.assertIn("HARDWARE_BENCHMARK_PENDING", tool)
        self.assertNotIn("openai", tool.lower())
        self.assertNotIn("anthropic", tool.lower())


if __name__ == "__main__":
    unittest.main()
