"""Phase 14R3: R05 Windows serial structure/timeouts, R08 per-request timing,
R07 bounded continuous CDC receive (host/static only; no hardware claim)."""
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


@unittest.skipUnless((MAIN / "finder_rx_policy.c").is_file(), "firmware tree not present")
class FinderRxPolicyHostC(unittest.TestCase):
    def test_original_vs_bounded_receive_model(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_rx_policy"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN), str(MAIN / "finder_rx_policy.c"),
                   str(FW / "host_tests" / "test_finder_rx_policy.c"),
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_rx_policy: all checks passed", run.stdout)
            self.assertIn("frame=8192 original_tail=62400us bounded_tail=3400us",
                          run.stdout)
            self.assertIn("frame=65536 original_tail=527200us bounded_tail=28200us",
                          run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class Phase14R3StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_r08_usb_link_saves_per_request_snapshot_under_lock(self):
        usb_h = self.read("usb_link.h")
        usb_c = self.read("usb_link.c")
        for field in ("int32_t total_us;", "uint16_t seq;", "uint8_t valid;",
                      "uint8_t ok;", "usb_link_perf_t *out_perf"):
            self.assertIn(field, usb_h)
        req = usb_c[usb_c.index("esp_err_t usb_link_request("):]
        self.assertIn("usb_link_perf_t *out_perf)", req)
        self.assertIn("memset(out_perf, 0, sizeof(*out_perf));", req)
        self.assertIn("perf.seq = seq;", req)
        self.assertIn("perf.valid = 1;", req)
        tail = req[req.index("if (H_TAKE(s_resp_sem"):
                   req.index("return result;")]
        self.assertIn("perf.first_rx_us = s_pending_perf.first_rx_us;", tail)
        self.assertIn("perf.cobs_us = s_pending_perf.cobs_us;", tail)
        self.assertIn("perf_publish_locked(&perf);", tail)
        self.assertIn("*out_perf = perf;", tail)
        self.assertLess(tail.index("*out_perf = perf;"),
                        tail.index("H_GIVE(s_req_lock);"))
        self.assertLess(tail.index("perf.first_rx_us = s_pending_perf.first_rx_us;"),
                        tail.index("s_pending_out = NULL;"))
        handle = self.section(usb_c, "static void handle_payload(",
                              "static void link_task(")
        self.assertIn("perf_note_rx_locked(seq, perf_crc_us, perf_hmac_us, timing);",
                      handle)
        self.assertGreaterEqual(
            handle.count("perf_note_rx_locked(seq, perf_crc_us, perf_hmac_us, timing);"),
            2)
        self.assertIn("if (s_pending_active && seq == s_pending_seq && s_pending_out != NULL)",
                      handle)
        link = self.section(usb_c, "static void link_task(",
                            "/* ---- public API ---- */")
        self.assertIn("handle_payload(s_rx_decoded, decoded_len, &timing);", link)
        self.assertIn("timing.frame_start_us = frame_start_us;", link)
        self.assertIn("timing.frame_complete_us = frame_complete_us;", link)
        self.assertIn("timing.cobs_us = perf_clamp_us(frame_complete_us - perf_cobs_start_us);",
                      link)
        self.assertIn("perf_publish_locked", usb_c)
        self.assertIn("void usb_link_perf_snapshot(usb_link_perf_t *out)", usb_c)

    def test_r08_main_uses_own_request_timing_not_global_snapshot(self):
        main_c = self.read("main.c")
        self.assertNotIn("usb_link_perf_snapshot", main_c)
        self.assertIn("static void handle_command(ui_cmd_t *cmd, usb_link_perf_t *out_perf)",
                      main_c)
        self.assertIn("handle_command(&cmd, &perf_link_cmd);", main_c)
        self.assertIn("perf_cmd_note_record(s_perf_cmd, &perf_link_cmd, perf_wait_us,",
                      main_c)
        self.assertIn("gateway_command_result(\"camera.set\", params, &resp,", main_c)
        self.assertIn("CAMERA_SET_TIMEOUT_MS, &link_err,", main_c)
        self.assertIn("out_perf);", main_c)
        self.assertIn("usb_link_perf_t perf_link_pv;", main_c)
        self.assertIn("&perf_link_pv);", main_c)
        self.assertIn("perf_preview_note_record(", main_c)
        self.assertIn("perf_preview_note_link(s_perf_pv, &perf_link_pv);", main_c)
        refs = main_c[main_c.index("/* ---------- opt-in performance diagnostics"):
                      main_c.index("/* ---------- Phase 06: optical equipment profiles")]
        for field in ("queue_wait_us;", "decode_us;", "red_us;", "orient_us;",
                      "lvgl_lock_us;", "submit_us;", "PERF_REQ_HISTORY",
                      "lastseq=%u", "lastdec=%lldms", "lastred=%lldms",
                      "lastorient=%lldms", "lastlvgl=%lldms", "lastsubmit=%lldms"):
            self.assertIn(field, refs)
        # Per-request records remain bounded (no unbounded buffers).
        self.assertIn("req_hist[PERF_REQ_HISTORY]", refs)
        self.assertIn("% PERF_REQ_HISTORY", refs)
        self.assertNotIn("malloc", refs)

    def test_r08_14r6d_bounded_request_history_uses_pending_snapshot(self):
        usb_c = self.read("usb_link.c")
        usb_h = self.read("usb_link.h")
        self.assertIn("#define USB_LINK_PERF_HISTORY 8", usb_h)
        self.assertIn("usb_link_perf_history_entry_t", usb_h)
        self.assertIn("usb_link_perf_history_snapshot(", usb_h)
        self.assertIn("static usb_link_perf_history_t s_perf_history[USB_LINK_PERF_HISTORY];",
                      usb_c)
        # History is written only from perf_publish_locked, which the request
        # path calls while s_pending_lock is still held (after the pending
        # snapshot is copied), never from a global/latest mirror.
        self.assertIn("perf_history_store_locked(perf);", usb_c)
        self.assertNotIn("s_perf_history_next++", usb_c)
        self.assertIn("s_perf_history_next = (s_perf_history_next + 1) % USB_LINK_PERF_HISTORY;",
                      usb_c)
        snap = self.section(usb_c, "size_t usb_link_perf_history_snapshot(",
                            "/* ---- frame primitives ---- */")
        self.assertIn("xSemaphoreTake(s_pending_lock, portMAX_DELAY);", snap)
        self.assertIn("xSemaphoreGive(s_pending_lock);", snap)
        self.assertNotIn("s_perf_seq", snap)
        self.assertNotIn("malloc", snap)
        # Default builds keep all timing fields zero and compile the function.
        self.assertIn("#if !FINDER_PERF_DIAG_ENABLED", snap)

    def test_r07_bounded_receive_keeps_chunk_and_idle_wait(self):
        usb_c = self.read("usb_link.c")
        cmake = self.read("CMakeLists.txt")
        self.assertIn('"finder_rx_policy.c"', cmake)
        self.assertIn('#include "finder_rx_policy.h"', usb_c)
        link = self.section(usb_c, "static void link_task(",
                            "/* ---- public API ---- */")
        self.assertIn("uint8_t chunk[512];", usb_c)
        self.assertIn("finder_rx_budget_continue(burst_bytes, last_bytes,",
                      link)
        self.assertIn("FINDER_RX_BURST_MAX_BYTES", link)
        self.assertIn("FINDER_RX_BURST_MAX_US", link)
        self.assertIn("H_DELAY(pdMS_TO_TICKS(burst_had_data ? FINDER_RX_BURST_YIELD_TICKS",
                      link)
        self.assertIn(": FINDER_RX_IDLE_DELAY_MS));", link)
        self.assertIn("uint8_t chunk[512];", link)
        policy_h = self.read("finder_rx_policy.h")
        self.assertIn("#define FINDER_RX_CHUNK_BYTES 512u", policy_h)
        self.assertIn("#define FINDER_RX_BURST_MAX_BYTES", policy_h)
        self.assertIn("#define FINDER_RX_BURST_MAX_US", policy_h)
        self.assertIn("#define FINDER_RX_IDLE_DELAY_MS 4u", policy_h)
        self.assertIn("#define FINDER_RX_BURST_YIELD_TICKS 1u", policy_h)


if __name__ == "__main__":
    unittest.main()
