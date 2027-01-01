"""Display preferences module tests (Phase 01).

Runs the host C unit tests for finder_prefs_core (defaults, bounds, corruption,
migration) when a C compiler is available, and static checks for the NVS
wrapper (namespace separation, debounce, no erasing pairing data).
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


@unittest.skipUnless((MAIN / "finder_prefs_core.c").is_file(), "firmware tree not present")
class FinderPrefsCoreTests(unittest.TestCase):
    def _compiler(self):
        for name in ("cc", "clang", "gcc"):
            path = shutil.which(name)
            if path:
                return path
        return None

    def test_host_unit_tests(self):
        cc = self._compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_finder_prefs_core"
            cmd = [
                cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-I", str(MAIN),
                str(FW / "host_tests" / "test_finder_prefs_core.c"),
                str(MAIN / "finder_prefs_core.c"),
                "-o", str(exe),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "finder_prefs.c").is_file(), "firmware tree not present")
class FinderPrefsWrapperTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def test_prefs_use_separate_nvs_namespace_and_never_erase(self):
        wrapper = self.read("finder_prefs.c")
        cfg = self.read("finder_config.h")
        # Dedicated prefs namespace, distinct from link/pairing namespace.
        self.assertIn('#define FINDER_NVS_PREFS_NS      "finder_prefs"', cfg)
        self.assertIn("FINDER_NVS_PREFS_NS", wrapper)
        self.assertNotIn("FINDER_NVS_LINK_NS", wrapper)
        self.assertNotIn('"touchui"', wrapper)
        # Never erase NVS or wipe pairing data from the prefs module.
        self.assertNotIn("nvs_flash_erase", wrapper)
        self.assertNotIn("nvs_erase", wrapper)

    def test_prefs_writes_are_debounced(self):
        wrapper = self.read("finder_prefs.c")
        cfg = self.read("finder_config.h")
        self.assertIn("FINDER_PREFS_DEBOUNCE_MS", cfg)
        self.assertIn("FINDER_PREFS_DEBOUNCE_MS", wrapper)
        # Updates only schedule the write; nvs_set_blob happens in write_locked.
        update = wrapper[wrapper.index("bool finder_prefs_update"):wrapper.index("void finder_prefs_tick")]
        self.assertNotIn("nvs_set_blob", update)
        self.assertNotIn("nvs_commit", update)
        self.assertIn("s_save_due_us", update)
        # Tick performs the delayed write.
        tick = wrapper[wrapper.index("void finder_prefs_tick"):wrapper.index("bool finder_prefs_flush")]
        self.assertIn("write_locked", tick)

    def test_prefs_wired_into_app(self):
        main_c = self.read("main.c")
        self.assertIn("finder_prefs_init()", main_c)
        update_ui = main_c[main_c.index("static void update_ui"):]
        update_ui = update_ui[: update_ui.index("static void", 10)]
        self.assertIn("finder_prefs_tick()", update_ui)

    def test_defaults_match_firmware_config(self):
        cfg = self.read("finder_config.h")
        core = self.read("finder_prefs_core.h")
        m = re.search(r"#define FINDER_BRIGHTNESS_PERCENT\s+(\d+)", cfg)
        self.assertIsNotNone(m)
        self.assertEqual(int(m.group(1)), 60)
        self.assertIn("#define FINDER_PREFS_DEFAULT_BRIGHTNESS 60u", core)
        # Phase 01 keeps existing behaviours: no timeout, no reticle, normal density.
        self.assertIn("#define FINDER_PREFS_DEFAULT_TIMEOUT FINDER_PREFS_TIMEOUT_DISABLED", core)
        self.assertRegex(core, r"#define\s+FINDER_PREFS_DEFAULT_RETICLE\s+FINDER_PREFS_RETICLE_CROSSHAIR\b")
        self.assertIn("#define FINDER_PREFS_DEFAULT_DENSITY FINDER_PREFS_DENSITY_NORMAL", core)


if __name__ == "__main__":
    unittest.main()
