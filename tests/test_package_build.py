"""Unified product package manifest and build metadata checks (no ISCC)."""
import json
import tempfile
import unittest
from pathlib import Path

from tools import build_package as builder

ROOT = Path(__file__).resolve().parents[1]


class UnifiedPackageBuildTests(unittest.TestCase):
    def test_manifest_is_single_unified_tree_with_experimental_observing(self):
        text = builder.DEFAULT_MANIFEST.read_text(encoding='utf-8')
        self.assertNotIn('packaging/public', text)
        entries = builder.parse_manifest(builder.DEFAULT_MANIFEST)
        targets = {target for _source, target in entries}
        for required in (
                'LICENSE', 'README.md', 'THIRD_PARTY_NOTICES.md', 'assets/pockethc.svg',
                'assets/readme/control-desktop.png', 'assets/readme/control-mobile.png',
                'assets/readme/control-login.png', 'assets/readme/observing-experimental.png',
                'docs/OBSERVING_EXPERIMENTAL.md', 'docs/RELEASE_REVIEW.md',
                'bridge/edition.py', 'bridge/gateway_control.py', 'bridge/gateway.py',
                'bridge/sharpcap_control.py', 'bridge/sharpcap.py',
                'bridge/observing.py', 'bridge/observing_panel.html',
                'bridge/live_annotation.html', 'scripts/sharpcap_start.py',
                'scripts/sharpcap_observing_start.py', 'scripts/start_gateway.ps1',
                'scripts/start_observing_gateway.ps1',
                'bridge/catalog_data/star_names_sources.md',
                'tests/test_control_package.py'):
            self.assertIn(required, targets)
        self.assertEqual(len(targets), len(entries))

    def test_built_package_is_control_default_with_observing_disabled(self):
        entries = builder.parse_manifest(builder.DEFAULT_MANIFEST)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / builder.PACKAGE_NAME
            built, zip_path, manifest = builder.write_package(
                entries, ROOT, out, builder.PACKAGE_VERSION, builder.DEFAULT_MANIFEST)
            self.assertEqual(built.name, 'TouchUI-for-SharpCap')
            self.assertTrue(zip_path.is_file())
            self.assertEqual(manifest['package'], 'TouchUI for SharpCap')
            self.assertEqual(manifest['edition'], 'control')
            self.assertEqual(manifest['default_entry'], 'control')
            self.assertEqual(manifest['distribution_status'], 'internal-acceptance-only')
            self.assertEqual(manifest['observing'], {
                'included': True, 'enabled_by_default': False,
                'experimental': True, 'supported': False,
                'manual_entry': 'scripts/start_observing_gateway.ps1'})
            self.assertEqual(manifest['build_markers'], {
                'gateway': 'pockethc-control-20261216e',
                'adapter': 'pockethc-adapter-20261216e',
                'observing_gateway': 'internal-observing-20261216e',
                'observing_adapter': 'sharpcap-features-20261216e'})
            self.assertEqual(manifest['source_manifest'], 'packaging/package-files.txt')
            self.assertTrue(any('Field validation pending' in item for item in manifest['blockers']))
            saved = json.loads((built / 'release-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['files'], manifest['files'])
            scan = json.loads((built / 'release-scan.json').read_text(encoding='utf-8'))
            self.assertEqual(scan['issues'], [])
            edition = (built / 'bridge' / 'edition.py').read_text(encoding='utf-8')
            self.assertIn("OBSERVING = False", edition)
            self.assertIn("OBSERVING_EXPERIMENTAL = True", edition)
            self.assertIn("OBSERVING_SUPPORTED = False", edition)
            readme = (built / 'README.md').read_text(encoding='utf-8')
            self.assertIn('实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索', readme)
            self.assertTrue((built / 'scripts' / 'sharpcap_observing_start.py').is_file())


if __name__ == '__main__':
    unittest.main()
