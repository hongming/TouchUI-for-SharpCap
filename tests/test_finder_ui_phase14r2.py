"""Phase 14R2 USB transmit/auth failure propagation and R11 UI guards."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import bridge.usb_link as usb_link

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
MAIN = FW / "main"


def _compiler():
    for name in ("cc", "clang", "gcc"):
        found = shutil.which(name)
        if found:
            return found
    return None


@unittest.skipUnless((MAIN / "finder_link_tx.c").is_file(), "firmware tree not present")
class Phase14R2HostC(unittest.TestCase):
    def test_finder_link_tx_classification(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_link_tx"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN), str(MAIN / "finder_link_tx.c"),
                   str(FW / "host_tests" / "test_finder_link_tx.c"),
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_link_tx: all checks passed", run.stdout)

    def test_link_tx_module_is_pure_classification(self):
        src = (MAIN / "finder_link_tx.c").read_text(encoding="utf-8")
        for forbidden in ("malloc", "free", "heap_caps_", "xSemaphore",
                          "tinyusb", "mbedtls", "s_secret"):
            self.assertNotIn(forbidden, src)
        self.assertIn("FINDER_TX_ERR_ENCODE", src)
        self.assertIn("FINDER_TX_ERR_TIMEOUT", src)
        self.assertIn("FINDER_TX_ERR_PARTIAL", src)
        self.assertIn("FINDER_TX_ERR_FLUSH", src)


@unittest.skipUnless((MAIN / "usb_link.c").is_file(), "firmware tree not present")
class Phase14R2StaticTests(unittest.TestCase):
    def read_main(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_14r6d_nvs_pair_secret_and_revoke_fail_closed(self):
        usb_c = self.read_main("usb_link.c")
        store = self.section(usb_c, "static bool store_secret(",
                             "/* ---- state ---- */")
        self.assertIn("static bool store_secret(", store)
        self.assertIn("esp_err_t err = nvs_set_blob(handle, NVS_KEY_SECRET, secret, 32);", store)
        self.assertIn("err = nvs_commit(handle);", store)
        self.assertIn("if (err != ESP_OK)", store)
        # Memory secret is only set after commit succeeds; on failure it is
        # cleared and the function reports false (never paired on disk loss).
        ok_branch = store[store.index("if (err != ESP_OK)"):]
        self.assertIn("memset(s_secret, 0, sizeof(s_secret));", ok_branch)
        self.assertIn("s_has_secret = false;", ok_branch)
        self.assertIn("memcpy(s_secret, secret, 32);", store)
        self.assertIn("s_has_secret = true;", store)
        event = self.section(usb_c, "static void handle_event(", "/* ---- Phase 15B")
        self.assertIn("if (store_secret(secret_bytes))", event)
        self.assertIn("set_state(LINK_STATE_PAIRED);", event)
        # Failure branch must not claim paired and re-announces HELLO.
        fail = event[event.index("if (store_secret(secret_bytes))"):]
        self.assertIn("set_state(LINK_STATE_UNPAIRED);", fail)
        self.assertIn("send_hello();", fail)
        self.assertIn("memset(secret_bytes, 0, sizeof(secret_bytes));", fail)
        self.assertIn("bool clear_secret(", store)
        self.assertIn("bool persisted = clear_secret();", event)
        self.assertIn("revoked by TouchUI persisted=%d", event)
        # Never log secret material in the persistence/event code.
        for forbidden in ("s_secret[", "secret_bytes[0]"):
            self.assertNotIn(forbidden, event)

    def test_hmac_errors_abort_send_and_drop_receive_without_logging_secret(self):
        usb_c = self.read_main("usb_link.c")
        hmac = self.section(usb_c, "static int hmac_tag(",
                            "static void put_u16(")
        self.assertIn("static int hmac_tag(", hmac)
        self.assertIn("return rc;", hmac)
        self.assertIn("memset(key_block, 0, sizeof(key_block));", hmac)
        self.assertIn("memset(pads, 0, sizeof(pads));", hmac)
        self.assertIn("memset(inner, 0, sizeof(inner));", hmac)
        self.assertIn("memset(digest, 0, sizeof(digest));", hmac)
        self.assertIn("auth tag compute failed rc=%d", hmac)
        for line in re.findall(r"ESP_LOG[WE]\s*\([^;]*;", hmac, re.S):
            self.assertNotIn("s_secret", line)
            self.assertNotIn("key_block", line)
            self.assertNotIn("pads", line)

        send = self.section(usb_c, "static finder_tx_result_t send_frame(",
                            "/* ---- NVS identity ---- */")
        self.assertIn("int tag_rc = hmac_tag(raw, signed_len, raw + signed_len);",
                      send)
        check = send.index("if (tag_rc != 0)")
        self.assertLess(check, send.index("put_u32(raw + signed_len"))
        self.assertLess(send.index("put_u32(raw + signed_len"),
                        send.index("cobs_encode("))
        auth_branch = send[check:send.index("signed_len += TAG_LEN;")]
        self.assertIn("return FINDER_TX_ERR_AUTH;", auth_branch)
        self.assertIn("memset(raw, 0, raw_len);", auth_branch)
        self.assertIn("send_frame auth failed type=%u rc=%d", send)

        handle = self.section(usb_c, "static void handle_payload(",
                              "static void link_task(")
        self.assertIn("int tag_rc = hmac_tag(payload, len - CRC_LEN - TAG_LEN, tag);",
                      handle)
        drop = handle.index("if (tag_rc != 0)")
        self.assertIn("auth tag unavailable; frame dropped", handle[drop:])
        self.assertLess(drop, handle.index("memcmp(tag,"))
        drop_branch = handle[drop:handle.index("if (memcmp(tag,")]
        self.assertIn("return;", drop_branch)
        for line in re.findall(r"ESP_LOG[WE]\s*\([^;]*;", handle, re.S):
            self.assertNotIn("s_secret", line)
            self.assertNotIn("tag,", line)

    def test_send_frame_classifies_failures_checks_deadline_and_resyncs(self):
        usb_c = self.read_main("usb_link.c")
        header = self.read_main("finder_link_tx.h")
        cmake = self.read_main("CMakeLists.txt")
        self.assertIn("finder_link_tx.c", cmake)
        for name in ("FINDER_TX_OK", "FINDER_TX_ERR_NO_MEM",
                     "FINDER_TX_ERR_ENCODE", "FINDER_TX_ERR_AUTH",
                     "FINDER_TX_ERR_PARTIAL", "FINDER_TX_ERR_TIMEOUT",
                     "FINDER_TX_ERR_FLUSH"):
            self.assertIn(name, header)

        resync = self.section(usb_c, "static bool queue_resync_delimiter(",
                              "static finder_tx_result_t send_frame(")
        self.assertIn("esp_timer_get_time() >= deadline_us", resync)
        self.assertIn("tinyusb_cdcacm_write_queue", resync)

        send = self.section(usb_c, "static finder_tx_result_t send_frame(",
                            "/* ---- NVS identity ---- */")
        self.assertIn("return FINDER_TX_ERR_NO_MEM;", send)
        self.assertIn("return FINDER_TX_ERR_ENCODE;", send)
        self.assertIn("return FINDER_TX_ERR_AUTH;", send)
        self.assertIn("while (offset < encoded_len) {", send)
        loop = send[send.index("while (offset < encoded_len)"):
                    send.index("finder_tx_result_t result;")]
        # Deadline is checked at the top of every loop iteration and while
        # waiting on a non-draining write, not only after the loop.
        self.assertGreaterEqual(
            loop.count("esp_timer_get_time() >= deadline_us"), 2)
        self.assertIn("finder_tx_classify(offset, encoded_len, false, false)",
                      send)
        self.assertIn("finder_tx_classify(offset, encoded_len, true, false)",
                      send)
        self.assertIn("finder_tx_classify(offset, encoded_len, false, flush_err == ESP_OK)",
                      send)
        self.assertIn("finder_tx_should_resync(offset, encoded_len, timed_out, false)",
                      send)
        self.assertIn("finder_tx_should_resync(offset, encoded_len, false, true)",
                      send)
        self.assertIn("send_frame timeout type=%u offset=%u/%u", send)
        self.assertIn("send_frame flush failed type=%u err=%d offset=%u/%u", send)
        self.assertLess(send.index("if (s_tx_resync_needed)"),
                        send.index("while (offset < encoded_len)"))
        self.assertIn("s_tx_resync_needed = false;", send)

    def test_request_cleanup_and_receive_write_permission(self):
        usb_c = self.read_main("usb_link.c")
        start = self.section(usb_c, "esp_err_t usb_link_start(void)",
                             "esp_err_t usb_link_request(")
        self.assertIn("s_pending_lock = xSemaphoreCreateMutexStatic(&s_pending_lock_storage);",
                      start)
        self.assertIn("s_pending_lock == NULL", start)
        req = usb_c[usb_c.index("esp_err_t usb_link_request("):]
        guard = req[:req.index("if (out == NULL")]
        self.assertIn("s_pending_lock == NULL", guard)
        self.assertIn("s_req_lock == NULL || s_resp_sem == NULL", guard)
        setup = req[req.index("H_TAKE(s_pending_lock, portMAX_DELAY);"):
                    req.index("finder_tx_result_t tx_result")]
        for token in ("H_TAKE(s_resp_sem, 0);", "s_pending_seq = seq;",
                      "s_pending_out = out;", "s_pending_done = false;",
                      "s_pending_active = true;", "H_GIVE(s_pending_lock);"):
            self.assertIn(token, setup)
        self.assertLess(setup.index("H_TAKE(s_pending_lock"),
                        setup.index("H_TAKE(s_resp_sem, 0);"))
        tx = req[req.index("finder_tx_result_t tx_result"):
                 req.index("if (H_TAKE(s_resp_sem")]
        self.assertIn("if (tx_result != FINDER_TX_OK)", tx)
        cleanup = tx[tx.index("if (tx_result != FINDER_TX_OK)"):]
        for token in ("H_TAKE(s_pending_lock, portMAX_DELAY);",
                      "s_pending_active = false;", "s_pending_done = false;",
                      "s_pending_out = NULL;", "H_GIVE(s_pending_lock);"):
            self.assertIn(token, cleanup)
        self.assertEqual(cleanup.count("s_pending_out = NULL;"), 1)
        for mapping in ("case FINDER_TX_ERR_NO_MEM:", "return ESP_ERR_NO_MEM;",
                        "case FINDER_TX_ERR_AUTH:", "return ESP_ERR_INVALID_STATE;",
                        "case FINDER_TX_ERR_ENCODE:", "return ESP_FAIL;",
                        "default:", "return ESP_ERR_TIMEOUT;"):
            self.assertIn(mapping, cleanup)
        tail = req[req.index("if (H_TAKE(s_resp_sem"):
                   req.index("return result;")]
        self.assertIn("H_TAKE(s_pending_lock, portMAX_DELAY);", tail)
        self.assertIn("s_pending_active = false;", tail)
        self.assertIn("s_pending_done = false;", tail)
        self.assertIn("s_pending_out = NULL;", tail)
        self.assertIn("H_GIVE(s_req_lock);", tail)
        self.assertLess(tail.index("s_pending_out = NULL;"),
                        tail.index("H_GIVE(s_req_lock);"))

        handle = self.section(usb_c, "static void handle_payload(const uint8_t *payload, size_t len, const link_rx_timing_t *timing)\n{",
                              "static void link_task(")
        bin_start = handle.index("if (type == LINK_TYPE_BIN)")
        # Phase 15R2: SIM builds handle capability/STOP RESP frames before
        # the ordinary pending slot; the ordinary RESP path starts after the
        # SIM-only block (the `if (s_pending_lock` that follows its #endif).
        resp_start = handle.index(
            "#endif\n        if (s_pending_lock != NULL) {", bin_start)
        resp_start = handle.index("\n", resp_start) + 1
        bin_sec = handle[bin_start:resp_start]
        resp_sec = handle[resp_start:]
        for part in (bin_sec, resp_sec):
            self.assertIn("s_pending_active && seq == s_pending_seq", part)
            self.assertIn("s_pending_out != NULL", part)
            self.assertIn("H_TAKE(s_pending_lock, portMAX_DELAY);", part)
            self.assertIn("H_GIVE(s_pending_lock);", part)
            self.assertLess(part.index("s_pending_active && seq == s_pending_seq"),
                            part.index("s_pending_out->status"))
        # BIN callback runs only after the pending lock is released and only
        # when the frame still matched the live request.
        self.assertIn("deliver = (s_bin_cb != NULL);", bin_sec)
        self.assertLess(bin_sec.index("H_GIVE(s_pending_lock);"),
                        bin_sec.index("s_bin_cb(meta,"))
        self.assertIn("if (deliver) {", bin_sec)

    def test_uncertain_camera_write_reconciles_readback_without_resending(self):
        main_c = self.read_main("main.c")
        helper = self.section(main_c, "static bool gateway_command_result(",
                              "static bool gateway_command(")
        self.assertIn("esp_err_t *out_link_err", helper)
        self.assertIn("*out_link_err = err;", helper)
        self.assertIn("return gateway_command_result(command, params_json, resp, timeout_ms, NULL, NULL);",
                      main_c)
        cmd = self.section(main_c, "static void handle_command(",
                           "static void cmd_task(")
        exp_start = cmd.index("case CMD_SET_EXP:")
        gain_start = cmd.index("case CMD_SET_GAIN:")
        exp = cmd[exp_start:gain_start]
        gain = cmd[gain_start:cmd.index("case CMD_SOLVE:", gain_start)]
        for label, part, noun in (("Exposure", exp, "Exposure"),
                                  ("Gain", gain, "Gain")):
            with self.subTest(kind=label):
                self.assertEqual(part.count('gateway_command_result("camera.set"'), 1)
                self.assertNotIn('gateway_command("camera.set"', part)
                uncertain = part[part.index("if (link_err != ESP_OK)"):
                                 part.index("} else {\n                state_set_message(error_message_from")]
                self.assertIn("bool reconciled = refresh_camera();", uncertain)
                self.assertIn("%s unconfirmed; SharpCap shows %%s" % noun, uncertain)
                self.assertIn("unconfirmed; check SharpCap", uncertain)
                self.assertNotIn("gateway_command_result", uncertain)
                self.assertNotIn("usb_link_request", uncertain)

    def test_wire_protocol_and_old_device_handshake_remain_compatible(self):
        # R09/R10 only change local transport error handling; old paired
        # devices/relays keep the exact frame layout, COBS framing and HMAC.
        self.assertEqual(usb_link.HEADER.size, 4)
        self.assertEqual(usb_link.TAG_LEN, 16)
        secret = b'o' * 32
        wire = usb_link.encode_frame(usb_link.FRAME_RESP, 9,
                                     b'{"status":200,"body":{"ok":true}}',
                                     secret=secret)
        payload = usb_link.cobs_decode(wire[:-1])
        frame_type, seq, flags, body = usb_link.parse_frame(payload,
                                                            secret=secret)
        self.assertEqual((frame_type, seq, flags & usb_link.FLAG_AUTH),
                         (usb_link.FRAME_RESP, 9, usb_link.FLAG_AUTH))
        self.assertEqual(body, b'{"status":200,"body":{"ok":true}}')
        hello = usb_link.encode_frame(usb_link.FRAME_HELLO, 1,
                                      b'{"device_id":"d","fw":"f"}')
        parsed = usb_link.parse_frame(usb_link.cobs_decode(hello[:-1]))
        self.assertEqual((parsed[0], parsed[1], parsed[2]), (5, 1, 0))

    def test_optics_confirmation_required_is_not_shown_as_calibrated(self):
        main_c = self.read_main("main.c")
        self.assertIn('strcmp(state, "confirmation_required") == 0', main_c)
        self.assertIn("Status: confirmation required", main_c)
        self.assertIn("Stored point is not used until camera/calibration is confirmed",
                      main_c)
        self.assertIn("Optical axis: confirmation required - using image center",
                      main_c)
        self.assertIn("Angular scale: unavailable (confirm camera/calibration)",
                      main_c)


if __name__ == "__main__":
    unittest.main()
