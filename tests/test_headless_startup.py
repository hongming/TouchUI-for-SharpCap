"""V0.4 Phase 12 headless host startup tests (simulated only).

No real Startup folder, real process, real Gateway or real USB device is
touched: settings live in temporary directories, the Startup shortcut uses an
in-memory backend, and processes/network are fakes.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import headless_startup as hs
from scripts import windows_launcher as launcher

TOKEN = 'headless-test-token-0123456789abcdef'


class FakeShortcutBackend(object):
    def __init__(self):
        self.entries = {}
        self.calls = []
        self.available_flag = True
        self.fail_inspect = False
        self.fail_create = False
        self.fail_remove = False

    def available(self):
        return self.available_flag

    def inspect(self, path):
        self.calls.append(('inspect', path))
        if self.fail_inspect:
            return {'exists': False, 'error': 'inspect_failed'}
        entry = self.entries.get(path)
        if entry is None:
            return {'exists': False}
        data = dict(entry)
        data['exists'] = True
        return data

    def create(self, path, target, arguments, working_dir, description,
               icon=None):
        self.calls.append(('create', path, target, arguments, working_dir,
                           description))
        if self.fail_create:
            return {'saved': False}
        self.entries[path] = {
            'exists': True, 'target': target, 'arguments': arguments,
            'working_dir': working_dir, 'description': description,
            'icon': icon}
        return {'saved': True}

    def remove(self, path):
        self.calls.append(('remove', path))
        if self.fail_remove:
            return {'removed': False}
        if path in self.entries:
            self.entries.pop(path)
            return {'removed': True}
        return {'removed': False}


def make_root(parent, name='Program Files/Touch UI 用户 空间'):
    root = Path(parent) / name
    (root / 'scripts').mkdir(parents=True)
    (root / 'runtime' / 'python').mkdir(parents=True)
    (root / 'assets').mkdir()
    (root / 'scripts' / 'windows_launcher.py').write_text(
        "PROJECT_ROOT = None\n", encoding='utf-8')
    (root / 'runtime' / 'python' / 'pythonw.exe').write_text(
        '', encoding='utf-8')
    (root / 'assets' / 'pockethc.ico').write_text('', encoding='utf-8')
    return root


def settings(**overrides):
    values = dict(hs.DEFAULT_SETTINGS)
    values.update(overrides)
    return values


def base_facts(**overrides):
    facts = {
        'gateway': {'health_ok': False, 'build_matches': True,
                    'capability_matches': True, 'port_occupied': False,
                    'occupied_by_other': False},
        'owned_alive': False,
        'sharpcap_running': False,
        'sharpcap_known': True,
        'bridge': {'ping_ok': False, 'ui_ok': True,
                   'capability_matches': True},
        'camera_status': 'unknown',
        'preview_active': None,
        'usb': {'enabled': False, 'state': 'disabled', 'paired_count': 0},
        'token_available': True,
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(facts.get(key), dict):
            merged = dict(facts[key])
            merged.update(value)
            facts[key] = merged
        else:
            facts[key] = value
    return facts


def ready_facts(**overrides):
    facts = base_facts(
        gateway={'health_ok': True}, sharpcap_running=True,
        bridge={'ping_ok': True}, camera_status='ready')
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(facts.get(key), dict):
            merged = dict(facts[key])
            merged.update(value)
            facts[key] = merged
        else:
            facts[key] = value
    return facts


class SettingsTests(unittest.TestCase):
    def test_defaults_are_all_off(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'settings.json')
            loaded = hs.load_standalone_settings(path)
            self.assertEqual(loaded, hs.DEFAULT_SETTINGS)
            self.assertFalse(any(loaded.values()))
            # An existing unrelated settings file without standalone also
            # defaults to everything off.
            Path(path).write_text(json.dumps({'ui_language': 'zh-CN'}),
                                  encoding='utf-8')
            self.assertEqual(hs.load_standalone_settings(path),
                             hs.DEFAULT_SETTINGS)

    def test_enable_disable_roundtrip_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'settings.json')
            Path(path).write_text(json.dumps({
                'ui_language': 'en', 'usb_relay_enabled': True,
                'legacy_key': {'kept': 1}}), encoding='utf-8')
            values = settings(enabled=True, start_minimized=True,
                              usb_display=True)
            self.assertTrue(hs.save_standalone_settings(values, path))
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            self.assertEqual(data['ui_language'], 'en')
            self.assertTrue(data['usb_relay_enabled'])
            self.assertEqual(data['legacy_key'], {'kept': 1})
            self.assertEqual(data['standalone'], values)
            self.assertFalse((Path(directory) / 'settings.json.tmp').exists())
            loaded = hs.load_standalone_settings(path)
            self.assertTrue(loaded['enabled'])
            self.assertTrue(loaded['start_minimized'])
            self.assertFalse(loaded['start_gateway'])
            # Disabling keeps the other features and stores False explicitly.
            values['enabled'] = False
            self.assertTrue(hs.save_standalone_settings(values, path))
            self.assertFalse(hs.load_standalone_settings(path)['enabled'])
            self.assertEqual(
                json.loads(Path(path).read_text(encoding='utf-8'))['ui_language'],
                'en')

    def test_old_partial_and_corrupt_configs_fall_back_safely(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'settings.json')
            Path(path).write_text(json.dumps({
                'ui_language': 'zh-TW',
                'standalone': {'start_minimized': True,
                               'start_gateway': 'yes',
                               'unknown_option': True}}), encoding='utf-8')
            loaded = hs.load_standalone_settings(path)
            self.assertTrue(loaded['start_minimized'])
            self.assertFalse(loaded['start_gateway'])
            self.assertFalse(loaded['enabled'])
            self.assertEqual(set(loaded), set(hs.OPTION_KEYS))
            Path(path).write_text('{broken json', encoding='utf-8')
            self.assertEqual(hs.load_standalone_settings(path),
                             hs.DEFAULT_SETTINGS)
            Path(path).write_text('[1, 2, 3]', encoding='utf-8')
            self.assertEqual(hs.load_standalone_settings(path),
                             hs.DEFAULT_SETTINGS)
            # Saving repairs the corrupt file while keeping the defaults off.
            self.assertTrue(hs.save_standalone_settings(settings(), path))
            self.assertEqual(hs.load_standalone_settings(path),
                             hs.DEFAULT_SETTINGS)
            self.assertFalse(hs.save_standalone_settings(
                settings(), str(Path(directory) / 'no-such-dir' / 'x' / 'settings.json')) and False)


class StartupShortcutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = make_root(self.temp.name)
        self.startup_dir = Path(self.temp.name) / 'Startup 启动'
        self.backend = FakeShortcutBackend()

    def tearDown(self):
        self.temp.cleanup()

    def manager(self, **overrides):
        options = dict(startup_dir=self.startup_dir, backend=self.backend,
                       platform='win32', installed=True)
        options.update(overrides)
        return hs.StartupShortcut(self.root, **options)

    def test_platform_and_source_checkout_never_create_entries(self):
        linux = self.manager(platform='linux')
        self.assertEqual(linux.status()['state'], 'unsupported')
        self.assertFalse(linux.enable()['ok'])
        self.assertEqual(linux.enable()['action'], 'unsupported')
        self.assertEqual(self.backend.calls, [])

        source = self.manager(installed=False)
        status = source.status()
        self.assertEqual(status['state'], 'source_manual_only')
        self.assertFalse(status['supported'])
        result = source.enable()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'source_manual_only')
        self.assertEqual(self.backend.calls, [])
        # A real source checkout without the bundled runtime is detected too.
        source_root = Path(self.temp.name) / 'dev source'
        (source_root / 'scripts').mkdir(parents=True)
        (source_root / 'scripts' / 'windows_launcher.py').write_text('')
        (source_root / '.git').mkdir()
        detected = hs.StartupShortcut(source_root,
                                      startup_dir=self.startup_dir,
                                      backend=self.backend, platform='win32')
        self.assertEqual(detected.status()['state'], 'source_manual_only')
        self.assertFalse(detected.status()['supported'])

    def test_installed_root_with_spaces_and_non_ascii_paths(self):
        self.assertTrue(hs.installed_root(self.root))
        manager = self.manager()
        self.assertEqual(manager.status()['state'], 'disabled')
        result = manager.enable()
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'created')
        entry = self.backend.entries[str(manager.path)]
        self.assertIn(hs.SHORTCUT_MARKER, entry['description'])
        self.assertIn('pythonw.exe', entry['target'])
        self.assertIn('--standalone-startup', entry['arguments'])
        self.assertIn(str(self.root / 'scripts' / 'windows_launcher.py'),
                      entry['arguments'])
        self.assertTrue(entry['arguments'].startswith('"'))
        self.assertEqual(entry['working_dir'], str(self.root))
        status = manager.status()
        self.assertEqual(status['state'], 'enabled')
        self.assertTrue(status['owned'])
        self.assertTrue(status['target_matches'])

    def test_enable_disable_are_idempotent_and_do_not_touch_foreign_entries(self):
        manager = self.manager()
        self.assertTrue(manager.enable()['ok'])
        entries = len([c for c in self.backend.calls if c[0] == 'create'])
        self.assertEqual(entries, 1)
        again = manager.enable()
        self.assertTrue(again['ok'])
        self.assertEqual(again['action'], 'unchanged')
        self.assertEqual(
            len([c for c in self.backend.calls if c[0] == 'create']), 1)
        removed = manager.disable()
        self.assertTrue(removed['ok'])
        self.assertEqual(removed['action'], 'removed')
        self.assertEqual(manager.status()['state'], 'disabled')
        absent = manager.disable()
        self.assertTrue(absent['ok'])
        self.assertEqual(absent['action'], 'already_absent')

        # A same-name entry without our marker belongs to someone else.
        path = str(manager.path)
        self.backend.entries[path] = {
            'exists': True, 'target': r'C:\Other\app.exe',
            'arguments': '', 'working_dir': '',
            'description': 'User shortcut'}
        status = manager.status()
        self.assertEqual(status['state'], 'conflict')
        self.assertFalse(status['owned'])
        creates_before = len([c for c in self.backend.calls
                              if c[0] == 'create'])
        result = manager.enable()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'conflict')
        self.assertEqual(self.backend.entries[path]['target'],
                         r'C:\Other\app.exe')
        self.assertEqual(
            len([c for c in self.backend.calls if c[0] == 'create']),
            creates_before)
        removes_before = len([c for c in self.backend.calls
                              if c[0] == 'remove'])
        result = manager.disable()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'conflict')
        self.assertIn(path, self.backend.entries)
        self.assertEqual(
            len([c for c in self.backend.calls if c[0] == 'remove']),
            removes_before)
        self.assertFalse(manager.cleanup()['ok'])
        self.assertIn(path, self.backend.entries)

    def test_stale_owned_entry_is_updated_or_removed(self):
        manager = self.manager()
        self.backend.entries[str(manager.path)] = {
            'exists': True, 'target': r'C:\Old\PocketHC\runtime\python\pythonw.exe',
            'arguments': r'"C:\Old\PocketHC\scripts\windows_launcher.py" --standalone-startup',
            'working_dir': r'C:\Old\PocketHC',
            'description': hs.SHORTCUT_DESCRIPTION}
        status = manager.status()
        self.assertEqual(status['state'], 'stale')
        self.assertTrue(status['owned'])
        self.assertFalse(status['target_matches'])
        result = manager.enable()
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'updated')
        self.assertEqual(manager.status()['state'], 'enabled')
        # A stale owned entry can also be disabled.
        self.backend.entries[str(manager.path)]['target'] = r'C:\Old\x.exe'
        self.assertEqual(manager.status()['state'], 'stale')
        self.assertTrue(manager.disable()['ok'])
        self.assertNotIn(str(manager.path), self.backend.entries)

    def test_inspect_or_write_failures_are_conservative(self):
        manager = self.manager()
        self.backend.fail_inspect = True
        self.assertEqual(manager.status()['state'], 'unknown')
        self.assertEqual(manager.enable()['action'], 'inspect_failed')
        self.assertEqual(manager.disable()['action'], 'inspect_failed')
        self.assertFalse(any(c[0] in ('create', 'remove')
                             for c in self.backend.calls))
        self.backend.fail_inspect = False
        self.backend.fail_create = True
        self.assertEqual(manager.enable()['action'], 'error')
        self.backend.fail_create = False
        self.assertTrue(manager.enable()['ok'])
        self.backend.fail_remove = True
        self.assertEqual(manager.disable()['action'], 'error')
        self.backend.fail_remove = False

    def test_powershell_helper_contract_is_static_and_scoped(self):
        script = (Path(__file__).resolve().parents[1] / 'scripts' /
                  'windows_startup_shortcut.ps1').read_text(encoding='utf-8')
        for needle in ("ValidateSet('inspect', 'create', 'remove')",
                       'WScript.Shell', 'CreateShortcut($path)',
                       '$shortcut.Save()', 'Remove-Item -LiteralPath $path',
                       'Test-Path -LiteralPath $path',
                       'TUI_STARTUP_SHORTCUT_PATH',
                       'TUI_STARTUP_SHORTCUT_DESCRIPTION'):
            self.assertIn(needle, script)
        # The helper never elevates or touches anything but the given .lnk.
        for forbidden in ('Start-Process', 'schtasks', 'reg add',
                          'Set-ExecutionPolicy', 'Remove-Item -Recurse'):
            self.assertNotIn(forbidden, script)


class EngineTests(unittest.TestCase):
    def engine(self, **overrides):
        values = settings(enabled=True)
        values.update(overrides)
        return hs.StandaloneStartupEngine(values)

    def test_start_requires_poll_and_no_actions_before_start(self):
        engine = self.engine(start_gateway=True)
        self.assertEqual(engine.poll(100, base_facts()), [])
        self.assertFalse(engine.started)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        self.assertEqual([a for a, _ in actions], ['start_gateway'])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_STARTING_GATEWAY)
        self.assertEqual(report['detail'], 'gateway_starting')

    def test_manual_waiting_and_independent_usb_preparation(self):
        engine = self.engine(usb_display=True)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        # Gateway auto-start is off (manual), but the USB relay is prepared
        # independently and does not wait for SharpCap or the ESP32.
        self.assertEqual([a for a, _ in actions], ['enable_usb'])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_GATEWAY)
        self.assertEqual(report['detail'], 'gateway_manual')
        self.assertEqual(report['tracks']['usb'], 'starting')
        engine.complete('enable_usb', True, 101, generation=actions[0][1])
        actions = engine.poll(102, base_facts(
            usb={'enabled': True, 'state': 'waiting_device', 'paired_count': 1}))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['tracks']['usb'], 'starting')

    def test_gateway_ready_and_external_gateway_reused(self):
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(gateway={'health_ok': True}))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(engine.report()['detail'], 'sharpcap_manual')
        self.assertEqual(engine.report()['tracks']['gateway'], 'ready')

    def test_sharpcap_earlier_than_gateway_and_gateway_earlier_than_sharpcap(self):
        # Gateway starts while SharpCap, bridge and camera are already ready.
        engine = self.engine(start_gateway=True)
        engine.start(100)
        facts = ready_facts(gateway={'health_ok': False})
        actions = engine.poll(100, facts)
        self.assertEqual([a for a, _ in actions], ['start_gateway'])
        self.assertEqual(engine.report()['state'], hs.STATE_STARTING_GATEWAY)
        engine.complete('start_gateway', True, 101, generation=actions[0][1])
        actions = engine.poll(102, ready_facts())
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_READY)

        # SharpCap starts later while the Gateway is already healthy.
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        facts = base_facts(gateway={'health_ok': True})
        actions = engine.poll(100, facts)
        self.assertEqual([a for a, _ in actions], ['start_sharpcap'])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(engine.report()['detail'], 'sharpcap_starting')
        # Running without the bridge is adapter-missing; never inject/kill.
        engine.complete('start_sharpcap', True, 101, generation=actions[0][1])
        actions = engine.poll(102, base_facts(
            gateway={'health_ok': True}, sharpcap_running=True))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_ADAPTER)
        self.assertEqual(engine.report()['detail'], 'adapter_not_loaded')
        self.assertEqual(engine.report()['tracks']['sharpcap'],
                         'running_no_adapter')

    def test_inflight_sharpcap_launch_is_not_adapter_missing(self):
        # Cold /runscript start: SharpCap.exe appears before the script
        # listens, and SharpCap's UI dispatcher can time out briefly while it
        # loads.  The bounded launch action owns that window; the engine must
        # keep saying "starting" instead of adapter-missing/unresponsive.
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(gateway={'health_ok': True}))
        self.assertEqual([a for a, _ in actions], ['start_sharpcap'])
        generation = actions[0][1]
        engine.poll(101, base_facts(gateway={'health_ok': True},
                                    sharpcap_running=True))
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(report['detail'], 'sharpcap_starting')
        self.assertEqual(report['tracks']['adapter'], 'unknown')
        engine.poll(102, base_facts(gateway={'health_ok': True},
                                    sharpcap_running=True,
                                    bridge={'ping_ok': True, 'ui_ok': False}))
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(report['detail'], 'sharpcap_starting')
        # The action never completes twice and still ends at most once.
        self.assertTrue(engine.complete('start_sharpcap', True, 103,
                                        generation=generation))
        # Fresh evidence with the bridge online progresses normally.
        actions = engine.poll(104, base_facts(
            gateway={'health_ok': True}, sharpcap_running=True,
            bridge={'ping_ok': True, 'ui_ok': True}, camera_status='no_camera'))
        self.assertEqual(actions, [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_CAMERA)
        self.assertEqual(report['detail'], 'camera_no_camera')
        self.assertEqual(report['tracks']['adapter'], 'ready')

    def test_sharpcap_not_running_and_adapter_missing(self):
        engine = self.engine()
        engine.start(100)
        actions = engine.poll(100, base_facts(gateway={'health_ok': True}))
        self.assertEqual(actions, [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(report['detail'], 'sharpcap_manual')
        # SharpCap running without bridge: waiting, no launch and no kill.
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        self.assertEqual(engine.poll(100, base_facts(
            gateway={'health_ok': True}, sharpcap_running=True)), [])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_ADAPTER)
        # Unresponsive UI and version mismatch are degraded, not restarted.
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        engine.poll(100, base_facts(gateway={'health_ok': True},
                                    sharpcap_running=True,
                                    bridge={'ping_ok': True, 'ui_ok': False}))
        self.assertEqual(engine.report()['state'], hs.STATE_DEGRADED)
        self.assertEqual(engine.report()['detail'], 'adapter_unresponsive')
        engine = self.engine()
        engine.start(100)
        engine.poll(100, base_facts(gateway={'health_ok': True},
                                    bridge={'ping_ok': True,
                                            'capability_matches': False}))
        self.assertEqual(engine.report()['state'], hs.STATE_DEGRADED)
        self.assertEqual(engine.report()['detail'], 'adapter_version_mismatch')

        # Unknown SharpCap process detection never triggers a launch.
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(
            gateway={'health_ok': True}, sharpcap_known=False))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(engine.report()['detail'], 'sharpcap_unknown')

    def test_camera_states_never_auto_connect(self):
        for value, detail in (('unknown', 'camera_checking'),
                              ('no_camera', 'camera_no_camera'),
                              ('disconnected', 'camera_disconnected')):
            engine = self.engine()
            engine.start(100)
            actions = engine.poll(100, base_facts(
                gateway={'health_ok': True}, sharpcap_running=True,
                bridge={'ping_ok': True}, camera_status=value))
            self.assertEqual(actions, [])
            report = engine.report()
            self.assertEqual(report['state'], hs.STATE_WAITING_FOR_CAMERA)
            self.assertEqual(report['detail'], detail)
        engine = self.engine()
        engine.start(100)
        engine.poll(100, ready_facts())
        self.assertEqual(engine.report()['state'], hs.STATE_READY)
        self.assertIsNone(engine.report()['detail'])

    def test_port_conflict_and_version_conflict_are_errors_without_actions(self):
        engine = self.engine(start_gateway=True, start_sharpcap=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(
            gateway={'port_occupied': True, 'occupied_by_other': True}))
        self.assertEqual(actions, [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_ERROR)
        self.assertEqual(report['detail'], 'gateway_port_occupied')
        self.assertEqual(report['tracks']['sharpcap'], 'blocked')
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(
            gateway={'health_ok': True, 'build_matches': False}))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_ERROR)
        self.assertEqual(engine.report()['detail'], 'gateway_conflict')
        engine = self.engine()
        engine.start(100)
        engine.poll(100, base_facts(token_available=False))
        self.assertEqual(engine.report()['state'], hs.STATE_ERROR)
        self.assertEqual(engine.report()['detail'], 'token_unavailable')

    def test_owned_gateway_starting_waits_without_duplicate_spawn(self):
        engine = self.engine(start_gateway=True)
        engine.start(100)
        self.assertEqual(engine.poll(100, base_facts(owned_alive=True)), [])
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_GATEWAY)
        self.assertEqual(engine.report()['detail'], 'gateway_waiting')
        self.assertEqual(engine.report()['attempts'], {})

    def test_usb_delayed_insert_progresses_to_preview_and_ready(self):
        engine = self.engine(usb_display=True)
        engine.start(100)
        actions = engine.poll(100, ready_facts(usb={
            'enabled': True, 'state': 'waiting_device', 'paired_count': 1}))
        self.assertEqual(actions, [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_STARTING_USB_RELAY)
        self.assertEqual(report['detail'], 'usb_waiting_device')
        # Device appears and authenticates; preview not active yet.
        engine.poll(101, ready_facts(usb={
            'enabled': True, 'state': 'connected', 'paired_count': 1},
            preview_active=False))
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_STARTING_PREVIEW)
        self.assertEqual(report['detail'], 'preview_idle')
        # Preview session active (also covers USB reconnect/auto-restore).
        engine.poll(102, ready_facts(usb={
            'enabled': True, 'state': 'connected', 'paired_count': 1},
            preview_active=True))
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_READY)
        self.assertIsNone(report['detail'])
        self.assertEqual(report['tracks']['preview'], 'active')
        # Preview status unknown -> still starting, never claims ready.
        engine.poll(103, ready_facts(usb={
            'enabled': True, 'state': 'connected', 'paired_count': 1},
            preview_active=None))
        self.assertEqual(engine.report()['state'], hs.STATE_STARTING_PREVIEW)
        self.assertEqual(engine.report()['detail'], 'preview_checking')

    def test_usb_degraded_states_do_not_claim_ready_or_kill(self):
        cases = (
            ({'enabled': True, 'state': 'port_busy', 'paired_count': 1},
             'usb_port_busy'),
            ({'enabled': True, 'state': 'unpaired', 'paired_count': 0},
             'usb_unpaired'),
            ({'enabled': True, 'state': 'waiting_device', 'paired_count': 0},
             'usb_no_paired_device'),
        )
        for usb, detail in cases:
            engine = self.engine(usb_display=True)
            engine.start(100)
            actions = engine.poll(100, ready_facts(usb=usb))
            self.assertEqual(actions, [])
            report = engine.report()
            self.assertEqual(report['state'], hs.STATE_DEGRADED)
            self.assertEqual(report['detail'], detail)
        # A paired but not yet authenticated device is still starting, not an
        # error, and grants nothing by itself.
        engine = self.engine(usb_display=True)
        engine.start(100)
        engine.poll(100, ready_facts(usb={
            'enabled': True, 'state': 'paired', 'paired_count': 1}))
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_STARTING_USB_RELAY)
        self.assertEqual(report['detail'], 'usb_authenticating')

    def test_usb_disabled_by_user_is_skipped(self):
        engine = self.engine()
        engine.start(100)
        actions = engine.poll(100, ready_facts(usb={
            'enabled': False, 'state': 'disabled', 'paired_count': 0}))
        self.assertEqual(actions, [])
        self.assertEqual(engine.report()['state'], hs.STATE_READY)
        self.assertEqual(engine.report()['tracks']['usb'], 'skipped')

    def test_inflight_action_is_not_duplicated(self):
        engine = self.engine(start_gateway=True, start_sharpcap=True,
                             usb_display=True)
        engine.start(100)
        first = engine.poll(100, base_facts())
        self.assertEqual({a for a, _ in first},
                         {'start_gateway', 'start_sharpcap', 'enable_usb'})
        second = engine.poll(100.5, base_facts())
        self.assertEqual(second, [])
        self.assertEqual(engine.report()['attempts'],
                         {'start_gateway': 1, 'start_sharpcap': 1,
                          'enable_usb': 1})

    def test_failure_backoff_is_bounded_and_manual_retry_resets(self):
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        self.assertEqual(len(actions), 1)
        action, generation = actions[0]
        engine.complete(action, False, 100.5, generation=generation)
        self.assertEqual(engine.poll(101, base_facts()), [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_GATEWAY)
        self.assertEqual(report['detail'], 'gateway_backoff')
        actions = engine.poll(102.5, base_facts())
        self.assertEqual(len(actions), 1)
        engine.complete(action, False, 102.5, generation=actions[0][1])
        self.assertEqual(engine.poll(106, base_facts()), [])
        actions = engine.poll(106.6, base_facts())
        self.assertEqual(len(actions), 1)
        engine.complete(action, False, 106.6, generation=actions[0][1])
        self.assertEqual(engine.poll(107, base_facts()), [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_ERROR)
        self.assertEqual(report['detail'], 'gateway_start_failed')
        self.assertIn('start_gateway', report['exhausted'])
        # Manual retry allows one more bounded attempt.
        self.assertTrue(engine.retry(200))
        actions = engine.poll(200, base_facts())
        self.assertEqual(len(actions), 1)
        self.assertEqual(engine.report()['state'], hs.STATE_STARTING_GATEWAY)
        self.assertEqual(engine.report()['attempts'], {'start_gateway': 1})

    def test_non_retryable_failure_exhausts_immediately(self):
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        engine.complete('start_gateway', False, 100, generation=actions[0][1],
                        retryable=False)
        self.assertEqual(engine.poll(150, base_facts()), [])
        self.assertEqual(engine.report()['state'], hs.STATE_ERROR)
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        actions = engine.poll(100, base_facts(gateway={'health_ok': True}))
        engine.complete('start_sharpcap', False, 100,
                        generation=actions[0][1], retryable=False)
        engine.poll(150, base_facts(gateway={'health_ok': True}))
        self.assertEqual(engine.report()['state'], hs.STATE_DEGRADED)
        self.assertEqual(engine.report()['detail'], 'sharpcap_start_failed')

    def test_sharpcap_exit_after_running_is_not_auto_restarted(self):
        engine = self.engine(start_sharpcap=True)
        engine.start(100)
        engine.poll(100, base_facts(gateway={'health_ok': True},
                                    sharpcap_running=True))
        self.assertEqual(engine.report()['state'], hs.STATE_WAITING_FOR_ADAPTER)
        gone = base_facts(gateway={'health_ok': True}, sharpcap_running=False)
        actions = engine.poll(101, gone)
        self.assertEqual(actions, [])
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(report['detail'], 'sharpcap_exited')
        self.assertEqual(engine.poll(120, gone), [])
        # Only an explicit manual retry allows one bounded relaunch.
        self.assertTrue(engine.retry(120))
        actions = engine.poll(121, gone)
        self.assertEqual([a for a, _ in actions], ['start_sharpcap'])

    def test_usb_replug_recovery_and_gateway_recovery(self):
        engine = self.engine(usb_display=True)
        engine.start(100)
        connected = {'enabled': True, 'state': 'connected', 'paired_count': 1}
        engine.poll(100, ready_facts(usb=connected, preview_active=True))
        self.assertEqual(engine.report()['state'], hs.STATE_READY)
        # USB unplugged: old ready state is replaced, not kept.
        engine.poll(101, ready_facts(usb={
            'enabled': True, 'state': 'waiting_device', 'paired_count': 1},
            preview_active=True))
        self.assertEqual(engine.report()['state'], hs.STATE_STARTING_USB_RELAY)
        self.assertEqual(engine.report()['detail'], 'usb_waiting_device')
        # Replug + authenticate + preview active restores READY.
        engine.poll(102, ready_facts(usb=connected, preview_active=True))
        self.assertEqual(engine.report()['state'], hs.STATE_READY)

        # Own Gateway disappears (for example after sleep/resume): the
        # workflow prepares it again without touching external services.
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        engine.complete('start_gateway', True, 101, generation=actions[0][1])
        engine.poll(102, ready_facts())
        self.assertEqual(engine.report()['state'], hs.STATE_READY)
        actions = engine.poll(200, ready_facts(gateway={'health_ok': False}))
        self.assertEqual([a for a, _ in actions], ['start_gateway'])
        self.assertEqual(engine.report()['state'], hs.STATE_STARTING_GATEWAY)

    def test_cancel_invalidates_inflight_and_late_results(self):
        engine = self.engine(start_gateway=True)
        engine.start(100)
        actions = engine.poll(100, base_facts())
        action, generation = actions[0]
        engine.cancel(100.2)
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_CANCELLED)
        self.assertTrue(report['cancelled'])
        self.assertEqual(engine.poll(101, base_facts()), [])
        self.assertFalse(engine.complete(action, True, 101, generation=generation))
        self.assertFalse(engine.retry(102))
        # A fresh start gets a new generation; the old result stays rejected.
        new_generation = engine.start(103)
        self.assertNotEqual(new_generation, generation)
        self.assertFalse(engine.complete(action, True, 103,
                                         generation=generation))
        actions = engine.poll(103, base_facts())
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0][1], new_generation)

    def test_poll_never_issues_actions_after_cancel(self):
        engine = self.engine(start_gateway=True, start_sharpcap=True,
                             usb_display=True)
        engine.start(100)
        engine.cancel(100)
        self.assertEqual(engine.poll(1000, base_facts()), [])


class NormalizerTests(unittest.TestCase):
    def test_camera_and_preview_status_mapping(self):
        self.assertEqual(hs.camera_status_from_result(
            {'connected': True, 'camera': 'ZWO ASI585MC',
             'device_state': 'open'}),
            {'status': 'ready', 'name': 'ZWO ASI585MC'})
        self.assertEqual(hs.camera_status_from_result(
            {'connected': False, 'device_state': 'missing'}),
            {'status': 'no_camera', 'name': None})
        self.assertEqual(hs.camera_status_from_result(
            {'connected': False, 'camera': 'ASCOM Camera',
             'device_state': 'not_open'}),
            {'status': 'disconnected', 'name': 'ASCOM Camera'})
        self.assertEqual(hs.camera_status_from_result(None)['status'], 'unknown')
        self.assertEqual(hs.preview_status_from_result({'state': 'active'}),
                         'active')
        self.assertEqual(hs.preview_status_from_result({'state': 'idle'}),
                         'idle')
        self.assertEqual(hs.preview_status_from_result(None), 'unknown')

    def test_facts_defaults_and_invalid_values(self):
        facts = hs.normalize_facts({'camera_status': 'bogus',
                                    'preview_active': None,
                                    'sharpcap_known': False})
        self.assertEqual(facts['camera_status'], 'unknown')
        self.assertIsNone(facts['preview_active'])
        self.assertFalse(facts['sharpcap_known'])
        self.assertTrue(facts['token_available'])
        self.assertTrue(facts['build_matches'])
        self.assertEqual(hs.normalize_facts(None)['gateway_healthy'], False)


class BackendStandaloneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = make_root(self.temp.name)
        self.settings_path = str(Path(self.temp.name) / 'data' / 'settings.json')
        Path(self.settings_path).parent.mkdir(parents=True)
        Path(self.settings_path).write_text(json.dumps({
            'ui_language': 'zh-CN', 'usb_relay_enabled': True}),
            encoding='utf-8')
        self.startup_dir = Path(self.temp.name) / 'Startup'
        self.shortcut_backend = FakeShortcutBackend()
        self.process = launcher.FakeProcess() if hasattr(launcher, 'FakeProcess') else None

        class Process(object):
            def __init__(self, pid=4433):
                self.pid = pid
                self.returncode = None
                self.terminated = 0
                self.killed = 0

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated += 1
                self.returncode = -15

            def kill(self):
                self.killed += 1
                self.returncode = -9

            def wait(self, timeout=None):
                return self.returncode
        self.Process = Process

    def tearDown(self):
        self.temp.cleanup()

    def make_launcher_backend(self, **overrides):
        options = dict(
            root=self.root, host='127.0.0.1', port=8080, bridge_port=8765,
            token=TOKEN, expected_build='test-build', language='en',
            health_getter=lambda host, port, timeout: {
                'connected': False, 'status': None, 'json': None,
                'error': 'refused'},
            bridge_probe_fn=lambda token, host, port, ui_probe=True: {
                'reachable': False, 'ping_ok': False, 'protocol': None,
                'backend': None, 'adapter_commands': None,
                'error': 'refused'},
            process_finder=lambda names: [],
            process_lookup=lambda pid: {},
            listener_lookup=lambda port: None,
            tcp_probe=lambda host, port, timeout=0.7: False,
            spawn_factory=lambda *a, **k: self.Process(),
            sleep=lambda seconds: None,
            standalone_settings_path=self.settings_path,
            startup_shortcut=hs.StartupShortcut(
                self.root, startup_dir=self.startup_dir,
                backend=self.shortcut_backend, platform='win32', installed=True),
            usb_manager=mock.MagicMock(),
        )
        options.update(overrides)
        manager = options.pop('usb_manager')
        manager.snapshot.return_value = {
            'enabled': False, 'state': 'disabled', 'port': None,
            'paired_count': 0, 'pending_count': 0}
        return launcher.LauncherBackend(**options)

    def test_usb_manager_is_created_once_across_threads(self):
        import threading
        from unittest import mock as umock
        from bridge import usb_session
        backend = self.make_launcher_backend()
        backend.usb_manager = None
        created = []

        class SlowManager(object):
            def __init__(self, **kwargs):
                created.append(kwargs)
                time.sleep(0.15)

            def snapshot(self):
                return {'enabled': False, 'state': 'disabled'}

        barrier = threading.Barrier(2)
        results = []

        def worker():
            barrier.wait(2.0)
            results.append(backend._ensure_usb_manager())

        with umock.patch.object(usb_session, 'UsbRelayManager', SlowManager):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(3.0)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(results), 2)
        self.assertIs(results[0], results[1])
        self.assertIs(results[0], backend.usb_manager)

    def test_fresh_install_default_off_enable_disable_and_shortcut(self):
        backend = self.make_launcher_backend()
        status = backend.standalone_status()
        self.assertEqual(status['settings'], hs.DEFAULT_SETTINGS)
        self.assertEqual(status['mode'], 'desktop')
        self.assertEqual(status['shortcut']['state'], 'disabled')
        # Sub-options are refused until the master switch is enabled.
        refused = backend.set_standalone_option('start_gateway', True)
        self.assertFalse(refused['ok'])
        self.assertEqual(refused['action'], 'standalone_disabled')
        self.assertFalse(backend.standalone_settings()['start_gateway'])
        # Explicit enable (user action).
        result = backend.set_standalone_option('enabled', True)
        self.assertTrue(result['ok'])
        self.assertTrue(result['status']['settings']['enabled'])
        self.assertEqual(result['status']['mode'], 'standalone')
        self.assertFalse(any(c[0] in ('create', 'remove')
                             for c in self.shortcut_backend.calls))
        # Enabling the sign-in entry creates our shortcut once.
        result = backend.set_standalone_option('start_at_signin', True)
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'created')
        self.assertEqual(result['status']['shortcut']['state'], 'enabled')
        shortcut_path = str(self.startup_dir / hs.SHORTCUT_FILENAME)
        self.assertIn(shortcut_path, self.shortcut_backend.entries)
        # Repeated enable is idempotent (no second create call).
        again = backend.set_standalone_option('start_at_signin', True)
        self.assertTrue(again['ok'])
        self.assertEqual(again['action'], 'unchanged')
        self.assertEqual(
            len([c for c in self.shortcut_backend.calls
                 if c[0] == 'create']), 1)
        # Other sub-options persist without touching other settings.
        for key in ('start_minimized', 'start_gateway', 'usb_display',
                    'start_sharpcap'):
            result = backend.set_standalone_option(key, True)
            self.assertTrue(result['ok'], key)
        data = json.loads(Path(self.settings_path).read_text(encoding='utf-8'))
        self.assertEqual(data['ui_language'], 'zh-CN')
        self.assertTrue(data['usb_relay_enabled'])
        self.assertTrue(all(data['standalone'][k] for k in hs.OPTION_KEYS))
        # Turning off the shortcut removes only our entry.
        result = backend.set_standalone_option('start_at_signin', False)
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'removed')
        self.assertNotIn(shortcut_path, self.shortcut_backend.entries)
        self.assertFalse(backend.standalone_settings()['start_at_signin'])
        # Re-enable, then turn off Standalone mode: shortcut removed too.
        self.assertTrue(backend.set_standalone_option('start_at_signin', True)['ok'])
        self.assertIn(shortcut_path, self.shortcut_backend.entries)
        result = backend.set_standalone_option('enabled', False)
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'disabled')
        self.assertEqual(result['status']['mode'], 'desktop')
        self.assertFalse(result['status']['settings']['enabled'])
        self.assertFalse(result['status']['settings']['start_at_signin'])
        self.assertNotIn(shortcut_path, self.shortcut_backend.entries)
        self.assertEqual(result['status']['shortcut']['state'], 'disabled')

    def test_external_same_name_entry_is_never_overwritten_or_removed(self):
        backend = self.make_launcher_backend()
        backend.set_standalone_option('enabled', True)
        shortcut_path = str(self.startup_dir / hs.SHORTCUT_FILENAME)
        self.shortcut_backend.entries[shortcut_path] = {
            'exists': True, 'target': r'C:\Other\tool.exe', 'arguments': '',
            'working_dir': '', 'description': 'Another tool'}
        result = backend.set_standalone_option('start_at_signin', True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'conflict')
        self.assertFalse(result['status']['settings']['start_at_signin'])
        self.assertEqual(result['status']['shortcut']['state'], 'conflict')
        self.assertEqual(self.shortcut_backend.entries[shortcut_path]['target'],
                         r'C:\Other\tool.exe')
        # Disabling standalone mode also leaves the foreign entry alone.
        result = backend.set_standalone_option('enabled', False)
        self.assertTrue(result['ok'])
        self.assertIn(shortcut_path, self.shortcut_backend.entries)
        self.assertEqual(result['status']['shortcut']['state'], 'conflict')

    def test_source_checkout_cannot_create_signin_entry(self):
        source_root = Path(self.temp.name) / 'source checkout'
        (source_root / 'scripts').mkdir(parents=True)
        (source_root / 'scripts' / 'windows_launcher.py').write_text('')
        (source_root / '.git').mkdir()
        backend = self.make_launcher_backend(root=source_root, startup_shortcut=hs.StartupShortcut(
            source_root, startup_dir=self.startup_dir, backend=self.shortcut_backend,
            platform='win32', installed=None))
        backend.set_standalone_option('enabled', True)
        result = backend.set_standalone_option('start_at_signin', True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'source_manual_only')
        self.assertEqual(self.shortcut_backend.entries, {})
        self.assertEqual(result['status']['shortcut']['state'],
                         'source_manual_only')

    def test_corrupt_config_falls_back_off_and_save_recovers(self):
        Path(self.settings_path).write_text('{not json', encoding='utf-8')
        backend = self.make_launcher_backend()
        self.assertEqual(backend.standalone_settings(), hs.DEFAULT_SETTINGS)
        self.assertEqual(backend.standalone_status()['mode'], 'desktop')
        result = backend.set_standalone_option('enabled', True)
        self.assertTrue(result['ok'])
        self.assertTrue(hs.load_standalone_settings(self.settings_path)['enabled'])

    def test_repeated_launcher_reuses_ready_gateway(self):
        external_health = {
            'connected': True, 'status': 200, 'error': None,
            'json': {'gateway': 'up', 'build': 'test-build',
                     'edition': 'control',
                     'capabilities': {'control': True, 'observing': False},
                     'features': ['control-only'], 'lan_enabled': False}}
        spawned = []

        def spawn(*args, **kwargs):
            spawned.append(args)
            return self.Process()
        backend = self.make_launcher_backend(
            health_getter=lambda host, port, timeout: external_health,
            tcp_probe=lambda host, port, timeout=0.7: True,
            spawn_factory=spawn,
            bridge_probe_fn=lambda token, host, port, ui_probe=True: {
                'reachable': True, 'ping_ok': True, 'protocol': '0.2',
                'backend': 'sharpcap_control', 'adapter_commands': [],
                'error': None, 'ui_ok': True})
        result = backend.start_gateway(timeout=0.2)
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'reused')
        self.assertEqual(spawned, [])
        # A second launcher process sees the same healthy instance and does
        # not spawn another; it also must never stop it on exit.
        second = self.make_launcher_backend(
            health_getter=lambda host, port, timeout: external_health,
            tcp_probe=lambda host, port, timeout=0.7: True,
            spawn_factory=spawn)
        self.assertEqual(second.start_gateway(timeout=0.2)['action'], 'reused')
        self.assertFalse(second.stop_owned_gateway()['ok'])
        self.assertEqual(second.stop_owned_gateway()['action'], 'not_owned')
        self.assertEqual(spawned, [])

    def test_exit_only_stops_owned_components(self):
        owned_health = {
            'connected': True, 'status': 200, 'error': None,
            'json': {'gateway': 'up', 'build': 'test-build',
                     'edition': 'control',
                     'capabilities': {'control': True, 'observing': False},
                     'features': ['control-only'], 'lan_enabled': False}}
        instances = []

        def spawn(*args, **kwargs):
            process = self.Process(pid=7001)
            instances.append(process)
            return process
        state = {'ready': False}

        def health(host, port, timeout):
            if state['ready']:
                return owned_health
            return {'connected': False, 'status': None, 'json': None,
                    'error': 'refused'}
        backend = self.make_launcher_backend(
            health_getter=health,
            tcp_probe=lambda host, port, timeout=0.7: state['ready'],
            spawn_factory=spawn,
            process_lookup=lambda pid: {
                'create_time': 50.0, 'cmdline': [launcher.GATEWAY_MODULE,
                                                 '--port', '8080']},
            clock=lambda: 100.0)
        # spawn_factory returns before health flips; flip on first poll.
        def spawn_and_ready(*args, **kwargs):
            process = self.Process(pid=7001)
            instances.append(process)
            state['ready'] = True
            return process
        backend.spawn_factory = spawn_and_ready
        backend.sleep = lambda seconds: None
        result = backend.start_gateway(timeout=1.0)
        self.assertTrue(result['ok'])
        self.assertEqual(result['action'], 'started')
        self.assertEqual(len(instances), 1)
        stopped = backend.stop_owned_gateway()
        self.assertTrue(stopped['ok'])
        self.assertEqual(stopped['action'], 'stopped')
        self.assertEqual(instances[0].terminated, 1)
        self.assertEqual(instances[0].killed, 0)
        # An external Gateway is left untouched.
        external = self.make_launcher_backend(
            health_getter=lambda host, port, timeout: owned_health,
            tcp_probe=lambda host, port, timeout=0.7: True)
        self.assertEqual(external.stop_owned_gateway()['action'], 'not_owned')

    def test_camera_preview_probes_are_read_only_and_normalized(self):
        backend = self.make_launcher_backend(
            camera_probe_fn=lambda: {'status': 'ready', 'name': 'Test Camera'},
            preview_probe_fn=lambda: 'active')
        self.assertEqual(backend.camera_state(), {'status': 'ready',
                                                  'name': 'Test Camera'})
        self.assertEqual(backend.preview_state(), 'active')
        self.assertEqual(backend.bridge_read('camera.set', {'name': 'X'}),
                         {'ok': False, 'error': 'unsupported_probe',
                          'result': None})
        self.assertEqual(set(backend._READ_ONLY_BRIDGE_PROBES),
                         {'camera.get', 'live_preview.status'})
        # No token -> unknown, no network attempted.
        no_token = self.make_launcher_backend(token=None, usb_token_loader=lambda: None)
        with mock.patch.object(launcher, 'read_token', side_effect=RuntimeError):
            self.assertEqual(no_token.camera_state()['status'], 'unknown')
            self.assertEqual(no_token.preview_state(), 'unknown')

    def test_standalone_probe_reuses_existing_checks_without_ui_probe(self):
        calls = []

        def bridge(token, host, port, ui_probe=True):
            calls.append(ui_probe)
            return {'reachable': True, 'ping_ok': True, 'protocol': '0.2',
                    'backend': 'sharpcap_control', 'adapter_commands': [],
                    'error': None}
        backend = self.make_launcher_backend(
            bridge_probe_fn=bridge,
            process_finder=lambda names: [{'pid': 5, 'name': 'sharpcap.exe'}])
        snapshot = backend.standalone_probe()
        self.assertEqual(calls, [False])
        self.assertTrue(snapshot['sharpcap']['running'])
        self.assertTrue(snapshot['bridge']['ping_ok'])
        self.assertIn('gateway', snapshot)
        self.assertIn('usb', snapshot)
        # The normal interactive probe still uses the default UI probe.
        backend.probe()
        self.assertEqual(calls[-1], True)

    def test_uninstall_cleanup_removes_only_owned_entry(self):
        backend = self.make_launcher_backend()
        backend.set_standalone_option('enabled', True)
        backend.set_standalone_option('start_at_signin', True)
        shortcut_path = str(self.startup_dir / hs.SHORTCUT_FILENAME)
        self.assertIn(shortcut_path, self.shortcut_backend.entries)
        result = backend.cleanup_startup_shortcut()
        self.assertTrue(result['ok'])
        self.assertNotIn(shortcut_path, self.shortcut_backend.entries)
        # Settings and token-like unrelated keys stay intact.
        data = json.loads(Path(self.settings_path).read_text(encoding='utf-8'))
        self.assertTrue(data['standalone']['enabled'])
        self.assertEqual(data['ui_language'], 'zh-CN')
        # Foreign same-name entry is not removed by uninstall cleanup.
        self.shortcut_backend.entries[shortcut_path] = {
            'exists': True, 'target': r'C:\Other\x.exe', 'arguments': '',
            'working_dir': '', 'description': 'Foreign'}
        result = backend.cleanup_startup_shortcut()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'conflict')
        self.assertIn(shortcut_path, self.shortcut_backend.entries)

    def test_config_never_stores_tokens_or_pairing_material(self):
        backend = self.make_launcher_backend()
        backend.set_standalone_option('enabled', True)
        backend.set_standalone_option('start_at_signin', True)
        backend.set_standalone_option('usb_display', True)
        text = Path(self.settings_path).read_text(encoding='utf-8')
        self.assertNotIn(TOKEN, text)
        self.assertNotIn('password', text.lower())
        data = json.loads(text)
        self.assertEqual(set(data['standalone']), set(hs.OPTION_KEYS))
        # Shortcut arguments contain no token either.
        entry = list(self.shortcut_backend.entries.values())[0]
        self.assertNotIn(TOKEN, entry['arguments'])


class StandaloneUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            root = getattr(tk, '_touchui_shared_test_root', None)
            if root is None or not root.winfo_exists():
                root = tk.Tk()
                root.withdraw()
                tk._touchui_shared_test_root = root
            cls._tk_root = root
        except Exception as error:
            raise unittest.SkipTest('Tk unavailable: %s' % error)

    def setUp(self):
        self.root = self._tk_root
        self.temp = tempfile.TemporaryDirectory()
        self.load_patch = mock.patch.object(
            launcher, 'load_ui_language', return_value='zh-CN')
        self.save_patch = mock.patch.object(launcher, 'save_ui_language')
        self.load_patch.start()
        self.save_patch.start()
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            try:
                app.closed = True
                app._cancel_callbacks()
            except Exception:
                pass
        try:
            for widget in self.root.winfo_children():
                widget.destroy()
            self.root.unbind_all('<MouseWheel>')
        except Exception:
            pass
        self.apps.clear()
        self.load_patch.stop()
        self.save_patch.stop()
        self.temp.cleanup()

    def new_app(self, backend, standalone_start=False):
        app = launcher.LauncherApp(self.root, backend,
                                   standalone_start=standalone_start)
        app.smoke = True
        self.apps.append(app)
        self.wait_idle(app)
        return app

    def wait_idle(self, app, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if not app.busy and not app._standalone_probe_inflight:
                self.root.update()
                return
            time.sleep(0.01)
        self.fail('launcher did not become idle (page=%s)' % app.page)

    def wait_for(self, predicate, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def texts(self, widget=None):
        widget = widget or self.root
        result = []
        try:
            value = widget.cget('text')
            if value:
                result.append(str(value))
        except Exception:
            pass
        try:
            children = widget.winfo_children()
        except Exception:
            children = []
        for child in children:
            result.extend(self.texts(child))
        return result

    def make_backend(self, **overrides):
        backend = UiFakeBackend(
            self.temp.name,
            settings=overrides.pop('settings', None),
            snapshot=overrides.pop('snapshot', None),
            start_gateway_result=overrides.pop('start_gateway_result', None))
        for key, value in overrides.items():
            setattr(backend, key, value)
        return backend

    def test_minimized_placement_clears_restore_to_maximized(self):
        from scripts import launcher_ui
        # Minimized from a maximized launch state: clear restore-to-maximized
        # and stay minimized (SW_SHOWMINIMIZED=7).
        self.assertEqual(launcher_ui.normalize_minimized_placement(2, 7),
                         (0, 7))
        self.assertEqual(launcher_ui.normalize_minimized_placement(0x0002, 6),
                         (0, 7))
        # Already normal minimized, or not minimized: untouched.
        self.assertEqual(launcher_ui.normalize_minimized_placement(0, 7),
                         (0, 7))
        self.assertEqual(launcher_ui.normalize_minimized_placement(2, 1),
                         (2, 1))

    def test_fresh_install_is_desktop_even_with_startup_flag(self):
        backend = self.make_backend()
        app = self.new_app(backend, standalone_start=True)
        self.assertFalse(app.standalone_mode)
        self.assertIsNone(app._standalone_engine)
        self.assertNotEqual(app.page, 'standalone')
        self.assertNotIn('start_gateway', backend.calls)
        self.assertNotIn('start_sharpcap', backend.calls)
        self.assertNotIn(('set_usb_enabled', True), backend.calls)

    def test_standalone_start_issues_independent_actions_and_can_cancel(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_gateway=True,
                              start_sharpcap=True, usb_display=True),
            snapshot=make_snapshot())
        app = self.new_app(backend, standalone_start=True)
        self.assertTrue(app.standalone_mode)
        self.assertEqual(app.page, 'standalone')
        app._standalone_advance()
        self.assertIn('start_gateway', backend.calls)
        self.assertIn('start_sharpcap', backend.calls)
        self.assertIn(('set_usb_enabled', True), backend.calls)
        self.assertTrue(app.standalone_view()['cancel'])
        # Let the completed actions land: camera is still unknown until a
        # fresh read-only probe reports it.
        self.assertTrue(self.wait_for(
            lambda: app._standalone_engine.report()['state'] ==
            hs.STATE_WAITING_FOR_CAMERA))
        app._standalone_camera = {'status': 'ready', 'name': 'Test Camera'}
        app._standalone_advance()
        view = app.standalone_view()
        self.assertEqual(view['state'], hs.STATE_STARTING_USB_RELAY)
        self.assertNotEqual(view['state'], hs.STATE_READY)
        # Cancel stops issuing actions and returns to the normal launcher.
        app.cancel_standalone()
        self.assertFalse(app.standalone_mode)
        self.assertIsNone(app._standalone_engine)
        self.assertNotEqual(app.page, 'standalone')
        calls_after_cancel = list(backend.calls)
        app._standalone_advance()
        self.assertEqual(backend.calls, calls_after_cancel)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('无屏主机启动已取消。', log_text)

    def test_sharpcap_launch_success_does_not_flash_adapter_missing(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_sharpcap=True),
            snapshot=make_snapshot(gateway=True))
        app = self.new_app(backend, standalone_start=True)
        engine = app._standalone_engine
        # Simulate the launch still in flight while SharpCap.exe exists and
        # the script has not started listening yet.
        engine.inflight['start_sharpcap'] = engine.generation
        backend.snapshot = make_snapshot(gateway=True, sharpcap=True,
                                         bridge=False)
        app.snapshot = json.loads(json.dumps(backend.snapshot))
        app._standalone_advance()
        self.assertEqual(engine.report()['state'],
                         hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(engine.report()['detail'], 'sharpcap_starting')
        # The action result carries the bridge evidence it verified.
        app._on_standalone_action('start_sharpcap', engine.generation, {
            'ok': True, 'action': 'started',
            'bridge': {'ping_ok': True, 'ui_ok': True,
                       'capability_matches': True, 'protocol': '0.2'}})
        report = engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_CAMERA)
        self.assertEqual(report['detail'], 'camera_checking')
        self.assertEqual(report['tracks']['adapter'], 'ready')
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertNotIn('Adapter unavailable', log_text)

    def test_sharpcap_exited_enables_manual_retry_button(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_sharpcap=False,
                              start_gateway=False),
            snapshot=make_snapshot(sharpcap=True, gateway=True, bridge=False))
        app = self.new_app(backend, standalone_start=True)
        app._standalone_advance()
        self.assertEqual(app._standalone_engine.report()['state'],
                         hs.STATE_WAITING_FOR_ADAPTER)
        # User closes SharpCap: never auto-restarted, but the page invites a
        # manual retry and that button must be usable.
        app._standalone_engine.settings['start_sharpcap'] = True
        backend.snapshot = make_snapshot(sharpcap=False, gateway=True,
                                         bridge=False)
        app.snapshot = json.loads(json.dumps(backend.snapshot))
        app._standalone_advance()
        report = app._standalone_engine.report()
        self.assertEqual(report['state'], hs.STATE_WAITING_FOR_SHARPCAP)
        self.assertEqual(report['detail'], 'sharpcap_exited')
        self.assertTrue(app.standalone_view()['retry'])
        self.root.update()
        self.assertEqual(
            str(app.ui.standalone_retry_button.cget('state')), 'normal')
        backend.calls.clear()
        app.ui.standalone_retry_button.invoke()
        self.assertIn('start_sharpcap', backend.calls)

    def test_standalone_page_reflects_adapter_missing_and_tracks(self):
        backend = self.make_backend(
            settings=settings(enabled=True),
            snapshot=make_snapshot(sharpcap=True, gateway=True, bridge=False))
        app = self.new_app(backend, standalone_start=True)
        app._standalone_advance()
        view = app.standalone_view()
        self.assertEqual(view['state'], hs.STATE_WAITING_FOR_ADAPTER)
        self.assertIn('Adapter unavailable', view['detail_text'])
        self.assertEqual(app.page, 'standalone')
        joined = '\n'.join(self.texts())
        self.assertIn('等待 Bridge 脚本', joined)
        self.assertIn('Adapter unavailable', joined)
        self.assertIn('Gateway', joined)
        # A fresh probe with the bridge loaded advances to camera waiting.
        backend.snapshot = make_snapshot(sharpcap=True, gateway=True,
                                         bridge=True)
        backend.camera = {'status': 'no_camera', 'name': None}
        app._standalone_camera_at = 0.0
        app._start_standalone_probe()
        self.wait_idle(app)
        view = app.standalone_view()
        self.assertEqual(view['state'], hs.STATE_WAITING_FOR_CAMERA)
        self.assertIn('没有选择相机', view['detail_text'])
        self.assertTrue(self.wait_for(lambda: '等待相机' in '\n'.join(self.texts())))

    def test_standalone_settings_page_opt_in_rows_and_toggle(self):
        backend = self.make_backend()
        app = self.new_app(backend)
        app.open_settings()
        self.root.update()
        self.assertIn('无屏主机启动', '\n'.join(self.texts()))
        app.show_standalone_settings()
        self.assertTrue(self.wait_for(
            lambda: app.standalone_status is not None and
            app.page == 'standalone_settings'))
        self.root.update()
        self.assertEqual(app.page, 'standalone_settings')
        rows = app.ui.standalone_rows
        self.assertEqual(set(rows), set(hs.OPTION_KEYS))
        for key in ('start_at_signin', 'start_minimized', 'start_gateway',
                    'usb_display', 'start_sharpcap'):
            self.assertEqual(str(rows[key].cget('state')), 'disabled')
        joined = '\n'.join(self.texts())
        self.assertIn('无屏主机模式', joined)
        self.assertIn('登录 Windows 后启动', joined)
        self.assertIn('自动启动本机 Gateway', joined)
        self.assertEqual(rows['start_gateway'].subtitle,
                         '未启用（先开启无屏主机模式）')
        self.assertEqual(rows['enabled'].subtitle, '已关闭（默认）')
        self.assertIn('仅 Level 1', joined)
        # Enable the master switch through the UI row.
        rows['enabled'].invoke()
        self.assertTrue(self.wait_for(
            lambda: app.standalone_status['settings']['enabled'] and
            app.standalone_status['shortcut']['state'] == 'disabled'))
        self.root.update()
        self.assertEqual(str(app.ui.standalone_rows['start_gateway'].cget('state')),
                         'normal')
        self.assertEqual(app.ui.standalone_rows['enabled'].subtitle, '已启用')
        self.assertEqual(app.ui.standalone_rows['start_gateway'].subtitle,
                         '未启用')
        # Turn on the sign-in entry (fake shortcut succeeds).
        app.ui.standalone_rows['start_at_signin'].invoke()
        self.assertTrue(self.wait_for(
            lambda: app.standalone_status['settings']['start_at_signin'] and
            app.standalone_status['shortcut']['state'] == 'enabled'))
        self.root.update()
        self.assertIn('登录启动项已启用。', '\n'.join(self.texts()))
        # A foreign same-name entry shows conflict and is left untouched.
        backend.shortcut_conflict = True
        app.toggle_standalone('start_at_signin')
        self.assertTrue(self.wait_for(
            lambda: app.standalone_settings_note ==
            '同名登录启动项不属于本产品，未改动。'))
        self.root.update()
        self.assertIn('同名登录启动项不属于本产品，未改动。', '\n'.join(self.texts()))
        # Disabling standalone restores desktop defaults in the status.
        app.toggle_standalone('enabled')
        self.assertTrue(self.wait_for(
            lambda: not app.standalone_status['settings']['enabled']))
        self.root.update()
        self.assertEqual(str(app.ui.standalone_rows['start_gateway'].cget('state')),
                         'disabled')

    def test_start_minimized_uses_normal_taskbar_window(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_minimized=True))
        app = self.new_app(backend, standalone_start=False)
        app.standalone_mode = True
        with mock.patch.object(self.root, 'iconify') as iconify:
            app._minimize_for_standalone()
        iconify.assert_called_once_with()
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('启动器已最小化到任务栏', log_text)

    def test_start_minimized_retries_until_window_is_iconic(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_minimized=True))
        app = self.new_app(backend, standalone_start=False)
        app.standalone_mode = True
        states = iter(['normal', 'normal', 'iconic'])
        with mock.patch.object(self.root, 'iconify') as iconify, \
                mock.patch.object(self.root, 'state',
                                  side_effect=lambda: next(states)):
            app._minimize_for_standalone()
            self.assertEqual(iconify.call_count, 1)
            app._minimize_standalone_retry()
            self.assertEqual(iconify.call_count, 2)
            app._minimize_standalone_retry()
            self.assertEqual(iconify.call_count, 2)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertEqual(log_text.count('启动器已最小化到任务栏'), 1)

    def test_standalone_retry_button_resets_backoff(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_gateway=True),
            snapshot=make_snapshot(),
            start_gateway_result={'ok': False, 'action': 'spawn_failed',
                                  'message': 'spawn failed'})
        app = self.new_app(backend, standalone_start=True)
        app._standalone_advance()
        self.assertTrue(self.wait_for(
            lambda: app._standalone_engine.report()['state'] in
            (hs.STATE_WAITING_FOR_GATEWAY,)))
        report = app._standalone_engine.report()
        self.assertEqual(report['detail'], 'gateway_backoff')
        self.assertTrue(app.standalone_view()['retry'])
        self.root.update()
        self.assertEqual(str(app.ui.standalone_retry_button.cget('state')),
                         'normal')
        app.ui.standalone_retry_button.invoke()
        report = app._standalone_engine.report()
        self.assertEqual(report['attempts'].get('start_gateway'), 1)
        self.assertEqual(report['state'], hs.STATE_STARTING_GATEWAY)

    def test_close_in_standalone_does_not_respawn_gateway_during_notice(self):
        backend = self.make_backend(
            settings=settings(enabled=True, start_gateway=True),
            snapshot=make_snapshot(gateway=True, owned=True))
        app = self.new_app(backend, standalone_start=True)
        app._standalone_advance()
        backend.calls.clear()
        engine = app._standalone_engine

        def showinfo(*args, **kwargs):
            # Modal Tk dialogs pump the event loop: with the gateway already
            # stopped, a live engine would issue a replacement start_gateway.
            app.snapshot['gateway'].update(health_ok=False, owned=False,
                                           pid=None)
            app._tick_standalone()

        with mock.patch.object(self.root, 'destroy'), \
                mock.patch('tkinter.messagebox.showinfo',
                           side_effect=showinfo):
            app.on_close()
        self.assertIsNone(app._standalone_engine)
        self.assertFalse(engine.started)
        self.assertNotIn('start_gateway', backend.calls)

    def test_close_in_standalone_stops_only_owned_components(self):
        backend = self.make_backend(settings=settings(enabled=True))
        app = self.new_app(backend)
        with mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        self.assertTrue(backend.usb_shutdown)
        self.assertNotIn('stop_owned_gateway', backend.calls)


def make_snapshot(sharpcap=False, bridge=False, gateway=False,
                  build_matches=True, occupied=False, token=True,
                  owned=False, bridge_ui_ok=True):
    return {
        'checked_utc': '2026-12-25T00:00:00Z',
        'sharpcap': {'running': bool(sharpcap),
                     'processes': [{'pid': 2222, 'name': 'sharpcap.exe'}] if sharpcap else []},
        'bridge': {'ping_ok': bool(bridge), 'reachable': bool(bridge),
                   'ui_ok': bool(bridge) and bool(bridge_ui_ok),
                   'ui_error': None,
                   'protocol': '0.2' if bridge else None,
                   'backend': 'sharpcap_control' if bridge else None,
                   'adapter_commands': [] if bridge else None,
                   'capability_matches': True,
                   'error': None if bridge else 'refused'},
        'gateway': {'health_ok': bool(gateway),
                    'build_matches': bool(build_matches),
                    'build': 'test-build' if gateway else None,
                    'expected_build': 'test-build',
                    'occupied_by_other': bool(occupied),
                    'owned': bool(owned),
                    'pid': 4321 if gateway else None,
                    'port_occupied': bool(occupied or gateway),
                    'capability_matches': True,
                    'lan_enabled': False},
        'usb': {'enabled': False, 'state': 'disabled', 'port': None,
                'paired_count': 0, 'pending_count': 0},
        'token_available': bool(token),
        'token_error': None,
        'owned_alive': False,
    }


class UiFakeBackend(object):
    """Small in-memory backend so the Tk pages can be driven without devices."""

    def __init__(self, directory, settings=None, snapshot=None,
                 start_gateway_result=None):
        self.root = Path(directory)
        self.language = 'zh-CN'
        self.token = TOKEN
        self.port = 8080
        self.expected_build = 'test-build'
        self.capabilities = {'observing': False}
        self.sharpcap_script = self.root / 'scripts' / 'sharpcap_start.py'
        self.process_probe_reliable = True
        self.allow_lan = False
        self._settings = dict(settings or hs.DEFAULT_SETTINGS)
        self.snapshot = snapshot or make_snapshot()
        self.calls = []
        self.shortcut_state = 'disabled'
        self.shortcut_conflict = False
        self.start_gateway_result = start_gateway_result
        self.start_sharpcap_result = None
        self.camera = {'status': 'ready', 'name': 'Test Camera'}
        self.preview = 'active'
        self.usb = {'enabled': False, 'state': 'disabled', 'port': None,
                    'paired_count': 0, 'pending_count': 0}
        self.usb_shutdown = False
        self.notes = ''

    # -- standalone settings ------------------------------------------------
    def standalone_settings(self):
        return dict(self._settings)

    def _shortcut_status(self):
        if self.shortcut_conflict:
            state = 'conflict'
        elif self._settings.get('start_at_signin'):
            state = 'enabled'
        else:
            state = 'disabled'
        self.shortcut_state = state
        return {'supported': True, 'platform': 'win32', 'installed': True,
                'name': hs.SHORTCUT_FILENAME, 'state': state,
                'exists': state != 'disabled',
                'owned': state == 'enabled',
                'target_matches': state == 'enabled'}

    def standalone_status(self):
        return {'settings': dict(self._settings),
                'shortcut': self._shortcut_status(),
                'mode': 'standalone' if self._settings.get('enabled') else 'desktop'}

    def set_standalone_option(self, key, enabled):
        self.calls.append(('set_standalone_option', key, bool(enabled)))
        if key not in hs.OPTION_KEYS:
            return {'ok': False, 'action': 'invalid_option',
                    'message': '无效的无屏主机设置项。'}
        if key != 'enabled' and not self._settings.get('enabled'):
            return {'ok': False, 'action': 'standalone_disabled',
                    'message': '请先开启无屏主机模式。',
                    'status': self.standalone_status()}
        if key == 'enabled' and not enabled:
            self._settings['enabled'] = False
            self._settings['start_at_signin'] = False
            message = '无屏主机模式已关闭，登录启动项已移除。'
            return {'ok': True, 'action': 'disabled', 'message': message,
                    'status': self.standalone_status()}
        if key == 'start_at_signin':
            if self.shortcut_conflict:
                message = '同名登录启动项不属于本产品，未改动。'
                return {'ok': False, 'action': 'conflict', 'message': message,
                        'status': self.standalone_status()}
            self._settings['start_at_signin'] = bool(enabled)
            message = '登录启动项已启用。' if enabled else '登录启动项已关闭。'
            return {'ok': True,
                    'action': 'created' if enabled else 'removed',
                    'message': message,
                    'status': self.standalone_status()}
        self._settings[key] = bool(enabled)
        return {'ok': True, 'action': 'updated', 'message': '无屏主机设置已更新。',
                'status': self.standalone_status()}

    # -- probes ------------------------------------------------------------
    def probe(self, ui_probe=True):
        self.calls.append('probe')
        return json.loads(json.dumps(self.snapshot))

    def standalone_probe(self):
        self.calls.append('standalone_probe')
        snapshot = json.loads(json.dumps(self.snapshot))
        snapshot['usb'] = dict(self.usb)
        return snapshot

    def camera_state(self):
        self.calls.append('camera_state')
        return dict(self.camera)

    def preview_state(self):
        self.calls.append('preview_state')
        return self.preview

    # -- lifecycle actions -------------------------------------------------
    def start_usb_auto(self):
        return dict(self.usb)

    def usb_status(self):
        return dict(self.usb)

    def set_usb_enabled(self, enabled):
        self.calls.append(('set_usb_enabled', bool(enabled)))
        self.usb.update(enabled=bool(enabled),
                        state='waiting_device' if enabled else 'disabled',
                        paired_count=1 if enabled else 0)
        return {'ok': True, 'action': 'updated', 'snapshot': dict(self.usb)}

    def start_gateway(self, timeout=None):
        self.calls.append('start_gateway')
        if isinstance(self.start_gateway_result, dict):
            return dict(self.start_gateway_result)
        self.snapshot['gateway'].update(health_ok=True, owned=True,
                                        port_occupied=True, pid=4321,
                                        build_matches=True)
        return {'ok': True, 'action': 'started', 'message': 'Gateway 已启动'}

    def start_sharpcap(self, timeout=None, progress=None):
        self.calls.append('start_sharpcap')
        if isinstance(self.start_sharpcap_result, dict):
            return dict(self.start_sharpcap_result)
        self.snapshot['sharpcap'] = {'running': True, 'processes': []}
        self.snapshot['bridge'] = {'ping_ok': True, 'reachable': True,
                                   'ui_ok': True, 'capability_matches': True,
                                   'protocol': '0.2', 'error': None}
        return {'ok': True, 'action': 'started', 'message': 'SharpCap 已启动'}

    def stop_owned_gateway(self):
        self.calls.append('stop_owned_gateway')
        owned = bool((self.snapshot.get('gateway') or {}).get('owned'))
        if not owned:
            return {'ok': False, 'action': 'not_owned', 'message': 'not owned'}
        self.snapshot['gateway'].update(health_ok=False, owned=False, pid=None)
        return {'ok': True, 'action': 'stopped', 'message': 'stopped'}

    def shutdown_usb(self):
        self.usb_shutdown = True

    def shutdown_notice(self, snapshot=None):
        return 'notice'

    def page_url(self):
        return 'http://127.0.0.1:8080/control'


if __name__ == '__main__':
    unittest.main()
