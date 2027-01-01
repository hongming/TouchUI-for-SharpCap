"""Phase 14 offline preview JPEG/quality benchmark tool tests."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "finder_preview_bench.py"

try:
    import numpy as np
    from PIL import Image
    HAVE_DEPS = True
except Exception:
    HAVE_DEPS = False


@unittest.skipUnless(HAVE_DEPS, "Pillow/numpy not available in dev environment")
class PreviewBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools import finder_preview_bench as bench
        cls.bench = bench

    def test_synthetic_scene_is_deterministic_and_has_required_content(self):
        a, meta_a = self.bench.make_synthetic_scene(640, 480, seed=1400)
        b, meta_b = self.bench.make_synthetic_scene(640, 480, seed=1400)
        c, _ = self.bench.make_synthetic_scene(640, 480, seed=1401)
        self.assertTrue(np.array_equal(a, b))
        self.assertFalse(np.array_equal(a, c))
        self.assertEqual(a.shape, (480, 640, 3))
        kinds = set(s['kind'] for s in meta_a['stars'])
        self.assertEqual(kinds, {'bright', 'defocused', 'cluster', 'faint',
                                 'nebula_star'})
        self.assertEqual(len(meta_a['stars']), len(meta_b['stars']))
        # Low-contrast background plus bright stars/nebula structure.
        self.assertGreater(int(a.max()), 150)
        self.assertGreater(int(a.min()), 0)
        self.assertLess(float(a.mean()), 120.0)

    def test_exposure_source_identical_for_all_configs_and_noise_deterministic(self):
        rgb, meta = self.bench.make_synthetic_scene(320, 240, seed=7)
        e50a = self.bench.synthesize_exposure(meta, rgb, 50, seed=7)
        e50b = self.bench.synthesize_exposure(meta, rgb, 50, seed=7)
        e200 = self.bench.synthesize_exposure(meta, rgb, 200, seed=7)
        self.assertTrue(np.array_equal(e50a, e50b))
        self.assertFalse(np.array_equal(e50a, e200))
        self.assertGreater(float(e200.mean()), float(e50a.mean()))

    def test_red_conversion_matches_firmware_luminance_order(self):
        # RGB565 red-channel conversion: green/blue output channels do not
        # exist (single red luminance); monotonic in grey levels.
        levels = np.array([[[g, g, g] for g in (0, 64, 128, 255)]],
                          dtype=np.uint8)
        full = self.bench.rgb_to_red_lum(levels, 100)
        deep = self.bench.rgb_to_red_lum(levels, 70)
        self.assertTrue(np.all(np.diff(full[0]) >= 0))
        self.assertTrue(np.all(np.diff(deep[0]) >= 0))
        self.assertTrue(np.all(deep <= full))
        red = np.array([[[255, 0, 0]]], dtype=np.uint8)
        green = np.array([[[0, 255, 0]]], dtype=np.uint8)
        blue = np.array([[[0, 0, 255]]], dtype=np.uint8)
        self.assertGreaterEqual(float(self.bench.rgb_to_red_lum(red, 100)[0][0]),
                                float(self.bench.rgb_to_red_lum(blue, 100)[0][0]))
        self.assertGreaterEqual(float(self.bench.rgb_to_red_lum(green, 100)[0][0]),
                                float(self.bench.rgb_to_red_lum(blue, 100)[0][0]))

    def test_same_source_quality_difference_and_matrix_shape(self):
        result = self.bench.run_matrix(
            configs={'A': (960, 72), 'B': (720, 72), 'C': (720, 65),
                     'D': (720, 55)},
            exposures=[50], themes=['day', 'night', 'deep-night'],
            width=960, height=720, seed=1400)
        self.assertEqual(len(result['rows']), 4 * 1 * 3)
        by = {(r['config'], r['theme']): r for r in result['rows']}
        # Same exposure source: A is larger/higher fidelity than D; quality 55
        # is smaller than quality 72 at the same 720px edge.
        self.assertGreater(by[('A', 'day')]['jpeg_bytes'],
                           by[('D', 'day')]['jpeg_bytes'])
        self.assertGreater(by[('B', 'day')]['jpeg_bytes'],
                           by[('D', 'day')]['jpeg_bytes'])
        self.assertGreaterEqual(
            by[('B', 'day')]['metrics']['faint_contrast_ratio'],
            by[('D', 'day')]['metrics']['faint_contrast_ratio'])
        for row in result['rows']:
            for key in ('dark_star_retention', 'faint_contrast_ratio',
                        'bright_halo_rms', 'background_blockiness',
                        'centroid_offset_mean_px', 'centroid_offset_max_px',
                        'zoom2x_psnr_db', 'zoom4x_psnr_db'):
                self.assertIn(key, row['metrics'])
            self.assertEqual(row['hardware']['unique_fps'],
                             self.bench.HARDWARE_PENDING)
            self.assertEqual(row['hardware']['usb_throughput'],
                             self.bench.HARDWARE_PENDING)
            self.assertEqual(row['hardware']['errors'],
                             self.bench.HARDWARE_PENDING)
        night = by[('B', 'night')]['metrics']
        deep = by[('B', 'deep-night')]['metrics']
        self.assertIsNotNone(night['dark_star_retention'])
        self.assertIsNotNone(deep['dark_star_retention'])
        self.assertGreaterEqual(night['faint_contrast_ratio'], 0.0)

    def test_cli_outputs_json_and_markdown_with_required_fields(self):
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [sys.executable, str(TOOL), '--width', '960', '--height', '720',
                 '--exposures', '50', '--configs', 'A,B,C', '--themes',
                 'day,night', '--out', td],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.load(open(os.path.join(td, 'benchmark.json'),
                                  encoding='utf-8'))
            self.assertEqual(len(data['rows']), 6)
            report = open(os.path.join(td, 'benchmark.md'),
                          encoding='utf-8').read()
            for column in ('Configuration', 'Exposure', 'JPEG size',
                           'Unique FPS', 'USB throughput', 'JPEG decode time',
                           'Night conversion time', 'Preview P50', 'Preview P95',
                           'Command P95', 'Memory', 'Image quality', 'Errors'):
                self.assertIn(column, report)
            self.assertIn('HARDWARE_BENCHMARK_PENDING', report)
            self.assertIn('实际测量', report)
            self.assertIn('未在真实 ESP32/USB/SharpCap 上测量', report)
            self.assertIn('合成星场', report)

    def test_cli_rejects_invalid_arguments(self):
        for argv in (['--configs', 'Z'], ['--exposures', '0'],
                     ['--themes', 'bogus'], ['--width', '10']):
            proc = subprocess.run([sys.executable, str(TOOL)] + argv,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertIn('error:', proc.stderr)


if __name__ == '__main__':
    unittest.main()
