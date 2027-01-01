"""Phase 15F final acceptance, regression and handoff checks (L1 only).

These tests invoke actual firmware production C logic through host compiler
entries, run the reproducible Phase 15F acceptance script against real relay /
adapter / FakeMount simulation fixtures, and verify packaged/default surfaces.
No flash, serial port, real camera/mount, existing service or Git write occurs.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / 'firmware'
MAIN = FW / 'main'
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))


def _compiler():
    # 15R4B-7: shared host compiler lookup (Windows: MSYS2 UCRT64 MinGW-w64
    # on PATH, else the known MinGW/cc directories).
    import test_finder_ui_phase15r0 as _r0
    return _r0._compiler()


@unittest.skipUnless((MAIN / 'main.c').is_file(), 'firmware tree not present')
class Phase15FAcceptanceTests(unittest.TestCase):
    def test_host_c_stop_and_sync_ui_entrypoints(self):
        cc = _compiler()
        if cc is None:
            self.skipTest('no host C compiler (cc/clang/gcc) available; required for Phase 15F host C tests')
        with tempfile.TemporaryDirectory(prefix='phase15f-host-c-') as td:
            stop_exe = os.path.join(td, 'test_finder_stop')
            stop_cmd = list(cc) + [
                '-std=c11', '-Wall', '-Wextra', '-Werror',
                '-I', str(MAIN), str(MAIN / 'finder_stop.c'),
                str(FW / 'host_tests' / 'test_finder_stop.c'),
                '-o', stop_exe,
            ]
            built = subprocess.run(stop_cmd, capture_output=True, text=True,
                                   timeout=60)
            self.assertEqual(built.returncode, 0,
                             built.stdout + built.stderr)
            ran = subprocess.run([stop_exe], capture_output=True, text=True,
                                 timeout=60)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertIn('finder_stop: all checks passed', ran.stdout)

            sync_exe = os.path.join(td, 'test_finder_sync_ui')
            sync_cmd = list(cc) + [
                '-std=c99', '-Wall', '-Wextra', '-Werror',
                '-I', str(MAIN), str(MAIN / 'finder_sync_ui.c'),
                str(FW / 'host_tests' / 'test_finder_sync_ui.c'),
                '-o', sync_exe, '-lm',
            ]
            built = subprocess.run(sync_cmd, capture_output=True, text=True,
                                   timeout=60)
            self.assertEqual(built.returncode, 0,
                             built.stdout + built.stderr)
            ran = subprocess.run([sync_exe], capture_output=True, text=True,
                                 timeout=60)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertIn('finder_sync_ui: all checks passed (130)',
                          ran.stdout)

    def test_reproducible_acceptance_script_and_f2_table(self):
        script = ROOT / 'tools' / 'phase15_acceptance.py'
        self.assertTrue(script.is_file())
        with tempfile.TemporaryDirectory(prefix='phase15f-out-') as td:
            proc = subprocess.run(
                [sys.executable, str(script), '--out', td, '--samples', '3'],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0,
                             proc.stdout[-2000:] + proc.stderr[-2000:])
            payload = json.loads(proc.stdout)
            report = (Path(td) / 'acceptance.json').read_text(encoding='utf-8')
            self.assertEqual(json.loads(report), payload)
            self.assertTrue((Path(td) / 'report.txt').is_file())
        self.assertEqual(payload['phase'], '15F')
        self.assertEqual(payload['mode'], 'L1_SIM_ONLY')
        self.assertTrue(payload['all_pass'])
        boundary = payload['safety_boundary']
        self.assertFalse(boundary['serial_ports_opened'])
        self.assertFalse(boundary['existing_services_touched'])
        self.assertFalse(boundary['hardware_used'])
        self.assertFalse(boundary['git_writes'])
        checks = payload['checks']
        self.assertEqual(checks['host_c_stop_and_sync_ui']['status'], 'PASS')
        self.assertIn('finder_stop: all checks passed',
                      checks['host_c_stop_and_sync_ui']['finder_stop']['output'])
        preempt = checks['stop_preemption']
        self.assertEqual(preempt['samples'], 3)
        self.assertEqual(preempt['failure_count'], 0)
        self.assertEqual(preempt['native_before_release_count'], 3)
        self.assertEqual(preempt['stop_reply_before_release_count'], 3)
        self.assertEqual(preempt['preview_recovery_count'], 3)
        self.assertEqual(preempt['tracking_preserved_count'], 3)
        g1 = checks['sync_g1_relay']
        self.assertEqual(g1['mount_sync_calls'], 1)
        self.assertEqual(g1['replay_sync_to_calls'], 1)
        self.assertEqual(g1['driver_epoch_conversion_count'], 0)
        arg = g1['driver_arguments'][0]
        self.assertAlmostEqual(arg['ra_hours'], 7.956958062373855, places=12)
        self.assertAlmostEqual(arg['dec_deg'], 29.84842999592012, places=12)
        self.assertEqual(arg['epoch'], 'J2000')
        self.assertEqual(len({
            g1['four_values'][key]['ra_hours'] for key in (
                'camera_solve_center', 'locked_target',
                'mount_reported_position', 'actual_sync_main_axis_center')
        }), 4)
        self.assertEqual(
            checks['stop_overtakes_blocked_confirm']['mount_sync_calls'], 0)
        self.assertTrue(checks['default_closed_surfaces']['status'] == 'PASS')
        self.assertEqual(payload['not_run']['L2'].split(' ')[0], 'NOT_RUN')
        self.assertEqual(payload['not_run']['real_hardware'].split(' ')[0],
                         'NOT_RUN')
        rows = {row['item']: row for row in payload['f2_table']}
        for item in ('STOP 可调度性', 'STOP 可信度', '主镜坐标', '同步授权',
                     '目视体验', '兼容与回归', '证据边界'):
            self.assertIn(item, rows)
            self.assertEqual(rows[item]['status'], 'PASS', item)

    def test_simulation_fixtures_and_internal_tools_are_not_packaged(self):
        manifest = (ROOT / 'packaging' / 'package-files.txt').read_text(
            encoding='utf-8')
        for forbidden in (
            'bridge/finder_sim.py', 'tools/phase15_acceptance.py',
            'tests/test_finder_ui_phase15f.py',
            'tests/test_finder_ui_phase15e.py', 'firmware/', 'artifacts/',
            'internal/',
        ):
            self.assertNotIn(forbidden, manifest)
        # Product host module remains in the explicit manifest.
        self.assertIn('bridge/finder_sync.py => bridge/finder_sync.py',
                      manifest)
        # Verify the built manifest resolver actually includes allowlisted
        # product files while excluding the dev simulation fixtures.
        from tools import build_package
        files = build_package.parse_manifest(
            ROOT / 'packaging' / 'package-files.txt')
        targets = {target for _source, target in files}
        self.assertIn('bridge/finder_sync.py', targets)
        for target in ('bridge/finder_sim.py',
                       'tools/phase15_acceptance.py',
                       'tests/test_finder_ui_phase15f.py'):
            self.assertNotIn(target, targets)


if __name__ == '__main__':
    unittest.main()
