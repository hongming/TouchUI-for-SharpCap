"""Phase 14R4 (R06): opt-in ESP32-P4 native JPEG experiment and host/static
layout validation.  Hardware decode/image/overlay comparison remains NOT_TESTED."""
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


@unittest.skipUnless((MAIN / "finder_jpeg_layout.c").is_file(), "firmware tree not present")
class FinderJpegLayoutHostC(unittest.TestCase):
    def test_storage_padding_crop_and_buffer_bounds(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_jpeg_layout"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN), str(MAIN / "finder_jpeg_layout.c"),
                   str(FW / "host_tests" / "test_finder_jpeg_layout.c"),
                   "-o", str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_jpeg_layout: all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class Phase14R4StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_r06_native_driver_is_opt_in_default_off_with_fallback(self):
        kconfig = self.read("Kconfig.projbuild")
        self.assertRegex(
            kconfig,
            r"config TOUCHUI_FINDER_JPEG_HW_DECODE[\s\S]*?default n")
        cfg = self.read("finder_config.h")
        self.assertIn("FINDER_JPEG_HW_DECODE_ENABLED 1", cfg)
        self.assertIn("FINDER_JPEG_HW_DECODE_ENABLED 0", cfg)
        main_c = self.read("main.c")
        self.assertIn('#include "driver/jpeg_decode.h"', main_c)
        self.assertIn('#include "finder_jpeg_layout.h"', main_c)
        self.assertIn("#if FINDER_JPEG_HW_DECODE_ENABLED", main_c)
        helper = self.section(main_c, "static uint8_t *decode_jpeg_native_attempt(",
                              "static uint8_t *decode_jpeg(")
        for token in ("jpeg_decoder_get_info(",
                      "jpeg_new_decoder_engine(&engine_cfg, &s_jpeg_hw_engine)",
                      "jpeg_decoder_process(s_jpeg_hw_engine, &decode_cfg, jpeg,",
                      "JPEG_DECODE_OUT_FORMAT_RGB565",
                      "JPEG_DEC_RGB_ELEMENT_ORDER_BGR",
                      "JPEG_YUV_RGB_CONV_STD_BT601",
                      "finder_jpeg_geometry(info.width, info.height, sample, capacity, &geom)",
                      "(geom.storage_bytes & 63u) != 0u",
                      "out_size != (uint32_t)geom.storage_bytes",
                      "finder_jpeg_compact_rgb565(buffer, &geom)",
                      "s_jpeg_hw_disabled = true;",
                      "jpeg_del_decoder_engine(s_jpeg_hw_engine)"):
            self.assertIn(token, helper)
        # GRAY input is not forced into RGB565 by hardware.
        sample_fn = self.section(main_c, "static bool finder_jpeg_hw_sample_type(",
                                 "static uint8_t *decode_jpeg_native_attempt(")
        self.assertIn("case JPEG_DOWN_SAMPLING_YUV444:", sample_fn)
        self.assertIn("case JPEG_DOWN_SAMPLING_YUV422:", sample_fn)
        self.assertIn("case JPEG_DOWN_SAMPLING_YUV420:", sample_fn)
        self.assertNotIn("case JPEG_DOWN_SAMPLING_GRAY:", sample_fn)
        self.assertIn("return false;", sample_fn)

    def test_r06_software_decoder_remains_the_fallback_path(self):
        main_c = self.read("main.c")
        decode = main_c[main_c.index("static uint8_t *decode_jpeg(const"):
                        main_c.index("static const cJSON *meta_header_ci(")]
        native_at = decode.index("decode_jpeg_native_attempt(jpeg, len,")
        self.assertIn("out_buffer != NULL ? out_buffer : g_decode_buf,", decode)
        software_at = decode.index("jpeg_dec_open(&config, &decoder)")
        self.assertLess(native_at, software_at)
        for token in ("JPEG_PIXEL_FORMAT_RGB565_LE",
                      "uint8_t *buffer = out_buffer != NULL ? out_buffer : g_decode_buf;",
                      "jpeg_dec_process(decoder, &io)",
                      "jpeg_dec_close(decoder);",
                      "if (native != NULL) {",
                      "return native;",
                      "return out;"):
            self.assertIn(token, decode)
        # The existing software path still rejects over-size images and uses
        # the supplied target or dedicated scratch fallback (never overwrites
        # the buffer LVGL is currently reading).
        self.assertIn("info.width > PREVIEW_MAX_EDGE || info.height > PREVIEW_MAX_EDGE", decode)
        self.assertIn("out_len <= 0 || (size_t)out_len > PREVIEW_BUF_BYTES", decode)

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

    def test_r06_buffer_alignment_and_no_extra_frame_buffer(self):
        main_c = self.read("main.c")
        self.assertEqual(
            main_c.count("heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES"), 3)
        self.assertIn("g_decode_buf = heap_caps_aligned_alloc(64, PREVIEW_BUF_BYTES", main_c)
        self.assertIn("s_jpeg_buf = heap_caps_aligned_alloc(16, JPEG_BUF_MAX", main_c)
        self.assertIn("if (s_jpeg_buf != NULL) { heap_caps_free(s_jpeg_buf); s_jpeg_buf = NULL; }",
                      main_c)
        # Default build view of main.c (SIM-only STOP key-scan task excluded).
        default_c = self._default_build_main(main_c)
        task_creates = default_c.count("xTaskCreate(") + default_c.count("xTaskCreateWithCaps(")
        self.assertEqual(task_creates, 2)
        cmake = self.read("CMakeLists.txt")
        self.assertIn('"finder_jpeg_layout.c"', cmake)
        self.assertIn("esp_driver_jpeg", cmake)
        layout_h = self.read("finder_jpeg_layout.h")
        self.assertIn("storage_h", layout_h)
        self.assertIn("stride_bytes", layout_h)
        self.assertIn("needs_compact", layout_h)


if __name__ == "__main__":
    unittest.main()
