"""Per-user Inno Setup installer preparation checks (no ISCC required)."""
import json
import tempfile
import unittest
from pathlib import Path

from tools import build_package as package_builder
from tools import build_windows_installer as installer

ROOT = Path(__file__).resolve().parents[1]
ISS_PATH = ROOT / 'packaging' / 'windows' / 'TouchUI-for-SharpCap.iss'


def make_fake_runtime(root):
    """Create the minimum layout validate_python_runtime expects."""
    runtime = Path(root) / 'python'
    files = (
        'python.exe', 'pythonw.exe', 'python3.dll', 'python313.dll',
        'vcruntime140.dll', 'vcruntime140_1.dll', 'LICENSE.txt', 'NEWS.txt',
        'Lib/os.py', 'Lib/tkinter/__init__.py', 'Lib/site-packages/big.py',
        'Lib/test/test_os.py', 'Lib/tkinter/test/test_tk.py',
        'Lib/idlelib/idle.py', 'Lib/ensurepip/__init__.py',
        'Lib/__pycache__/os.cpython-313.pyc',
        'DLLs/_tkinter.pyd', 'DLLs/tcl86t.dll', 'DLLs/tk86t.dll',
        'DLLs/_testcapi.pyd', 'DLLs/python_lib.cat', 'DLLs/readme.pdb',
        'tcl/tcl8.6/init.tcl', 'tcl/tk8.6/tk.tcl',
        'tcl/tk8.6/license.terms', 'tcl/tcl86t.lib', 'tcl/tclConfig.sh',
        'tcl/nmake/rules.vc',
    )
    for relative in files:
        path = runtime / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x')
    return runtime


class WindowsInstallerScriptTests(unittest.TestCase):
    def test_inno_script_is_per_user_and_versioned(self):
        text = ISS_PATH.read_text(encoding='utf-8-sig')
        for needle in (
                'AppId={{9D3C4F1A-7E52-4B6A-8C71-2F0B5E6D4A93}',
                'PrivilegesRequired=lowest',
                r'DefaultDirName={localappdata}\Programs\PocketHC',
                r'DefaultGroupName=TouchUI for SharpCap',
                r'AppName=TouchUI for SharpCap',
                r'OutputBaseFilename=TouchUI-for-SharpCap-Setup-{#AppVersion}',
                'UsePreviousGroup=no',
                'DisableProgramGroupPage=yes',
                'UsePreviousAppDir=yes',
                'ArchitecturesAllowed=x64compatible',
                'CloseApplications=no',
                'RestartApplications=no',
                'ChangesEnvironment=no',
                'LicenseFile={#SourceDir}\\LICENSE',
                r'Name: "{userprograms}\TouchUI for SharpCap\TouchUI for SharpCap"',
                r'Name: "{userdesktop}\TouchUI for SharpCap"',
                r'Filename: "{app}\runtime\python\python.exe"',
                r'Parameters: "-B ""{app}\scripts\windows_prepare.py"""',
                '[UninstallDelete]',
                'Type: filesandordirs; Name: "{app}"',
                'windows_launcher.cmd',
                'windows_one_click.cmd',
                'AppPublisherURL=https://github.com/hongming/TouchUI-for-SharpCap',
                'AppSupportURL=https://github.com/hongming/TouchUI-for-SharpCap/issues',
                'AppUpdatesURL=https://github.com/hongming/TouchUI-for-SharpCap/releases',
                'SetupIconFile={#SourceDir}\\assets\\pockethc.ico',
                'IconFilename: "{app}\\assets\\pockethc.ico"'):
            self.assertIn(needle, text)
        self.assertNotIn('PythonPrerequisiteReady', text)
        self.assertNotIn('where pythonw', text)
        self.assertNotIn('python -B', text)
        self.assertNotIn('[Code]', text)
        self.assertIn('#define AppVersion "%s"' % package_builder.PACKAGE_VERSION, text)

    def test_version_defines_render_from_package_version(self):
        text = ISS_PATH.read_text(encoding='utf-8-sig')
        version = '1.2.3-preview-test'
        rendered = installer.render_iss(text, version)
        self.assertIn('#define AppVersion "1.2.3-preview-test"', rendered)
        self.assertIn('#define VersionInfoVersion "1.2.3.0"', rendered)
        self.assertEqual(installer.version_info_version('0.1.0-preview-20261215'),
                         '0.1.0.0')
        with self.assertRaises(ValueError):
            installer.version_info_version('preview')

    def test_prepare_build_root_stages_clean_package_runtime_and_script(self):
        version = package_builder.PACKAGE_VERSION
        with tempfile.TemporaryDirectory() as directory:
            runtime_dir = make_fake_runtime(Path(directory) / 'source')
            staged = installer.prepare_build_root(
                Path(directory) / 'build', ISS_PATH, version,
                runtime_dir=runtime_dir)
            self.assertTrue(staged['package_dir'].is_dir())
            self.assertTrue((staged['package_dir'] / 'bridge' / 'gateway_control.py').is_file())
            self.assertTrue((staged['package_dir'] / 'assets' / 'pockethc.ico').is_file())
            self.assertTrue(staged['iss_path'].is_file())
            self.assertIn('#define AppVersion "%s"' % version,
                          staged['iss_path'].read_text(encoding='utf-8-sig'))
            self.assertEqual(staged['expected_exe'].name,
                             'TouchUI-for-SharpCap-Setup-%s.exe' % version)
            self.assertEqual(staged['package_dir'].name, package_builder.PACKAGE_NAME)
            self.assertFalse(list(staged['package_dir'].rglob('__pycache__')))
            manifest = json.loads(
                (staged['package_dir'] / 'release-manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['edition'], 'control')
            self.assertEqual(manifest['distribution_status'], 'public-preview')
            runtime_out = staged['package_dir'] / 'runtime' / 'python'
            for relative in (
                    'python.exe', 'pythonw.exe', 'python313.dll', 'vcruntime140.dll',
                    'LICENSE.txt', 'Lib/os.py', 'Lib/tkinter/__init__.py',
                    'DLLs/_tkinter.pyd', 'DLLs/tcl86t.dll', 'DLLs/tk86t.dll',
                    'tcl/tcl8.6/init.tcl', 'tcl/tk8.6/tk.tcl',
                    'tcl/tk8.6/license.terms'):
                self.assertTrue((runtime_out / relative).is_file(), relative)
            for excluded in (
                    'NEWS.txt', 'Lib/site-packages/big.py', 'Lib/test/test_os.py',
                    'Lib/tkinter/test/test_tk.py', 'Lib/idlelib/idle.py',
                    'Lib/ensurepip/__init__.py', 'DLLs/_testcapi.pyd',
                    'DLLs/python_lib.cat', 'tcl/nmake/rules.vc',
                    'tcl/tcl86t.lib', 'tcl/tclConfig.sh'):
                self.assertFalse((runtime_out / excluded).exists(), excluded)
            self.assertFalse(list(runtime_out.rglob('*.pyc')))
            self.assertGreater(staged['runtime']['files'], 10)
            self.assertGreater(staged['runtime']['bytes'], 0)
            self.assertEqual(staged['runtime']['python_dll'], 'python313.dll')
            # Package manifest and checksums stay focused on package files.
            self.assertNotIn('runtime/python/python.exe', json.dumps(manifest))

    def test_invalid_runtime_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'python'
            runtime.mkdir()
            (runtime / 'python.exe').write_bytes(b'x')
            with self.assertRaises(ValueError) as context:
                installer.stage_python_runtime(runtime, Path(directory) / 'out')
            self.assertIn('Invalid Python runtime directory', str(context.exception))


if __name__ == '__main__':
    unittest.main()
