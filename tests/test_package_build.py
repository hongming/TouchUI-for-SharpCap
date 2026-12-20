"""Unified product package manifest and build metadata checks (no ISCC)."""
import json
import re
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
                'LICENSE', 'README.md', 'README.zh-CN.md', 'README.zh-TW.md',
                'AGENTS.md', 'CONTRIBUTING.md', 'SECURITY.md', 'pytest.ini',
                'THIRD_PARTY_NOTICES.md', 'assets/pockethc.svg',
                'assets/readme/control-desktop.png', 'assets/readme/control-mobile.png',
                'assets/readme/control-login.png', 'assets/readme/observing-experimental.png',
                'assets/readme/field-pc-plate-solve.png',
                'assets/readme/field-mobile-liveview.png',
                'docs/README.md', 'docs/developer/first-change.md', 'docs/project/field-tests.md',
                'docs/QUICK_START.md', 'docs/MOBILE_CONNECTION.md',
                'docs/COMPATIBILITY.md', 'docs/TROUBLESHOOTING.md',
                'docs/SECURITY.md', 'docs/ARCHITECTURE.md', 'docs/DEVELOPMENT.md',
                'docs/OBSERVING_EXPERIMENTAL.md', 'docs/RELEASE_REVIEW.md',
                'bridge/edition.py', 'bridge/gateway_control.py', 'bridge/gateway.py',
                'bridge/livestack.py', 'tests/test_livestack.py',
                'bridge/sharpcap_control.py', 'bridge/sharpcap.py',
                'bridge/observing.py', 'bridge/observing_panel.html',
                'bridge/live_annotation.html', 'scripts/sharpcap_start.py',
                'scripts/sharpcap_observing_start.py', 'scripts/start_gateway.ps1',
                'scripts/start_observing_gateway.ps1',
                'scripts/native_console.py',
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
            self.assertEqual(manifest['distribution_status'], 'public-preview')
            self.assertEqual(manifest['observing'], {
                'included': True, 'enabled_by_default': False,
                'experimental': True, 'supported': False,
                'manual_entry': 'scripts/start_observing_gateway.ps1'})
            self.assertEqual(manifest['build_markers'], {
                'gateway': 'touchui-control-20261220g',
                'adapter': 'touchui-adapter-20261220b',
                'observing_gateway': 'internal-observing-20261216e',
                'observing_adapter': 'sharpcap-features-20261216f'})
            self.assertEqual(manifest['source_manifest'], 'packaging/package-files.txt')
            self.assertTrue(any('Public preview known limitations' in item
                                for item in manifest['known_limitations']))
            saved = json.loads((built / 'release-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['files'], manifest['files'])
            scan = json.loads((built / 'release-scan.json').read_text(encoding='utf-8'))
            self.assertEqual(scan['issues'], [])
            edition = (built / 'bridge' / 'edition.py').read_text(encoding='utf-8')
            self.assertIn("OBSERVING = False", edition)
            self.assertIn("OBSERVING_EXPERIMENTAL = True", edition)
            self.assertIn("OBSERVING_SUPPORTED = False", edition)
            readme = (built / 'README.md').read_text(encoding='utf-8')
            self.assertIn('Experimental · unfinished · unsupported · no stability guarantee · manual exploration only', readme)
            self.assertIn('not affiliated with or endorsed by SharpCap', readme)
            self.assertIn('## About this project', readme)
            self.assertIn('extensive use of AI coding tools', readme)
            self.assertNotIn('internal-acceptance-only', readme)
            self.assertNotIn('build e', readme)
            self.assertIn('实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索',
                          (built / 'README.zh-CN.md').read_text(encoding='utf-8'))
            self.assertIn('實驗性功能 · 未完成 · 不受支援 · 不保證穩定性 · 僅供手動探索',
                          (built / 'README.zh-TW.md').read_text(encoding='utf-8'))
            self.assertIn('Experimental · unfinished · unsupported · no stability guarantee · manual exploration only',
                          (built / 'docs' / 'OBSERVING_EXPERIMENTAL.md').read_text(encoding='utf-8'))
            self.assertIn('public-preview',
                          (built / 'docs' / 'RELEASE_REVIEW.md').read_text(encoding='utf-8'))
            for name in ('README.md', 'README.zh-CN.md', 'README.zh-TW.md'):
                localized = (built / name).read_text(encoding='utf-8')
                self.assertIn('src="assets/pockethc.svg"', localized, name)
                for shot in ('control-desktop.png', 'control-mobile.png',
                             'field-pc-plate-solve.png', 'field-mobile-liveview.png'):
                    self.assertIn('assets/readme/' + shot, localized, (name, shot))
            for page in [*built.glob('README*.md'), *(built / 'docs').rglob('*.md')]:
                for link in re.findall(r'(?:\]\(|src=")([^)"\s]+)', page.read_text(encoding='utf-8')):
                    if link.startswith(('https://', 'http://', '#')):
                        continue
                    target = (page.parent / link.split('#')[0]).resolve()
                    self.assertTrue(target.is_relative_to(built.resolve()) and target.exists(), (page, link))
            self.assertTrue((built / 'scripts' / 'sharpcap_observing_start.py').is_file())
            self.assertIn('testpaths = tests',
                          (built / 'pytest.ini').read_text(encoding='utf-8'))
            self.assertIn('Hardware Safety', (built / 'AGENTS.md').read_text(encoding='utf-8'))
            self.assertIn('Reporting a vulnerability',
                          (built / 'SECURITY.md').read_text(encoding='utf-8'))
            self.assertIn('Pull request expectations',
                          (built / 'CONTRIBUTING.md').read_text(encoding='utf-8'))

    def test_repository_automation_files_are_present(self):
        for template in ('bug_report.yml', 'hardware_compatibility.yml',
                         'feature_request.yml'):
            path = ROOT / '.github' / 'ISSUE_TEMPLATE' / template
            text = path.read_text(encoding='utf-8')
            self.assertIn('name:', text, template)
            self.assertIn('body:', text, template)
            self.assertIn('required: true', text, template)
        workflow = (ROOT / '.github' / 'workflows' / 'tests.yml').read_text(encoding='utf-8')
        self.assertIn('python3-pytest', workflow)
        self.assertIn('python -m pytest -q', workflow)
        self.assertIn('tools/control_behavior_test.py', workflow)
        self.assertIn('unittest discover -s tests -t tests -q', workflow)


if __name__ == '__main__':
    unittest.main()
