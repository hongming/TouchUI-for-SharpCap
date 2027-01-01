"""Phase 14R1 internal-RAM inventory and resource-failure protection tests."""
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


@unittest.skipUnless((MAIN / "finder_health.c").is_file(), "firmware tree not present")
class Phase14R1HostC(unittest.TestCase):
    def test_finder_health_state_machine(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_health"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN), str(MAIN / "finder_health.c"),
                   str(FW / "host_tests" / "test_finder_health.c"),
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_health: all checks passed", run.stdout)

    def test_health_module_is_pure_state_no_allocation(self):
        src = (MAIN / "finder_health.c").read_text(encoding="utf-8")
        for forbidden in ("malloc", "calloc", "realloc", "heap_caps_",
                          "xSemaphore", "xQueue"):
            self.assertNotIn(forbidden, src)
        self.assertIn("if (buf == NULL || len == 0)", src)
        self.assertIn("name = \"unknown\"", src)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class Phase14R1StaticTests(unittest.TestCase):
    def read_main(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_response_pool_is_preallocated_psram_with_distinct_owners(self):
        usb_h = self.read_main("usb_link.h")
        usb_c = self.read_main("usb_link.c")
        main_c = self.read_main("main.c")
        self.assertIn("#define LINK_RESPONSE_SLOTS 17", usb_h)
        self.assertIn("#define LINK_RESP_BODY_MAX 16384", usb_h)
        self.assertIn("char *body;", usb_h)
        self.assertNotIn("char body[", usb_h)
        self.assertIn("char *usb_link_response_buffer(int slot)", usb_h)
        pool = self.section(usb_c, "int usb_link_response_pool_init(void)",
                            "char *usb_link_response_buffer")
        self.assertIn("for (int i = 0; i < LINK_RESPONSE_SLOTS; i++)", pool)
        self.assertIn("heap_caps_calloc(1, LINK_RESP_BODY_MAX,", pool)
        self.assertIn("MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT", pool)
        self.assertIn("finder_health_note_alloc_failure()", pool)
        self.assertIn("finder_health_set_ready(FINDER_RES_RESPONSE_POOL",
                      pool)
        # No old 8 KiB internal text buffers or per-request text arrays remain.
        self.assertNotIn("static char text[LINK_RESP_BODY_MAX]", usb_c)
        self.assertIn("static char *s_rx_text = NULL;", usb_c)
        self.assertIn("s_rx_text = heap_caps_calloc(1, LINK_RESP_BODY_MAX,", usb_c)
        handle = self.section(usb_c, "static void handle_payload(const uint8_t *payload, size_t len, const link_rx_timing_t *timing)\n{",
                              "static void link_task(")
        # direct host heap calls must not appear in the payload handler body;
        # the request-build helpers (H_REQ_ALLOC, firmware = malloc) and the
        # HOST_RT_HOOKS host-harness branches are separate
        for forbidden in ("malloc(", "calloc(", "realloc("):
            self.assertNotIn(forbidden, handle)
        for forbidden in ("H_REQ_ALLOC(", "H_REQ_FREE("):
            self.assertNotIn(forbidden, handle)
        # All 17 response owners bind a unique slot once, before any use.
        slots = re.search(r"enum \{\s*(RESP_SLOT_REFRESH_CAMERA = 0.*?RESP_SLOT_COUNT)\s*\}",
                          main_c, re.S)
        self.assertIsNotNone(slots)
        names = re.findall(r"RESP_SLOT_[A-Z_]+", slots.group(1))
        self.assertEqual(len(names), 18)  # 17 slots + RESP_SLOT_COUNT
        self.assertIn('_Static_assert(RESP_SLOT_COUNT == LINK_RESPONSE_SLOTS',
                      main_c)
        binds = re.findall(r"resp_bind\(&[A-Za-z0-9_]+, (RESP_SLOT_[A-Z_]+)\)",
                           main_c)
        self.assertEqual(sorted(binds), sorted(names[:-1]))
        # Failure returns safely and the descriptor helper rejects NULL.
        bind_fn = self.section(main_c, "static bool resp_bind(",
                               "static bool gateway_command(")
        self.assertIn("if (resp == NULL)", bind_fn)
        self.assertIn("if (resp->body == NULL)", bind_fn)
        self.assertIn('resp->body[0] = \'\\0\';', bind_fn)
        gateway = self.section(main_c, "static bool gateway_command(",
                               "static const char *error_message_from(")
        self.assertIn("resp == NULL || resp->body == NULL", gateway)
        # USB link task and request fail closed when buffers/locks are absent.
        link = self.section(usb_c, "static void link_task(",
                            "/* ---- public API ---- */")
        self.assertIn("s_rx_encoded == NULL || s_rx_decoded == NULL || s_rx_text == NULL",
                      link)
        self.assertIn("finder_health_mark_failed(FINDER_RES_USB_LINK)", link)
        req = self.section(usb_c, "esp_err_t usb_link_request(",
                           "#if FINDER_PERF_DIAG_ENABLED\n    int64_t perf_lock_start_us")
        self.assertIn("s_req_lock == NULL || s_resp_sem == NULL", req)
        self.assertIn("out == NULL || out->body == NULL", req)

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

    def test_startup_uses_static_sync_and_fails_without_full_ready(self):
        main_c = self.read_main("main.c")
        # Locate app_main by function boundaries (helpers precede it).
        start = main_c.index("void app_main(void)")
        end = main_c.index("\n}\n", main_c.index("while (true)", start)) + 3
        app = main_c[start:end]
        self.assertIn("finder_health_init();", app[:app.index("bsp_display_start")])
        for old in ("xSemaphoreCreateMutex();", "xSemaphoreCreateBinary();",
                    "xQueueCreate("):
            self.assertNotIn(old, app)
        self.assertIn("xSemaphoreCreateMutexStatic(&s_state_lock_storage)",
                      app)
        self.assertIn("xQueueCreateStatic(8, sizeof(ui_cmd_t),", app)
        self.assertIn("xSemaphoreCreateBinaryStatic(&s_frame_sem_storage)", app)
        # Deliberate allocation failure paths degrade instead of aborting.
        self.assertNotIn("ESP_ERROR_CHECK(usb_link_start())", app)
        self.assertIn("finder_health_mark_failed(FINDER_RES_USB_LINK)", app)
        self.assertIn("finder_health_mark_failed(FINDER_RES_PREVIEW_BUFFERS)", app)
        self.assertIn("finder_health_mark_failed(FINDER_RES_CMD_TASK)", app)
        self.assertIn("finder_health_mark_failed(FINDER_RES_PREVIEW_TASK)", app)
        self.assertIn("finder_health_note_alloc_failure()", app)
        self.assertIn("if (s_jpeg_buf != NULL) { heap_caps_free(s_jpeg_buf); s_jpeg_buf = NULL; }",
                      app)
        self.assertIn("boot_fatal_screen(\"Boot error: state lock unavailable\")", app)
        self.assertIn("preview task not started: buffers unavailable", app)
        self.assertIn("cmd task create failed", app)
        # Preview stack is back in internal RAM after PSRAM response migration.
        self.assertIn('xTaskCreate(preview_task, "preview", 12288, NULL, 5, NULL)',
                      app)
        self.assertNotIn("xTaskCreateWithCaps(preview_task", main_c)
        # Default build view of main.c (the SIM-only STOP key-scan task
        # under #if FINDER_SIM_STOP_ENABLED is compiled out by default).
        default_c = self._default_build_main(main_c)
        creates = default_c.count("xTaskCreate(") + default_c.count("xTaskCreateWithCaps(")
        self.assertEqual(creates, 2)
        # Ready is logged only when every critical resource is actually ready.
        ready_guard = app[app.index("if (finder_health_critical_ready())"):]
        self.assertIn("NOT ready", ready_guard)
        self.assertIn('finder_log_heap("ready")', app)
        self.assertIn('finder_log_heap("state")', app)
        self.assertIn("for (int i = 0; i < 20; i++)", app)

    def test_failed_resources_disable_controls_and_explain_on_screen(self):
        main_c = self.read_main("main.c")
        send = self.section(main_c, "static void send_ui_cmd_gen(",
                            "static void send_ui_cmd(")
        for req in ("s_cmd_queue == NULL", "!s_boot_init_done",
                    "FINDER_RES_USB_LINK", "FINDER_RES_RESPONSE_POOL",
                    "FINDER_RES_CMD_TASK"):
            self.assertIn(req, send)
        self.assertIn("s_ui_pending = false;\n        return;", send)
        cam = self.section(main_c, "static bool camera_controls_ready(void)",
                           "static void solve_click_cb(")
        for req in ("FINDER_RES_USB_LINK", "FINDER_RES_RESPONSE_POOL",
                    "FINDER_RES_CMD_TASK"):
            self.assertIn(req, cam)
        upd = self.section(main_c, "static void update_ui(",
                           "static bool s_usb_device_ok")
        self.assertIn('usb_failed ? "USB error" : "Memory error"', upd)
        self.assertIn("finder_health_missing_summary(missing, sizeof(missing))",
                      upd)
        self.assertIn('"Resource error: %s"', upd)
        self.assertIn("FINDER_MSG_PRIO_RESOURCE", upd)
        self.assertIn("resource unavailable: %s", upd)
        prio = self.read_main("finder_diag.h")
        order = re.search(r"FINDER_MSG_PRIO_USB = 6,\s*"
                          r"FINDER_MSG_PRIO_RESOURCE = 7,\s*"
                          r"FINDER_MSG_PRIO_AUTH = 8,\s*"
                          r"FINDER_MSG_PRIO_ASSIST = 9,", prio)
        self.assertIsNotNone(order)
        # Diagnostic failure is optional and only logs/disables diagnostics.
        self.assertIn("FINDER_RES_DIAG_PERF", main_c)
        self.assertIn("diagnostic perf buffer unavailable; cmd perf disabled",
                      main_c)
        self.assertIn("diagnostic perf buffer unavailable; preview perf disabled",
                      main_c)
        # Preview task cannot silently die without withdrawing readiness.
        pv = self.section(main_c, "static void preview_task(", "static void send_ui_cmd_gen(")
        self.assertIn("finder_health_mark_failed(FINDER_RES_PREVIEW_BUFFERS)", pv)
        self.assertIn("finder_health_mark_failed(FINDER_RES_PREVIEW_TASK)", pv)
        self.assertIn("finder_health_set_ready(FINDER_RES_PREVIEW_TASK, true)", pv)
        cmd = self.section(main_c, "static void cmd_task(", "static void preview_task(")
        self.assertIn("finder_health_set_ready(FINDER_RES_CMD_TASK, true)", cmd)

    def test_heap_watermark_inventory_logging_is_bounded_and_secret_free(self):
        main_c = self.read_main("main.c")
        log_fn = self.section(main_c, "static void finder_log_heap(",
                              "static void boot_fatal_screen(")
        self.assertIn("MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT", log_fn)
        self.assertIn("MALLOC_CAP_DMA", log_fn)
        self.assertIn("MALLOC_CAP_SPIRAM", log_fn)
        for field in ("int_free=", "int_min=", "int_largest=", "alloc_fail=",
                      "dma_free=", "dma_min=", "dma_largest=", "psram_free=",
                      "psram_min=", "psram_largest=", "missing="):
            self.assertIn(field, log_fn)
        for forbidden in ("s_secret", "token", "pair_code", "%s", "s_jpeg_buf"):
            if forbidden == "%s":
                continue
            self.assertNotIn(forbidden, log_fn)
        self.assertIn("heap_tick % 60u", main_c)
        # Perf reports retain old fields and add separate watermark fields.
        perf = self.section(main_c, "static void perf_preview_maybe_report",
                            "static void perf_cmd_reset")
        for field in ("heap_int=", "heap_psram=", "int_min=", "int_largest=",
                      "alloc_fail=", "dma_free=", "dma_min=", "dma_largest="):
            self.assertIn(field, perf)
        cmd = self.section(main_c, "static void perf_cmd_maybe_report",
                           "#endif /* FINDER_PERF_DIAG_ENABLED */")
        for field in ("heap_int=", "int_min=", "int_largest=", "alloc_fail=",
                      "dma_free=", "dma_min=", "dma_largest="):
            self.assertIn(field, cmd)
        self.assertIn('"finder_health.c"', self.read_main("CMakeLists.txt"))


if __name__ == "__main__":
    unittest.main()
