"""Phase 15R4B-2 - host test fixtures are repository files, not artifact copies.

L1 offline only (file reads, in-memory hashing, git metadata of the local
checkout; no network, no board, no serial port).

The 15R4A raw-frame and bench host harnesses used to live in the ignored
local `artifacts/phase15r4a/...` run trees and the raw-frame suite compiled an
archived copy of `usb_link.c` instead of the product file.  These tests pin
the repository layout and the properties that replace that copy:

  * tests import the committed fixture trees only (no `artifacts/`, no
    home-directory paths, no phase run ids) and the fixture files exist;
  * the raw-frame harness compiles the CURRENT `firmware/main/usb_link.c`
    (copied into the build directory at test time, host hooks under
    `#ifdef HOST_RT_HOOKS`), and there is no second hand-maintained copy of
    the product file next to the fixtures;
  * the committed cJSON copy carries its MIT licence; the fixture directories
    carry provenance notes; no byte-code cache or build output is committed;
  * the fixture directories are not part of the packaged product.

Run: python3 -B -m pytest -q -p no:cacheprovider tests/test_finder_ui_phase15r4b2.py
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / 'firmware' / 'main'
RAWFIX = ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame'
BENCH = ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'bench'
RAWFREERTOS = ROOT / 'tests' / 'fixtures' / 'esp32_finder' / 'raw_frame' / 'freertos'
FINDER_TESTS = ('tests/test_finder_ui_phase15r4a.py',
                'tests/test_finder_ui_phase15r4a3.py',
                'tests/test_finder_ui_phase15r4a4.py',
                'tests/test_finder_ui_phase15r4a5.py',
                'tests/test_finder_ui_phase15r4a6.py')


class FixtureLayoutTests(unittest.TestCase):

    def test_raw_frame_fixture_tree_is_complete(self):
        for rel in ('usb_rt_tu.c', 'host_rt_hooks.inc', 'PROVENANCE.md',
                    'sdkconfig_default.h', 'esp_err.h', 'esp_log.h',
                    'esp_random.h', 'esp_timer.h', 'esp_heap_caps.h',
                    'nvs.h', 'nvs_flash.h', 'tinyusb_cdc_acm.h',
                    'mbedtls/md.h', 'mbedtls/sha256.h',
                    'cJSON/cJSON.c', 'cJSON/cJSON.h'):
            self.assertTrue((RAWFIX / rel).is_file(), rel)
        for h in ('FreeRTOS.h', 'task.h', 'semphr.h', 'idf_additions.h',
                  'queue.h'):
            self.assertTrue((RAWFREERTOS / h).is_file(), h)

    def test_bench_fixture_tree_is_complete(self):
        for rel in ('compile.sh', 'bench.py', 'qnorm.py', 'bench_glue.c',
                    'bench_main.c', 'bench_api.h', 'standin.c', 'standin.h',
                    'standin_rt.c', 'fw_bridge.c', 'fw_bridge_lock.c',
                    'app_main_return.c', 'lvgl.h', 'p15_ns.c',
                    'sdkconfig.h', 'sdkconfig_sim.h', 'sdkconfig_default.h',
                    'PROVENANCE.md', 'gen_win32_shim.py', 'p15_host_clock.h',
                    'cJSON/cJSON.c', 'cJSON/cJSON.h',
                    'freertos/FreeRTOS.h', 'bsp/esp-bsp.h'):
            self.assertTrue((BENCH / rel).is_file(), rel)

    def test_no_second_hand_maintained_copy_of_product_usb_link(self):
        copies = sorted(p for p in list(RAWFIX.rglob('*')) + list(BENCH.rglob('*'))
                        if p.is_file() and p.name in ('usb_link.c',
                                                      'usb_link_patch.c'))
        self.assertEqual(copies, [], 'archived usb_link copies must not be fixtures')
        self.assertTrue((MAIN / 'usb_link.c').is_file())

    def test_fixtures_carry_no_results_caches_or_binaries(self):
        for tree in (RAWFIX, BENCH, RAWFIX.parent.parent):
            for p in tree.rglob('*'):
                if not p.is_file():
                    continue
                self.assertNotIn('__pycache__', p.parts, str(p))
                self.assertNotIn('.pytest_cache', p.parts, str(p))
                self.assertNotIn(p.suffix, ('.pyc', '.o', '.dylib', '.so',
                                            '.bin', '.elf', '.log', '.jsonl',
                                            '.png', '.jpg'), str(p))

    def test_cjson_licence_and_identical_copies(self):
        a = RAWFIX / 'cJSON'
        b = BENCH / 'cJSON'
        for name in ('cJSON.c', 'cJSON.h'):
            ta = (a / name).read_text(encoding='utf-8')
            tb = (b / name).read_text(encoding='utf-8')
            self.assertEqual(ta, tb, name)
            head = ta[:1500]
            self.assertIn('Permission is hereby granted, free of charge', head)
            self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', head)
        self.assertIn('cJSON 1.7.19', (BENCH / 'PROVENANCE.md').read_text(encoding='utf-8'))

    def test_harness_compiles_current_product_source(self):
        r4a = (ROOT / 'tests' / 'test_finder_ui_phase15r4a.py').read_text(encoding='utf-8')
        self.assertIn("RAWFIX = ROOT / 'firmware' / 'host_tests' / 'fixtures' / 'raw_frame'", r4a)
        self.assertIn("shutil.copy(MAIN / 'usb_link.c', base / 'usb_link.c')", r4a)
        self.assertIn('MAIN / \'usb_link.c\'', r4a)
        tu = (RAWFIX / 'usb_rt_tu.c').read_text(encoding='utf-8')
        self.assertIn('#include "usb_link.c"', tu)
        self.assertNotIn('usb_link_patch.c', tu)

    def test_bench_build_finds_repository_root_without_fixed_depth(self):
        sh = (BENCH / 'compile.sh').read_text(encoding='utf-8')
        self.assertNotIn('$HERE/../../../../', sh)
        self.assertIn('firmware/main', sh)
        bench = (BENCH / 'bench.py').read_text(encoding='utf-8')
        self.assertIn("sys.platform == 'darwin'", bench)

    def test_ci_linux_host_harness_compat(self):
        # 15R4B-7: GitHub ubuntu-latest gcc-13 defaults
        hooks = (RAWFIX / 'host_rt_hooks.inc').read_text(encoding='utf-8')
        self.assertIn('extern void host_chain_add_ev(int kind, int a, int b);', hooks)
        self.assertNotIn('HOST_SHARED_OBJ_CFLAGS', hooks)
        sh = (BENCH / 'compile.sh').read_text(encoding='utf-8')
        self.assertIn('-shared -Wl,-soname,"$BENCH_LIB"', sh)
        self.assertNotIn('-shared -no-pie', sh)
        # 15R4B-7: the Linux shared object is linked from -fPIC objects only
        self.assertIn('so|dylib) CFLAGS="$CFLAGS -fPIC"', sh)
        r0 = (ROOT / 'tests' / 'test_finder_ui_phase15r0.py').read_text(encoding='utf-8')
        # 15R4B-7: every host UI object (stub, scan host, extracted firmware
        # objects) is compiled with the platform flag list: -fPIC on
        # Linux/macOS, -rdynamic at the Linux link.  The stub and scan host
        # compiles must carry the same flags as compile_c (no bare compile).
        self.assertNotIn("list(cc) + ['-std=gnu17', '-O0', '-I', str(base), '-c', str(base / 'lv_stub.c')", r0)
        self.assertIn("_ui_host_compile_flags() + ['-std=gnu17', '-O0', '-I', str(base), '-c', str(base / 'lv_stub.c')", r0)
        self.assertIn("_ui_host_compile_flags() + ['-std=gnu17', '-O0', '-I', str(base), '-I', str(shim), '-I', str(MAIN),", r0)
        # 15R4B-7: Windows host builds: MinGW compiler fallback, compiler
        # PATH for children, UTF-8 pipe decoding everywhere.
        bench = (BENCH / 'bench.py').read_text(encoding='utf-8')
        self.assertIn('def find_compiler(', bench)
        self.assertIn('def env_with_windows_cc(', bench)
        self.assertIn('def _child_env(', r0)
        self.assertIn("'encoding': 'utf-8', 'errors': 'replace'", r0)
        r1 = (ROOT / 'tests' / 'test_finder_ui_phase15r1.py').read_text(encoding='utf-8')
        self.assertIn("encoding='utf-8', errors='replace'", r1)
        r2 = (ROOT / 'tests' / 'test_finder_ui_phase15r2.py').read_text(encoding='utf-8')
        self.assertIn("encoding='utf-8'", r2)
        self.assertIn('gen_win32_shim.py', sh)
        self.assertIn("return ['-rdynamic']", r0)
        self.assertIn("return ['-fPIC']", r0)
        # 15R4B-7: Windows timing: phase15c/r4a3/acceptance use a
        # high-resolution clock (time.monotonic ticks at 15.625 ms there);
        # the clock rule checks themselves are untouched.
        r4a3 = (ROOT / 'tests' / 'test_finder_ui_phase15r4a3.py').read_text(encoding='utf-8')
        self.assertIn('return _REAL_PERF_COUNTER_NS()', r4a3)
        self.assertIn('_REAL_PERF_COUNTER_NS = time.perf_counter_ns', r4a3)
        self.assertIn('def _host_clock_ns()', r4a3)
        self.assertIn('def _wait_clock()', r4a3)
        # 15R4B-7 (fourth round): the offline-LVGL UI feedback probe press
        # stamp and the C render probe read ONE clock function of the bench
        # library (p15_host_clock.h; no two system clocks subtracted, no
        # macOS stack-address witness).  The cached usb_r0 exe is checked
        # by running a probe session before it is used or cached.
        self.assertIn('p15_host_clock_now_ns', (BENCH / 'p15_host_clock.h').read_text(encoding='utf-8'))
        self.assertIn('int64_t p15_bench_host_clock_ns(void)', (BENCH / 'bench_api.h').read_text(encoding='utf-8'))
        self.assertIn('#include "p15_host_clock.h"', (BENCH / 'bench_glue.c').read_text(encoding='utf-8'))
        self.assertIn("getattr(r4a4.B.Bench(r4a4._harness('sim')).lib, 'p15_bench_host_clock_ns')", r4a3)
        self.assertNotIn('_sp_lib', r4a3)
        # the probe is a module function, not a TestCase method: r2/r3/r4
        # call _build_usb_harness() on throw-away R0BCapabilityTests
        # instances, whose Python cleanups run at return and replace
        # TestCase._outcome (cleanups bound to them are not run)
        self.assertIn('def _usb_harness_probe(exe):', r0)
        self.assertNotIn('def _usb_harness_check(', r0)
        self.assertNotIn('self._usb_harness_check', r0)
        self.assertIn("'usb_r0 probe exit 0x%08X (expected 0): %s'", r0)
        # a cached exe is only reused when the probe passes (and is rebuilt
        # otherwise); the outcome is stored at the end of every path
        self.assertIn("Path(cached).is_file() and _usb_harness_probe(cached)", r0)
        self.assertIn('_USB_PROBE_ERROR[\'msg\'] = msg', r0)
        # 15R4B-7 (fifth round): the PE DLL export list keeps only symbols the
        # bench objects define (GNU ld refuses to export header-only names
        # that only the macOS dlopen shim forwards).
        gen = (BENCH / 'gen_win32_shim.py').read_text(encoding='utf-8')
        self.assertIn("['-g', '--defined-only'], ['-gU']", gen)
        self.assertIn('header-only names not defined by the objects', gen)
        # every p15_* function bench_glue.c defines is a bench entry point of
        # the DLL (also those bench_api.h never declared); an unusable nm
        # listing falls back to exporting every header name (never empty)
        self.assertIn("'bench_glue.c'", gen)
        self.assertIn('nm listing unusable', gen)
        self.assertIn('"$OUT/bench_exports.def" $OBJS', sh)
        # the real main.c entry (renamed app_main at compile) is exported by
        # name for lib.app_main(); static-library symbols are not exported
        self.assertIn("printf '  %s\\n' app_main >> \"$OUT/bench_exports.def\"", sh)
        self.assertIn('-Wl,--exclude-libs,ALL', sh)
        c = (ROOT / 'tests' / 'test_finder_ui_phase15c.py').read_text(encoding='utf-8')
        self.assertIn('def _now_s()', c)
        self.assertIn("return time.perf_counter_ns() / 1e9", c)
        acc = (ROOT / 'tools' / 'phase15_acceptance.py').read_text(encoding='utf-8')
        self.assertIn('def _now_s()', acc)
        r4a4 = (ROOT / 'tests' / 'test_finder_ui_phase15r4a4.py').read_text(encoding='utf-8')
        self.assertIn('sys.dont_write_bytecode = True', r4a4)


class NoArtifactDependencyTests(unittest.TestCase):

    def test_finder_tests_have_no_artifact_home_or_run_id_dependency(self):
        pats = (r"['\"]artifacts/", r"/Users/", r"/home/", r"/Users/[a-z]+\\",
                r"20261230T162037Z", r"20261231T141043Z")
        for rel in FINDER_TESTS:
            p = ROOT / rel
            if not p.is_file():
                continue
            text = p.read_text(encoding='utf-8')
            # only executable/string content counts: strip comment lines
            code = '\n'.join(l for l in text.splitlines()
                             if not l.lstrip().startswith('#'))
            for pat in pats:
                m = re.search(pat, code)
                self.assertIsNone(m, '%s matches %s near %r' % (
                    rel, pat, code[m.start() - 40:m.end() + 40] if m else ''))

    def test_ci_checks_out_all_host_test_fixture_files(self):
        # 15R4B-4: tests/test_fixtures/ must not be excluded by .gitignore
        # patterns, otherwise fresh clones and CI lose the host fixtures.
        import shutil
        import subprocess
        if shutil.which('git') is None or not (ROOT / '.git').exists():
            self.skipTest('git checkout with the git CLI required')
        for rel in ('tests/fixtures/esp32_finder/bench/bench.py',
                    'tests/fixtures/esp32_finder/bench/compile.sh',
                    'tests/fixtures/esp32_finder/bench/cJSON/cJSON.c',
                    'firmware/host_tests/fixtures/raw_frame/usb_rt_tu.c',
                    'firmware/host_tests/fixtures/raw_frame/cJSON/cJSON.c'):
            proc = subprocess.run(['git', 'check-ignore', '-q', rel], cwd=str(ROOT))
            self.assertEqual(proc.returncode, 1, '%s is ignored by .gitignore' % rel)

    def test_fixtures_are_not_packaged(self):
        manifest = (ROOT / 'packaging' / 'package-files.txt').read_text(encoding='utf-8')
        for forbidden in ('host_tests/', 'tests/fixtures/', 'esp32_finder/'):
            self.assertNotIn(forbidden, manifest)


if __name__ == '__main__':
    unittest.main()
