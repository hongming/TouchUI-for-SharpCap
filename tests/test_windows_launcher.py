"""Launcher model tests; no GUI, no device commands, no real network required."""
import json
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from scripts import windows_launcher as launcher

TOKEN = 'launcher-test-token-0123456789'


def make_root(build='test-build'):
    directory = tempfile.TemporaryDirectory()
    root = Path(directory.name)
    (root / 'bridge').mkdir()
    (root / 'bridge' / 'gateway_control.py').write_text(
        "GATEWAY_BUILD = '%s'\n" % build, encoding='utf-8')
    return directory, root


class FakeProcess(object):
    def __init__(self, pid=4321):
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


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.root = make_root()
        self.process = FakeProcess()
        self.spawn_calls = []
        self.net = {'open': False}
        self.health_override = None

    def tearDown(self):
        self.temp.cleanup()

    def backend(self, **overrides):
        options = dict(
            root=self.root, host='127.0.0.1', port=8080, bridge_port=8765,
            token=TOKEN, expected_build='test-build',
            health_getter=self.health_getter,
            bridge_probe_fn=lambda token, host, port: {
                'reachable': True, 'ping_ok': True, 'protocol': '0.2',
                'backend': 'fake',
                'adapter_commands': ['sharpcap.annotation.status'],
                'error': None},
            process_finder=lambda names: [{'pid': 20828, 'name': 'sharpcap.exe',
                                           'create_time': 1.0}],
            process_lookup=lambda pid: {'pid': pid, 'create_time': 10.0,
                                        'cmdline': ['python', '-m',
                                                    'bridge.gateway_control',
                                                    '--port', '8080'],
                                        'name': 'python.exe'},
            listener_lookup=lambda port: 4321,
            tcp_probe=lambda host, port, timeout=0: self.net['open'],
            spawn_factory=self.spawn,
            sleep=lambda seconds: None,
        )
        options.update(overrides)
        return launcher.LauncherBackend(**options)

    def health_getter(self, host, port, timeout):
        if not self.net['open']:
            return {'json': None, 'error': 'refused', 'connected': False}
        if self.health_override is not None:
            return self.health_override
        return {'json': {'gateway': 'up', 'build': 'test-build',
                         'features': ['control-panel', 'control-only'],
                         'edition': 'control',
                         'capabilities': {'control': True, 'observing': False}},
                'error': None, 'connected': True}

    def spawn(self, *args, **kwargs):
        self.spawn_calls.append((args, kwargs))
        self.net['open'] = True
        return self.process

    def test_probe_healthy_gateway(self):
        self.net['open'] = True
        snapshot = self.backend().probe()
        self.assertTrue(snapshot['sharpcap']['running'])
        self.assertTrue(snapshot['bridge']['ping_ok'])
        self.assertTrue(snapshot['gateway']['health_ok'])
        self.assertTrue(snapshot['gateway']['build_matches'])
        self.assertEqual(snapshot['gateway']['pid'], 4321)

    def test_probe_build_mismatch_is_not_occupied(self):
        self.net['open'] = True
        self.health_override = {'json': {'gateway': 'up', 'build': 'old-build'},
                                'error': None, 'connected': True}
        gateway = self.backend().probe()['gateway']
        self.assertTrue(gateway['health_ok'])
        self.assertFalse(gateway['build_matches'])
        self.assertFalse(gateway['occupied_by_other'])

    def test_probe_port_occupied_by_other(self):
        self.net['open'] = True
        self.health_override = {'json': None, 'error': 'HTTP 404',
                                'connected': True}
        gateway = self.backend().probe()['gateway']
        self.assertFalse(gateway['health_ok'])
        self.assertTrue(gateway['occupied_by_other'])

    def test_probe_no_gateway(self):
        gateway = self.backend().probe()['gateway']
        self.assertFalse(gateway['running'])
        self.assertFalse(gateway['port_occupied'])

    def test_bridge_unreachable(self):
        backend = self.backend(bridge_probe_fn=lambda *args: {
            'reachable': False, 'ping_ok': False, 'error': 'ConnectionRefusedError'})
        bridge = backend.probe()['bridge']
        self.assertFalse(bridge['reachable'])
        self.assertFalse(bridge['ping_ok'])

    def test_start_reuses_existing_gateway(self):
        self.net['open'] = True
        result = self.backend().start_gateway()
        self.assertEqual(result['action'], 'reused')
        self.assertEqual(self.spawn_calls, [])

    def test_start_refuses_occupied_port(self):
        self.net['open'] = True
        self.health_override = {'json': None, 'error': 'HTTP 404',
                                'connected': True}
        result = self.backend().start_gateway()
        self.assertEqual(result['action'], 'refused')
        self.assertEqual(self.spawn_calls, [])

    def test_start_spawns_once_and_stop_owned(self):
        backend = self.backend()
        result = backend.start_gateway()
        self.assertEqual(result['action'], 'started', result)
        self.assertEqual(len(self.spawn_calls), 1)
        command = self.spawn_calls[0][0][0]
        joined = ' '.join(command)
        self.assertIn('bridge.gateway_control', joined)
        self.assertIn('--port 8080', joined)
        self.assertNotIn(TOKEN, joined)

        duplicate = backend.start_gateway()
        self.assertEqual(duplicate['action'], 'reused')
        self.assertEqual(len(self.spawn_calls), 1)

        stopped = backend.stop_owned_gateway()
        self.assertTrue(stopped['ok'])
        self.assertEqual(stopped['action'], 'stopped')
        self.assertEqual(self.process.terminated, 1)
        self.assertEqual(backend._owned, None)

    def test_spawn_failure(self):
        def failing(*args, **kwargs):
            raise OSError('no spawn')
        backend = self.backend(spawn_factory=failing)
        result = backend.start_gateway()
        self.assertEqual(result['action'], 'spawn_failed')
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_child_exit_is_reported(self):
        process = FakeProcess()
        process.returncode = 7

        def spawn(*args, **kwargs):
            self.spawn_calls.append((args, kwargs))
            return process
        backend = self.backend(spawn_factory=spawn)
        result = backend.start_gateway()
        self.assertEqual(result['action'], 'exited')
        self.assertEqual(result['returncode'], 7)
        self.assertIsNone(backend._owned)

    def test_stop_refuses_unowned_gateway(self):
        backend = self.backend()
        result = backend.stop_owned_gateway()
        self.assertEqual(result['action'], 'not_owned')
        self.assertEqual(self.process.terminated, 0)

    def test_stop_refuses_identity_mismatch(self):
        backend = self.backend()
        self.assertEqual(backend.start_gateway()['action'], 'started')
        backend._owned_verified = lambda: False
        result = backend.stop_owned_gateway()
        self.assertEqual(result['action'], 'identity_mismatch')
        self.assertEqual(self.process.terminated, 0)
        self.assertIsNotNone(backend._owned)

    def test_token_never_appears_in_messages_or_log(self):
        self.net['open'] = True
        backend = self.backend()
        snapshot = backend.probe()
        start = backend.start_gateway()
        notice = backend.shutdown_notice(snapshot)
        blob = json.dumps([snapshot, start, notice], ensure_ascii=False)
        self.assertNotIn(TOKEN, blob)
        self.assertEqual(backend._redact('value=' + TOKEN), 'value=[redacted]')

    def test_shutdown_notice_owned_child(self):
        backend = self.backend()
        backend.start_gateway()
        self.assertIn('自动停止', backend.shutdown_notice())

    def test_start_all_with_manual_sharpcap_without_bridge_does_not_touch_or_duplicate(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [{'pid': 555, 'name': 'sharpcap.exe',
                                           'create_time': 1.0}],
            bridge_probe_fn=lambda *args: {
                'reachable': True, 'ping_ok': False, 'error': 'bad_token'},
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_all(timeout=1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'sharpcap_already_running_no_bridge')
        self.assertIn('Run Script', result['message'])
        self.assertEqual(calls, [])
        self.assertTrue(backend.probe()['sharpcap']['running'])

    def test_start_all_with_manual_sharpcap_and_bridge_reuses_without_second_sharpcap(self):
        exe, script = self.make_sharpcap_files()
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [{'pid': 555, 'name': 'sharpcap.exe',
                                           'create_time': 1.0}],
            spawn_factory=self.spawn)
        result = backend.start_all(timeout=1)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['action'], 'ready')
        self.assertEqual(result['sharpcap']['action'], 'reused')
        self.assertEqual(result['gateway']['action'], 'started')
        self.assertEqual(len(self.spawn_calls), 1)
        command = self.spawn_calls[0][0][0]
        self.assertIn('bridge.gateway_control', ' '.join(command))
        self.assertNotIn('/runscript', ' '.join(command))

    def test_public_profile_checks_capability_and_omits_preview_flag(self):
        (self.root / 'bridge' / 'gateway_control.py').write_text(
            "GATEWAY_BUILD = 'test-build'\n", encoding='utf-8')
        self.net['open'] = True
        self.health_override = {
            'json': {'gateway': 'up', 'build': 'test-build',
                     'features': ['control-panel', 'control-only'],
                     'edition': 'control',
                     'capabilities': {'control': True, 'observing': False}},
            'error': None, 'connected': True}
        backend = launcher.LauncherBackend(
            root=self.root, host='127.0.0.1', port=8080, bridge_port=8765,
            token=TOKEN, health_getter=self.health_getter,
            expected_edition='control', capabilities={'observing': False},
            gateway_module='bridge.gateway_control',
            gateway_source='bridge/gateway_control.py',
            include_preview_fps=False,
            tcp_probe=lambda host, port, timeout=0: self.net['open'],
            process_finder=lambda names: [{'pid': 20828, 'name': 'sharpcap.exe'}],
            process_lookup=lambda pid: None, listener_lookup=lambda port: 4321,
            spawn_factory=self.spawn, sleep=lambda seconds: None,
            bridge_probe_fn=lambda token, host, port: {
                'reachable': True, 'ping_ok': True, 'protocol': '0.2',
                'backend': 'fake',
                'adapter_commands': ['sharpcap.annotation.status'],
                'error': None})
        command = ' '.join(backend.gateway_command())
        self.assertIn('bridge.gateway_control', command)
        self.assertNotIn('--preview-fps', command)
        probe = backend.probe()
        self.assertTrue(probe['gateway']['capability_matches'])
        self.assertTrue(probe['bridge']['capability_matches'])
        self.assertEqual(launcher.derive_launcher_view(probe)['state'], 'ready')
        self.assertEqual(backend.start_gateway()['action'], 'reused')
        self.health_override = {
            'json': {'gateway': 'up', 'build': 'test-build',
                     'features': ['observing-panel', 'control-panel'],
                     'edition': 'internal',
                     'capabilities': {'control': True, 'observing': True}},
            'error': None, 'connected': True}
        probe = backend.probe()
        self.assertFalse(probe['gateway']['capability_matches'])
        self.assertEqual(launcher.derive_launcher_view(probe)['state'],
                         'capability_mismatch')
        conflict = backend.start_gateway()
        self.assertFalse(conflict['ok'])
        self.assertEqual(conflict['action'], 'capability_conflict')
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual(self.process.terminated, 0)

    def test_gateway_command_has_no_token(self):
        joined = ' '.join(self.backend().gateway_command())
        self.assertNotIn(TOKEN, joined)
        self.assertIn('--host 127.0.0.1', joined)
        self.assertNotIn('--preview-fps', joined)

    def test_allow_lan_command_is_explicit_opt_in(self):
        default = self.backend()
        joined_default = ' '.join(default.gateway_command())
        self.assertIn('--host 127.0.0.1', joined_default)
        self.assertNotIn('--allow-lan', joined_default)
        enabled = self.backend(allow_lan=True)
        joined_enabled = ' '.join(enabled.gateway_command())
        self.assertIn('--host 0.0.0.0', joined_enabled)
        self.assertIn('--allow-lan', joined_enabled)
        self.assertNotIn(TOKEN, joined_enabled)

    def test_set_allow_lan_restarts_only_owned_gateway(self):
        self.net['open'] = True
        external = self.backend()
        refused = external.set_allow_lan(True)
        self.assertFalse(refused['ok'])
        self.assertEqual(refused['action'], 'external_gateway')
        self.assertEqual(self.spawn_calls, [])

        self.net['open'] = False
        idle = self.backend()
        updated = idle.set_allow_lan(True)
        self.assertTrue(updated['ok'])
        self.assertEqual(updated['action'], 'updated')
        self.assertTrue(idle.allow_lan)

    def test_set_allow_lan_restarts_owned_gateway_with_new_binding(self):
        processes = []
        state = {'lan': False, 'open': False}

        class ClosingProcess(FakeProcess):
            def terminate(self):
                state['open'] = False
                super(ClosingProcess, self).terminate()

        def spawn(*args, **kwargs):
            self.spawn_calls.append((args, kwargs))
            process = ClosingProcess(pid=5000 + len(processes))
            processes.append(process)
            state['open'] = True
            state['lan'] = '--allow-lan' in args[0]
            return process

        def health_getter(host, port, timeout):
            if not state['open']:
                return {'json': None, 'error': 'refused', 'connected': False}
            return {'json': {'gateway': 'up', 'build': 'test-build',
                             'edition': 'control',
                             'capabilities': {'control': True, 'observing': False},
                             'features': ['control-panel', 'control-only', 'lan-pairing'],
                             'lan_enabled': state['lan']},
                    'error': None, 'connected': True}

        backend = self.backend(
            spawn_factory=spawn, health_getter=health_getter,
            tcp_probe=lambda host, port, timeout=0: state['open'],
            listener_lookup=lambda port: (processes[-1].pid
                                          if state['open'] and processes else None))
        started = backend.start_gateway()
        self.assertTrue(started['ok'], started)
        self.assertFalse(started['gateway']['lan_enabled'])
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertNotIn('--allow-lan', self.spawn_calls[0][0][0])

        toggled = backend.set_allow_lan(True)
        self.assertTrue(toggled['ok'], toggled)
        self.assertEqual(toggled['action'], 'restarted')
        self.assertTrue(toggled['gateway']['lan_enabled'])
        self.assertEqual(len(self.spawn_calls), 2)
        self.assertIn('--allow-lan', self.spawn_calls[1][0][0])
        self.assertIn('--host', self.spawn_calls[1][0][0])
        self.assertEqual(self.spawn_calls[1][0][0][
            self.spawn_calls[1][0][0].index('--host') + 1], '0.0.0.0')
        self.assertEqual(processes[0].terminated, 1)

    def test_create_pairing_link_contains_only_one_time_code(self):
        self.net['open'] = True
        self.health_override = {
            'json': {'gateway': 'up', 'build': 'test-build', 'edition': 'control',
                     'capabilities': {'control': True, 'observing': False},
                     'features': ['control-panel', 'control-only', 'lan-pairing'],
                     'lan_enabled': True},
            'error': None, 'connected': True}
        calls = []
        pair_code = 'PAIRCODE_0123456789abcdef'

        def pair_request(host, port, token, timeout):
            calls.append((host, port, token, timeout))
            return {'status': 200, 'connected': True, 'error': None,
                    'json': {'ok': True, 'pairing_token': pair_code,
                             'expires_in': 600}}

        backend = self.backend(
            allow_lan=True, lan_address_finder=lambda: '192.168.1.50',
            pair_request_fn=pair_request)
        result = backend.create_pairing_link()
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['url'],
                         'http://192.168.1.50:8080/control#pair=' + pair_code)
        self.assertNotIn(TOKEN, result['url'])
        self.assertEqual(result['expires_in'], 600)
        self.assertEqual(calls, [('127.0.0.1', 8080, TOKEN, 4.0)])

    def test_create_pairing_link_refuses_when_lan_disabled_or_no_address(self):
        self.net['open'] = True
        disabled = self.backend(allow_lan=True)
        result = disabled.create_pairing_link()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'lan_disabled')

        self.health_override = {
            'json': {'gateway': 'up', 'build': 'test-build', 'edition': 'control',
                     'capabilities': {'control': True, 'observing': False},
                     'features': ['control-panel', 'control-only', 'lan-pairing'],
                     'lan_enabled': True},
            'error': None, 'connected': True}
        no_address = self.backend(allow_lan=True, lan_address_finder=lambda: None)
        result = no_address.create_pairing_link()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'no_lan_address')

        bad_gateway = self.backend(
            allow_lan=True, lan_address_finder=lambda: '192.168.1.50',
            pair_request_fn=lambda *args: {'status': 403, 'connected': True,
                                           'error': 'HTTP 403', 'json': None})
        result = bad_gateway.create_pairing_link()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'pair_create_failed')

    def test_gateway_command_prefers_bundled_runtime(self):
        backend = self.backend()
        self.assertEqual(backend.gateway_command()[0], launcher.sys.executable)
        runtime_python = self.root / 'runtime' / 'python' / 'pythonw.exe'
        runtime_python.parent.mkdir(parents=True)
        runtime_python.write_bytes(b'MZ')
        self.assertEqual(backend.gateway_command()[0], str(runtime_python))

    def test_ui_uses_worker_thread_and_main_thread_pump(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        self.assertIn('threading.Thread', text)
        self.assertIn('queue.Queue', text)
        self.assertIn('root.after(100, self._pump)', text)
        self.assertNotIn('root.after(0', text)
        self.assertIn('webbrowser.open', text)
        self.assertNotIn('WebView', text)

    def test_page_urls_default_to_control_and_keep_observing(self):
        backend = self.backend()
        self.assertEqual(backend.page_url(), 'http://127.0.0.1:8080/control')
        self.assertEqual(backend.observing_page_url(), 'http://127.0.0.1:8080/observing')

    def test_ui_offers_control_and_observing_pages(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        view = launcher.derive_launcher_view({
            'sharpcap': {'running': True, 'processes': []},
            'bridge': {'ping_ok': True, 'reachable': True},
            'gateway': {'health_ok': True, 'build_matches': True, 'owned': False},
            'token_available': True})
        self.assertEqual(view['button_key'], '打开控制台')
        self.assertEqual(view['action'], 'open_page')
        self.assertIn("'打开控制台'", text)
        self.assertIn("text='打开观测页'", text)

    def test_ui_offers_hidden_short_code_controls(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        self.assertIn("text='••••••'", text)
        self.assertIn("text='显示'", text)
        self.assertIn("text='复制短码'", text)
        self.assertIn("text=self.short_code if self.pin_visible.get() else '••••••'", text)

    def test_ui_offers_one_click_start(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        view = launcher.derive_launcher_view({
            'sharpcap': {'running': False, 'processes': []},
            'bridge': {'ping_ok': False, 'reachable': False},
            'gateway': {'health_ok': False, 'occupied_by_other': False},
            'token_available': True})
        self.assertEqual(view['button_key'], '一键启动')
        self.assertEqual(view['action'], 'start_all')
        self.assertIn("'一键启动'", text)
        self.assertIn("--start-all", text)
        cmd = Path(launcher.__file__).with_name('windows_one_click.cmd').read_text(
            encoding='utf-8')
        self.assertIn('windows_launcher.py --start-all', cmd)

    def make_sharpcap_files(self):
        exe_dir = self.root / 'SharpCap'
        exe_dir.mkdir()
        exe = exe_dir / 'SharpCap.exe'
        exe.write_bytes(b'MZ')
        script = self.root / 'scripts' / 'sharpcap_start.py'
        script.parent.mkdir()
        script.write_text('# bridge script\n', encoding='utf-8')
        return exe, script

    def test_start_sharpcap_uses_runscript(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        state = {'bridge': False}

        def spawn(*args, **kwargs):
            calls.append((args, kwargs))
            state['bridge'] = True
            return FakeProcess(pid=777)

        def probe(*args):
            return {'reachable': True, 'ping_ok': state['bridge'],
                    'protocol': '0.2' if state['bridge'] else None,
                    'backend': None, 'error': None}

        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [],
            bridge_probe_fn=probe, spawn_factory=spawn)
        result = backend.start_sharpcap(timeout=1)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['action'], 'started')
        self.assertEqual(len(calls), 1)
        command = calls[0][0][0]
        self.assertEqual(command, [str(exe), '/runscript', str(script)])
        self.assertEqual(calls[0][1]['cwd'], str(exe.parent))
        self.assertNotIn(TOKEN, ' '.join(command))

    def test_start_sharpcap_reuses_loaded_instance(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_sharpcap(timeout=1)
        self.assertEqual(result['action'], 'reused')
        self.assertEqual(calls, [])

    def test_start_sharpcap_refuses_running_without_bridge(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            bridge_probe_fn=lambda *args: {
                'reachable': True, 'ping_ok': False, 'error': 'bad_token'},
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_sharpcap(timeout=1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'already_running_no_bridge')
        self.assertIn('Run Script', result['message'])
        self.assertEqual(calls, [])

    def test_start_sharpcap_missing_exe_or_timeout_does_not_kill(self):
        exe, script = self.make_sharpcap_files()
        missing = self.backend(sharpcap_exe=self.root / 'missing.exe',
                               sharpcap_script=script,
                               process_finder=lambda names: [])
        self.assertEqual(missing.start_sharpcap(timeout=0)['action'],
                         'sharpcap_not_found')
        process = FakeProcess(pid=778)
        calls = []

        def spawn(*args, **kwargs):
            calls.append((args, kwargs))
            return process
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [],
            bridge_probe_fn=lambda *args: {
                'reachable': False, 'ping_ok': False, 'error': 'refused'},
            spawn_factory=spawn)
        result = backend.start_sharpcap(timeout=0)
        self.assertEqual(result['action'], 'timeout')
        self.assertEqual(len(calls), 1)
        self.assertEqual(process.terminated, 0)
        self.assertEqual(process.killed, 0)

    def test_start_all_runs_sharpcap_then_gateway(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        state = {'bridge': False}

        def spawn(*args, **kwargs):
            calls.append((args, kwargs))
            command = args[0]
            if '/runscript' in command:
                state['bridge'] = True
                return FakeProcess(pid=901)
            self.net['open'] = True
            return self.process

        def probe(*args):
            return {'reachable': True, 'ping_ok': state['bridge'],
                    'protocol': '0.2' if state['bridge'] else None,
                    'backend': None, 'error': None}

        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [],
            bridge_probe_fn=probe, spawn_factory=spawn)
        result = backend.start_all(timeout=1)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['action'], 'ready')
        self.assertEqual(result['sharpcap']['action'], 'started')
        self.assertEqual(result['gateway']['action'], 'started')
        self.assertEqual(len(calls), 2)
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_start_all_preflights_occupied_port_before_sharpcap(self):
        exe, script = self.make_sharpcap_files()
        self.net['open'] = True
        self.health_override = {'json': None, 'error': 'HTTP 404',
                                'connected': True}
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [],
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_all(timeout=1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'gateway_refused')
        self.assertEqual(calls, [])

    def test_start_all_requires_token_without_spawning(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            token=None, sharpcap_exe=exe, sharpcap_script=script,
            process_finder=lambda names: [],
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_all()
        self.assertFalse(result['ok'])
        self.assertEqual(result['action'], 'token_unavailable')
        self.assertEqual(calls, [])



def make_snapshot(sharpcap=False, bridge=False, gateway=False, build_matches=True,
                  occupied=False, token=True, owned=False, build='test-build'):
    return {
        'sharpcap': {'running': bool(sharpcap),
                     'processes': [{'pid': 2222, 'name': 'sharpcap.exe'}] if sharpcap else []},
        'bridge': {'ping_ok': bool(bridge), 'reachable': bool(bridge),
                   'protocol': '0.2' if bridge else None, 'error': None if bridge else 'refused'},
        'gateway': {'health_ok': bool(gateway), 'build_matches': bool(build_matches),
                    'build': build if gateway else None, 'expected_build': 'test-build',
                    'occupied_by_other': bool(occupied), 'owned': bool(owned),
                    'pid': 4321 if gateway else None, 'port_occupied': bool(occupied or gateway)},
        'token_available': bool(token),
    }


class PrimaryViewTests(unittest.TestCase):
    def test_busy_and_initial_states_are_non_interactive(self):
        busy = launcher.derive_launcher_view(make_snapshot(), busy=True, busy_kind='start_all')
        self.assertEqual(busy['state'], 'busy')
        self.assertFalse(busy['enabled'])
        self.assertEqual(busy['action'], 'none')
        self.assertEqual(busy['button_key'], '启动中…')
        initial = launcher.derive_launcher_view(None)
        self.assertEqual(initial['state'], 'checking')
        self.assertFalse(initial['enabled'])
        self.assertEqual(initial['button_key'], '检查中…')

    def test_idle_ready_gateway_and_sharpcap_states(self):
        idle = launcher.derive_launcher_view(make_snapshot())
        self.assertEqual((idle['action'], idle['button_key'], idle['enabled']),
                         ('start_all', '一键启动', True))

        no_bridge = launcher.derive_launcher_view(make_snapshot(sharpcap=True))
        self.assertEqual((no_bridge['action'], no_bridge['button_key']),
                         ('show_guidance', '查看处理方法'))
        self.assertTrue(no_bridge['abnormal'])

        gateway_down = launcher.derive_launcher_view(make_snapshot(sharpcap=True, bridge=True))
        self.assertEqual((gateway_down['action'], gateway_down['button_key']),
                         ('start_gateway', '启动控制服务'))

        ready = launcher.derive_launcher_view(make_snapshot(sharpcap=True, bridge=True, gateway=True))
        self.assertEqual((ready['state'], ready['action'], ready['button_key']),
                         ('ready', 'open_page', '打开控制台'))

    def test_error_guidance_priorities_do_not_start_or_stop_external_services(self):
        occupied = launcher.derive_launcher_view(make_snapshot(occupied=True))
        self.assertEqual((occupied['state'], occupied['action'], occupied['button_key']),
                         ('port_occupied', 'show_guidance', '查看处理方法'))
        self.assertTrue(occupied['abnormal'])

        mismatch = launcher.derive_launcher_view(
            make_snapshot(sharpcap=True, bridge=True, gateway=True, build_matches=False))
        self.assertEqual(mismatch['state'], 'version_mismatch')
        self.assertEqual(mismatch['action'], 'show_guidance')
        self.assertEqual(mismatch['note_vars']['expected'], 'test-build')

        capability = launcher.derive_launcher_view({
            'sharpcap': {'running': True, 'processes': []},
            'bridge': {'ping_ok': True, 'reachable': True,
                       'capability_matches': True},
            'gateway': {'health_ok': True, 'build_matches': True,
                        'capability_matches': False, 'owned': False},
            'token_available': True})
        self.assertEqual(capability['state'], 'capability_mismatch')
        self.assertEqual(capability['action'], 'show_guidance')
        self.assertTrue(capability['abnormal'])
        bridge_capability = launcher.derive_launcher_view({
            'sharpcap': {'running': True, 'processes': []},
            'bridge': {'ping_ok': True, 'reachable': True,
                       'capability_matches': False},
            'gateway': {'health_ok': True, 'build_matches': True,
                        'capability_matches': True, 'owned': False},
            'token_available': True})
        self.assertEqual(bridge_capability['state'], 'capability_mismatch')
        credentials = launcher.derive_launcher_view(make_snapshot(token=False))
        self.assertEqual(credentials['state'], 'credentials_unavailable')
        self.assertEqual(credentials['action'], 'show_guidance')

    def test_all_view_keys_have_translations(self):
        from scripts import launcher_i18n as li
        views = [
            launcher.derive_launcher_view(None),
            launcher.derive_launcher_view(None, busy=True, busy_kind='probe'),
            launcher.derive_launcher_view(None, busy=True, busy_kind='start_all'),
            launcher.derive_launcher_view(None, busy=True, busy_kind='start_gateway'),
            launcher.derive_launcher_view(None, busy=True, busy_kind='stop'),
            launcher.derive_launcher_view(make_snapshot()),
            launcher.derive_launcher_view(make_snapshot(sharpcap=True)),
            launcher.derive_launcher_view(make_snapshot(sharpcap=True, bridge=True)),
            launcher.derive_launcher_view(make_snapshot(sharpcap=True, bridge=True, gateway=True)),
            launcher.derive_launcher_view(make_snapshot(sharpcap=True, bridge=True, gateway=True,
                                                        build_matches=False)),
            launcher.derive_launcher_view(make_snapshot(occupied=True)),
            launcher.derive_launcher_view(make_snapshot(token=False)),
        ]
        for action in ('sharpcap_spawn_failed', 'gateway_timeout', 'gateway_exited',
                       'exception', 'other'):
            views.append(launcher.derive_launcher_view(
                None, last_failure={'action': action, 'retry_action': 'start_all'}))
        for view in views:
            for field in ('status_key', 'button_key', 'note_key'):
                key = view.get(field)
                if key:
                    self.assertIn(key, li.EN, field)
                    self.assertIn(key, li.TW, field)

    def test_retryable_failures_stay_visible_and_retry_same_action(self):
        for action, retry_action in (('sharpcap_spawn_failed', 'start_all'),
                                     ('gateway_timeout', 'start_gateway'),
                                     ('exception', 'refresh')):
            result = {'ok': False, 'action': action, 'message': 'detail'}
            self.assertTrue(launcher.failure_is_retryable(result))
            view = launcher.derive_launcher_view(
                make_snapshot(sharpcap=True, bridge=True, gateway=True),
                last_failure={'action': action, 'retry_action': retry_action})
            self.assertEqual(view['state'], 'failure')
            self.assertEqual(view['button_key'], '重试')
            self.assertEqual(view['action'], retry_action)
            self.assertTrue(view['enabled'])
            self.assertTrue(view['abnormal'])
        for action in ('gateway_refused', 'token_unavailable',
                       'sharpcap_already_running_no_bridge'):
            self.assertFalse(launcher.failure_is_retryable({'ok': False, 'action': action}))


class FakeLauncherBackend(object):
    def __init__(self, root, snapshot=None, capabilities=None, token=TOKEN):
        self.language = 'zh-CN'
        self.token = token
        self.root = Path(root)
        self.host = '127.0.0.1'
        self.port = 8080
        self.expected_build = 'test-build'
        self.sharpcap_script = self.root / 'scripts' / 'sharpcap_start.py'
        self.capabilities = {'observing': True} if capabilities is None else dict(capabilities)
        self.snapshot = snapshot or make_snapshot()
        self.allow_lan = False
        self.calls = []
        self.start_all_result = {'ok': True, 'action': 'ready', 'message': 'started'}
        self.start_gateway_result = {'ok': True, 'action': 'started', 'message': 'gateway started'}
        self.stop_result = {'ok': True, 'action': 'stopped', 'message': 'stopped'}

    def probe(self):
        self.calls.append('probe')
        return json.loads(json.dumps(self.snapshot))

    def start_all(self):
        self.calls.append('start_all')
        return dict(self.start_all_result)

    def start_gateway(self):
        self.calls.append('start_gateway')
        return dict(self.start_gateway_result)

    def stop_owned_gateway(self):
        self.calls.append('stop_owned_gateway')
        return dict(self.stop_result)

    def set_allow_lan(self, enabled):
        self.calls.append(('set_allow_lan', bool(enabled)))
        self.allow_lan = bool(enabled)
        gateway = self.snapshot.setdefault('gateway', {})
        if gateway.get('health_ok'):
            gateway['lan_enabled'] = bool(enabled)
        return {'ok': True, 'action': 'updated',
                'message': 'LAN setting updated'}

    def create_pairing_link(self):
        self.calls.append('create_pairing_link')
        return {'ok': True, 'action': 'created',
                'url': 'http://192.168.1.50:8080/control#pair=PAIRCODE_0123456789abcdef',
                'expires_in': 600, 'host': '192.168.1.50', 'port': 8080}

    def page_url(self):
        return 'http://127.0.0.1:8080/control'

    def observing_page_url(self):
        return 'http://127.0.0.1:8080/observing'

    def shutdown_notice(self, snapshot=None):
        return 'notice'


class LauncherUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        try:
            cls._tk_root = tk.Tk()
        except Exception as error:
            raise unittest.SkipTest('Tk unavailable: %s' % error)
        cls._tk_root.withdraw()

    @classmethod
    def tearDownClass(cls):
        try:
            cls._tk_root.destroy()
        except Exception:
            pass

    def setUp(self):
        self.root = self._tk_root
        self.temp = tempfile.TemporaryDirectory()
        self.load_patch = mock.patch.object(
            launcher, 'load_ui_language', return_value='zh-CN')
        self.save_patch = mock.patch.object(
            launcher, 'save_ui_language')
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


    def new_app(self, snapshot=None, capabilities=None, token=TOKEN):
        backend = FakeLauncherBackend(self.temp.name, snapshot, capabilities, token)
        app = launcher.LauncherApp(self.root, backend)
        app.smoke = True
        self.apps.append(app)
        self.wait_idle(app)
        return app, backend

    def wait_idle(self, app, timeout=3.0):
        import time
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if not app.busy:
                self.root.update()
                return
            time.sleep(0.01)
        self.fail('launcher did not become idle')

    def wait_for(self, predicate, timeout=3.0):
        import time
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_default_window_shows_primary_pin_and_pairing_section(self):
        app, _ = self.new_app()
        self.assertEqual(app.primary_button.cget('text'), '一键启动')
        self.assertEqual(str(app.primary_button.cget('state')), 'normal')
        self.assertIn('未启动', app.status_label.cget('text'))
        self.assertTrue(app.note.cget('text'))
        self.assertTrue(app._section_expanded['lan'])
        self.assertEqual(app.section_contents['lan'].winfo_manager(), 'pack')
        for name in ('status', 'advanced', 'log'):
            self.assertFalse(app._section_expanded[name])
            self.assertEqual(app.section_contents[name].winfo_manager(), '')
        self.assertEqual(app.pin_label.cget('text'), '••••••')
        self.assertNotEqual(str(app.stop_button.cget('state')), 'normal')

    def test_sections_toggle_and_logs_stay_collapsed_on_refresh(self):
        app, _ = self.new_app()
        app.section_headers['log'].invoke()
        self.root.update_idletasks()
        self.assertTrue(app._section_expanded['log'])
        self.assertEqual(app.section_contents['log'].winfo_manager(), 'pack')
        app.section_headers['log'].invoke()
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertFalse(app._section_expanded['log'])
        for text in [w.cget('text') for w in app.root.winfo_children()
                     if hasattr(w, 'cget') and 'text' in w.keys()]:
            self.assertNotIn('打开日志目录', text)

    def test_accordion_content_stays_under_its_header_and_window_size_is_stable(self):
        app, _ = self.new_app()
        self.root.update_idletasks()
        geometry_before = self.root.geometry()
        for name in ('log', 'advanced', 'status'):
            app.section_headers[name].invoke()
        self.root.update_idletasks()
        self.assertEqual(self.root.geometry(), geometry_before)
        self.assertEqual(app.folds_frame.pack_slaves(),
                         [app.section_wraps[name] for name in ('lan', 'status', 'advanced', 'log')])
        for name in ('lan', 'status', 'advanced', 'log'):
            self.assertEqual(app.section_wraps[name].pack_slaves(),
                             [app.section_headers[name], app.section_contents[name]])

    def test_ready_primary_action_opens_control_console(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=True, gateway=True))
        self.assertEqual(app.primary_button.cget('text'), '打开控制台')
        self.assertIn('系统已就绪', app.status_label.cget('text'))
        with mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.primary_button.invoke()
        opened.assert_called_once_with('http://127.0.0.1:8080/control')
        self.assertIn('probe', backend.calls)

    def test_start_all_auto_opens_once_and_duplicate_callbacks_do_not_reopen(self):
        app, backend = self.new_app(make_snapshot())
        ready = make_snapshot(sharpcap=True, bridge=True, gateway=True)
        backend.start_all = lambda: (backend.calls.append('start_all'), dict(backend.start_all_result))[1]
        with mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.primary_button.invoke()
            self.assertTrue(self.wait_for(lambda: not app.busy and 'start_all' in backend.calls))
            app._on_start_all(dict(backend.start_all_result))
            self.wait_idle(app)
            app.set_language('en', persist=False)
            app.refresh()
            self.wait_idle(app)
        self.assertEqual(opened.call_count, 1)
        opened.assert_called_once_with('http://127.0.0.1:8080/control')
        self.assertIn('probe', backend.calls)

    def test_guidance_auto_expands_status_once_and_respects_manual_collapse(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=False))
        self.assertEqual(app.primary_button.cget('text'), '查看处理方法')
        self.assertTrue(app._section_expanded['status'])
        self.assertIn('Scripting → Run Script', app.note.cget('text'))
        app.section_headers['status'].invoke()
        self.assertFalse(app._section_expanded['status'])
        backend.snapshot = make_snapshot(sharpcap=True, bridge=False)
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertFalse(app._section_expanded['status'])

    def test_stop_gateway_requires_ownership_and_distinguishes_mount_stop(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=True, gateway=True))
        self.assertNotEqual(str(app.stop_button.cget('state')), 'normal')
        app.stop_gateway()
        self.assertNotIn('stop_owned_gateway', backend.calls)
        self.assertIn('底座停止请在控制页操作', app.stop_hint.cget('text'))

        backend.snapshot = make_snapshot(sharpcap=True, bridge=True, gateway=True, owned=True)
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(str(app.stop_button.cget('state')), 'normal')
        app.stop_gateway()
        self.assertTrue(self.wait_for(lambda: 'stop_owned_gateway' in backend.calls))
        self.wait_idle(app)

    def test_observing_entry_is_present_with_capability(self):
        app, _ = self.new_app(capabilities={'observing': True})
        self.assertIsNotNone(app.observing_button)
        self.assertEqual(app.observing_button.cget('text'), '打开观测页')

    def test_observing_entry_is_absent_without_capability(self):
        app, _ = self.new_app(capabilities={'observing': False})
        self.assertIsNone(app.observing_button)
        def texts(widget):
            result = []
            try:
                value = widget.cget('text')
                if value:
                    result.append(str(value))
            except Exception:
                pass
            for child in widget.winfo_children():
                result.extend(texts(child))
            return result
        self.assertFalse(any('打开观测页' in value or 'Observing' in value
                             for value in texts(self.root)))

    def test_language_switch_keeps_busy_snapshot_and_fold_state(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=True, gateway=True))
        app.section_headers['status'].invoke()
        app.set_busy(True, kind='start_gateway')
        snapshot_before = app.snapshot
        app.set_language('en', persist=False)
        self.assertTrue(app.busy)
        self.assertIs(app.snapshot, snapshot_before)
        self.assertTrue(app._section_expanded['status'])
        self.assertEqual(app.primary_button.cget('text'), 'Starting…')
        self.assertEqual(str(app.primary_button.cget('state')), 'disabled')
        self.assertIn('Starting', app.status_label.cget('text'))
        self.assertIn('Run status', app.section_headers['status'].cget('text'))
        app.set_language('zh-TW', persist=False)
        self.assertIn('啟動中', app.primary_button.cget('text'))
        self.assertIn('執行狀態', app.section_headers['status'].cget('text'))
        app.set_busy(False)
        self.assertEqual(app.primary_button.cget('text'), '開啟控制台')

    def test_short_code_masking_copy_feedback_and_no_secret_in_log(self):
        app, _ = self.new_app()
        from bridge.config import short_code
        code = short_code(TOKEN)
        self.assertEqual(app.pin_label.cget('text'), '••••••')
        app.pin_visible.set(True)
        app.render_pin()
        self.assertEqual(app.pin_label.cget('text'), code)
        app.copy_short_code()
        self.assertEqual(app.pin_feedback.cget('text'), '已复制')
        log_text = '\n'.join(app._log_text(entry) for entry in app._log_entries)
        self.assertIn('已复制', log_text)
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn(code, log_text)
        self.assertNotIn(code, app.pin_feedback.cget('text'))

    def test_start_failure_shows_retry_and_keeps_detail_in_log(self):
        app, backend = self.new_app(make_snapshot())
        backend.start_all_result = {'ok': False, 'action': 'sharpcap_timeout',
                                    'message': 'timeout detail for log'}
        app.primary_button.invoke()
        self.assertTrue(self.wait_for(lambda: app.last_failure is not None and not app.busy))
        self.wait_idle(app)
        self.assertEqual(app.primary_button.cget('text'), '重试')
        self.assertEqual(str(app.primary_button.cget('state')), 'normal')
        self.assertIn('启动超时', app.note.cget('text'))
        self.assertTrue(any('timeout detail for log' in app._log_text(entry)
                            for entry in app._log_entries))
        count = backend.calls.count('start_all')
        app.primary_button.invoke()
        self.assertTrue(self.wait_for(lambda: backend.calls.count('start_all') > count))
        self.wait_idle(app)

    def test_duplicate_clicks_blocked_while_busy_and_slow_probe_keeps_ui_responsive(self):
        import threading
        import time
        started = threading.Event()
        release = threading.Event()
        app_holder = {}
        class SlowBackend(FakeLauncherBackend):
            def probe(inner):
                if not started.is_set():
                    started.set()
                    release.wait(2.0)
                return FakeLauncherBackend.probe(inner)
        backend = SlowBackend(self.temp.name)
        app = launcher.LauncherApp(self.root, backend)
        app.smoke = True
        self.apps.append(app)
        self.assertTrue(started.wait(1.0))
        ticked = []
        self.root.after(50, lambda: ticked.append(True))
        end = time.time() + 1.0
        while time.time() < end and not ticked:
            self.root.update()
            time.sleep(0.01)
        self.assertTrue(ticked, 'Tk timer did not fire while probe was blocked')
        app.start_all()
        self.assertEqual(backend.calls.count('start_all'), 0)
        release.set()
        self.wait_idle(app)
        backend.start_all_result = {'ok': True, 'action': 'ready', 'message': 'ok'}
        app2, backend2 = self.new_app(make_snapshot())
        with mock.patch.object(launcher.webbrowser, 'open'):
            app2.start_all()
            app2.start_all()
        self.wait_idle(app2)
        self.assertEqual(backend2.calls.count('start_all'), 1)

    def test_closing_uses_shutdown_notice_without_touching_processes(self):
        app, backend = self.new_app(make_snapshot())
        with mock.patch.object(app.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        self.assertTrue(app.closed)
        self.assertNotIn('stop_owned_gateway', backend.calls)
        self.assertTrue(any('notice' in app._log_text(entry)
                            for entry in app._log_entries))

    def test_closing_stops_launcher_owned_gateway_before_destroy(self):
        app, backend = self.new_app(
            make_snapshot(sharpcap=True, bridge=True, gateway=True, owned=True))
        with mock.patch.object(app.root, 'destroy') as destroyed:
            app.on_close()
        self.assertIn('stop_owned_gateway', backend.calls)
        destroyed.assert_called_once()
        self.assertTrue(app.closed)
        log_text = '\n'.join(app._log_text(entry) for entry in app._log_entries)
        self.assertIn('stopped', log_text)
        self.assertNotIn('notice', log_text)

    def test_closing_does_not_stop_external_or_reused_gateway(self):
        app, backend = self.new_app(
            make_snapshot(sharpcap=True, bridge=True, gateway=True, owned=False))
        with mock.patch.object(app.root, 'destroy') as destroyed:
            app.on_close()
        self.assertNotIn('stop_owned_gateway', backend.calls)
        destroyed.assert_called_once()

    def test_layout_metrics_target_primary_secondary_sections_and_scroll(self):
        app, _ = self.new_app()
        self.root.update_idletasks()
        scale = app._scale
        geometry = self.root.geometry().split('+')[0]
        width, height = [int(part) for part in geometry.split('x')]
        self.assertGreaterEqual(width, int(480 * scale) - 2)
        self.assertLessEqual(width, int(560 * scale) + 2)
        self.assertGreaterEqual(height, int(400 * scale) - 2)
        self.assertLessEqual(height, int(500 * scale) + 2)
        self.assertGreaterEqual(app.primary_button.winfo_reqheight(), int(60 * scale) - 1)
        self.assertLessEqual(app.primary_button.winfo_reqheight(), int(72 * scale) + 2)
        self.assertGreaterEqual(app.start_gateway_button.winfo_reqheight(), int(44 * scale) - 1)
        self.assertLessEqual(app.start_gateway_button.winfo_reqheight(), int(52 * scale) + 2)
        self.assertGreaterEqual(app.section_headers['status'].winfo_reqheight(), int(48 * scale) - 1)
        for name in ('status', 'advanced', 'log'):
            app.section_headers[name].invoke()
        self.root.update_idletasks()
        app._on_folds_configure()
        bbox = app.canvas.bbox('all')
        self.assertIsNotNone(bbox)
        self.assertGreater(bbox[3], height)


    def test_lan_opt_in_and_pairing_dialog_keep_secret_out_of_log(self):
        snapshot = make_snapshot(sharpcap=True, bridge=True, gateway=True)
        snapshot['gateway']['lan_enabled'] = False
        app, backend = self.new_app(snapshot=snapshot)
        self.assertTrue(app._section_expanded['lan'])
        self.assertEqual(app.allow_lan_toggle.master, app.section_contents['lan'])
        self.assertEqual(app.pair_button.master, app.section_contents['lan'])
        self.assertEqual(app.section_contents['lan'].winfo_manager(), 'pack')
        self.assertIn('手机扫码配对', app.section_headers['lan'].cget('text'))
        self.assertFalse(bool(app.allow_lan_var.get()))
        self.assertEqual(str(app.pair_button.cget('state')), 'disabled')
        app.allow_lan_var.set(True)
        app._on_lan_toggled()
        self.wait_idle(app)
        self.assertIn(('set_allow_lan', True), backend.calls)
        self.assertTrue(bool(app.allow_lan_var.get()))
        self.assertEqual(str(app.pair_button.cget('state')), 'normal')

        app.show_pairing_qr()
        self.wait_idle(app)
        self.assertTrue(self.wait_for(lambda: app.pairing_window is not None))
        self.assertGreater(len(app._pair_canvas.find_all()), 10)
        log_text = app.log_box.get('1.0', 'end')
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn('PAIRCODE_0123456789abcdef', log_text)
        self.assertNotIn('pair=', log_text)
        app._close_pairing_dialog()
        self.assertIsNone(app.pairing_window)


if __name__ == '__main__':
    unittest.main()
