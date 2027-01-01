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
        import bridge.focuser
        import bridge.livestack
        import bridge.sharpcap_features
        import bridge.solve
        import bridge.thermal
        modules = (bridge, bridge.catalog, bridge.config, bridge.control_api,
                   bridge.control_preview, bridge.controls, bridge.core, bridge.gateway_control,
                   bridge.gateway_core, bridge.mock, bridge.mount,
                   bridge.focuser, bridge.livestack, bridge.sharpcap_features,
                   bridge.solve, bridge.thermal)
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
import os, sys, threading, types, tempfile, time
os.environ['SHARPCAP_BRIDGE_OBSERVING'] = '1'
system = types.ModuleType('System')
system.Action = lambda callback: callback
class Environment:
    ProcessId = 4242
system.Environment = Environment
class TimeSpan:
    @staticmethod
    def FromSeconds(seconds):
        return ('seconds', float(seconds))
system.TimeSpan = TimeSpan
sys.modules['System'] = system
threading_module = types.ModuleType('System.Threading')
class CancellationTokenSource:
    instances = []
    def __init__(self):
        self.token = object()
        self.IsCancellationRequested = False
        self.disposed = False
        CancellationTokenSource.instances.append(self)
    @property
    def Token(self):
        return self.token
    def Cancel(self):
        self.IsCancellationRequested = True
    def Dispose(self):
        self.disposed = True
threading_module.CancellationTokenSource = CancellationTokenSource
sys.modules['System.Threading'] = threading_module
sharpcap_package = types.ModuleType('SharpCap')
sharpcap_ui = types.ModuleType('SharpCap.UI')
class CaptureLimitType:
    TimeLimited = 'TimeLimited'
sharpcap_ui.CaptureLimitType = CaptureLimitType
sharpcap_package.UI = sharpcap_ui
sys.modules['SharpCap'] = sharpcap_package
sys.modules['SharpCap.UI'] = sharpcap_ui

from bridge.control_api import CONTROL_ADAPTER_COMMANDS
from bridge.core import BridgeError
from bridge.sharpcap_control import ADAPTER_BUILD, SharpCapControlAdapter
assert ADAPTER_BUILD == 'touchui-adapter-20261225d'

class ControlValue:
    def __init__(self, value):
        self.Value = value

class DisplayStretch:
    BlackLevelControl = ControlValue(0.0)
    MidLevelControl = ControlValue(0.5)
    WhiteLevelControl = ControlValue(1.0)
    StretchEnabled = ControlValue(1)
    NegativeDisplay = False
    def __init__(self):
        self.calls = 0
        self.fail = False
        self.auto_calls = 0
        self.reset_calls = 0
        self.ContinuousAutoStretch = False
    def SaveAsViewed(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError('native save failed')
    def CalcAutoStretch(self):
        self.auto_calls += 1
    def Reset(self):
        self.reset_calls += 1

class ChoiceControl:
    Available = True
    ReadOnly = False
    Connected = True
    AutoAvailable = Automatic = False
    ManualAvailable = True
    def __init__(self, value, choices):
        self.Value = value
        self.AvailableValues = choices

class ThermalControl:
    def __init__(self, value, minimum=None, maximum=None, step=None,
                 available=True, read_only=False, connected=True,
                 manual_available=True, automatic=False, auto_available=False,
                 choices=None, ignore_write=False):
        self._value = value
        self.writes = []
        self.Available = available
        self.ReadOnly = read_only
        self.Connected = connected
        self.ManualAvailable = manual_available
        self.Automatic = automatic
        self.AutoAvailable = auto_available
        self.ignore_write = ignore_write
        if minimum is not None:
            self.Minimum = minimum
        if maximum is not None:
            self.Maximum = maximum
        if step is not None:
            self.Step = step
        if choices is not None:
            self.AvailableValues = choices
    @property
    def Value(self):
        return self._value
    @Value.setter
    def Value(self, value):
        self.writes.append(value)
        if not self.ignore_write:
            self._value = value

class NightMode:
    def __init__(self):
        self.Enabled = False

class Focuser:
    def __init__(self):
        self.Name = 'Test Focuser'
        self.Connected = True
        self.Position = 1000
        self.IsMoving = False
        self.Temperature = 20.5
        self.MaxStep = 5000
        self.StepSize = 1.0
        self.Absolute = True
        self.move_calls = []
        self.halt_calls = 0
    def Move(self, position):
        self.move_calls.append(position)
        self.Position = position
        self.IsMoving = True
    def Halt(self):
        self.halt_calls += 1
        self.IsMoving = False

class FocuserCollection:
    def __init__(self, focuser):
        self.SelectedFocuser = focuser

class LiveStackPoint:
    def __init__(self, x, y):
        self.X = x
        self.Y = y

class LiveStackActions:
    def __init__(self, transform):
        self.transform = transform
        self.calls = []
    def Pause(self):
        self.calls.append('Pause')
        self.transform.IsPaused = True
    def Resume(self):
        self.calls.append('Resume')
        self.transform.IsPaused = False
    def DoAutoStretch(self):
        self.calls.append('DoAutoStretch')
    def DoAutoWhiteBalance(self):
        self.calls.append('DoAutoWhiteBalance')

class LiveStackTransform:
    def __init__(self, directory):
        self.directory = directory
        self.StackedFrames = 10
        self.TotalFrames = 12
        self.LastSavedAtFrames = 0
        self.IsPaused = False
        self.AlignActive = True
        self.DriftOffset = LiveStackPoint(1.5, -0.25)
        self.Actions = LiveStackActions(self)
        self.saved_files = []
        self.save_args = []
        self.reset_calls = 0
        self.saved_seq = 0
    def Reset(self):
        self.reset_calls += 1
        self.StackedFrames = 0
        self.TotalFrames = 0
    def SaveFrame(self, bit_depth, filename):
        self.saved_seq += 1
        path = os.path.join(self.directory, 'stack_%d_%d.fits' % (bit_depth, self.saved_seq))
        self.save_args.append(('SaveFrame', bit_depth, filename))
        with open(path, 'wb') as stream:
            stream.write(b'stack-data')
        self.saved_files.append(path)
        return path
    def SaveFrameAsSeen(self, filename):
        self.saved_seq += 1
        path = os.path.join(self.directory, 'viewed_%d.png' % self.saved_seq)
        self.save_args.append(('SaveFrameAsSeen', None, filename))
        with open(path, 'wb') as stream:
            stream.write(b'viewed')
        self.saved_files.append(path)
        return path
    def GetSavedFiles(self):
        return list(self.saved_files)

class CaptureTask:
    def __init__(self):
        self.IsCompleted = False
        self.IsCanceled = False
        self.IsFaulted = False
        self.Exception = None

class CaptureConfig:
    def __init__(self):
        self.CaptureLimitType = None
        self.CaptureLimitTime = None
        self.CaptureLimitValue = None

class Camera:
    def __init__(self, device_name='Test Camera', video_device_id=None):
        self.DeviceName = device_name
        self.VideoDeviceId = video_device_id or ('sim-video:' + device_name)
        self.IsOpen = True
        self.Capturing = False
        self.CapturingSingleFrame = False
        self.CanStillCapture = True
        self.CanCapture = True
        self.CapturedFrameCount = 0
        self.IsTestCamera = True
        self.IsPreviewing = True
        self.CanRunInLiveMode = True
        self.LiveView = True
        self.Paused = False
        self.start_preview_calls = 0
        self.Controls = type('Controls', (), {
            'ColourSpace': ChoiceControl('RAW8', ['RAW8', 'RAW16']),
            'OutputFormat': ChoiceControl('PNG files (*.png)',
                                          ['PNG files (*.png)', 'FITS files (*.fits)',
                                           'AVI files (*.avi)', 'SER files (*.ser)']),
            'Temperature': ThermalControl(18.5, read_only=True),
            'HeatSinkTemperature': ThermalControl(22.0, read_only=True),
            'CoolerOnOff': ThermalControl('Off', choices=['Off', 'On']),
            'CoolerPower': ThermalControl(0.0, read_only=True),
            'TargetTemperature': ThermalControl(5.0, minimum=-10.0, maximum=30.0, step=0.5),
        })()
        self.CaptureConfig = CaptureConfig()
        self.capture_paths = []
        self.capture_task = None
        self.prepared = 0
        self.ran = 0
        self.stop_calls = 0
        self.cancel_calls = 0
        self.last_filename = None
    def CaptureSingleFrameToAsync(self, path, token, allow_previous=False):
        self.capture_paths.append((path, allow_previous))
        self.capture_task = CaptureTask()
        return self.capture_task
    def StartPreview(self):
        self.start_preview_calls += 1
        self.IsPreviewing = True
    def PrepareToCapture(self):
        self.prepared += 1
    def RunCapture(self):
        self.ran += 1
        self.Capturing = True
        self.last_filename = os.path.join('recordings', 'capture.avi')
    def StopCapture(self):
        self.stop_calls += 1
        self.Capturing = False
    def CancelCapture(self):
        self.cancel_calls += 1
        self.Capturing = False
    def __str__(self):
        return self.DeviceName

class CameraCollection:
    def __init__(self, items):
        self.items = list(items)
    @property
    def Count(self):
        return len(self.items)
    def __getitem__(self, index):
        return self.items[index]

class Dispatcher:
    def Invoke(self, callback):
        # Model SharpCap's real dispatcher: the callback runs on the UI thread
        # while the request thread waits.  Re-entering a non-reentrant lock
        # held by the caller therefore deadlocks instead of passing silently.
        outcome = {}
        def run():
            try:
                outcome['value'] = callback()
            except Exception as error:
                outcome['error'] = error
        worker = threading.Thread(target=run, name='fake-sharpcap-ui')
        worker.daemon = True
        worker.start()
        worker.join(3.0)
        if worker.is_alive():
            raise RuntimeError('UI callback deadlocked waiting on a caller-held lock')
        if 'error' in outcome:
            raise outcome['error']
        return outcome.get('value')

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

class FakeMountType:
    def __str__(self):
        return 'SharpCap.MountProxy.ASCOM.MountInterceptionProxy'

class FakeAscomMount:
    def __init__(self, connected=False):
        self.Name = 'Test ASCOM Mount'
        self.Description = 'Test ASCOM Mount Description'
        self.DriverInfo = 'TestMountDriver, Version=1.0.0.0'
        self.DriverVersion = '1.0.0.0'
        self.Connected = connected
        self.CanSlewAsync = True
        self.CanSync = True
        self.CanSetTracking = True
        self.EquatorialSystem = 'Topocentric'
        self.AlignmentMode = 'GermanPolar'
        self.SiteLatitude = 31.2
        self.SiteLongitude = 121.4
    def GetType(self):
        return FakeMountType()

class FakeMount:
    def __init__(self, connected=False):
        self.Name = 'Test Mount'
        self.MountType = 'Equatorial'
        self.HardwareType = 'Telescope'
        self.AscomMount = FakeAscomMount(connected)
        self._connected = bool(connected)
        self._initialized = False
        self.connect_calls = []
        self.Tracking = False
        self.Slewing = False
        self.RA = 1.0
        self.Dec = 2.0
        self.Epoch = 'J2000'
        self.Parked = False
        self.CanGoto = True
        self.CanSync = True
        self.CanParkUnpark = True
        self.CanMoveAxis = True
        self._initialized = True
    @property
    def Connected(self):
        return self._connected
    @Connected.setter
    def Connected(self, value):
        if not getattr(self, '_initialized', False):
            self._connected = bool(value)
            return
        self.connect_calls.append(bool(value))
        self._connected = bool(value)
        self.AscomMount.Connected = bool(value)

class FakeMountCollection:
    def __init__(self, mount):
        self.SelectedMount = mount
        self.items = [mount]
    @property
    def Count(self):
        return len(self.items)
    def __getitem__(self, index):
        return self.items[index]

class Application:
    def __init__(self):
        first = Camera('Test Camera')
        second = Camera('Second Camera')
        self.Cameras = CameraCollection([first, second])
        self.SelectedCamera = first
        self.Dispatcher = Dispatcher()
        self.DisplayStretch = DisplayStretch()
        self.ZoomPercent = 100
        self.CaptureFolder = r'C:\Captures'
        self.TargetName = 'Capture'
        self.Focusers = FocuserCollection(Focuser())
        self.IsLiveStacking = False
        self.LiveStacking = None
        self.NightModeControl = NightMode()
        self.KeepAwake = False
        self.DeepSkyAnnotation = Annotation()
        self.PixelPositionProvider = Provider()
        self.Mounts = FakeMountCollection(FakeMount(connected=False))
    def GetLastCaptureFilename(self):
        return self.SelectedCamera.last_filename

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
display = adapter.display_get({})
assert display['available'] is True
assert display['continuous_auto_stretch'] is False
auto_display = adapter.display_stretch({'mode': 'auto'})
assert auto_display['continuous_auto_stretch'] is False
assert app.DisplayStretch.auto_calls == 1
cont_display = adapter.display_stretch({'mode': 'continuous'})
assert cont_display['continuous_auto_stretch'] is True
assert app.DisplayStretch.auto_calls == 2
off_display = adapter.display_stretch({'mode': 'continuous_off'})
assert off_display['continuous_auto_stretch'] is False
reset_display = adapter.display_stretch({'mode': 'reset'})
assert reset_display['available'] is True and app.DisplayStretch.reset_calls == 1
assert adapter._enable_continuous_auto_stretch_native() is True
assert app.DisplayStretch.ContinuousAutoStretch is True
app.DisplayStretch.ContinuousAutoStretch = False
app.DisplayStretch.auto_calls = 0
device_preview = adapter.control_preview.start(
    {'max_frames': 1, 'max_seconds': 5, 'auto_stretch': True})
assert device_preview['state'] == 'active'
assert app.DisplayStretch.ContinuousAutoStretch is True
assert app.DisplayStretch.auto_calls == 1
adapter.control_preview.stop({})
app.DisplayStretch.ContinuousAutoStretch = False
for bad_stretch in ({'mode': 'bogus'}, {}, {'mode': 'continuous', 'x': 1}):
    try:
        adapter.display_stretch(bad_stretch)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad_stretch, error.code)
    else:
        raise AssertionError('display.stretch accepted invalid params: %r' % (bad_stretch,))
assert display['zoom_available'] is True and display['zoom'] == 100.0
assert adapter.display_zoom_set({'zoom': 0})['zoom'] == 0.0
assert app.ZoomPercent == 0
assert adapter.display_zoom_set({'zoom': 200})['zoom'] == 200.0
for bad in ({'zoom': True}, {'zoom': 12.5}, {'zoom': -1}, {'zoom': 1601}, {}):
    try:
        adapter.display_zoom_set(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('display.zoom.set accepted invalid params: %r' % (bad,))
colour = adapter.set_format({'value': 'RAW16'})
assert colour['controls']['ColourSpace']['value'] == 'RAW16'
output = adapter.set_output_format({'value': 'FITS files (*.fits)'})
assert output['controls']['OutputFormat']['value'] == 'FITS files (*.fits)'
for bad in ({'value': 'UNKNOWN'}, {}, {'value': 1}):
    try:
        adapter.set_output_format(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('output format accepted invalid params: %r' % (bad,))

cameras = adapter.camera_list({})
assert cameras['available'] is True and len(cameras['cameras']) == 2
assert cameras['selected_index'] == 0 and cameras['cameras'][0]['selected'] is True
# Phase 12B: each entry exposes an opaque stable identity derived from
# SharpCap's VideoDeviceId, never the raw driver string.
first_id = cameras['cameras'][0]['device_id']
second_id = cameras['cameras'][1]['device_id']
assert isinstance(first_id, str) and len(first_id) == 16, first_id
assert isinstance(second_id, str) and len(second_id) == 16, second_id
assert first_id != second_id and 'sim-video' not in first_id
snapshot_now = adapter.snapshot()
assert snapshot_now['device_id'] == first_id
switched = adapter.camera_select({'index': 1, 'device_name': 'Second Camera',
                                  'device_id': second_id})
assert switched['camera'] == 'Second Camera'
assert app.SelectedCamera is app.Cameras[1]
cameras = adapter.camera_list({})
assert cameras['selected_index'] == 1 and cameras['cameras'][1]['selected'] is True
# Wrong/duplicate identity at the same name/index must still be rejected.
for bad in ({'index': 1, 'device_name': 'Second Camera', 'device_id': first_id},
            {'index': 1, 'device_name': 'Second Camera', 'device_id': 'f' * 16},
            {'index': 1, 'device_name': 'Second Camera', 'device_id': 123},
            {'index': 1, 'device_name': 'Second Camera', 'device_id': 'x' * 65},
            {'index': 1, 'device_name': 'Second Camera', 'device_id': ''}):
    try:
        adapter.camera_select(bad)
    except BridgeError as error:
        assert error.code in ('camera_list_changed', 'invalid_params'), (bad, error.code)
    else:
        raise AssertionError('camera.select accepted bad identity: %r' % (bad,))
# Duplicate same-name cameras are distinguished by their stable identity.
dup_collection = CameraCollection([Camera('Test Camera'),
                                   Camera('Second Camera'),
                                   Camera('Second Camera', 'sim-video:second-b')])
saved_collection = app.Cameras
saved_selected = app.SelectedCamera
app.Cameras = dup_collection
app.SelectedCamera = dup_collection[1]
try:
    dup_list = adapter.camera_list({})
    assert [c['device_name'] for c in dup_list['cameras']] == [
        'Test Camera', 'Second Camera', 'Second Camera']
    assert len({c['device_id'] for c in dup_list['cameras']}) == 3
    chosen = dup_list['cameras'][2]
    picked = adapter.camera_select({'index': chosen['index'],
                                    'device_name': chosen['device_name'],
                                    'device_id': chosen['device_id']})
    assert picked['camera'] == 'Second Camera'
    assert app.SelectedCamera is dup_collection[2]
    try:
        adapter.camera_select({'index': 1, 'device_name': 'Second Camera',
                               'device_id': chosen['device_id']})
    except BridgeError as error:
        assert error.code == 'camera_list_changed', error.code
    else:
        raise AssertionError('duplicate-name camera accepted wrong identity')
finally:
    app.Cameras = saved_collection
    app.SelectedCamera = saved_selected
for bad in ({'index': 0, 'device_name': 'Wrong Camera'},
            {'index': 2, 'device_name': 'Second Camera'}):
    try:
        adapter.camera_select(bad)
    except BridgeError as error:
        assert error.code == 'camera_list_changed', (bad, error.code)
    else:
        raise AssertionError('camera.select accepted stale list: %r' % (bad,))
for bad in ({'index': True, 'device_name': 'Test Camera'},
            {'index': 0}, {'index': 0, 'device_name': ''}):
    try:
        adapter.camera_select(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('camera.select accepted invalid params: %r' % (bad,))
app.SelectedCamera.Capturing = True
try:
    adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('camera switch allowed during capture')
app.SelectedCamera.Capturing = False
app.DeepSkyAnnotation.IsActive = True
try:
    adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('camera switch allowed during annotation')
app.DeepSkyAnnotation.IsActive = False
same = adapter.camera_select({'index': 1, 'device_name': 'Second Camera'})
assert same['camera'] == 'Second Camera'
adapter.control_preview.session = {'frames_remaining': 1, 'deadline': time.monotonic() + 60}
try:
    adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('camera switch allowed during live preview')
adapter.control_preview.session = None
with adapter.mount.jog_lock:
    adapter.mount.jog = {'lease_id': 'test-jog'}
try:
    adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('camera switch allowed during mount jog')
with adapter.mount.jog_lock:
    adapter.mount.jog = None

mount_list = adapter.command_handlers['mount.list']({})
assert mount_list['available'] is True and len(mount_list['mounts']) == 1
assert mount_list['selected_index'] == 0 and mount_list['mounts'][0]['selected'] is True
assert mount_list['mounts'][0]['connected'] is False
assert 'mount.connection.set' not in adapter.command_handlers
assert not hasattr(adapter.mount, 'connection_set')
mount_snapshot = adapter.mount.status({})['mount']
assert mount_snapshot['identity']['allowed'] is False
assert mount_snapshot['connection']['disconnected_confirmed'] is True

# Real still capture and native recording (simulated SharpCap APIs).
capture_dir = tempfile.mkdtemp()
app.CaptureFolder = capture_dir
camera = app.SelectedCamera
camera.Controls.OutputFormat.Value = 'PNG files (*.png)'
camera.last_filename = None
still = adapter.command_handlers['camera.capture.still']({})
assert still['still']['state'] == 'capturing', still
still_path = still['still']['path']
assert still_path.startswith(capture_dir) and still_path.endswith('.png'), still_path
assert camera.capture_paths[-1][1] is False
assert adapter.capture_busy() is True
for label, call in (
        ('still', lambda: adapter.command_handlers['camera.capture.still']({})),
        ('recording', lambda: adapter.command_handlers['camera.recording.start']({'duration_seconds': 5})),
        ('output format', lambda: adapter.set_output_format({'value': 'FITS files (*.fits)'})),
        ('camera select', lambda: adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})),
        ('save viewed', lambda: adapter.save_viewed({})),
        ('annotation', lambda: adapter.sharpcap_annotation_start({'mode': 'nearby'})),
        ('jog', lambda: adapter.command_handlers['mount.jog.start']({}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError('capture busy guard allowed %s during still capture' % label)
with open(still_path, 'wb') as handle:
    handle.write(b'png-data')
camera.capture_task.IsCompleted = True
still_status = adapter.command_handlers['camera.capture.status']({})
assert still_status['still']['state'] == 'saved', still_status['still']
assert still_status['still']['saved'] is True and still_status['still']['file_size'] == 8
assert adapter.capture_busy() is False
second = adapter.command_handlers['camera.capture.still']({})
second_id = second['still']['capture_id']
cancelling = adapter.command_handlers['camera.capture.cancel']({'capture_id': second_id})
assert cancelling['still']['state'] == 'cancelling', cancelling['still']
camera.capture_task.IsCanceled = True
camera.capture_task.IsCompleted = True
cancelled = adapter.command_handlers['camera.capture.status']({})
assert cancelled['still']['state'] == 'cancelled' and cancelled['still']['saved'] is False
assert adapter.save_viewed({})['triggered'] is True

# Video formats disable the lightweight SaveAsViewed path.
assert adapter.set_output_format({'value': 'AVI files (*.avi)'})['controls']['OutputFormat']['value'] == 'AVI files (*.avi)'
try:
    adapter.save_viewed({})
except BridgeError as error:
    assert error.code == 'capture_format_unsupported', error.code
else:
    raise AssertionError('save viewed allowed with AVI output format')
recording = adapter.command_handlers['camera.recording.start']({'duration_seconds': 15})
assert recording['recording']['state'] == 'recording', recording['recording']
assert recording['recording']['format'] == 'AVI'
assert camera.prepared == 1 and camera.ran == 1
assert camera.CaptureConfig.CaptureLimitType == 'TimeLimited'
assert camera.CaptureConfig.CaptureLimitTime == ('seconds', 15.0)
assert adapter.capture_busy() is True
for label, call in (
        ('still', lambda: adapter.command_handlers['camera.capture.still']({})),
        ('recording', lambda: adapter.command_handlers['camera.recording.start']({'duration_seconds': 5})),
        ('output format', lambda: adapter.set_output_format({'value': 'PNG files (*.png)'})),
        ('camera select', lambda: adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})),
        ('save viewed', lambda: adapter.save_viewed({})),
        ('annotation', lambda: adapter.sharpcap_annotation_start({'mode': 'nearby'})),
        ('jog', lambda: adapter.command_handlers['mount.jog.start']({}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError('capture busy guard allowed %s during recording' % label)
camera.CapturedFrameCount = 77
active = adapter.command_handlers['camera.capture.status']({})
assert active['recording']['active'] is True and active['recording']['frame_count'] == 77
stopped = adapter.command_handlers['camera.recording.stop']({})
assert stopped['recording']['state'] == 'stopped', stopped['recording']
assert stopped['recording']['stop_confirmed'] is True and stopped['recording']['stop_requested'] is True
assert camera.stop_calls == 1 and camera.Capturing is False
assert adapter.capture_busy() is False
assert adapter.set_output_format({'value': 'PNG files (*.png)'})['controls']['OutputFormat']['value'] == 'PNG files (*.png)'

# A recording started directly in SharpCap is reported and can be stopped.
camera.Capturing = True
external = adapter.command_handlers['camera.capture.status']({})
assert external['recording']['external'] is True and external['recording']['active'] is True
external_stop = adapter.command_handlers['camera.recording.stop']({})
assert external_stop['recording']['state'] == 'stopped', external_stop['recording']
assert external_stop['recording']['external'] is True and camera.stop_calls == 2
assert camera.Capturing is False

# External SharpCap recording (before any TouchUI status poll) blocks all
# mutating/start commands in the UI callback, even with a disconnected mount.
camera.Capturing = True
for label, call in (
        ('goto', lambda: adapter.command_handlers['mount.goto']({'ra_hours': 1.0, 'dec_deg': 2.0})),
        ('jog', lambda: adapter.command_handlers['mount.jog.start']({'axis': 0, 'direction': 1, 'rate_index': 0, 'lease_seconds': 2})),
        ('still', lambda: adapter.command_handlers['camera.capture.still']({})),
        ('recording', lambda: adapter.command_handlers['camera.recording.start']({'duration_seconds': 5})),
        ('format', lambda: adapter.set_output_format({'value': 'FITS files (*.fits)'})),
        ('camera select', lambda: adapter.camera_select({'index': 0, 'device_name': 'Test Camera'})),
        ('solve identify', lambda: adapter.command_handlers['annotation.identify.start']({})),
        ('annotation', lambda: adapter.command_handlers['sharpcap.annotation.start']({'mode': 'nearby'})),
        ('focuser', lambda: adapter.focuser_move({'position': 1200})),
        ('save viewed', lambda: adapter.save_viewed({}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError('external recording allowed %s' % label)
camera.Capturing = False
camera.CapturingSingleFrame = True
for label, call in (
        ('goto single', lambda: adapter.command_handlers['mount.goto']({'ra_hours': 1.0, 'dec_deg': 2.0})),
        ('jog single', lambda: adapter.command_handlers['mount.jog.start']({'axis': 0, 'direction': 1, 'rate_index': 0, 'lease_seconds': 2})),
        ('format single', lambda: adapter.set_output_format({'value': 'FITS files (*.fits)'})),
        ('select single', lambda: adapter.camera_select({'index': 0, 'device_name': 'Test Camera'}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError('external single-frame capture allowed %s' % label)
camera.CapturingSingleFrame = False

# Capture admission in the "starting" state also blocks GoTo/Jog.
adapter.capture.starting = True
try:
    for label, call in (
            ('goto starting', lambda: adapter.command_handlers['mount.goto']({'ra_hours': 1.0, 'dec_deg': 2.0})),
            ('jog starting', lambda: adapter.command_handlers['mount.jog.start']({'axis': 0, 'direction': 1, 'rate_index': 0, 'lease_seconds': 2}))):
        try:
            call()
        except BridgeError as error:
            assert error.code == 'busy', (label, error.code)
        else:
            raise AssertionError('capture starting allowed %s' % label)
finally:
    adapter.capture.starting = False

# Capture start, GoTo start and Jog start all share the same non-blocking
# admission lock, so at most one can be admitted at a time.
admission_held = threading.Event()
admission_release = threading.Event()

def hold_admission_lock():
    adapter.solves.lock.acquire()
    admission_held.set()
    admission_release.wait(2.0)
    adapter.solves.lock.release()

admission_thread = threading.Thread(target=hold_admission_lock)
admission_thread.start()
assert admission_held.wait(2.0)
try:
    for label, call in (
            ('goto locked', lambda: adapter.command_handlers['mount.goto']({'ra_hours': 1.0, 'dec_deg': 2.0})),
            ('jog locked', lambda: adapter.command_handlers['mount.jog.start']({'axis': 0, 'direction': 1, 'rate_index': 0, 'lease_seconds': 2})),
            ('still locked', lambda: adapter.command_handlers['camera.capture.still']({})),
            ('format locked', lambda: adapter.set_output_format({'value': 'FITS files (*.fits)'}))):
        try:
            call()
        except BridgeError as error:
            assert error.code == 'busy', (label, error.code)
        else:
            raise AssertionError('admission lock allowed %s' % label)
finally:
    admission_release.set()
    admission_thread.join(2.0)
assert not admission_thread.is_alive()

# SharpCap target name, night mode, keep-awake and native live-view shortcuts.
scope = adapter.command_handlers['scope.status']({})
assert scope['target_name']['available'] is True and scope['target_name']['value'] == 'Capture'
assert scope['night_mode']['available'] is True and scope['night_mode']['enabled'] is False
assert scope['keep_awake']['available'] is True and scope['keep_awake']['enabled'] is False
assert scope['live_view']['available'] is True and scope['live_view']['live_view'] is True
assert scope['live_view']['is_previewing'] is True
assert scope['live_view']['can_run_in_live_mode'] is True
named = adapter.scope_target_name_set({'value': '  M42  '})
assert named['confirmed'] is True and named['readback'] == 'M42'
assert app.TargetName == 'M42'
assert named['scope']['target_name']['value'] == 'M42'
for bad in ({'value': ''}, {'value': 'a' * 129}, {'value': 'M/42'},
            {'value': 'M42\n'}, {'value': 'M' + chr(1)}, {}):
    try:
        adapter.scope_target_name_set(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('target name accepted invalid value: %r' % (bad,))
assert app.TargetName == 'M42'
night = adapter.scope_night_mode_set({'enabled': True})
assert night['confirmed'] is True and app.NightModeControl.Enabled is True
assert night['scope']['night_mode']['enabled'] is True
night_off = adapter.scope_night_mode_set({'enabled': False})
assert night_off['confirmed'] is True and app.NightModeControl.Enabled is False
for bad in ({'enabled': 1}, {'enabled': 'true'}, {}):
    try:
        adapter.scope_night_mode_set(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('night mode accepted invalid params: %r' % (bad,))
saved_night = app.NightModeControl
app.NightModeControl = None
try:
    adapter.scope_night_mode_set({'enabled': True})
except BridgeError as error:
    assert error.code == 'unsupported', error.code
else:
    raise AssertionError('night mode succeeded without NightModeControl')
app.NightModeControl = saved_night
awake = adapter.scope_keep_awake_set({'enabled': True})
assert awake['confirmed'] is True and app.KeepAwake is True
assert awake['scope']['keep_awake']['enabled'] is True
awake_off = adapter.scope_keep_awake_set({'enabled': False})
assert awake_off['confirmed'] is True and app.KeepAwake is False
saved_awake = app.KeepAwake
app.KeepAwake = None
try:
    adapter.scope_keep_awake_set({'enabled': True})
except BridgeError as error:
    assert error.code == 'unsupported', error.code
else:
    raise AssertionError('keep awake succeeded without application setting')
app.KeepAwake = saved_awake
restored_noop = adapter.scope_live_view_restore({})
assert restored_noop['changed'] is False and restored_noop['confirmed'] is True
camera.LiveView = False
camera.IsPreviewing = False
starts_before = camera.start_preview_calls
restored = adapter.scope_live_view_restore({})
assert restored['confirmed'] is True and restored['changed'] is True
assert camera.LiveView is True and camera.IsPreviewing is True
assert camera.start_preview_calls == starts_before + 1
assert 'live_view' in restored['changes'] and 'start_preview' in restored['changes']
assert restored['scope']['live_view']['live_view'] is True
camera.Capturing = True
try:
    adapter.scope_live_view_restore({})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('live view restored during capture')
camera.Capturing = False
app.DeepSkyAnnotation.IsActive = True
try:
    adapter.scope_live_view_restore({})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('live view restored during annotation')
app.DeepSkyAnnotation.IsActive = False
adapter.control_preview.session = {'frames_remaining': 1, 'deadline': time.monotonic() + 60}
try:
    adapter.scope_live_view_restore({})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('live view restored during preview session')
adapter.control_preview.session = None
for bad in ({'x': 1},):
    try:
        adapter.scope_live_view_restore(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', error.code
    else:
        raise AssertionError('live view restore accepted parameters')

# Camera temperature and cooling are capability-gated and explicit.
thermal = adapter.command_handlers['camera.thermal.status']({})
assert thermal['available'] is True and thermal['cooling_supported'] is True
assert thermal['temperature_available'] is True and thermal['temperature_c'] == 18.5
assert thermal['cooler_on'] is False and thermal['cooler_on_controllable'] is True
assert thermal['target_temperature_c'] == 5.0
assert thermal['target_temperature_controllable'] is True
assert thermal['target_min_c'] == -10.0 and thermal['target_max_c'] == 30.0
target_result = adapter.command_handlers['camera.thermal.set']({'target_temperature': 3.5})
assert target_result['confirmed'] is True
assert target_result['readback_temperature_c'] == 3.5
assert camera.Controls.TargetTemperature.Value == 3.5
assert target_result['thermal']['target_temperature_c'] == 3.5
cooler_result = adapter.command_handlers['camera.thermal.set']({'cooler_on': True})
assert cooler_result['confirmed'] is True
assert cooler_result['readback_cooler_on'] is True
assert camera.Controls.CoolerOnOff.Value == 'On'
assert cooler_result['thermal']['cooler_on'] is True
cooler_off = adapter.command_handlers['camera.thermal.set']({'cooler_on': False})
assert cooler_off['confirmed'] is True and camera.Controls.CoolerOnOff.Value == 'Off'
try:
    adapter.command_handlers['camera.thermal.set']({'target_temperature': 99.0})
except BridgeError as error:
    assert error.code == 'out_of_range', error.code
else:
    raise AssertionError('target temperature accepted out-of-range value')
assert camera.Controls.TargetTemperature.Value == 3.5
for bad in ({}, {'target_temperature': True}, {'target_temperature': '3'},
            {'target_temperature': 10 ** 400},
            {'cooler_on': 'on'}, {'cooler_on': True, 'target_temperature': 1.0},
            {'x': 1}):
    try:
        adapter.command_handlers['camera.thermal.set'](bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('thermal set accepted invalid params: %r' % (bad,))
camera.Capturing = True
try:
    adapter.command_handlers['camera.thermal.set']({'target_temperature': 2.0})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('thermal set allowed during capture')
camera.Capturing = False
saved_controls = camera.Controls
camera.Controls = type('UncooledControls', (), {
    'Temperature': ThermalControl(24.0, read_only=True),
})()
uncooled = adapter.command_handlers['camera.thermal.status']({})
assert uncooled['available'] is True and uncooled['cooling_supported'] is False
assert uncooled['reason'] == 'cooling_unsupported'
for payload in ({'target_temperature': 2.0}, {'cooler_on': True}):
    try:
        adapter.command_handlers['camera.thermal.set'](payload)
    except BridgeError as error:
        assert error.code == 'unsupported', (payload, error.code)
    else:
        raise AssertionError('unsupported camera accepted cooling write: %r' % (payload,))
camera.Controls = saved_controls

# Electric focuser: explicit, capability-gated movement and stop readback.
focuser = app.Focusers.SelectedFocuser
focus_status = adapter.command_handlers['focuser.status']({})
assert focus_status['available'] is True and focus_status['connected'] is True
assert focus_status['name'] == 'Test Focuser' and focus_status['position'] == 1000
assert focus_status['is_moving'] is False and focus_status['can_move'] is True
assert focus_status['can_stop'] is True and focus_status['max_step'] == 5000
assert focus_status['temperature_c'] == 20.5 and focus_status['stop_method'] == 'Halt'
for bad in ({}, {'position': True}, {'position': '1200'}, {'position': 1200.5},
            {'position': 1200, 'x': 1}):
    try:
        adapter.focuser_move(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('focuser.move accepted invalid params: %r' % (bad,))
for bad in (-1, 5001):
    try:
        adapter.focuser_move({'position': bad})
    except BridgeError as error:
        assert error.code == 'out_of_range', (bad, error.code)
    else:
        raise AssertionError('focuser.move accepted out-of-range target: %r' % (bad,))
assert focuser.move_calls == []
moved = adapter.focuser_move({'position': 1500})
assert moved['accepted'] is True and moved['arrived'] is False
assert moved['before_position'] == 1000 and moved['readback_position'] == 1500
assert moved['moving'] is True and focuser.move_calls == [1500]
assert moved['focuser']['move_pending'] is True
try:
    adapter.focuser_move({'position': 1600})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('focuser accepted a second move while pending')
assert focuser.move_calls == [1500]
focuser.IsMoving = False
settled = adapter.focuser_status({})
assert settled['is_moving'] is False and settled['move_pending'] is False
assert settled['target_position'] is None
# Focusing while the read-only live preview session is active is allowed.
adapter.control_preview.session = {'frames_remaining': 1, 'deadline': time.monotonic() + 60}
preview_move = adapter.focuser_move({'position': 1600})
assert preview_move['accepted'] is True and focuser.move_calls == [1500, 1600]
focuser.IsMoving = False
after_preview = adapter.focuser_status({})
assert after_preview['move_pending'] is False
adapter.control_preview.session = None
# Guards: capture, annotation and mount jog refuse movement.
camera.Capturing = True
try:
    adapter.focuser_move({'position': 1700})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('focuser moved during capture')
camera.Capturing = False
app.DeepSkyAnnotation.IsActive = True
try:
    adapter.focuser_move({'position': 1700})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('focuser moved during annotation')
app.DeepSkyAnnotation.IsActive = False
with adapter.mount.jog_lock:
    adapter.mount.jog = {'lease_id': 'focuser-jog'}
try:
    adapter.focuser_move({'position': 1700})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('focuser moved during mount jog')
with adapter.mount.jog_lock:
    adapter.mount.jog = None
# Stop works even while a capture guard is active and confirms from readback.
focuser.IsMoving = True
camera.Capturing = True
stopped = adapter.focuser_stop({})
assert stopped['confirmed'] is True and stopped['stop_method'] == 'Halt'
assert focuser.halt_calls == 1 and focuser.IsMoving is False
camera.Capturing = False
# No stop method -> structured unsupported, no movement.
focuser.Halt = None
assert adapter.focuser_status({})['can_stop'] is False
try:
    adapter.focuser_stop({})
except BridgeError as error:
    assert error.code == 'unsupported', error.code
else:
    raise AssertionError('focuser stop succeeded without a stop method')
focuser.Halt = Focuser.Halt.__get__(focuser)
# Disconnected focuser refuses move and stop.
focuser.Connected = False
disconnected = adapter.focuser_status({})
assert disconnected['connected'] is False and disconnected['can_move'] is False
for label, call in (('move', lambda: adapter.focuser_move({'position': 1700})),
                    ('stop', lambda: adapter.focuser_stop({}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'focuser_disconnected', (label, error.code)
    else:
        raise AssertionError('disconnected focuser accepted %s' % label)
focuser.Connected = True
assert app.Mounts.SelectedMount.Tracking is False
assert app.Mounts.SelectedMount.connect_calls == []
assert not hasattr(adapter.mount, 'connection_set')
# No focuser selected -> unavailable status and structured refusal.
app.Focusers.SelectedFocuser = None
missing_focuser = adapter.focuser_status({})
assert missing_focuser['available'] is False and missing_focuser['reason'] == 'no_focuser'
for label, call in (('move', lambda: adapter.focuser_move({'position': 1200})),
                    ('stop', lambda: adapter.focuser_stop({}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'no_focuser', (label, error.code)
    else:
        raise AssertionError('missing focuser accepted %s' % label)
app.Focusers.SelectedFocuser = focuser

# Live Stacking: capability-gated control of an active SharpCap session only.
inactive_stack = adapter.livestack_status({})
assert inactive_stack['supported'] is True and inactive_stack['active'] is False
assert inactive_stack['reason'] == 'not_active' and inactive_stack['can_save_stack'] is False
for label, call in (('action', lambda: adapter.livestack_action({'action': 'reset'})),
                    ('save', lambda: adapter.livestack_save({'mode': 'stack'}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'livestack_inactive', (label, error.code)
    else:
        raise AssertionError('inactive live stack accepted %s' % label)
live_stack = LiveStackTransform(tempfile.mkdtemp())
mount_before = app.Mounts.SelectedMount
app.LiveStacking = live_stack
live_status = adapter.livestack_status({})
assert live_status['active'] is False and live_status['transform_present'] is True
app.IsLiveStacking = True
app.LiveStacking = live_stack
live_status = adapter.livestack_status({})
assert live_status['active'] is True and live_status['stacked_frames'] == 10
assert live_status['total_frames'] == 12 and live_status['paused'] is False
assert live_status['drift_offset'] == {'x': 1.5, 'y': -0.25}
assert live_status['can_pause'] is True and live_status['can_save_stack'] is True
assert live_status['save_stack_method'] == 'SaveFrame'
assert live_status['save_viewed_method'] == 'SaveFrameAsSeen'
paused_ls = adapter.livestack_action({'action': 'pause'})
assert paused_ls['confirmed'] is True and paused_ls['method'] == 'Actions.Pause'
assert live_stack.IsPaused is True and live_stack.Actions.calls == ['Pause']
try:
    adapter.livestack_action({'action': 'pause'})
except BridgeError as error:
    assert error.code == 'invalid_state', error.code
else:
    raise AssertionError('live stack accepted duplicate pause')
resumed_ls = adapter.livestack_action({'action': 'resume'})
assert resumed_ls['confirmed'] is True and live_stack.IsPaused is False
stretch_ls = adapter.livestack_action({'action': 'auto_stretch'})
assert stretch_ls['dispatched'] is True and stretch_ls['confirmed'] is None
assert live_stack.Actions.calls[-1] == 'DoAutoStretch'
balance_ls = adapter.livestack_action({'action': 'auto_white_balance'})
assert balance_ls['dispatched'] is True and live_stack.Actions.calls[-1] == 'DoAutoWhiteBalance'
saved_ls = adapter.livestack_save({'mode': 'stack', 'bit_depth': 16})
assert saved_ls['confirmed'] is True and saved_ls['method'] == 'SaveFrame'
assert saved_ls['bit_depth'] == 16 and saved_ls['file_size'] > 0
assert os.path.isfile(saved_ls['file'])
assert live_stack.save_args[-1] == ('SaveFrame', 16, None)
saved_default = adapter.livestack_save({'mode': 'stack'})
assert saved_default['bit_depth'] == 16 and saved_default['confirmed'] is True
viewed_ls = adapter.livestack_save({'mode': 'viewed'})
assert viewed_ls['confirmed'] is True and viewed_ls['method'] == 'SaveFrameAsSeen'
assert live_stack.save_args[-1] == ('SaveFrameAsSeen', None, None)
for bad in ({}, {'action': 'start'}, {'action': 'stop'}, {'action': 'pause', 'x': 1}):
    try:
        adapter.livestack_action(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('livestack.action accepted %r' % (bad,))
for bad in ({}, {'mode': 'other'}, {'mode': 'viewed', 'bit_depth': 8},
            {'mode': 'stack', 'bit_depth': 32}, {'mode': 'stack', 'filename': 'x'}):
    try:
        adapter.livestack_save(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('livestack.save accepted %r' % (bad,))
reset_ls = adapter.livestack_action({'action': 'reset'})
assert reset_ls['confirmed'] is True and live_stack.StackedFrames == 0
try:
    adapter.livestack_save({'mode': 'stack'})
except BridgeError as error:
    assert error.code == 'empty_stack', error.code
else:
    raise AssertionError('empty live stack was saved')
live_stack.StackedFrames = 5
adapter.capture.starting = True
for label, call in (('action', lambda: adapter.livestack_action({'action': 'reset'})),
                    ('save', lambda: adapter.livestack_save({'mode': 'stack'}))):
    try:
        call()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError('live stack %s ran during capture' % label)
adapter.capture.starting = False
with adapter.mount.jog_lock:
    adapter.mount.jog = {'lease_id': 'live-stack-jog'}
try:
    adapter.livestack_save({'mode': 'stack'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('live stack saved during mount jog')
with adapter.mount.jog_lock:
    adapter.mount.jog = None
original_solve_lock = adapter.solves.lock
adapter.solves.lock = threading.Lock()
assert adapter.solves.lock.acquire(False)
try:
    adapter.livestack_action({'action': 'auto_stretch'})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('live stack action bypassed solver admission lock')
finally:
    adapter.solves.lock.release()
    adapter.solves.lock = original_solve_lock
assert app.Mounts.SelectedMount is mount_before
assert app.Mounts.SelectedMount.Tracking is False
assert sorted(adapter.command_handlers) == sorted(CONTROL_ADAPTER_COMMANDS)
for name in adapter.command_handlers:
    assert not (name.startswith('livestack.') and
                (name.endswith('.start') or name.endswith('.stop'))), name
app.LiveStacking = None
app.IsLiveStacking = False
adapter.control_preview.close()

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
        # Pass the large contract script on stdin: Windows CreateProcess caps a
        # command line at about 32K characters and would fail with WinError 206.
        result = subprocess.run([sys.executable, '-'], input=code, cwd=str(ROOT),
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

    def test_local_auto_login_is_loopback_full_token_and_never_leaks_secrets(self):
        from bridge.config import short_code
        # LAN pairing stays disabled when local auto-login is available.
        status, _, body = self.harness.request(
            'POST', '/api/pair/create', {}, bearer=TOKEN)
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body.decode('utf-8')).get('code'), 'lan_disabled')

        def create(bearer=None, origin=None):
            status, _, body = self.harness.request(
                'POST', '/api/local/create', {}, bearer=bearer, origin=origin)
            try:
                payload = json.loads(body.decode('utf-8'))
            except ValueError:
                payload = {}
            return status, payload

        def redeem(code, origin=None):
            status, _, body = self.harness.request(
                'POST', '/api/local/redeem', {'login_token': code}, origin=origin)
            try:
                payload = json.loads(body.decode('utf-8'))
            except ValueError:
                payload = {}
            return status, payload

        self.assertEqual(create(bearer=None)[0], 401)
        self.assertEqual(create(bearer=short_code(TOKEN))[0], 401)
        self.assertEqual(create(bearer='wrong-token-000000')[0], 401)
        self.assertEqual(create(origin='https://evil.example')[0], 403)
        status, issued = create(bearer=TOKEN)
        self.assertEqual(status, 200)
        self.assertTrue(issued.get('ok'))
        code = issued.get('login_token')
        self.assertIsInstance(code, str)
        self.assertGreaterEqual(len(code), 16)
        self.assertNotEqual(code, TOKEN)
        self.assertNotIn(TOKEN, code)
        self.assertGreater(issued.get('expires_in'), 0)

        self.assertEqual(redeem(code, origin='https://evil.example')[0], 403)
        # Rejected cross-origin attempt must not consume the one-time code.
        status, redeemed = redeem(code, origin=self.harness.base)
        self.assertEqual(status, 200)
        session = redeemed.get('session_token')
        self.assertIsInstance(session, str)
        self.assertGreaterEqual(len(session), 16)
        self.assertNotEqual(session, TOKEN)
        self.assertNotEqual(session, code)
        self.assertNotIn(TOKEN, session)
        self.assertEqual(redeem(code)[0], 401)
        status, payload = self.harness.command('ping', token=session)
        self.assertEqual(status, 200)
        self.assertTrue(payload.get('ok'))
        # A temporary local session cannot mint more local login codes or
        # pairing codes, and cannot be used as the full credential.
        self.assertEqual(create(bearer=session)[0], 401)
        self.assertEqual(create(bearer=session, origin='https://evil.example')[0], 403)
        status, payload = self.harness.command('ping', token='wrong-session-000000')
        self.assertEqual(status, 401)
        # Local short code keeps working unchanged.
        self.assertEqual(self.harness.command('ping', token=short_code(TOKEN))[0], 200)

        log_path = Path(self.harness.temp.name) / 'gateway-events.log'
        log_text = log_path.read_text(encoding='utf-8') if log_path.exists() else ''
        for secret in (TOKEN, code, session):
            self.assertNotIn(secret, log_text)
        self.assertIn('local_login_code_issued', log_text)
        self.assertIn('local_login_redeemed', log_text)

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

    def test_router_refreshes_declared_allowlist_on_hot_reload_but_keeps_narrow_lists(self):
        from bridge.core import Router

        class DummyAdapter(object):
            name = 'dummy'

            def __init__(self, allowed, commands, replacement=None):
                self.allowed_commands = frozenset(allowed)
                self.command_handlers = {
                    name: (lambda params, name=name: {'command': name, 'params': params})
                    for name in commands}
                self.replacement = replacement

            def reload_adapter(self):
                return self.replacement

        def request(router, command):
            return router.handle({'id': 1, 'token': TOKEN, 'command': command,
                                  'params': {}})

        old_allowed = ('ping', 'bridge.reload_adapter', 'old.cmd')
        replacement = DummyAdapter(old_allowed + ('new.cmd',),
                                   ('old.cmd', 'new.cmd'))
        old = DummyAdapter(old_allowed, ('old.cmd',), replacement=replacement)
        router = Router(TOKEN, old, allowed_commands=old_allowed)
        self.assertTrue(request(router, 'old.cmd')['ok'])
        self.assertEqual(request(router, 'new.cmd')['error']['code'], 'unknown_command')
        self.assertTrue(request(router, 'bridge.reload_adapter')['ok'])
        self.assertTrue(request(router, 'new.cmd')['ok'])
        self.assertTrue(request(router, 'old.cmd')['ok'])

        # A caller-supplied narrower allowlist must never be widened by reload.
        replacement2 = DummyAdapter(old_allowed + ('new.cmd',),
                                    ('old.cmd', 'new.cmd'))
        declared = old_allowed + ('unused.cmd',)
        old2 = DummyAdapter(declared, ('old.cmd',), replacement=replacement2)
        narrow = Router(TOKEN, old2, allowed_commands=old_allowed)
        self.assertTrue(request(narrow, 'bridge.reload_adapter')['ok'])
        self.assertEqual(request(narrow, 'new.cmd')['error']['code'], 'unknown_command')
        self.assertEqual(narrow.allowed_commands, frozenset(old_allowed))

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
        self.assertNotIn('mount.connection.set', payload['result']['adapter_commands'])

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
                        'camera.format.set', 'camera.output_format.set',
                        'camera.capture.status', 'camera.capture.still',
                        'camera.capture.cancel', 'camera.recording.start',
                        'camera.recording.stop',
                        'camera.list', 'camera.select', 'display.zoom.set',
                        'mount.list',
                        'camera.thermal.status', 'camera.thermal.set',
                        'scope.status', 'scope.target_name.set',
                        'scope.night_mode.set', 'scope.keep_awake.set',
                        'scope.live_view.restore',
                        'focuser.status', 'focuser.move', 'focuser.stop',
                        'livestack.status', 'livestack.action', 'livestack.save'):
            status, payload = self.harness.command(command, {})
            self.assertEqual(status, 200)
            self.assertTrue(payload['ok'], (command, payload))
            if command not in ('camera.format.set', 'camera.output_format.set',
                               'camera.capture.status', 'camera.capture.still',
                               'camera.capture.cancel', 'camera.recording.start',
                               'camera.recording.stop',
                               'camera.list', 'camera.select', 'display.zoom.set',
                               'mount.list'):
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
        listener.listen(2)
        port = listener.getsockname()[1]
        seen = []

        def serve():
            try:
                for _ in range(2):
                    connection, _ = listener.accept()
                    try:
                        data = connection.makefile('rb').readline()
                        request = json.loads(data.decode('utf-8'))
                        seen.append(request)
                        if request.get('command') == 'ping':
                            result = {
                                'protocol': '0.2', 'backend': 'sharpcap-experimental',
                                'adapter_commands': ['display.get',
                                                     'sharpcap.annotation.status']}
                        else:
                            result = {'available': True}
                        response = {'id': request.get('id'), 'ok': True,
                                    'result': result}
                        connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
                    finally:
                        connection.close()
            finally:
                listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        self.assertTrue(result['ui_ok'])
        self.assertIsNone(result['ui_error'])
        self.assertEqual(result['adapter_commands'],
                         ['display.get', 'sharpcap.annotation.status'])
        self.assertEqual([item['command'] for item in seen],
                         ['ping', 'display.get'])

    def test_public_launcher_treats_ui_dispatched_unsupported_as_responsive(self):
        from scripts import windows_launcher as launcher
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(2)
        port = listener.getsockname()[1]
        seen = []

        def serve():
            try:
                for _ in range(2):
                    connection, _ = listener.accept()
                    try:
                        request = json.loads(
                            connection.makefile('rb').readline().decode('utf-8'))
                        seen.append(request.get('command'))
                        if request.get('command') == 'ping':
                            response = {'id': request.get('id'), 'ok': True, 'result': {
                                'protocol': '0.2', 'backend': 'sharpcap-experimental',
                                'adapter_commands': ['display.get']}}
                        else:
                            # SharpCap with no camera selected: display.get is
                            # dispatched to the UI thread and refused there.
                            response = {'id': request.get('id'), 'ok': False, 'error': {
                                'code': 'unsupported',
                                'message': 'Display control BlackLevelControl is unavailable'}}
                        connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
                    finally:
                        connection.close()
            finally:
                listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        self.assertTrue(result['ui_ok'])
        self.assertIsNone(result['ui_error'])
        self.assertEqual(seen, ['ping', 'display.get'])

    def test_public_launcher_rejects_listener_level_error_as_ui_proof(self):
        from scripts import windows_launcher as launcher
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(2)
        port = listener.getsockname()[1]

        def serve():
            try:
                for _ in range(2):
                    connection, _ = listener.accept()
                    try:
                        request = json.loads(
                            connection.makefile('rb').readline().decode('utf-8'))
                        if request.get('command') == 'ping':
                            response = {'id': request.get('id'), 'ok': True, 'result': {
                                'protocol': '0.2', 'backend': 'sharpcap-experimental',
                                'adapter_commands': ['display.get']}}
                        else:
                            response = {'id': request.get('id'), 'ok': False, 'error': {
                                'code': 'unknown_command',
                                'message': 'Command is not allowed'}}
                        connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
                    finally:
                        connection.close()
            finally:
                listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        self.assertFalse(result['ui_ok'])
        self.assertEqual(result['ui_error'], 'unknown_command')

    def test_public_launcher_flags_frozen_ui_despite_successful_ping(self):
        from scripts import windows_launcher as launcher
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(2)
        port = listener.getsockname()[1]
        commands = []

        def serve():
            try:
                connection, _ = listener.accept()
                try:
                    request = json.loads(
                        connection.makefile('rb').readline().decode('utf-8'))
                    commands.append(request.get('command'))
                    response = {'id': request.get('id'), 'ok': True, 'result': {
                        'protocol': '0.2', 'backend': 'sharpcap-experimental',
                        'adapter_commands': ['display.get']}}
                    connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
                finally:
                    connection.close()
                connection, _ = listener.accept()
                try:
                    request = json.loads(
                        connection.makefile('rb').readline().decode('utf-8'))
                    commands.append(request.get('command'))
                    time.sleep(0.4)
                finally:
                    connection.close()
            finally:
                listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port,
                                      timeout=0.5, ui_timeout=0.15)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        self.assertFalse(result['ui_ok'])
        self.assertEqual(result['ui_error'], 'timeout')
        self.assertEqual(commands, ['ping', 'display.get'])

    def test_public_launcher_skipped_ui_probe_is_not_unresponsive(self):
        from scripts import windows_launcher as launcher
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        seen = []

        def serve():
            try:
                connection, _ = listener.accept()
                try:
                    request = json.loads(
                        connection.makefile('rb').readline().decode('utf-8'))
                    seen.append(request.get('command'))
                    response = {'id': request.get('id'), 'ok': True, 'result': {
                        'protocol': '0.2', 'backend': 'sharpcap-experimental',
                        'adapter_commands': ['display.get']}}
                    connection.sendall(
                        (json.dumps(response) + '\n').encode('utf-8'))
                finally:
                    connection.close()
            finally:
                listener.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = launcher.bridge_ping(TOKEN, '127.0.0.1', port,
                                      ui_probe=False)
        thread.join(2)
        self.assertTrue(result['ping_ok'])
        # Skipped UI probe is unknown, never False ("unresponsive").
        self.assertIsNone(result['ui_ok'])
        self.assertEqual(seen, ['ping'])
        from scripts import headless_startup as hs
        facts = hs.normalize_facts({'bridge': result})
        self.assertTrue(facts['bridge_ping'])
        self.assertTrue(facts['bridge_ui'])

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
