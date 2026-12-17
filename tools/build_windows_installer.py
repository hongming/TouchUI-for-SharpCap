#!/usr/bin/env python3
"""Build the per-user TouchUI for SharpCap Windows installer with Inno Setup (ISCC).

This script stages a clean unified product package, stages a trimmed copy of the
CPython runtime (including Tcl/Tk/tkinter) under runtime/python, stages a copy
of packaging/windows/TouchUI-for-SharpCap.iss with the package version inserted, invokes
ISCC.exe, and copies the resulting setup executable to dist/. It never
installs the application or modifies the registry.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import build_package as package_builder

DEFAULT_ISS = ROOT / 'packaging' / 'windows' / 'TouchUI-for-SharpCap.iss'
DEFAULT_ISCC_CANDIDATES = (
    Path(r'C:\Program Files\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files (x86)\Inno Setup 7\ISCC.exe'),
    Path(r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'),
)


def find_iscc(explicit=None):
    candidates = [explicit, os.environ.get('ISCC_EXE')] + list(DEFAULT_ISCC_CANDIDATES)
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def version_info_version(version):
    """Return a 4-part numeric FileVersion for an AppVersion string."""
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)', str(version))
    if not match:
        raise ValueError('Version must start with numeric major.minor.patch: %r' % (version,))
    return '%d.%d.%d.0' % tuple(int(part) for part in match.groups())


def render_iss(iss_text, version):
    """Insert AppVersion and VersionInfoVersion into the installer script."""
    replacements = {
        r'^\s*#define\s+AppVersion\s+"[^"]*"': '#define AppVersion "%s"' % version,
        r'^\s*#define\s+VersionInfoVersion\s+"[^"]*"': (
            '#define VersionInfoVersion "%s"' % version_info_version(version)),
    }
    rendered = iss_text
    for pattern, replacement in replacements.items():
        rendered, count = re.subn(pattern, replacement, rendered, count=1, flags=re.MULTILINE)
        if count != 1:
            raise ValueError('Installer script is missing expected define: %s' % pattern)
    return rendered


RUNTIME_LIB_EXCLUDED_PARTS = {
    'site-packages', 'test', 'tests', 'idlelib', 'ensurepip', 'turtledemo',
    '__pycache__',
}
RUNTIME_DLL_EXCLUDED_SUFFIXES = {'.pyc', '.pyo', '.pdb', '.lib', '.exp'}
RUNTIME_TCL_EXCLUDED_SUFFIXES = {'.pyc', '.pyo', '.pdb', '.lib', '.sh'}


def default_runtime_dir():
    """Return the build interpreter's installation directory on Windows."""
    override = os.environ.get('POCKETHC_PYTHON_RUNTIME')
    if override:
        return Path(override)
    if os.name == 'nt':
        return Path(sys.base_prefix)
    return None


def validate_python_runtime(source):
    """Check that source looks like a full Windows CPython install with tkinter."""
    source = Path(source)
    if not source.is_dir():
        raise ValueError('Python runtime directory not found: %s' % source)
    required = ('python.exe', 'pythonw.exe', 'LICENSE.txt',
                'Lib/os.py', 'Lib/tkinter/__init__.py', 'DLLs/_tkinter.pyd')
    missing = [name for name in required if not (source / name).is_file()]
    if not any(re.match(r'^python3\d+\.dll$', item.name)
               for item in source.glob('python*.dll')):
        missing.append('python3XX.dll')
    for pattern, label in (
            ('tcl8*t.dll', 'DLLs/tcl8*t.dll'),
            ('tk8*t.dll', 'DLLs/tk8*t.dll')):
        if not list((source / 'DLLs').glob(pattern)):
            missing.append(label)
    if not list((source / 'tcl').glob('tcl8.*/init.tcl')):
        missing.append('tcl/tcl8.*/init.tcl')
    if not list((source / 'tcl').glob('tk8.*/tk.tcl')):
        missing.append('tcl/tk8.*/tk.tcl')
    if missing:
        raise ValueError('Invalid Python runtime directory %s; missing: %s' % (
            source, ', '.join(missing)))
    return source


def stage_python_runtime(source, target):
    """Copy a trimmed relocatable CPython+tcl/tk runtime into target."""
    source = validate_python_runtime(source)
    target = Path(target)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)
    copied = 0

    def copy_file(relative):
        nonlocal copied
        src = source / relative
        dst = target / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        dst.chmod(0o644)
        copied += 1

    for item in sorted(source.iterdir()):
        if not item.is_file():
            continue
        lower = item.name.lower()
        if (lower in ('python.exe', 'pythonw.exe', 'license.txt') or
                re.match(r'^(python\d*|vcruntime\d+.*)\.dll$', lower)):
            copy_file(Path(item.name))

    for item in sorted((source / 'DLLs').rglob('*')):
        if not item.is_file():
            continue
        relative = item.relative_to(source)
        lower = item.name.lower()
        if any(part == '__pycache__' for part in relative.parts):
            continue
        if item.suffix.lower() in RUNTIME_DLL_EXCLUDED_SUFFIXES:
            continue
        if lower == 'python_lib.cat':
            continue
        if '_test' in lower and lower.endswith('.pyd'):
            continue
        copy_file(relative)

    for item in sorted((source / 'Lib').rglob('*')):
        if not item.is_file():
            continue
        relative = item.relative_to(source)
        if any(part in RUNTIME_LIB_EXCLUDED_PARTS for part in relative.parts):
            continue
        if item.suffix.lower() in ('.pyc', '.pyo', '.pdb'):
            continue
        copy_file(relative)

    for item in sorted((source / 'tcl').rglob('*')):
        if not item.is_file():
            continue
        relative = item.relative_to(source)
        if any(part.lower() == 'nmake' for part in relative.parts):
            continue
        if item.suffix.lower() in RUNTIME_TCL_EXCLUDED_SUFFIXES:
            continue
        copy_file(relative)

    total_bytes = sum(path.stat().st_size for path in target.rglob('*') if path.is_file())
    versioned_dll = sorted(
        path.name for path in (source).glob('python3*.dll')
        if re.match(r'^python3\d+\.dll$', path.name))
    return {
        'source': str(source),
        'target': str(target),
        'files': copied,
        'bytes': total_bytes,
        'python_dll': versioned_dll[0] if versioned_dll else None,
    }


def _copy_clean_tree(source, target):
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo', '.DS_Store')
    shutil.copytree(Path(source), Path(target), ignore=ignore)


def prepare_build_root(build_root, iss_path, version, source_dir=None, runtime_dir=None):
    """Stage clean unified product package, Python runtime and installer script under build_root."""
    build_root = Path(build_root)
    dist_dir = build_root / 'dist'
    package_dir = dist_dir / package_builder.PACKAGE_NAME
    windows_dir = build_root / 'packaging' / 'windows'
    windows_dir.mkdir(parents=True, exist_ok=True)
    if source_dir is None:
        entries = package_builder.parse_manifest(package_builder.DEFAULT_MANIFEST)
        out, _zip_path, manifest = package_builder.write_package(
            entries, ROOT, package_dir, version, package_builder.DEFAULT_MANIFEST)
        package_dir = out
        file_count = len(manifest['files'])
    else:
        source = Path(source_dir).resolve()
        if not source.is_dir():
            raise ValueError('Product package source directory not found: %s' % source)
        _copy_clean_tree(source, package_dir)
        manifest_path = package_dir / 'release-manifest.json'
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if manifest.get('version') != version:
                raise ValueError('Package manifest version %r does not match %r' % (
                    manifest.get('version'), version))
        file_count = sum(1 for item in package_dir.rglob('*') if item.is_file())
    required = ('README.md', 'README.zh-CN.md', 'README.zh-TW.md',
                'AGENTS.md', 'CONTRIBUTING.md', 'SECURITY.md', 'pytest.ini',
                'LICENSE', 'THIRD_PARTY_NOTICES.md',
                'bridge/gateway_control.py', 'bridge/gateway.py', 'bridge/observing.py',
                'bridge/observing_panel.html', 'scripts/windows_launcher.py',
                'scripts/launcher_i18n.py', 'scripts/launcher_theme.py',
                'scripts/launcher_widgets.py', 'scripts/launcher_ui.py',
                'scripts/windows_prepare.py', 'scripts/sharpcap_start.py',
                'scripts/sharpcap_observing_start.py', 'scripts/start_gateway.ps1',
                'scripts/start_observing_gateway.ps1',
                'docs/QUICK_START.md', 'docs/MOBILE_CONNECTION.md',
                'docs/COMPATIBILITY.md', 'docs/TROUBLESHOOTING.md',
                'docs/SECURITY.md', 'docs/ARCHITECTURE.md', 'docs/DEVELOPMENT.md',
                'docs/OBSERVING_EXPERIMENTAL.md', 'docs/RELEASE_REVIEW.md')
    missing = [name for name in required if not (package_dir / name).is_file()]
    if missing:
        raise ValueError('Product package is missing required files: %s' % ', '.join(missing))
    runtime_source = Path(runtime_dir) if runtime_dir else default_runtime_dir()
    if runtime_source is None:
        raise ValueError('Python runtime directory is required; pass runtime_dir or --runtime-dir')
    runtime_info = stage_python_runtime(runtime_source, package_dir / 'runtime' / 'python')
    for required_runtime in ('python.exe', 'pythonw.exe'):
        if not (package_dir / 'runtime' / 'python' / required_runtime).is_file():
            raise ValueError('Staged runtime is missing %s' % required_runtime)
    iss_text = Path(iss_path).read_text(encoding='utf-8-sig')
    staged_iss = windows_dir / 'TouchUI-for-SharpCap.iss'
    staged_iss.write_text(render_iss(iss_text, version), encoding='utf-8-sig')
    return {
        'build_root': build_root,
        'package_dir': package_dir,
        'iss_path': staged_iss,
        'output_dir': dist_dir,
        'expected_exe': dist_dir / ('%s-Setup-%s.exe' % (package_builder.PACKAGE_NAME, version)),
        'file_count': file_count,
        'runtime': runtime_info,
    }


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def build_installer(version=None, iscc=None, source_dir=None, out_dir=None,
                    runtime_dir=None, verbose=True):
    version = version or package_builder.PACKAGE_VERSION
    iscc_path = find_iscc(iscc)
    if iscc_path is None:
        raise ValueError('ISCC.exe was not found; pass --iscc or set ISCC_EXE')
    with tempfile.TemporaryDirectory(prefix='pockethc-installer-') as temporary:
        staged = prepare_build_root(Path(temporary) / 'build', DEFAULT_ISS, version,
                                    source_dir=source_dir, runtime_dir=runtime_dir)
        command = [str(iscc_path), str(staged['iss_path']), '/Qp']
        if verbose:
            print('ISCC: %s' % iscc_path)
            print('Package files: %d' % staged['file_count'])
            print('Runtime files: %d (%.1f MB)' % (
                staged['runtime']['files'], staged['runtime']['bytes'] / (1024 * 1024)))
        result = subprocess.run(command, cwd=str(staged['build_root']),
                                capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=300)
        if result.stdout and verbose:
            print(result.stdout.rstrip())
        if result.stderr and verbose:
            print(result.stderr.rstrip(), file=sys.stderr)
        if result.returncode != 0:
            raise RuntimeError('ISCC failed with exit code %d' % result.returncode)
        exe = staged['expected_exe']
        if not exe.is_file():
            raise RuntimeError('ISCC succeeded but expected installer is missing: %s' % exe)
        destination_dir = Path(out_dir or (ROOT / 'dist')).resolve()
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / exe.name
        shutil.copyfile(exe, destination)
        checksum = sha256_file(destination)
        checksum_path = destination.with_name(destination.name + '.sha256')
        checksum_path.write_text('%s  %s\n' % (checksum, destination.name), encoding='ascii')
        report = {
            'ok': True,
            'installer': str(destination),
            'sha256': checksum,
            'size': destination.stat().st_size,
            'version': version,
            'per_user': True,
            'iscc': str(iscc_path),
            'package_files': staged['file_count'],
            'runtime': staged['runtime'],
            'checksum_file': str(checksum_path),
        }
        if verbose:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default=package_builder.PACKAGE_VERSION)
    parser.add_argument('--iscc', default=None, help='Path to Inno Setup ISCC.exe')
    parser.add_argument('--source-dir', default=None,
                        help='Use an existing unified package directory instead of rebuilding')
    parser.add_argument('--runtime-dir', default=None,
                        help='Full Windows CPython install directory with tkinter '
                             '(default: current Windows interpreter)')
    parser.add_argument('--out-dir', default=str(ROOT / 'dist'))
    args = parser.parse_args(argv)
    try:
        build_installer(version=args.version, iscc=args.iscc,
                        source_dir=args.source_dir, out_dir=args.out_dir,
                        runtime_dir=args.runtime_dir)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print('INSTALLER BUILD FAILED: %s' % error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
