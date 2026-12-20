#!/usr/bin/env python3
"""Build the deterministic unified TouchUI for SharpCap product package.

Reads the release manifest in packaging/package-files.txt, copies the listed
single-codebase files (default Control entry plus experimental Observing
modules included but disabled by default) into a newly created output
directory, writes release metadata/checksums, and creates a ZIP archive.  It
never removes an existing user directory: an occupied output path gets a
fresh sibling staging directory instead.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / 'packaging' / 'package-files.txt'
PACKAGE_NAME = 'TouchUI-for-SharpCap'
PACKAGE_DISPLAY_NAME = 'TouchUI for SharpCap'
PACKAGE_VERSION = '0.1.0-preview-20261220b'
ZIP_TIMESTAMP = (2026, 12, 15, 0, 0, 0)
DISTRIBUTION_STATUS = 'public-preview'
KNOWN_LIMITATIONS = [
    'Public preview known limitations: real-camera PNG/FITS still capture and AVI/SER recording, temperature/cooling, electric-focuser, Live Stacking active-session and SharpCap shortcut (target name, night mode, keep-awake, native live view) field validation, broader mount models/modes/firmware and connection/reconnection edge cases, long-running camera, explicit Solve + Sync on real sky and broader optics, physical iPhone Safari background/lock-screen/offline-stop and preview recovery, and unsigned Windows installer (SmartScreen warning).',
]
FORBIDDEN_SUFFIXES = ('.pyc', '.pyo', '.png', '.jpg', '.jpeg', '.gif', '.bmp',
                      '.webp', '.pdf', '.log', '.pem', '.key', '.pfx', '.p12',
                      '.exe', '.dll', '.db', '.sqlite', '.zip')
FORBIDDEN_NAMES = {'token', 'settings.json', '.env', '.DS_Store'}


def parse_manifest(manifest_path):
    entries = []
    seen_targets = set()
    for line_number, raw in enumerate(manifest_path.read_text(encoding='utf-8').splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if '=>' not in line:
            raise ValueError('%s:%d: expected "source => target"' % (manifest_path, line_number))
        source_text, target_text = [part.strip() for part in line.split('=>', 1)]
        for label, text in (('source', source_text), ('target', target_text)):
            path = Path(text)
            if not text or path.is_absolute() or any(part in ('..', '') for part in path.parts):
                raise ValueError('%s:%d: unsafe %s path %r' % (
                    manifest_path, line_number, label, text))
            if any(part.startswith('.') for part in path.parts):
                raise ValueError('%s:%d: hidden %s path is not allowed: %r' % (
                    manifest_path, line_number, label, text))
        if target_text in seen_targets:
            raise ValueError('%s:%d: duplicate target %r' % (
                manifest_path, line_number, target_text))
        seen_targets.add(target_text)
        entries.append((source_text, target_text))
    if not entries:
        raise ValueError('Package file manifest is empty')
    return entries


def _check_no_symlink(root, relative_text):
    current = root
    for part in Path(relative_text).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symlink is not allowed in package source: %s' % relative_text)


def validate_sources(entries, root):
    resolved_root = root.resolve()
    validated = []
    for source_text, target_text in entries:
        _check_no_symlink(root, source_text)
        source = root / source_text
        try:
            resolved = source.resolve(strict=True)
        except OSError:
            raise ValueError('Missing required package file: %s' % source_text)
        try:
            resolved.relative_to(resolved_root)
        except ValueError:
            raise ValueError('Source escapes repository root: %s' % source_text)
        if not resolved.is_file():
            raise ValueError('Required package entry is not a file: %s' % source_text)
        validated.append((source_text, target_text, resolved))
    return validated


def _choose_output(out_arg, root):
    out = Path(out_arg)
    if not out.is_absolute():
        out = root / out
    out = out.resolve()
    if out.exists():
        if out.is_file():
            raise ValueError('Output path exists and is a file: %s' % out)
        if any(out.iterdir()):
            stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime())
            candidate = out.with_name('%s-staging-%s-%s' % (
                out.name, stamp, uuid.uuid4().hex[:6]))
            print('Output path already exists and is not empty; using new staging directory: %s' %
                  candidate.name)
            out = candidate
    if out.exists() and any(out.iterdir()):
        raise ValueError('Refusing to reuse non-empty output directory: %s' % out)
    return out


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _build_marker(text, name):
    match = re.search(r"^%s\s*=\s*'([^']+)'" % re.escape(name), text, re.MULTILINE)
    return match.group(1) if match else None


def scan_package(stage, root):
    issues = []
    checked = 0
    root_text = str(root.resolve())
    absolute_pattern = re.compile(r'/(?:Users|home)/[^/\s"\']+/')
    for path in sorted(stage.rglob('*')):
        if path.is_dir():
            continue
        checked += 1
        relative = path.relative_to(stage).as_posix()
        parts = path.relative_to(stage).parts
        if any(part.startswith('.') for part in parts):
            issues.append({'path': relative, 'type': 'hidden_path'})
        if any(part in FORBIDDEN_NAMES for part in parts):
            issues.append({'path': relative, 'type': 'credential_or_local_state_name'})
        readme_png = (relative.startswith('assets/readme/')
                      and path.suffix.lower() == '.png')
        if path.suffix.lower() in FORBIDDEN_SUFFIXES and not readme_png:
            issues.append({'path': relative, 'type': 'forbidden_file_type'})
        if readme_png and path.read_bytes()[:8] != b'\x89PNG\r\n\x1a\n':
            issues.append({'path': relative, 'type': 'invalid_readme_screenshot'})
        if path.is_symlink():
            issues.append({'path': relative, 'type': 'symlink'})
            continue
        if path.suffix.lower() in ('.gz',):
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        if root_text and root_text in text:
            issues.append({'path': relative, 'type': 'local_workspace_path'})
        if absolute_pattern.search(text):
            issues.append({'path': relative, 'type': 'local_home_path'})
        if '192.168.100.' in text or 'QYCB22036' in text:
            issues.append({'path': relative, 'type': 'environment_address_or_host'})
    return {'checked_files': checked, 'issues': issues}


def write_package(entries, root, out, version, manifest_path):
    validated = validate_sources(entries, root)
    out = _choose_output(out, root)
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = out.parent / ('.%s.building-%s' % (out.name, uuid.uuid4().hex[:8]))
    stage.mkdir()
    try:
        for source_text, target_text, resolved in validated:
            target = stage / target_text
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(resolved, target)
            target.chmod(0o644)
        files = []
        for path in sorted(stage.rglob('*')):
            if path.is_dir():
                continue
            relative = path.relative_to(stage).as_posix()
            files.append({'path': relative, 'sha256': _sha256(path),
                          'size': path.stat().st_size})
        gateway_build = _build_marker(
            (stage / 'bridge' / 'gateway_control.py').read_text(encoding='utf-8'),
            'GATEWAY_BUILD')
        adapter_build = _build_marker(
            (stage / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8'),
            'ADAPTER_BUILD')
        observing_gateway_build = _build_marker(
            (stage / 'bridge' / 'gateway.py').read_text(encoding='utf-8'),
            'GATEWAY_BUILD')
        observing_adapter_build = _build_marker(
            (stage / 'bridge' / 'observing.py').read_text(encoding='utf-8'),
            'ADAPTER_BUILD')
        manifest = {
            'package': PACKAGE_DISPLAY_NAME,
            'version': version,
            'edition': 'control',
            'default_entry': 'control',
            'observing': {
                'included': True,
                'enabled_by_default': False,
                'experimental': True,
                'supported': False,
                'manual_entry': 'scripts/start_observing_gateway.ps1',
            },
            'distribution_status': DISTRIBUTION_STATUS,
            'build_markers': {
                'gateway': gateway_build,
                'adapter': adapter_build,
                'observing_gateway': observing_gateway_build,
                'observing_adapter': observing_adapter_build,
            },
            'source_manifest': 'packaging/package-files.txt',
            'rebuild': 'python tools/build_package.py --out <fresh-directory>',
            'known_limitations': KNOWN_LIMITATIONS,
            'files': files,
        }
        (stage / 'release-manifest.json').write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + '\n',
            encoding='utf-8')
        scan = scan_package(stage, root)
        (stage / 'release-scan.json').write_text(
            json.dumps(scan, indent=2, ensure_ascii=False, sort_keys=True) + '\n',
            encoding='utf-8')
        if scan['issues']:
            summary = ', '.join('%s (%s)' % (item['path'], item['type'])
                                for item in scan['issues'])
            raise ValueError('Package scan failed: ' + summary)
        checksum_lines = []
        for path in sorted(stage.rglob('*')):
            if path.is_dir() or path.name == 'SHA256SUMS':
                continue
            relative = path.relative_to(stage).as_posix()
            checksum_lines.append('%s  %s' % (_sha256(path), relative))
        (stage / 'SHA256SUMS').write_text('\n'.join(checksum_lines) + '\n', encoding='utf-8')
        if out.exists():
            if any(out.iterdir()):
                raise ValueError('Refusing to overwrite non-empty output directory: %s' % out)
            out.rmdir()
        stage.rename(out)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    zip_path = out.parent / (out.name + '.zip')
    if zip_path.exists():
        zip_path = out.parent / ('%s-%s.zip' % (out.name, uuid.uuid4().hex[:6]))
    temp_zip = out.parent / ('.%s.zip.building-%s' % (out.name, uuid.uuid4().hex[:8]))
    try:
        with zipfile.ZipFile(temp_zip, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(out.rglob('*')):
                if path.is_dir():
                    continue
                relative = path.relative_to(out).as_posix()
                info = zipfile.ZipInfo('%s/%s' % (out.name, relative), date_time=ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100644 & 0xFFFF) << 16
                archive.writestr(info, path.read_bytes())
        temp_zip.rename(zip_path)
    except Exception:
        try:
            temp_zip.unlink()
        except OSError:
            pass
        raise
    return out, zip_path, manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default=str(ROOT / 'dist' / PACKAGE_NAME),
                        help='fresh output directory (existing non-empty paths get a new staging sibling)')
    parser.add_argument('--manifest', default=str(DEFAULT_MANIFEST))
    parser.add_argument('--version', default=PACKAGE_VERSION)
    parser.add_argument('--zip', action='store_true', help='kept for compatibility; ZIP is always built')
    args = parser.parse_args(argv)
    try:
        entries = parse_manifest(Path(args.manifest))
        out, zip_path, manifest = write_package(entries, ROOT, Path(args.out),
                                                args.version, Path(args.manifest))
    except ValueError as error:
        print('BUILD FAILED: %s' % error, file=sys.stderr)
        return 1
    print('Built %s (%d files)' % (out, len(manifest['files'])))
    print('ZIP %s' % zip_path)
    print('Distribution status: %s' % manifest['distribution_status'])
    print('Known limitations: %s' % '; '.join(manifest['known_limitations']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
