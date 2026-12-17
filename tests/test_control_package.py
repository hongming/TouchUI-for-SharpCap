"""Independent tests shipped with the unified TouchUI for SharpCap package.

Run from the unpacked package root:
    python -m unittest discover -s tests -t tests -q
No internal source directory, real Gateway, SharpCap or device is used.
"""
import base64
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge import gateway_control
from bridge.config import short_code
from bridge.control_api import (CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS)
from bridge.core import BridgeError, Router, Server
from bridge.gateway_core import exchange
from bridge.mock import MockAdapter
from bridge.pairing import PairingManager
from bridge.qr_code import qr_matrix

TOKEN = 'public-control-test-token-0123456789'
EXCLUDED_COMMANDS = (
    'preview.snapshot', 'preview.session.start', 'preview.session.status',
    'preview.session.stop', 'preview.still', 'annotation.frame',
    'annotation.overlay', 'annotation.mapping', 'annotation.calibrate',
    'annotation.overlay_calibrated', 'annotation.solve_mapping',
    'annotation.inspect', 'annotation.identify.cancel',
    'sharpcap.annotation.inspect', 'camera.mode.start', 'camera.mode.status',
    'camera.mode.confirm', 'recenter.start', 'recenter.status', 'recenter.cancel',
    'solve.start', 'solve.status', 'solve.cancel', 'mount.inspect',
)
EXCLUDED_GET_ROUTES = (
    '/observing', '/observing/', '/annotation', '/annotation/',
    '/api/preview.jpg', '/api/preview.mjpeg', '/api/preview/status',
)
EXCLUDED_POST_ROUTES = ('/api/preview/still', '/api/annotation/frame')


class MockControlAdapter(object):
    name = 'public-mock'

    def __init__(self, include_excluded=False):
        self.calls = []
        self.controls = {
            'Exposure': {'value': 100, 'min': 1, 'max': 10000, 'unit': 'ms', 'read_only': False},
            'Gain': {'value': 100, 'min': 0, 'max': 600, 'unit': None, 'read_only': False},
            'Binning': {'value': 1, 'min': 1, 'max': 1, 'unit': None, 'read_only': True},
        }
        commands = list(CONTROL_ADAPTER_COMMANDS)
        if include_excluded:
            commands += list(EXCLUDED_COMMANDS)
        self.command_handlers = {name: self._handler(name) for name in commands}

    def _handler(self, command):
        def handle(params):
            self.calls.append((command, dict(params or {})))
            if command == 'display.get':
                return {'available': True, 'black': 0.0, 'mid': 0.5, 'white': 1.0,
                        'enabled': True, 'negative': False,
                        'continuous_auto_stretch': False}
            if command.startswith('sharpcap.annotation.'):
                return {'command': command, 'available': True, 'active': False,
                        'has_plate_solve_info': False, 'describe': None,
                        'failure': None, 'can_map_pixel': False, 'can_goto': False}
            if command == 'mount.status':
                return {'command': command, 'state': 'idle', 'selected': False}
            return {'command': command, 'params': params or {}}
        return handle

    def snapshot(self):
        return {'connected': True, 'camera': 'Mock Camera', 'controls':
                {key: dict(value) for key, value in self.controls.items()}}

    def set_control(self, name, value):
        control = self.controls[name]
        if control['read_only']:
            raise BridgeError('read_only', 'Control is read-only')
        if not control['min'] <= value <= control['max']:
            raise BridgeError('out_of_range', 'Value outside device range')
        control['value'] = value
        return self.snapshot()

    def describe(self, root):
        return {'root': root, 'members': sorted(self.controls) if root == 'controls' else ['Mock only']}


class GatewayHarness(object):
    def __init__(self, adapter=None, router_allowlist=CONTROL_ALLOWED_COMMANDS,
                 allow_lan=False):
        self.temp = tempfile.TemporaryDirectory()
        self.allow_lan = bool(allow_lan)
        self.adapter = adapter or MockControlAdapter()
        self.bridge = Server(Router(TOKEN, self.adapter, allowed_commands=router_allowlist),
                             port=0).start()
        self.http = ThreadingHTTPServer(
            ('127.0.0.1', 0),
            gateway_control.handler_for(TOKEN, self.bridge.port,
                                        artifact_directory=self.temp.name,
                                        allow_lan=self.allow_lan))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:%s' % self.http.server_port

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.bridge.stop()
        self.temp.cleanup()

    def request(self, method, path, payload=None, token=None, bearer=None,
                origin=None, headers=None):
        headers = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if bearer is not None:
            headers['Authorization'] = 'Bearer ' + bearer
        if origin is not None:
            headers['Origin'] = origin
        request = urllib.request.Request(self.base + path, data=data, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read()

    def command(self, command, params=None, token=TOKEN, origin=None):
        status, _, body = self.request(
            'POST', '/api/command',
            {'id': 'public-test', 'token': token, 'command': command,
             'params': params or {}}, origin=origin)
        return status, json.loads(body.decode('utf-8'))


class PackageIsolationTests(unittest.TestCase):
    def test_modules_load_from_the_unpacked_public_package(self):
        import bridge
        import bridge.catalog
        import bridge.config
        import bridge.control_api
        import bridge.control_preview
        import bridge.controls
        import bridge.core
        import bridge.gateway_control
        import bridge.gateway_core
        import bridge.mock
        import bridge.mount
        import bridge.sharpcap_features
        import bridge.solve
        modules = (bridge, bridge.catalog, bridge.config, bridge.control_api,
                   bridge.control_preview, bridge.controls, bridge.core, bridge.gateway_control,
                   bridge.gateway_core, bridge.mock, bridge.mount,
                   bridge.sharpcap_features, bridge.solve)
        for module in modules:
            loaded = Path(module.__file__).resolve()
            self.assertIn(ROOT, loaded.parents, loaded)

    def test_observing_sources_pages_and_manual_scripts_are_included_but_disabled(self):
        import bridge.edition
        for relative in ('bridge/gateway.py', 'bridge/sharpcap.py',
                         'bridge/observing.py', 'bridge/stream.py',
                         'bridge/frame_identity.py', 'bridge/preview.py',
                         'bridge/annotation.py', 'bridge/mode.py',
                         'bridge/recenter.py', 'bridge/discovery.py',
                         'bridge/diagnostics.py', 'bridge/observing_panel.html',
                         'bridge/live_annotation.html',
                         'scripts/sharpcap_observing_start.py',
                         'scripts/start_observing_gateway.ps1',
                         'docs/OBSERVING_EXPERIMENTAL.md'):
            self.assertTrue((ROOT / relative).is_file(), relative)
        for name in ('bridge.gateway', 'bridge.sharpcap', 'bridge.observing',
                     'bridge.stream', 'bridge.annotation', 'bridge.preview',
                     'bridge.mode', 'bridge.recenter'):
            self.assertIsNotNone(importlib.util.find_spec(name), name)
        self.assertTrue(bridge.edition.OBSERVING_EXPERIMENTAL)
        self.assertFalse(bridge.edition.OBSERVING_SUPPORTED)
        self.assertFalse(bridge.edition.OBSERVING)
        warning = '实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索'
        for name in ('observing_panel.html', 'live_annotation.html'):
            self.assertIn(warning, (ROOT / 'bridge' / name).read_text(encoding='utf-8'))
        manual = (ROOT / 'scripts' / 'start_observing_gateway.ps1').read_text(encoding='utf-8')
        self.assertIn('bridge.gateway', manual)
        self.assertIn('8081', manual)
        self.assertNotIn('bridge.gateway_control', manual)
        self.assertIn('EXPERIMENTAL',
                      (ROOT / 'scripts' / 'sharpcap_observing_start.py').read_text(encoding='utf-8'))

    def test_public_launcher_resources_and_edition_profile(self):
        from scripts import windows_launcher as launcher
        import bridge.edition
        self.assertEqual(bridge.edition.EDITION, 'control')
        self.assertFalse(bridge.edition.OBSERVING)
        self.assertEqual(launcher.GATEWAY_MODULE, 'bridge.gateway_control')
        self.assertEqual(launcher.read_expected_build(ROOT), gateway_control.GATEWAY_BUILD)
        self.assertTrue((ROOT / 'scripts' / 'launcher_i18n.py').is_file())
        backend = launcher.LauncherBackend(root=ROOT, token=TOKEN)
        self.assertEqual(backend.capabilities, {'observing': False})
        self.assertEqual(backend.expected_edition, 'control')
        command = ' '.join(backend.gateway_command())
        self.assertIn('bridge.gateway_control', command)
        self.assertNotIn('--preview-fps', command)

    def test_touchui_branding_and_storage_identity(self):
        import bridge.edition
        self.assertEqual(bridge.edition.PRODUCT_NAME, 'TouchUI for SharpCap')
        self.assertEqual(bridge.edition.DATA_DIR_NAME, 'PocketHC')
        self.assertEqual(bridge.edition.TOKEN_ENV_VAR, 'POCKETHC_TOKEN')
        license_text = (ROOT / 'LICENSE').read_text(encoding='utf-8')
        self.assertIn('MIT License', license_text)
        self.assertIn('Chu Hongming (褚红明)', license_text)
        self.assertIn('hongming@gmail.com', license_text)
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertIn('# TouchUI for SharpCap', readme)
        self.assertIn('**Same SharpCap. A more touch-friendly experience.**', readme)
        self.assertIn('not affiliated with or endorsed by SharpCap', readme)
        index = (ROOT / 'docs/README.md').read_text(encoding='utf-8')
        public_docs = ('developer/first-change.md', 'project/field-tests.md',
                       'LIVE_PREVIEW_EVALUATION.md', 'QUICK_START.md', 'MOBILE_CONNECTION.md', 'COMPATIBILITY.md',
                       'TROUBLESHOOTING.md', 'SECURITY.md', 'ARCHITECTURE.md',
                       'DEVELOPMENT.md', 'OBSERVING_EXPERIMENTAL.md', 'RELEASE_REVIEW.md')
        for doc in public_docs:
            self.assertTrue((ROOT / 'docs' / doc).is_file(), doc)
            self.assertIn('](' + doc + ')', index, doc)
        self.assertIn('docs/README.md', readme)
        self.assertIn('README.zh-CN.md', readme)
        self.assertIn('README.zh-TW.md', readme)
        quick_start = (ROOT / 'docs' / 'QUICK_START.md').read_text(encoding='utf-8')
        self.assertIn('%LOCALAPPDATA%\\Programs\\PocketHC', quick_start)
        self.assertIn('%LOCALAPPDATA%\\PocketHC', quick_start)
        self.assertNotIn("PROJECT_ROOT = r'C:\\PocketHC'", (ROOT / 'scripts' / 'sharpcap_start.py').read_text(encoding='utf-8'))
        self.assertIn('$PSScriptRoot', (ROOT / 'scripts' / 'start_gateway.ps1').read_text(encoding='utf-8'))
        for name in ('README.md', 'README.zh-CN.md', 'README.zh-TW.md'):
            text = (ROOT / name).read_text(encoding='utf-8')
            self.assertIn('SharpCap', text, name)
            self.assertIn('assets/pockethc.svg', text, name)
            self.assertEqual(text.count('SharpCap' + '-Bridge'), 0, name)
            self.assertNotIn('QYC' + 'B22036', text, name)
            self.assertNotIn('192.168.' + '100.', text, name)
        self.assertIn('## About this project', readme)
        self.assertIn('extensive use of AI coding tools', readme)
        self.assertIn('independent code reviews are welcome', readme)
        for name in ('README.zh-CN.md', 'README.zh-TW.md'):
            text = (ROOT / name).read_text(encoding='utf-8')
            self.assertIn('Same SharpCap. A more touch-friendly experience.', text, name)
            self.assertIn('docs/README.md', text, name)
        self.assertIn('AI 编程工具', (ROOT / 'README.zh-CN.md').read_text(encoding='utf-8'))
        self.assertIn('AI 程式設計工具', (ROOT / 'README.zh-TW.md').read_text(encoding='utf-8'))
        observing_doc = (ROOT / 'docs' / 'OBSERVING_EXPERIMENTAL.md').read_text(encoding='utf-8')
        self.assertIn('Experimental · unfinished · unsupported · no stability guarantee · manual exploration only',
                      observing_doc)
        from bridge.config import token_path
        with tempfile.TemporaryDirectory() as local_app:
            with patch.dict(os.environ, {'LOCALAPPDATA': local_app}):
                self.assertTrue(token_path().endswith('PocketHC' + os.sep + 'token'))

    def test_contributor_guidance_and_pytest_scope(self):
        agents = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        for heading in ('Project Overview', 'Repository Map', 'Runtime Environments',
                        'Architecture', 'Development Workflow', 'Testing',
                        'Hardware Safety', 'Security', 'Packaging',
                        'Known Limitations', 'Contribution Rules'):
            self.assertIn('## ' + heading, agents)
        self.assertIn('Support all connected ASCOM/ASCOM Alpaca mounts by default', agents)
        self.assertIn('Never change Tracking automatically', agents)
        self.assertIn('Never default to `0.0.0.0` or silently enable LAN', agents)
        self.assertIn('screenshots', agents)
        self.assertIn('experimental, unfinished, unsupported, disabled-by-default', agents)
        self.assertIn('all three languages', agents)
        self.assertIn('simulator tests', agents)
        self.assertIn('real-hardware verification status', agents)
        contributing = (ROOT / 'CONTRIBUTING.md').read_text(encoding='utf-8')
        self.assertIn('Security issues:', contributing)
        self.assertIn('Pull request expectations', contributing)
        security = (ROOT / 'SECURITY.md').read_text(encoding='utf-8')
        self.assertIn('Reporting a vulnerability', security)
        self.assertIn('docs/SECURITY.md', security)
        self.assertTrue('do not include' in security.lower() or 'do **not** include' in security)
        pytest_config = (ROOT / 'pytest.ini').read_text(encoding='utf-8')
        self.assertIn('testpaths = tests', pytest_config)
        for name in ('README.md', 'README.zh-CN.md', 'README.zh-TW.md'):
            readme = (ROOT / name).read_text(encoding='utf-8')
            self.assertIn('CONTRIBUTING.md', readme, name)
            self.assertIn('SECURITY.md', readme, name)

    def test_public_startup_script_resolves_relative_install_root(self):
        script = (ROOT / 'scripts' / 'sharpcap_start.py').read_text(encoding='utf-8')
        prefix = script.split('previous_server =', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            fake_root = Path(directory) / 'PocketHC'
            (fake_root / 'bridge').mkdir(parents=True)
            (fake_root / 'scripts').mkdir()
            script_path = fake_root / 'scripts' / 'sharpcap_start.py'
            namespace = {'__file__': str(script_path)}
            saved = list(sys.path)
            try:
                exec(compile(prefix, str(script_path), 'exec'), namespace)
                self.assertEqual(Path(namespace['PROJECT_ROOT']).resolve(),
                                 fake_root.resolve())
            finally:
                sys.path[:] = saved
        gateway = (ROOT / 'scripts' / 'start_gateway.ps1').read_text(encoding='utf-8')
        self.assertIn('$root = Split-Path -Parent $PSScriptRoot', gateway)
        self.assertIn(r"runtime\python\python.exe", gateway)
        self.assertNotIn("$root = 'C:\\PocketHC'", gateway)
        for name in ('windows_launcher.cmd', 'windows_one_click.cmd',
                     'windows_launcher_debug.cmd'):
            wrapper = (ROOT / 'scripts' / name).read_text(encoding='utf-8')
            self.assertIn(r"runtime\python\python", wrapper, name)
        from scripts import windows_launcher as launcher
        with tempfile.TemporaryDirectory() as runtime_dir:
            fake_root = Path(runtime_dir)
            self.assertEqual(launcher.resolve_python_executable(fake_root),
                             sys.executable)
            bundled = fake_root / 'runtime' / 'python' / 'pythonw.exe'
            bundled.parent.mkdir(parents=True)
            bundled.write_bytes(b'MZ')
            self.assertEqual(launcher.resolve_python_executable(fake_root), str(bundled))

    def test_static_ui_resources_and_launcher_translations(self):
        page = (ROOT / 'bridge' / 'control_panel.html').read_text(encoding='utf-8')
        self.assertIn('placeholder="搜索 M42"', page)
        self.assertIn('"搜索 M42": "Search M42"', page)
        self.assertIn('"搜索 M42": "搜尋 M42"', page)
        self.assertIn('id="mountSite"', page)
        mount_card = page[page.index('<section class="card area-mount">'):
                          page.index('</section>', page.index('<section class="card area-mount">'))]
        self.assertGreater(mount_card.index('id="mountState"'),
                           mount_card.index('id="mountNote"'))
        self.assertGreater(mount_card.index('id="mountSite"'),
                           mount_card.index('id="mountState"'))
        self.assertIn('"站点位置": "Site location"', page)
        self.assertIn('"站点位置": "站點位置"', page)
        self.assertNotIn('/api/preview', page)
        self.assertNotIn('/observing', page)
        self.assertIn('/api/live/frame', page)
        self.assertIn('id="livePreviewImage"', page)
        self._check_logo_usage()

    def _check_logo_usage(self):
        svg = (ROOT / 'assets' / 'pockethc.svg').read_bytes().replace(b'\r\n', b'\n')
        self.assertTrue((ROOT / 'assets' / 'pockethc.ico').is_file())
        uri = 'data:image/svg+xml;base64,' + base64.b64encode(svg).decode('ascii')
        for name in ('README.md', 'README.zh-CN.md', 'README.zh-TW.md'):
            readme = (ROOT / name).read_text(encoding='utf-8')
            self.assertIn('src="assets/pockethc.svg"', readme, name)
            self.assertLess(readme.index('/releases)'), readme.index('field-pc-plate-solve.png'))
            for doc, image in [('QUICK_START.md', 'control-login.png'),
                               ('OBSERVING_EXPERIMENTAL.md', 'observing-experimental.png')]:
                self.assertIn('../assets/readme/' + image, (ROOT / 'docs' / doc).read_text(encoding='utf-8'))
                self.assertTrue((ROOT / 'assets/readme' / image).is_file())
            for shot in ('control-desktop.png', 'control-mobile.png',
                         'field-pc-plate-solve.png', 'field-mobile-liveview.png'):
                self.assertIn('assets/readme/' + shot, readme, (name, shot))
                self.assertTrue((ROOT / 'assets' / 'readme' / shot).is_file(), shot)
        for name in ('control_panel.html', 'observing_panel.html', 'live_annotation.html'):
            text = (ROOT / 'bridge' / name).read_text(encoding='utf-8')
            self.assertIn('rel="icon" href="' + uri + '"', text, name)
            self.assertIn('src="' + uri + '"', text, name)
        self.assertNotIn('data:image/svg+xml,%3Csvg',
                         (ROOT / 'bridge' / 'control_panel.html').read_text(encoding='utf-8'))
        from scripts import launcher_i18n
        self.assertEqual(set(launcher_i18n.EN), set(launcher_i18n.TW))
        self.assertTrue(all(launcher_i18n.EN[key] for key in launcher_i18n.EN))
        self.assertTrue(all(launcher_i18n.TW[key] for key in launcher_i18n.TW))
        self.assertEqual(launcher_i18n.translate('en', '打开控制台'), 'Open control panel')


    def test_control_entry_does_not_import_observing_modules_in_clean_process(self):
        code = (
            "import sys, types\n"
            "system = types.ModuleType('System')\n"
            "system.Action = lambda callback: callback\n"
            "sys.modules['System'] = system\n"
            "from bridge import gateway_control, sharpcap_control\n"
            "forbidden = ('bridge.gateway', 'bridge.stream', 'bridge.observing',\n"
            "             'bridge.annotation', 'bridge.preview', 'bridge.mode',\n"
            "             'bridge.recenter', 'bridge.sharpcap')\n"
            "loaded = [name for name in forbidden if name in sys.modules]\n"
            "assert not loaded, loaded\n"
            "print('control-only-imports-ok')\n")
        env = dict(os.environ)
        env['PYTHONPATH'] = ''
        result = subprocess.run([sys.executable, '-c', code], cwd=str(ROOT),
                                env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('control-only-imports-ok', result.stdout)

    def test_control_adapter_has_no_observing_commands_or_reload_escape(self):
        code = r'''
import os, sys, types, tempfile
os.environ['SHARPCAP_BRIDGE_OBSERVING'] = '1'
system = types.ModuleType('System')
system.Action = lambda callback: callback
class Environment:
    ProcessId = 4242
system.Environment = Environment
sys.modules['System'] = system

from bridge.control_api import CONTROL_ADAPTER_COMMANDS
from bridge.core import BridgeError
from bridge.sharpcap_control import ADAPTER_BUILD, SharpCapControlAdapter
assert ADAPTER_BUILD == 'touchui-adapter-20261217c'

class ControlValue:
    def __init__(self, value):
        self.Value = value

class DisplayStretch:
    BlackLevelControl = ControlValue(0.0)
    MidLevelControl = ControlValue(0.5)
    WhiteLevelControl = ControlValue(1.0)
    StretchEnabled = ControlValue(1)
    NegativeDisplay = False
    ContinuousAutoStretch = False
    def __init__(self):
        self.calls = 0
        self.fail = False
    def SaveAsViewed(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError('native save failed')
    def CalcAutoStretch(self):
        pass
    def Reset(self):
        pass

class Camera:
    def __init__(self):
        self.IsOpen = True
        self.Capturing = False
        self.IsTestCamera = True
        self.Controls = type('Controls', (), {})()
    def __str__(self):
        return 'Test Camera'

class Dispatcher:
    def Invoke(self, callback):
        return callback()

class Annotation:
    IsActive = False
    HasPlateSolveInfo = True
    def Activate(self):
        self.IsActive = True
    def Deactivate(self):
        self.IsActive = False
    def StartPlateSolveNearby(self):
        pass

class Provider:
    FailureMessage = None
    def CanMapPixel(self):
        return True
    def CanGoto(self):
        return True
    def DescribePlateSolveInfo(self):
        return 'M42 solved'

class Application:
    def __init__(self):
        self.SelectedCamera = Camera()
        self.Dispatcher = Dispatcher()
        self.DisplayStretch = DisplayStretch()
        self.CaptureFolder = r'C:\Captures'
        self.DeepSkyAnnotation = Annotation()
        self.PixelPositionProvider = Provider()

app = Application()
artifact_dir = tempfile.mkdtemp()
adapter = SharpCapControlAdapter(app, artifact_dir)
assert sorted(adapter.command_handlers) == sorted(CONTROL_ADAPTER_COMMANDS), sorted(adapter.command_handlers)
for forbidden in ('preview.snapshot', 'preview.session.start', 'preview.still',
                  'annotation.frame', 'annotation.overlay', 'annotation.calibrate',
                  'camera.mode.start', 'solve.start', 'recenter.start'):
    assert forbidden not in adapter.command_handlers, forbidden
snapshot = adapter.snapshot()
assert 'preview_session' not in snapshot and 'preview_requests_remaining' not in snapshot
assert snapshot['build'] == ADAPTER_BUILD
result = adapter.save_viewed({})
assert result['backend'] == 'DisplayStretch.SaveAsViewed' and result['triggered'] is True
assert result['folder'] == r'C:\Captures' and app.DisplayStretch.calls == 1
assert os.listdir(artifact_dir) == []
for bad in ({'x': 1}, {'format': 'jpeg'}):
    try:
        adapter.save_viewed(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', error.code
    else:
        raise AssertionError('save_viewed accepted parameters')
app.SelectedCamera.Capturing = True
try:
    adapter.save_viewed({})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('save allowed during capture')
app.SelectedCamera.Capturing = False
status = adapter.sharpcap_annotation_status({})
assert status['available'] is True and status['describe'] == 'M42 solved'
started = adapter.sharpcap_annotation_start({'mode': 'nearby'})
assert started['started'] is True
stopped = adapter.sharpcap_annotation_stop({})
assert stopped['closed'] is True
reticule_status = adapter.sharpcap_reticule_status({})
assert reticule_status['available'] is False and reticule_status['active'] is False
try:
    adapter.sharpcap_reticule_set({'enabled': True})
except BridgeError as error:
    assert error.code == 'unsupported', error.code
else:
    raise AssertionError('reticule switch succeeded without SharpCap reticules')
assert adapter.display_get({})['available'] is True

# Reload only imports Control modules; an accidental observing module is not loaded.
replacement = adapter.reload_adapter()
assert sorted(replacement.command_handlers) == sorted(CONTROL_ADAPTER_COMMANDS)
for name in ('bridge.observing', 'bridge.gateway', 'bridge.stream',
             'bridge.annotation', 'bridge.preview'):
    assert name not in sys.modules, name
assert 'preview_session' not in replacement.snapshot()
replacement.close()
print('control adapter contract ok')
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=str(ROOT),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


class GatewayControlTests(unittest.TestCase):
    def setUp(self):
        self.harness = GatewayHarness(MockControlAdapter())

    def tearDown(self):
        self.harness.close()

    def test_health_features_edition_and_capabilities_match_control_only(self):
        status, _, body = self.harness.request('GET', '/health')
        self.assertEqual(status, 200)
        health = json.loads(body.decode('utf-8'))
        self.assertEqual(health['gateway'], 'up')
        self.assertEqual(health['build'], gateway_control.GATEWAY_BUILD)
        self.assertEqual(health['edition'], 'control')
        self.assertEqual(health['capabilities'], {'control': True, 'observing': False})
        self.assertIn('control-panel', health['features'])
        self.assertIn('control-only', health['features'])
        self.assertIn('live-preview', health['features'])
        for marker in ('observing-panel', 'annotation-browser-page', 'preview-session',
                       'shared-producer', 'same-frame-annotation-frame'):
            self.assertNotIn(marker, health['features'])

    def test_lan_pairing_is_disabled_by_default(self):
        status, _, body = self.harness.request('GET', '/health')
        self.assertEqual(status, 200)
        health = json.loads(body.decode('utf-8'))
        self.assertIs(health.get('lan_enabled'), False)
        status, _, body = self.harness.request(
            'POST', '/api/pair/create', {}, bearer=TOKEN)
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body.decode('utf-8')).get('code'), 'lan_disabled')
        status, _, body = self.harness.request(
            'POST', '/api/pair/redeem', {'pairing_token': 'a' * 24})
        self.assertEqual(status, 403)

    def test_control_page_is_served_without_images_or_observing_links(self):
        status, headers, body = self.harness.request('GET', '/control')
        self.assertEqual(status, 200)
        text = body.decode('utf-8')
        self.assertIn('id="app"', text)
        self.assertIn('在浏览器中控制 SharpCap，照片保存在电脑上', text)
        self.assertIn('输入启动器上显示的 6 位连接码', text)
        self.assertIn('连接 SharpCap', text)
        self.assertIn('高级连接选项', text)
        self.assertNotIn('不保存图像', text)
        self.assertNotIn('/api/preview', text)
        self.assertNotIn('/observing', text)
        self.assertIn('/api/live/frame', text)
        self.assertIn('id="livePreviewImage"', text)
        self.assertNotIn('mjpeg', text)
        self.assertNotIn('<canvas', text)

    def test_authentication_full_token_short_code_and_origin_rules(self):
        status, payload = self.harness.command('ping', token=None)
        self.assertEqual(status, 401)
        status, payload = self.harness.command('ping', token='wrong-token-000000')
        self.assertEqual(status, 401)
        status, payload = self.harness.command('ping', token=short_code(TOKEN))
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['result']['backend'], 'public-mock')
        status, payload = self.harness.command(
            'ping', token=short_code(TOKEN), origin='https://evil.example')
        self.assertEqual(status, 401)
        response = exchange('127.0.0.1', self.harness.bridge.port,
                            {'id': 'x', 'token': 'wrong', 'command': 'ping', 'params': {}})
        self.assertEqual(response['error']['code'], 'unauthorized')

    def test_control_adapter_refreshes_allowlist_on_hot_reload(self):
        source = (ROOT / 'bridge' / 'sharpcap_control.py').read_text(encoding='utf-8')
        self.assertIn("if 'bridge.control_api' in sys.modules:", source)
        self.assertIn("importlib.reload(sys.modules['bridge.control_api'])", source)
        self.assertIn("self.log_backend_error('reload_adapter')", source)

    def test_ping_lists_exact_control_adapter_commands(self):
        status, payload = self.harness.command('ping')
        self.assertEqual(status, 200)
        self.assertEqual(sorted(payload['result']['adapter_commands']),
                         sorted(CONTROL_ADAPTER_COMMANDS))
        for forbidden in EXCLUDED_COMMANDS:
            self.assertNotIn(forbidden, payload['result']['adapter_commands'])

    def test_offline_catalog_is_local_and_control_commands_work(self):
        status, payload = self.harness.command(
            'catalog.query', {'q': 'M42', 'kinds': ['messier'], 'limit': 5})
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual([item['id'] for item in payload['result']['targets']], ['M42'])
        self.assertNotIn('catalog.query', [call[0] for call in self.harness.adapter.calls])
        status, payload = self.harness.command('camera.get')
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['result']['controls']['Exposure']['value'], 100)
        status, payload = self.harness.command('camera.set', {'name': 'Exposure', 'value': 250})
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['result']['controls']['Exposure']['value'], 250)
        status, payload = self.harness.command('camera.set', {'name': 'Gain', 'value': 50})
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['result']['controls']['Gain']['value'], 50)
        status, payload = self.harness.command('camera.set', {'name': 'Gain', 'value': 9999})
        self.assertFalse(payload['ok'])
        self.assertEqual(payload['error']['code'], 'out_of_range')
        for command in ('display.get', 'display.set', 'display.stretch',
                        'mount.status', 'mount.goto', 'mount.stop', 'mount.sync',
                        'mount.tracking.set', 'mount.jog.rates', 'mount.jog.start',
                        'mount.jog.status', 'mount.jog.heartbeat', 'mount.jog.stop',
                        'sharpcap.annotation.start', 'sharpcap.annotation.status',
                        'sharpcap.annotation.stop',
                        'sharpcap.reticule.status', 'sharpcap.reticule.set',
                        'annotation.identify.start',
                        'annotation.identify.status', 'camera.save_viewed',
                        'camera.format.set'):
            status, payload = self.harness.command(command, {})
            self.assertEqual(status, 200)
            self.assertTrue(payload['ok'], (command, payload))
            if command != 'camera.format.set':
                self.assertIn(command, [call[0] for call in self.harness.adapter.calls], command)

    def test_direct_messier_list_with_altitude_degrades_safely(self):
        status, payload = self.harness.command(
            'catalog.query', {'kinds': ['messier'], 'limit': 200,
                              'with_altitude': True})
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        result = payload['result']
        self.assertEqual(result['count'], 110)
        self.assertFalse(result['visibility']['available'])
        self.assertTrue(all(item['above_min_altitude'] is False
                            for item in result['targets']))
        self.assertNotIn('catalog.query', [call[0] for call in self.harness.adapter.calls])
        self.assertIn('mount.status', [call[0] for call in self.harness.adapter.calls])

    def test_live_preview_route_requires_auth_and_session_header(self):
        status, _, body = self.harness.request('GET', '/api/live/frame')
        self.assertEqual(status, 401)
        status, headers, body = self.harness.request(
            'GET', '/api/live/frame', bearer=TOKEN)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body.decode('utf-8'))['code'], 'invalid_params')
        status, _, body = self.harness.request(
            'GET', '/api/live/frame', bearer=short_code(TOKEN))
        self.assertEqual(status, 400)
        status, headers, body = self.harness.request(
            'GET', '/api/live/frame', bearer=TOKEN,
            headers={'X-Preview-Session': '12345678-1234-4234-8234-123456789abc'})
        self.assertEqual(status, 502)
        self.assertNotIn('image/', headers.get('Content-Type', ''))

    def test_excluded_routes_do_not_exist_with_or_without_credentials(self):
        for route in EXCLUDED_GET_ROUTES:
            for bearer in (None, TOKEN):
                status, _, body = self.harness.request('GET', route, bearer=bearer)
                self.assertEqual(status, 404, (route, bearer))
                self.assertNotIn(b'image/', body)
        for route in EXCLUDED_POST_ROUTES:
            for bearer in (None, TOKEN):
                status, _, body = self.harness.request(
                    'POST', route, payload={'targets': []}, bearer=bearer)
                self.assertEqual(status, 404, (route, bearer))
        self.assertEqual(self.harness.adapter.calls, [])

    def test_excluded_commands_rejected_before_any_device_call(self):
        harness = GatewayHarness(MockControlAdapter(include_excluded=True),
                                 router_allowlist=None)
        try:
            for command in EXCLUDED_COMMANDS:
                status, payload = harness.command(command)
                self.assertEqual(status, 200)
                self.assertFalse(payload['ok'], command)
                self.assertEqual(payload['error']['code'], 'unknown_command', command)
                status, payload = harness.command(command, token=None)
                self.assertEqual(status, 401)
                status, payload = harness.command(command, token='wrong-token-000000')
                self.assertEqual(status, 401)
            self.assertEqual(harness.adapter.calls, [])
            status, payload = harness.command('sharpcap.annotation.status')
            self.assertTrue(payload['ok'])
            self.assertIn(('sharpcap.annotation.status', {}), harness.adapter.calls)
        finally:
            harness.close()

    def test_local_router_rejects_excluded_commands_even_if_adapter_registers_them(self):
        adapter = MockControlAdapter(include_excluded=True)
        bridge = Server(Router(TOKEN, adapter, allowed_commands=CONTROL_ALLOWED_COMMANDS),
                        port=0).start()
        try:
            for command in EXCLUDED_COMMANDS:
                response = exchange('127.0.0.1', bridge.port,
                                    {'id': 'x', 'token': TOKEN, 'command': command,
                                     'params': {}})
                self.assertFalse(response['ok'], command)
                self.assertEqual(response['error']['code'], 'unknown_command', command)
            unauthorized = exchange('127.0.0.1', bridge.port,
                                    {'id': 'x', 'token': 'wrong', 'command': 'preview.snapshot',
                                     'params': {}})
            self.assertEqual(unauthorized['error']['code'], 'unauthorized')
            self.assertEqual(adapter.calls, [])
            allowed = exchange('127.0.0.1', bridge.port,
                               {'id': 'x', 'token': TOKEN, 'command': 'camera.set',
                                'params': {'name': 'Exposure', 'value': 300}})
            self.assertTrue(allowed['ok'])
            self.assertEqual(allowed['result']['controls']['Exposure']['value'], 300)
            handler = exchange('127.0.0.1', bridge.port,
                               {'id': 'x', 'token': TOKEN, 'command': 'sharpcap.annotation.status',
                                'params': {}})
            self.assertTrue(handler['ok'])
            self.assertEqual(adapter.calls, [('sharpcap.annotation.status', {})])
        finally:
            bridge.stop()

    def test_ui_language_event_log_never_contains_credentials(self):
        with tempfile.TemporaryDirectory() as local_app:
            with patch.dict(os.environ, {'LOCALAPPDATA': local_app}):
                status, _, body = self.harness.request(
                    'POST', '/api/ui-language', {'language': 'en'},
                    origin='http://127.0.0.1:%s' % self.harness.http.server_port)
                self.assertEqual(status, 200)
                status, _, body = self.harness.request('GET', '/control')
                self.assertIn('<html lang="en"', body.decode('utf-8'))
        log_path = Path(self.harness.temp.name) / 'gateway-events.log'
        text = log_path.read_text(encoding='utf-8')
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(short_code(TOKEN), text)

    def test_gateway_cli_rejects_preview_flag_and_launches_control_entry(self):
        env = dict(os.environ)
        env['PYTHONPATH'] = ''
        env['POCKETHC_TOKEN'] = TOKEN
        rejected = subprocess.run(
            [sys.executable, '-m', 'bridge.gateway_control', '--preview-fps', '12'],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('--preview-fps', rejected.stderr)
        adapter = MockControlAdapter()
        bridge = Server(Router(TOKEN, adapter, allowed_commands=CONTROL_ALLOWED_COMMANDS),
                        port=0).start()
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
        probe.close()
        artifacts_existed = (ROOT / 'artifacts').exists()
        process = None
        try:
            process = subprocess.Popen(
                [sys.executable, '-u', '-m', 'bridge.gateway_control',
                 '--host', '127.0.0.1', '--port', str(port),
                 '--bridge-port', str(bridge.port)],
                cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
            deadline = time.time() + 8
            health = None
            while time.time() < deadline:
                if process.poll() is not None:
                    self.fail('gateway exited early: ' + (process.stdout.read() or ''))
                try:
                    with urllib.request.urlopen(
                            'http://127.0.0.1:%s/health' % port, timeout=1) as response:
                        health = json.load(response)
                        break
                except Exception:
                    time.sleep(0.1)
            self.assertIsNotNone(health)
            self.assertEqual(health['edition'], 'control')
            self.assertEqual(health['capabilities']['observing'], False)
            self.assertIs(health.get('lan_enabled'), False)
            base = 'http://127.0.0.1:%s' % port
            request = urllib.request.Request(
                base + '/api/command',
                data=json.dumps({'id': 'cli', 'token': TOKEN, 'command': 'ping',
                                 'params': {}}).encode(),
                headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=3) as response:
                payload = json.load(response)
            self.assertTrue(payload['ok'])
            self.assertEqual(payload['result']['backend'], 'public-mock')
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(base + '/observing', timeout=3)
            self.assertEqual(caught.exception.code, 404)
        finally:
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                if process.stdout is not None:
                    process.stdout.close()
            bridge.stop()
            if not artifacts_existed and (ROOT / 'artifacts').exists():
                import shutil
                shutil.rmtree(ROOT / 'artifacts', ignore_errors=True)


class GatewayLanPairingTests(unittest.TestCase):
    def setUp(self):
        self.harness = GatewayHarness(MockControlAdapter(), allow_lan=True)

    def tearDown(self):
        self.harness.close()

    def _create(self, bearer=TOKEN, origin=None):
        status, _, body = self.harness.request(
            'POST', '/api/pair/create', {}, bearer=bearer, origin=origin)
        try:
            payload = json.loads(body.decode('utf-8'))
        except ValueError:
            payload = {}
        return status, payload

    def _redeem(self, code, origin=None):
        status, _, body = self.harness.request(
            'POST', '/api/pair/redeem', {'pairing_token': code}, origin=origin)
        try:
            payload = json.loads(body.decode('utf-8'))
        except ValueError:
            payload = {}
        return status, payload

    def test_create_requires_loopback_full_token_and_lan_enabled(self):
        status, _, body = self.harness.request('GET', '/health')
        self.assertIs(json.loads(body.decode('utf-8')).get('lan_enabled'), True)
        self.assertEqual(self._create(bearer=None)[0], 401)
        self.assertEqual(self._create(bearer=short_code(TOKEN))[0], 401)
        self.assertEqual(self._create(bearer='wrong-token-000000')[0], 401)
        self.assertEqual(self._create(origin='https://evil.example')[0], 403)
        status, payload = self._create()
        self.assertEqual(status, 200)
        self.assertTrue(payload.get('ok'))
        code = payload.get('pairing_token')
        self.assertIsInstance(code, str)
        self.assertGreaterEqual(len(code), 16)
        self.assertNotIn(TOKEN, code)
        self.assertGreater(payload.get('expires_in'), 0)

    def test_redeem_is_one_time_and_session_works_for_commands(self):
        status, issued = self._create()
        self.assertEqual(status, 200)
        code = issued['pairing_token']
        self.assertEqual(self._redeem(code, origin='https://evil.example')[0], 403)
        # The rejected cross-origin attempt must not consume the code.
        origin = self.harness.base
        status, redeemed = self._redeem(code, origin=origin)
        self.assertEqual(status, 200)
        self.assertTrue(redeemed.get('ok'))
        session = redeemed.get('session_token')
        self.assertIsInstance(session, str)
        self.assertGreaterEqual(len(session), 16)
        self.assertNotEqual(session, TOKEN)
        self.assertNotEqual(session, code)
        self.assertNotIn(TOKEN, session)
        self.assertEqual(self._redeem(code)[0], 401)
        status, payload = self.harness.command('ping', token=session)
        self.assertEqual(status, 200)
        self.assertTrue(payload.get('ok'))
        # A temporary session cannot mint further pairing codes.
        self.assertEqual(self._create(bearer=session)[0], 401)
        self.assertEqual(
            self.harness.command('ping', token='wrong-session-000000')[0], 401)
        # The short code keeps working for local loopback clients.
        self.assertEqual(self.harness.command('ping', token=short_code(TOKEN))[0], 200)

    def test_redeem_requires_lan_enabled(self):
        status, issued = self._create()
        self.assertEqual(status, 200)
        self.harness.allow_lan = False
        # Existing harness handler still has LAN enabled; verify a fresh default
        # harness refuses redeem even for a plausible code.
        other = GatewayHarness(MockControlAdapter())
        try:
            status, _, _ = other.request(
                'POST', '/api/pair/redeem', {'pairing_token': issued['pairing_token']})
            self.assertEqual(status, 403)
        finally:
            other.close()


    def _status(self, flow_id, bearer=TOKEN, origin=None):
        path = '/api/pair/status?flow_id=' + flow_id
        status, _, body = self.harness.request(
            'GET', path, bearer=bearer, origin=origin)
        try:
            payload = json.loads(body.decode('utf-8'))
        except ValueError:
            payload = {}
        return status, payload

    def test_pairing_status_is_local_full_token_only_and_never_leaks_secrets(self):
        status, issued = self._create()
        self.assertEqual(status, 200)
        code = issued['pairing_token']
        flow_id = issued.get('flow_id')
        self.assertIsInstance(flow_id, str)
        self.assertGreaterEqual(len(flow_id), 8)
        self.assertNotEqual(flow_id, code)
        self.assertNotIn(TOKEN, flow_id)
        self.assertEqual(self._status(flow_id, bearer=None)[0], 401)
        self.assertEqual(self._status(flow_id, bearer=short_code(TOKEN))[0], 401)
        self.assertEqual(self._status(flow_id, bearer='wrong-token-000000')[0], 401)
        self.assertEqual(self._status(flow_id,
                                      origin='https://evil.example')[0], 403)
        status, pending = self._status(flow_id)
        self.assertEqual(status, 200)
        self.assertEqual(pending.get('state'), 'pending')
        self.assertEqual(pending.get('flow_id'), flow_id)
        blob = json.dumps(pending)
        for secret in (TOKEN, code, 'pairing_token', 'session_token'):
            self.assertNotIn(secret, blob)
        # A redeemed session cannot query pairing management state.
        status, redeemed = self._redeem(code, origin=self.harness.base)
        self.assertEqual(status, 200)
        session = redeemed['session_token']
        self.assertEqual(self._status(flow_id, bearer=session)[0], 401)
        status, body = self._status(flow_id)
        self.assertEqual(status, 200)
        self.assertEqual(body.get('state'), 'redeemed')
        blob = json.dumps(body)
        for secret in (TOKEN, code, session, 'pairing_token', 'session_token'):
            self.assertNotIn(secret, blob)
        # The one-time code still cannot be redeemed twice.
        self.assertEqual(self._redeem(code, origin=self.harness.base)[0], 401)
        # Missing / malformed / unknown flow ids are rejected honestly.
        status, _, _ = self.harness.request(
            'GET', '/api/pair/status', bearer=TOKEN)
        self.assertEqual(status, 400)
        self.assertEqual(self._status('x')[0], 404)
        # Gateway restart (new harness/manager) invalidates the old flow id.
        other = GatewayHarness(MockControlAdapter(), allow_lan=True)
        try:
            status, _, _ = other.request(
                'GET', '/api/pair/status?flow_id=' + flow_id, bearer=TOKEN)
            self.assertEqual(status, 404)
        finally:
            other.close()
        # LAN disabled refuses status queries as well.
        disabled = GatewayHarness(MockControlAdapter())
        try:
            status, _, _ = disabled.request(
                'GET', '/api/pair/status?flow_id=' + flow_id, bearer=TOKEN)
            self.assertEqual(status, 403)
        finally:
            disabled.close()


class PairingManagerTests(unittest.TestCase):
    def test_codes_are_one_time_and_expire(self):
        now = [1000.0]
        manager = PairingManager(clock=lambda: now[0], pairing_ttl=600.0,
                                 session_ttl=7200.0)
        issued = manager.issue()
        code = issued['pairing_token']
        self.assertEqual(issued['expires_in'], 600)
        self.assertEqual(manager.pending_count(), 1)
        redeemed = manager.redeem(code)
        self.assertIsNotNone(redeemed)
        session = redeemed['session_token']
        self.assertEqual(redeemed['expires_in'], 7200)
        self.assertIsNone(manager.redeem(code))
        self.assertTrue(manager.session_valid(session))
        now[0] += 7201.0
        self.assertFalse(manager.session_valid(session))
        self.assertEqual(manager.session_count(), 0)
        expired = manager.issue()['pairing_token']
        now[0] += 601.0
        self.assertIsNone(manager.redeem(expired))
        self.assertEqual(manager.pending_count(), 0)

    def test_pending_code_limit_and_invalid_inputs(self):
        manager = PairingManager(clock=lambda: 0.0)
        codes = [manager.issue()['pairing_token'] for _ in range(20)]
        self.assertEqual(manager.pending_count(), 16)
        self.assertIsNone(manager.redeem(None))
        self.assertIsNone(manager.redeem('short'))
        self.assertIsNone(manager.redeem('x' * 24))
        self.assertFalse(manager.session_valid('short'))
        valid = [code for code in codes if manager.redeem(code)]
        self.assertGreaterEqual(len(valid), 1)


    def test_flow_status_tracks_redeem_expiry_and_is_bounded(self):
        now = [1000.0]
        manager = PairingManager(clock=lambda: now[0], pairing_ttl=600.0,
                                 session_ttl=7200.0)
        issued = manager.issue()
        code = issued['pairing_token']
        flow_id = issued['flow_id']
        self.assertNotEqual(flow_id, code)
        self.assertEqual(manager.flow_status(flow_id)['state'], 'pending')
        redeemed = manager.redeem(code)
        self.assertIsNotNone(redeemed)
        status = manager.flow_status(flow_id)
        self.assertEqual(status['state'], 'redeemed')
        blob = json.dumps(status)
        self.assertNotIn(code, blob)
        self.assertNotIn(redeemed['session_token'], blob)
        self.assertEqual(manager.flow_status('bad')['state'], 'unknown')
        now[0] += 601.0
        self.assertEqual(manager.flow_status(flow_id)['state'], 'unknown')
        flows = [manager.issue() for _ in range(90)]
        self.assertLessEqual(manager.flow_count(), 64)
        self.assertGreaterEqual(manager.flow_count(), 1)
        # Pending code survives until its own TTL; flow lookup is bounded.
        last_flow = flows[-1]['flow_id']
        self.assertEqual(manager.flow_status(last_flow)['state'], 'pending')


class QrCodeTests(unittest.TestCase):
    def test_qr_matrix_is_square_with_finder_patterns(self):
        url = 'http://192.168.1.20:8080/control#pair=ABCDEFGHIJKLMNOPQRSTUVWX'
        matrix = qr_matrix(url)
        size = len(matrix)
        self.assertGreaterEqual(size, 21)
        self.assertEqual((size - 21) % 4, 0)
        self.assertTrue(all(len(row) == size for row in matrix))
        for x, y in ((0, 0), (size - 7, 0), (0, size - 7)):
            for dy in range(7):
                for dx in range(7):
                    border = dx in (0, 6) or dy in (0, 6)
                    core = 2 <= dx <= 4 and 2 <= dy <= 4
                    self.assertEqual(bool(matrix[y + dy][x + dx]), border or core)
        self.assertEqual(matrix, qr_matrix(url))


class LauncherCapabilityTests(unittest.TestCase):
    def test_public_launcher_ready_and_capability_conflict_states(self):
        from scripts import windows_launcher as launcher
        good = {
            'checked_utc': '2026-12-15T00:00:00Z',
            'sharpcap': {'running': True, 'processes': []},
            'bridge': {'reachable': True, 'ping_ok': True, 'capability_matches': True},
            'gateway': {'health_ok': True, 'build_matches': True,
                        'capability_matches': True, 'owned': False},
            'token_available': True,
        }
        view = launcher.derive_launcher_view(good)
        self.assertEqual(view['state'], 'ready')
        self.assertEqual(view['action'], 'open_page')
        for target, mutate in (('gateway', {'capability_matches': False}),
                               ('bridge', {'capability_matches': False})):
            snapshot = json.loads(json.dumps(good))
            snapshot[target].update(mutate)
            view = launcher.derive_launcher_view(snapshot)
            self.assertEqual(view['state'], 'capability_mismatch')
            self.assertEqual(view['action'], 'show_guidance')
            self.assertTrue(view['abnormal'])

    def test_public_launcher_checks_bridge_adapter_commands_in_ping(self):
        from scripts import windows_launcher as launcher
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        seen = {}

        def serve():
            connection, _ = listener.accept()
            try:
                data = connection.makefile('rb').readline()
                seen.update(json.loads(data.decode('utf-8')))
                response = {'id': seen.get('id'), 'ok': True, 'result': {
                    'protocol': '0.2', 'backend': 'sharpcap-experimental',
                    'adapter_commands': ['sharpcap.annotation.status']}}
                connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
            finally:
                connection.close()
                listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        self.assertEqual(result['adapter_commands'], ['sharpcap.annotation.status'])
        self.assertEqual(seen['command'], 'ping')

    def test_conflicting_internal_gateway_is_reported_not_reused_or_killed(self):
        from scripts import windows_launcher as launcher
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'bridge').mkdir()
            (root / 'bridge' / 'gateway_control.py').write_text(
                "GATEWAY_BUILD = 'control-build'\n", encoding='utf-8')
            spawned = []
            terminated = []

            class FakeProcess(object):
                pid = 999
                returncode = None
                def poll(self):
                    return self.returncode
                def terminate(self):
                    terminated.append(True)
                    self.returncode = -15
                def kill(self):
                    terminated.append('kill')
                    self.returncode = -9
                def wait(self, timeout=None):
                    return self.returncode

            def spawn(*args, **kwargs):
                spawned.append((args, kwargs))
                return FakeProcess()

            health = {'connected': True, 'status': 200, 'error': None, 'json': {
                'gateway': 'up', 'build': 'internal-build',
                'features': ['observing-panel', 'control-panel'],
                'edition': 'internal',
                'capabilities': {'control': True, 'observing': True}}}
            bridge_probe = {'reachable': True, 'ping_ok': True, 'protocol': '0.2',
                            'backend': 'sharpcap-experimental',
                            'adapter_commands': ['preview.snapshot',
                                                 'sharpcap.annotation.status'],
                            'error': None}
            backend = launcher.LauncherBackend(
                root=root, token=TOKEN, expected_build='control-build',
                health_getter=lambda host, port, timeout: health,
                bridge_probe_fn=lambda *args: dict(bridge_probe),
                process_finder=lambda names: [{'pid': 1, 'name': 'sharpcap.exe'}],
                process_lookup=lambda pid: None,
                listener_lookup=lambda port: 123,
                tcp_probe=lambda host, port, timeout=0: True,
                spawn_factory=spawn, sleep=lambda seconds: None)
            probe = backend.probe()
            self.assertTrue(probe['gateway']['health_ok'])
            self.assertFalse(probe['gateway']['build_matches'])
            self.assertFalse(probe['gateway']['capability_matches'])
            self.assertFalse(probe['bridge']['capability_matches'])
            view = launcher.derive_launcher_view(probe)
            self.assertEqual(view['state'], 'capability_mismatch')
            started = backend.start_gateway()
            self.assertFalse(started['ok'])
            self.assertEqual(started['action'], 'capability_conflict')
            self.assertEqual(spawned, [])
            self.assertEqual(terminated, [])

            health['json'] = {
                'gateway': 'up', 'build': 'control-build',
                'features': ['control-panel', 'control-only'],
                'edition': 'control',
                'capabilities': {'control': True, 'observing': False}}
            bridge_probe['adapter_commands'] = list(CONTROL_ADAPTER_COMMANDS)
            probe = backend.probe()
            self.assertTrue(probe['gateway']['build_matches'])
            self.assertTrue(probe['gateway']['capability_matches'])
            self.assertTrue(probe['bridge']['capability_matches'])
            self.assertEqual(launcher.derive_launcher_view(probe)['state'], 'ready')
            reused = backend.start_gateway()
            self.assertTrue(reused['ok'])
            self.assertEqual(reused['action'], 'reused')
            self.assertEqual(spawned, [])


if __name__ == '__main__':
    unittest.main()
