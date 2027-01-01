"""Launcher model tests; no GUI, no device commands, no real network required."""
import json
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from scripts import windows_launcher as launcher

TOKEN = 'launcher-test-token-0123456789'
ROOT = Path(__file__).resolve().parents[1]


def shared_tk_root():
    import tkinter as tk
    root = getattr(tk, '_touchui_shared_test_root', None)
    try:
        if root is not None and root.winfo_exists():
            return root
    except Exception:
        root = None
    root = tk.Tk()
    root.withdraw()
    tk._touchui_shared_test_root = root
    return root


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
            token=TOKEN, expected_build='test-build', language='en',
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

    @unittest.skipIf(launcher.os.name == 'nt', 'lsof fallback is POSIX-only')
    def test_listener_pid_falls_back_to_lsof_without_psutil(self):
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  return_value=b'\n4321\n') as called:
            self.assertEqual(launcher.listener_pid(18092), 4321)
        args = called.call_args[0][0]
        self.assertEqual(args[0], 'lsof')
        self.assertIn('-iTCP:18092', args)

    @unittest.skipIf(launcher.os.name == 'nt', 'lsof fallback is POSIX-only')
    def test_listener_pid_fallback_handles_missing_lsof_and_junk(self):
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  side_effect=OSError('missing')):
            self.assertIsNone(launcher.listener_pid(18092))
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  return_value=b'not-a-pid\n'):
            self.assertIsNone(launcher.listener_pid(18092))

    def test_windows_listener_pid_falls_back_to_netstat_without_psutil(self):
        sample = (
            b'  TCP    127.0.0.1:8080         0.0.0.0:0              LISTENING       12072\r\n'
            b'  TCP    127.0.0.1:8080         127.0.0.1:64413        TIME_WAIT       0\r\n'
            b'  TCP    [::1]:8080             [::]:0                 LISTENING       12072\r\n'
            b'  TCP    127.0.0.1:9090         0.0.0.0:0              LISTENING       9999\r\n'
            b'  UDP    0.0.0.0:8080           *:*                                    8888\r\n'
        )
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.os, 'name', 'nt'), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  return_value=sample) as called:
            self.assertEqual(launcher.listener_pid(8080), 12072)
        args = called.call_args[0][0]
        self.assertEqual(args, ['netstat', '-ano', '-p', 'tcp'])

    def test_windows_listener_pid_fallback_handles_failure_and_junk(self):
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.os, 'name', 'nt'), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  side_effect=OSError('missing')):
            self.assertIsNone(launcher.listener_pid(8080))
        with mock.patch.object(launcher, '_psutil_module', return_value=None), \
                mock.patch.object(launcher.os, 'name', 'nt'), \
                mock.patch.object(launcher.subprocess, 'check_output',
                                  return_value=b'not a netstat line\r\n'):
            self.assertIsNone(launcher.listener_pid(8080))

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
        self.assertEqual(backend.language, 'en')
        backend.start_gateway()
        self.assertIn('stops the Gateway it started', backend.shutdown_notice())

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

    def test_local_console_url_requests_one_time_loopback_login_code(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = []
        code = 'LOCALCODE_0123456789abcdef'
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers.get('Authorization')))
                if self.path != '/api/local/create':
                    self.send_response(404)
                    self.end_headers()
                    return
                if self.headers.get('Authorization') != 'Bearer ' + TOKEN:
                    self.send_response(401)
                    self.end_headers()
                    return
                data = json.dumps({'ok': True, 'login_token': code,
                                   'expires_in': 300}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            backend = launcher.LauncherBackend(root=self.root, port=port, token=TOKEN)
            info = backend.local_console_url()
            self.assertTrue(info['auto_login'])
            self.assertEqual(info['url'], 'http://127.0.0.1:%d/control#local=%s' % (port, code))
            self.assertEqual(seen, [('/api/local/create', 'Bearer ' + TOKEN)])
            self.assertNotIn(TOKEN, info['url'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        # Unsupported/older Gateway falls back to the plain login page.
        backend = launcher.LauncherBackend(root=self.root, port=9, token=TOKEN)
        fallback = backend.local_console_url()
        self.assertFalse(fallback['auto_login'])
        self.assertEqual(fallback['url'], 'http://127.0.0.1:9/control')

    def test_usb_lifecycle_backend_delegates_to_manager(self):
        class StubManager(object):
            def __init__(self):
                self.calls = []

            def start_auto(self):
                self.calls.append('start_auto')
                return {'enabled': True, 'state': 'waiting_device'}

            def snapshot(self):
                self.calls.append('snapshot')
                return {'enabled': True, 'state': 'connected'}

            def set_enabled(self, enabled):
                self.calls.append(('set_enabled', enabled))
                return {'enabled': bool(enabled),
                        'state': 'waiting_device' if enabled else 'disabled'}

            def open_pairing(self):
                self.calls.append('open_pairing')
                return {'enabled': True, 'state': 'waiting_device'}

            def shutdown(self):
                self.calls.append('shutdown')

        manager = StubManager()
        backend = self.backend(usb_manager=manager)
        self.assertEqual(backend.start_usb_auto()['state'], 'waiting_device')
        self.assertEqual(backend.probe()['usb']['state'], 'connected')
        result = backend.set_usb_enabled(False)
        self.assertTrue(result['ok'])
        self.assertFalse(result['snapshot']['enabled'])
        opened = backend.open_usb_pairing()
        self.assertTrue(opened['ok'])
        self.assertEqual(opened['action'], 'usb_pairing_opened')
        backend.shutdown_usb()
        self.assertIn('start_auto', manager.calls)
        self.assertIn(('set_enabled', False), manager.calls)
        self.assertIn('open_pairing', manager.calls)
        self.assertIn('shutdown', manager.calls)
        blob = json.dumps([result, opened])
        self.assertNotIn(TOKEN, blob)

    def test_ui_offers_control_and_observing_pages(self):
        launcher_text = Path(launcher.__file__).read_text(encoding='utf-8')
        ui_text = (ROOT / 'scripts' / 'launcher_ui.py').read_text(encoding='utf-8')
        view = launcher.derive_launcher_view({
            'sharpcap': {'running': True, 'processes': []},
            'bridge': {'ping_ok': True, 'reachable': True},
            'gateway': {'health_ok': True, 'build_matches': True, 'owned': False},
            'token_available': True})
        self.assertEqual(view['button_key'], '打开控制台')
        self.assertEqual(view['action'], 'open_page')
        self.assertIn('打开控制台', ui_text)
        self.assertIn('打开观测页', ui_text)
        self.assertIn('open_observing_page', launcher_text)
        self.assertIn("launcher_features(self.backend).get('observing')", launcher_text)

    def test_ui_offers_hidden_short_code_controls(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        ui_text = (ROOT / 'scripts' / 'launcher_ui.py').read_text(encoding='utf-8')
        self.assertIn("'••• •••'", text)
        self.assertIn("'显示连接码'", ui_text)
        self.assertIn("'复制连接码'", ui_text)
        self.assertIn('masked_code_text', text)
        self.assertIn('def masked_code_text', text)

    def test_ui_offers_one_click_start(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        view = launcher.derive_launcher_view({
            'sharpcap': {'running': False, 'processes': []},
            'bridge': {'ping_ok': False, 'reachable': False},
            'gateway': {'health_ok': False, 'occupied_by_other': False},
            'token_available': True})
        self.assertEqual(view['button_key'], '一键启动')
        self.assertEqual(view['action'], 'start_all')
        ui_text = (ROOT / 'scripts' / 'launcher_ui.py').read_text(encoding='utf-8')
        self.assertIn('一键启动', ui_text)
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

    def test_start_sharpcap_refuses_unresponsive_existing_instance(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            bridge_probe_fn=lambda *args: {
                'reachable': True, 'ping_ok': True, 'ui_ok': False,
                'ui_error': 'timeout', 'protocol': '0.2', 'backend': 'fake',
                'adapter_commands': None, 'error': None},
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_sharpcap(timeout=1)
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['action'], 'unresponsive')
        self.assertIn('Task Manager', result['message'])
        self.assertEqual(calls, [])
        self.assertEqual(backend.probe()['sharpcap']['running'], True)

    def test_start_all_does_not_reuse_unresponsive_sharpcap(self):
        exe, script = self.make_sharpcap_files()
        calls = []
        backend = self.backend(
            sharpcap_exe=exe, sharpcap_script=script,
            bridge_probe_fn=lambda *args: {
                'reachable': True, 'ping_ok': True, 'ui_ok': False,
                'ui_error': 'timeout', 'protocol': '0.2', 'backend': 'fake',
                'adapter_commands': None, 'error': None},
            spawn_factory=lambda *a, **k: calls.append((a, k)))
        result = backend.start_all(timeout=1)
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['action'], 'sharpcap_unresponsive')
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




class PairingBackendTests(BackendTests):
    def test_create_pairing_link_returns_opaque_flow_id_without_secrets(self):
        self.net['open'] = True
        self.health_override = {
            'json': {'gateway': 'up', 'build': 'test-build', 'edition': 'control',
                     'capabilities': {'control': True, 'observing': False},
                     'features': ['control-panel', 'control-only', 'lan-pairing',
                                  'pairing-status'],
                     'lan_enabled': True},
            'error': None, 'connected': True}
        pair_code = 'PAIRCODE_0123456789abcdef'
        flow_id = 'flow_0123456789abcdef'
        backend = self.backend(
            allow_lan=True, lan_address_finder=lambda: '192.168.1.50',
            pair_request_fn=lambda *a: {'status': 200, 'connected': True,
                                        'error': None,
                                        'json': {'ok': True, 'pairing_token': pair_code,
                                                 'expires_in': 600,
                                                 'flow_id': flow_id}})
        result = backend.create_pairing_link()
        self.assertTrue(result['ok'])
        self.assertEqual(result['flow_id'], flow_id)
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertNotIn(pair_code, json.dumps(result.get('flow_id')))

    def test_pairing_status_uses_full_token_and_returns_only_state(self):
        calls = []

        def status_fn(host, port, token, flow_id, timeout):
            calls.append((host, port, token, flow_id, timeout))
            return {'status': 200, 'connected': True, 'error': None,
                    'json': {'ok': True, 'state': 'redeemed',
                             'flow_id': flow_id, 'expires_in': 120}}
        backend = self.backend(pairing_status_fn=status_fn)
        result = backend.pairing_status('flow_0123456789abcdef')
        self.assertEqual(result, {'ok': True, 'state': 'redeemed',
                                  'expires_in': 120})
        self.assertEqual(calls, [('127.0.0.1', 8080, TOKEN,
                                  'flow_0123456789abcdef', 2.0)])
        blob = json.dumps(result)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn('session', blob)
        self.assertEqual(backend.pairing_status('short')['error'],
                         'invalid_flow_id')
        unknown = self.backend(pairing_status_fn=lambda *a: {
            'status': 404, 'connected': True, 'error': 'HTTP 404',
            'json': {'ok': False, 'code': 'pairing_unknown'}})
        self.assertEqual(unknown.pairing_status('flow_0123456789abcdef')['state'],
                         'unknown')
        self.assertEqual(unknown.pairing_status('flow_0123456789abcdef')['error'],
                         'pairing_unknown')

    def test_start_all_progress_reports_real_phases(self):
        exe, script = self.make_sharpcap_files()
        stages = []
        state = {'bridge': False}

        def spawn(*args, **kwargs):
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
        result = backend.start_all(timeout=1, progress=stages.append)
        self.assertTrue(result['ok'], result)
        self.assertIn('sharpcap', stages)
        self.assertIn('bridge', stages)
        self.assertIn('gateway', stages)
        self.assertEqual(stages[-1], 'console')
        self.assertNotIn(TOKEN, json.dumps(result))


def make_snapshot(sharpcap=False, bridge=False, gateway=False, build_matches=True,
                  occupied=False, token=True, owned=False, build='test-build',
                  bridge_ui_ok=True):
    return {
        'sharpcap': {'running': bool(sharpcap),
                     'processes': [{'pid': 2222, 'name': 'sharpcap.exe'}] if sharpcap else []},
        'bridge': {'ping_ok': bool(bridge), 'reachable': bool(bridge),
                   'ui_ok': bool(bridge) and bool(bridge_ui_ok),
                   'ui_error': None if (bridge and bridge_ui_ok) else ('timeout' if bridge else None),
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

    def test_unresponsive_sharpcap_is_not_reported_ready(self):
        snapshot = make_snapshot(sharpcap=True, bridge=True, gateway=True,
                                 bridge_ui_ok=False)
        view = launcher.derive_launcher_view(snapshot)
        self.assertEqual(view['state'], 'sharpcap_unresponsive')
        self.assertEqual(view['action'], 'show_guidance')
        self.assertTrue(view['abnormal'])
        self.assertEqual(view['status_key'], 'SharpCap 未响应')
        self.assertEqual(launcher.classify_runtime_state(snapshot),
                         'sharpcap_unresponsive')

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
                                                        bridge_ui_ok=False)),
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


class FakeUsbManager(object):
    def __init__(self):
        self.status_result = {
            'enabled': True, 'state': 'waiting_device', 'port': None,
            'last_error': None, 'paired_count': 0, 'pending_count': 0,
            'transport_open': False, 'protocol_seen': False,
            'paired_seen': False, 'authenticated': False,
        }
        self.pending_list = []
        self.paired_map = {}
        self.calls = []
        self.shutdown_calls = 0

    def status(self):
        result = dict(self.status_result)
        result['pending_count'] = len(self.pending_list)
        result['paired_count'] = len(self.paired_map)
        return result

    def snapshot(self):
        return self.status()

    def pending(self):
        return [dict(item) for item in self.pending_list]

    def paired(self):
        return {key: dict(value) for key, value in self.paired_map.items()}

    def confirm(self, device_id, label=''):
        self.calls.append(('confirm', device_id, label))
        for item in list(self.pending_list):
            if item['device_id'] == device_id:
                self.pending_list.remove(item)
                self.paired_map[device_id] = {'label': label or device_id,
                                               'paired_at': 1.0}
                self.status_result['enabled'] = True
                self.status_result['state'] = 'connected'
                return True
        return False

    def revoke(self, device_id):
        self.calls.append(('revoke', device_id))
        removed = self.paired_map.pop(device_id, None) is not None
        if removed:
            self.status_result['state'] = 'waiting_device'
        return removed

    def set_enabled(self, enabled):
        self.calls.append(('set_enabled', bool(enabled)))
        self.status_result['enabled'] = bool(enabled)
        self.status_result['state'] = 'waiting_device' if enabled else 'disabled'
        if not enabled:
            self.status_result['port'] = None
        return self.status()

    def shutdown(self):
        self.shutdown_calls += 1
        self.status_result['enabled'] = False
        self.status_result['state'] = 'stopped'


class FakeLauncherBackend(object):
    def __init__(self, root, snapshot=None, capabilities=None, token=TOKEN):
        import copy
        self._copy = copy.deepcopy
        self.language = 'zh-CN'
        self.token = token
        self.root = Path(root)
        self.host = '127.0.0.1'
        self.port = 8080
        self.expected_build = 'test-build'
        self.sharpcap_script = self.root / 'scripts' / 'sharpcap_start.py'
        self.capabilities = {'observing': True} if capabilities is None else dict(capabilities)
        self.snapshot = copy.deepcopy(snapshot or make_snapshot())
        self.allow_lan = bool((self.snapshot.get('gateway') or {}).get('lan_enabled'))
        self.calls = []
        self.start_all_result = {'ok': True, 'action': 'ready', 'message': 'started'}
        self.start_all_snapshot = None
        self.start_progress_stages = ('sharpcap', 'bridge', 'gateway', 'console')
        self.start_gateway_result = {'ok': True, 'action': 'started', 'message': 'gateway started'}
        self.stop_result = {'ok': True, 'action': 'stopped', 'message': 'stopped'}
        self.set_allow_lan_result = None
        self.pairing_create_result = None
        self.pairing_status_result = None
        self.local_login_result = None
        self.native_console_result = None
        self.usb_pairing_result = None
        self.usb_enabled_result = None
        self.usb_manager = FakeUsbManager()
        self.usb_auto_started = False
        self.usb_shutdown = False
        self.pairing_status_fn = None
        self.pair_expires_in = 600
        self.pairing_flow_id = 'flow_0123456789abcdef'
        self.pairing_url = 'http://192.168.1.50:8080/control#pair=PAIRCODE_0123456789abcdef'
        self.pair_create_calls = 0
        self.probe_gate = None
        self.pair_create_gate = None
        self.start_all_gate = None
        self.probe_error = None

    def probe(self):
        self.calls.append('probe')
        if self.probe_gate is not None:
            self.probe_gate.wait(3.0)
        if self.probe_error is not None:
            raise RuntimeError(self.probe_error)
        return self._copy(self.snapshot)

    def start_all(self, progress=None):
        self.calls.append('start_all')
        if progress is not None:
            for stage in self.start_progress_stages:
                progress(stage)
        if self.start_all_gate is not None:
            self.start_all_gate.wait(3.0)
        if self.start_all_result.get('ok'):
            if self.start_all_snapshot is not None:
                self.snapshot = self._copy(self.start_all_snapshot)
            else:
                gateway = self.snapshot.setdefault('gateway', {})
                gateway.update(health_ok=True, build_matches=True, build='test-build',
                               expected_build='test-build', owned=True,
                               occupied_by_other=False, port_occupied=True, pid=4321,
                               capability_matches=True)
                self.snapshot['sharpcap'] = {
                    'running': True,
                    'processes': [{'pid': 2222, 'name': 'sharpcap.exe'}]}
                self.snapshot['bridge'] = {
                    'ping_ok': True, 'reachable': True, 'protocol': '0.2',
                    'error': None, 'capability_matches': True}
                self.snapshot['token_available'] = bool(self.token)
        return dict(self.start_all_result)

    def start_gateway(self):
        self.calls.append('start_gateway')
        if self.start_gateway_result.get('ok'):
            gateway = self.snapshot.setdefault('gateway', {})
            gateway.update(health_ok=True, build_matches=True, build='test-build',
                           expected_build='test-build', owned=True,
                           occupied_by_other=False, port_occupied=True, pid=4321,
                           capability_matches=True)
        return dict(self.start_gateway_result)

    def stop_owned_gateway(self):
        self.calls.append('stop_owned_gateway')
        if self.stop_result.get('ok'):
            gateway = self.snapshot.get('gateway') or {}
            gateway.update(health_ok=False, owned=False, pid=None,
                           port_occupied=False)
        return dict(self.stop_result)

    def set_allow_lan(self, enabled):
        self.calls.append(('set_allow_lan', bool(enabled)))
        override = self.set_allow_lan_result
        if callable(override):
            override = override(enabled)
        if isinstance(override, dict):
            return dict(override)
        self.allow_lan = bool(enabled)
        gateway = self.snapshot.setdefault('gateway', {})
        if gateway.get('health_ok'):
            gateway['lan_enabled'] = bool(enabled)
        return {'ok': True, 'action': 'updated',
                'message': 'LAN setting updated'}

    def create_pairing_link(self):
        self.calls.append('create_pairing_link')
        self.pair_create_calls += 1
        if self.pair_create_gate is not None:
            self.pair_create_gate.wait(3.0)
        if isinstance(self.pairing_create_result, dict):
            return dict(self.pairing_create_result)
        return {'ok': True, 'action': 'created',
                'url': self.pairing_url,
                'expires_in': self.pair_expires_in,
                'host': '192.168.1.50', 'port': 8080,
                'flow_id': self.pairing_flow_id}

    def pairing_status(self, flow_id):
        self.calls.append(('pairing_status', flow_id))
        if callable(self.pairing_status_fn):
            return self.pairing_status_fn(flow_id)
        if isinstance(self.pairing_status_result, dict):
            return dict(self.pairing_status_result)
        return {'ok': True, 'state': 'pending', 'expires_in': 500}

    def page_url(self):
        return 'http://127.0.0.1:8080/control'

    def local_console_url(self):
        self.calls.append('local_console_url')
        if isinstance(self.local_login_result, dict):
            return dict(self.local_login_result)
        return {'url': self.page_url(), 'auto_login': False, 'error': 'test'}

    def observing_page_url(self):
        return 'http://127.0.0.1:8080/observing'

    def open_native_console(self):
        self.calls.append('open_native_console')
        if isinstance(self.native_console_result, dict):
            return dict(self.native_console_result)
        return {'ok': True, 'action': 'native_started', 'pid': 9876,
                'message': 'Native console opened'}

    def open_usb_pairing(self):
        self.calls.append('open_usb_pairing')
        if isinstance(self.usb_pairing_result, dict):
            return dict(self.usb_pairing_result)
        return {'ok': True, 'action': 'usb_pairing_opened',
                'snapshot': self.usb_manager.status(),
                'message': 'USB pairing opened'}

    def start_usb_auto(self):
        self.usb_auto_started = True
        return self.usb_manager.status()

    def usb_status(self):
        if isinstance(self.usb_enabled_result, dict):
            return dict(self.usb_enabled_result)
        return self.usb_manager.status()

    def set_usb_enabled(self, enabled):
        self.calls.append(('set_usb_enabled', bool(enabled)))
        snapshot = self.usb_manager.set_enabled(enabled)
        return {'ok': True, 'action': 'updated', 'snapshot': snapshot}

    def shutdown_usb(self):
        self.usb_shutdown = True
        self.usb_manager.shutdown()

    def shutdown_notice(self, snapshot=None):
        return 'notice'


def make_ready_snapshot(lan=False, owned=True, pid=4321):
    snapshot = make_snapshot(sharpcap=True, bridge=True, gateway=True, owned=owned)
    snapshot['gateway']['lan_enabled'] = bool(lan)
    snapshot['gateway']['pid'] = pid
    return snapshot


class LauncherUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls._tk_root = shared_tk_root()
        except Exception as error:
            raise unittest.SkipTest('Tk unavailable: %s' % error)

    @classmethod
    def tearDownClass(cls):
        try:
            for child in list(cls._tk_root.winfo_children()):
                child.destroy()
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
        self.save_mock = self.save_patch.start()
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

    def new_app(self, snapshot=None, capabilities=None, token=TOKEN,
                auto_pump=True, language=None):
        backend = FakeLauncherBackend(self.temp.name, snapshot, capabilities, token)
        if language is not None:
            backend.language = language
        app = launcher.LauncherApp(self.root, backend)
        app.smoke = True
        self.apps.append(app)
        if auto_pump:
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
        self.fail('launcher did not become idle (page=%s busy_kind=%s)' % (
            app.page, app.busy_kind))

    def wait_for(self, predicate, timeout=3.0):
        import time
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

    def make_ready_lan_app(self, lan=True):
        app, backend = self.new_app(make_ready_snapshot(lan=lan))
        return app, backend

    def test_window_setup_is_compact_normal_and_resizable(self):
        from scripts import launcher_theme
        from scripts.launcher_ui import LauncherUI
        self.assertLessEqual(launcher_theme.WINDOW_WIDTH, 380)
        self.assertGreaterEqual(launcher_theme.WINDOW_HEIGHT, 600)
        self.assertLessEqual(launcher_theme.WINDOW_HEIGHT, 760)
        self.assertGreaterEqual(
            launcher_theme.WINDOW_HEIGHT - launcher_theme.WINDOW_WIDTH, 260)
        self.assertLessEqual(launcher_theme.WINDOW_MIN_WIDTH,
                             launcher_theme.WINDOW_WIDTH)
        self.assertLessEqual(launcher_theme.WINDOW_MIN_HEIGHT,
                             launcher_theme.WINDOW_HEIGHT)

        class FakeTheme(object):
            def __init__(self, scale):
                self.scale = scale
            def color(self, name):
                return '#000000'
            def px(self, logical):
                return int(round(logical * self.scale))

        class FakeRoot(object):
            def __init__(self, state='zoomed', screen=(2560, 1600)):
                self.current_state = state
                self.screen = screen
                self.geometry_value = None
                self.minsize_value = None
                self.resizable_value = None
                self.state_sets = []
            def configure(self, **kwargs):
                pass
            def winfo_screenwidth(self):
                return self.screen[0]
            def winfo_screenheight(self):
                return self.screen[1]
            def state(self, value=None):
                if value is None:
                    return self.current_state
                self.state_sets.append(value)
                self.current_state = value
                return value
            def geometry(self, value=None):
                self.geometry_value = value
            def minsize(self, width, height):
                self.minsize_value = (width, height)
            def resizable(self, width, height):
                self.resizable_value = (width, height)

        for scale in (1.0, 1.5):
            root = FakeRoot(state='zoomed')
            ui = object.__new__(LauncherUI)
            ui.root = root
            ui.theme = FakeTheme(scale)
            ui._setup_window()
            expected_w = int(round(launcher_theme.WINDOW_WIDTH * scale))
            expected_h = int(round(launcher_theme.WINDOW_HEIGHT * scale))
            self.assertEqual(root.geometry_value,
                             '%dx%d' % (expected_w, expected_h))
            self.assertEqual(root.state_sets, ['normal'])
            self.assertEqual(root.minsize_value, (
                int(round(launcher_theme.WINDOW_MIN_WIDTH * scale)),
                int(round(launcher_theme.WINDOW_MIN_HEIGHT * scale))))
            self.assertEqual(root.resizable_value, (True, True))

        # A background/withdrawn window keeps its visibility state.
        root = FakeRoot(state='withdrawn')
        ui = object.__new__(LauncherUI)
        ui.root = root
        ui.theme = FakeTheme(1.0)
        ui._setup_window()
        self.assertEqual(root.state_sets, [])

    def test_deferred_guard_reclaims_compact_window_after_maximized_mapping(self):
        from scripts import launcher_theme
        from scripts.launcher_ui import LauncherUI

        class FakeTheme(object):
            scale = 1.0
            def color(self, name):
                return '#000000'
            def px(self, logical):
                return int(logical)

        class MapRoot(object):
            def __init__(self):
                self.current_state = 'normal'
                self.width = 1
                self.height = 1
                self.geometry_value = None
                self.state_sets = []
                self.idle = []
                self.timers = []
                self.cancelled = []
            def configure(self, **kwargs):
                pass
            def winfo_screenwidth(self):
                return 1920
            def winfo_screenheight(self):
                return 1280
            def state(self, value=None):
                if value is None:
                    return self.current_state
                self.state_sets.append(value)
                self.current_state = value
                return value
            def geometry(self, value=None):
                self.geometry_value = value
                if value:
                    w, h = value.split('+', 1)[0].split('x')
                    self.width, self.height = int(w), int(h)
            def minsize(self, width, height):
                pass
            def resizable(self, width, height):
                pass
            def winfo_width(self):
                return self.width
            def winfo_height(self):
                return self.height
            def after_idle(self, fn):
                self.idle.append(fn)
                return 'idle-1'
            def after(self, delay, fn):
                self.timers.append((delay, fn))
                return 'after-%d' % len(self.timers)
            def after_cancel(self, handle):
                self.cancelled.append(handle)
            def unbind_all(self, sequence):
                pass

        root = MapRoot()
        ui = object.__new__(LauncherUI)
        ui.root = root
        ui.theme = FakeTheme()
        ui.app = mock.Mock(closed=False)
        ui.cleanup = []
        ui.language_menu = None
        ui._setup_window()
        self.assertEqual(root.geometry_value, '%dx%d' % (
            launcher_theme.WINDOW_WIDTH, launcher_theme.WINDOW_HEIGHT))
        self.assertEqual(len(root.idle), 1)
        self.assertEqual([delay for delay, _ in root.timers], [80, 400, 1000])

        # Simulate Windows applying a maximized show state after the window
        # has been mapped by the event loop.
        root.current_state = 'zoomed'
        root.width, root.height = 1920, 1280
        root.idle[0]()
        self.assertEqual(root.current_state, 'normal')
        self.assertEqual(root.geometry_value, '%dx%d' % (
            launcher_theme.WINDOW_WIDTH, launcher_theme.WINDOW_HEIGHT))

        # Also reclaim oversized normal-state geometry once a timer fires.
        root.width, root.height = 1600, 1200
        root.geometry_value = '1600x1200'
        root.timers[0][1]()
        self.assertEqual(root.geometry_value, '%dx%d' % (
            launcher_theme.WINDOW_WIDTH, launcher_theme.WINDOW_HEIGHT))

        # Destroy cancels all deferred callbacks so stale roots are untouched.
        ui.destroy()
        self.assertEqual(set(root.cancelled),
                         {'idle-1', 'after-1', 'after-2', 'after-3'})

    @staticmethod
    def _settings_height_detail(ui, body):
        """Diagnostic lists for a Settings page taller than its budget."""
        import tkinter as tk
        from scripts.launcher_widgets import TouchButton
        try:
            screen = (ui.root.winfo_screenwidth(), ui.root.winfo_screenheight())
            root_wh = (ui.root.winfo_width(), ui.root.winfo_height())
        except Exception:
            screen, root_wh = (), ()
        out = {'root': root_wh + (ui.theme.scale,) + screen}
        for child in body.winfo_children():
            info = [child.winfo_class(), child.winfo_reqheight(),
                    child.winfo_reqwidth()]
            if isinstance(child, TouchButton):
                info += [child.kind, child.text]
            elif isinstance(child, tk.Frame):
                info.append([(c.winfo_class(), c.winfo_reqheight(),
                              c.winfo_reqwidth(), str(c.cget('text'))[:30]
                              if c.winfo_class() == 'Label' else '')
                             for c in child.winfo_children()])
            else:
                try:
                    info.append(str(child.cget('text'))[:30])
                except Exception:
                    pass
            try:
                info.append(child.winfo_manager())
                info.append(str(child.pack_info().get('pady')))
                info.append(str(child.pack_info().get('fill')))
            except Exception:
                pass
            out.setdefault('children', []).append(info)
        return out

    def test_tall_narrow_launcher_header_and_settings_fit(self):
        from scripts import launcher_theme
        app, _ = self.make_ready_lan_app(lan=False)
        ui = app.ui
        self.assertEqual(ui.header_title_label.cget('text'),
                         'TouchUI for SharpCap')
        ui._sync_header_title(ui.theme.px(340))
        self.assertEqual(ui.header_title_label.cget('text'), 'TouchUI')
        ui._sync_header_title(ui.theme.px(360))
        self.assertEqual(ui.header_title_label.cget('text'),
                         'TouchUI for SharpCap')

        class ConfigureEvent(object):
            width = 348

        expected_h = app.ui.theme.px(
            launcher_theme.WINDOW_HEIGHT - launcher_theme.HEADER_HEIGHT - 1)
        for code in ('zh-CN', 'zh-TW', 'en'):
            app.set_language(code, persist=False, refresh=True)
            app.open_settings()
            self.root.update_idletasks()
            ui = app.ui
            self.assertIsNotNone(ui.scroll)
            ui.scroll._on_canvas(ConfigureEvent())
            self.root.update_idletasks()
            got_h = ui.scroll.inner.winfo_reqheight()
            body = ui.scroll.inner.winfo_children()[0]
            extra = None
            if got_h > expected_h:
                extra = self._settings_height_detail(ui, body)
            self.assertLessEqual(got_h, expected_h,
                                 (code, got_h, expected_h, extra))
            # Row title/subtitle are positioned from measured text boxes and
            # must never overlap, even when a subtitle wraps at high DPI.
            from scripts.launcher_widgets import TouchButton
            body = ui.scroll.inner.winfo_children()[0]
            rows = [child for child in body.winfo_children()
                    if isinstance(child, TouchButton) and child.kind == 'row']
            self.assertEqual(len(rows), 7, code)
            for row in rows:
                texts = [item for item in row.find_all()
                         if row.type(item) == 'text']
                self.assertEqual(len(texts), 2, (code, row.text))
                title_box = row.bbox(texts[0])
                sub_box = row.bbox(texts[1])
                self.assertLessEqual(title_box[3], sub_box[1] + 1,
                                     (code, row.text, title_box, sub_box))
                self.assertGreaterEqual(title_box[1], 0, (code, row.text))
                self.assertLessEqual(sub_box[3], row.winfo_height() + 1,
                                     (code, row.text, sub_box))

    def test_settings_rows_stay_inside_their_row_and_about_note_is_single_line(self):
        # 15R4B-7: a font stack that reserves more height than the measured
        # ink must not push a row subtitle outside its row box, and every
        # Settings label stays single-line so the page height cannot grow
        # through wrapped About text.
        from scripts import launcher_theme
        from scripts.launcher_widgets import TouchButton
        from scripts.launcher_ui import PAGE_PAD_X
        app, _ = self.make_ready_lan_app(lan=False)
        expected_h = app.ui.theme.px(
            launcher_theme.WINDOW_HEIGHT - launcher_theme.HEADER_HEIGHT - 1)

        class ConfigureEvent(object):
            width = 348

        for code in ('zh-CN', 'zh-TW', 'en'):
            app.set_language(code, persist=False, refresh=True)
            app.open_settings()
            self.root.update_idletasks()
            ui = app.ui
            ui.scroll._on_canvas(ConfigureEvent())
            self.root.update_idletasks()
            body = ui.scroll.inner.winfo_children()[0]
            rows = [child for child in body.winfo_children()
                    if isinstance(child, TouchButton) and child.kind == 'row']
            self.assertTrue(rows)
            for row in rows:
                texts = [item for item in row.find_all()
                         if row.type(item) == 'text']
                self.assertGreaterEqual(len(texts), 2)
                sub_box = row.bbox(texts[1])
                self.assertIsNotNone(sub_box, (code, row.text))
                self.assertLessEqual(sub_box[3], row.winfo_height() + 1,
                                     (code, row.text, sub_box))
                self.assertGreaterEqual(sub_box[1], 0, (code, row.text, sub_box))
            labels = []
            stack = [body]
            while stack:
                node = stack.pop()
                for child in node.winfo_children():
                    if child.winfo_class() == 'Label':
                        labels.append(child)
                    stack.append(child)
            self.assertTrue(labels)
            # The page is inside a canvas window of 348 px: no label may ask
            # for more than that (a wrapped label asks for its full text).
            limit = 348 - 2 * ui.theme.px(PAGE_PAD_X)
            for label in labels:
                self.assertLessEqual(label.winfo_reqwidth(), limit,
                                     (code, label.cget('text')))
            # The About note is fitted to the About card itself (not only to
            # the page): its requested width never exceeds the card's inner
            # width, and when it is shortened it ends in an ellipsis.
            import tkinter as tk
            cards = [c for c in body.winfo_children() if isinstance(c, tk.Frame)]
            self.assertTrue(cards, code)
            card = cards[0]
            inner = card.winfo_width() - 2 * ui.theme.px(14) - 2
            self.assertGreater(inner, 40, code)
            card_labels = []
            stack = [card]
            while stack:
                node = stack.pop()
                for child in node.winfo_children():
                    if child.winfo_class() == 'Label':
                        card_labels.append(child)
                    stack.append(child)
            # 15R4B-7: the note may be the full text (ends with the
            # sentence full stop) or the ellipsized form; the ellipsized form
            # can be cut before the word SharpCap on a host whose Tk measures
            # the text wider (CI X11 Tk), so it is identified by the ellipsis.
            notes = [l for l in card_labels
                     if str(l.cget('text')).endswith(u'…')
                     or ('SharpCap' in str(l.cget('text'))
                         and len(str(l.cget('text'))) > len('TouchUI for SharpCap'))]
            self.assertTrue(notes, code)
            for note in notes:
                self.assertLessEqual(note.winfo_reqwidth(), inner + 1,
                                     (code, note.cget('text'), inner))
                self.assertIn(str(note.cget('text'))[-1], u'。.…',
                              (code, note.cget('text')))
            got_h2 = ui.scroll.inner.winfo_reqheight()
            extra2 = None
            if got_h2 > expected_h:
                extra2 = self._settings_height_detail(ui, body)
            self.assertLessEqual(got_h2, expected_h,
                                 (code, got_h2, expected_h, extra2))

    def test_settings_rows_fit_window_budget_when_font_lines_are_tall(self):
        # 15R4B-7: a font stack whose lines are taller than macOS/Linux Tk
        # (Windows Microsoft YaHei UI) must still fit the 360x720 window:
        # the Settings rows are reduced with one common height until the
        # page fits, never below the 40 px floor.
        from scripts import launcher_theme
        app, _ = self.make_ready_lan_app(lan=False)
        ui = app.ui
        parent = ui.page_frame

        class ConfigureEvent(object):
            width = 348

        from scripts import launcher_theme as _lt
        budget = ui.theme.px(_lt.WINDOW_HEIGHT - _lt.HEADER_HEIGHT - 1)
        # nominal stack: rows keep their touch heights (58/50 logical) when
        # the host's own fonts leave the page within the budget (macOS/Linux
        # Tk).  A host whose fonts already overflow the budget (Windows
        # Microsoft YaHei UI: 55 px rows after the fit) reduces them the
        # same way.
        app.set_language('zh-CN', persist=False, refresh=True)
        app.open_settings()
        self.root.update_idletasks()
        ui.scroll._on_canvas(ConfigureEvent())
        self.root.update_idletasks()
        nominal = [ui.theme.px(58), ui.theme.px(58), ui.theme.px(50), ui.theme.px(58),
                   ui.theme.px(58), ui.theme.px(58), ui.theme.px(58)]
        heights = [r._fixed_height for r, _n in ui._settings_rows]
        self.assertLessEqual(ui.scroll.inner.winfo_reqheight(), budget)
        self.assertGreaterEqual(min(heights), ui.theme.px(40))
        # every row stays at or below its touch height
        for got, want in zip(heights, nominal):
            self.assertLessEqual(got, want)
        for row, _n in ui._settings_rows:
            self.assertLessEqual(row.winfo_reqheight(), row._fixed_height + 1,
                                 (row.text, row.winfo_reqheight(), row._fixed_height))
        if heights[:2] + heights[3:] != nominal[:2] + nominal[3:]:
            # reduced: the 58 px rows all share one common height
            self.assertEqual(len(set(heights[:2] + heights[3:])), 1, heights)

        # a stack whose text lines are taller (Windows-like): build the
        # Settings page in a throw-away frame of the test window.
        import tkinter as tk
        import tkinter.font as tkfont
        real_fonts = ui.theme.fonts
        tall = {}
        for key in ('heading', 'body', 'body_bold', 'small', 'small_bold', 'tiny'):
            f = real_fonts[key]
            # Windows Microsoft YaHei UI-like: each line about 4-5 px taller
            tall[key] = tkfont.Font(root=self.root, family=f.actual('family'),
                                    size=-max(1, abs(int(f.actual('size'))) + 5))
        self.assertGreater(tall['small'].metrics('linespace'),
                           real_fonts['small'].metrics('linespace'))
        page = tk.Frame(self.root, bg=ui.color('window'))
        page.pack(fill='both', expand=True)
        saved_page_frame = ui.page_frame
        try:
            ui.page_frame = page
            ui.theme.fonts.update(tall)
            ui._render_settings()
            self.root.update_idletasks()
            ui.scroll._on_canvas(ConfigureEvent())
            self.root.update_idletasks()
            budget = ui.theme.px(launcher_theme.WINDOW_HEIGHT - launcher_theme.HEADER_HEIGHT - 1)
            self.assertLessEqual(ui.scroll.inner.winfo_reqheight(), budget)
            rows = [r for r, _n in ui._settings_rows]
            heights = [r._fixed_height for r in rows]
            self.assertGreaterEqual(min(heights), ui.theme.px(40))
            # reduced before the tall fonts were applied, the rows are at or
            # below their touch heights; with the tall fonts the page fits
            # the window budget (checked above) without any reduction below
            # the 40 px floor
            self.assertLessEqual(min(heights), min(nominal))
            self.assertLessEqual(len(set(heights[:2] + heights[3:])), 2, heights)
            # every row keeps its measured box: the subtitle is drawn inside
            # the row (a row never reports less than its reduced height)
            for row in rows:
                self.assertLessEqual(row.winfo_reqheight(), row._fixed_height + 1,
                                     (row.text, row.winfo_reqheight(), row._fixed_height))
        finally:
            ui.page_frame = saved_page_frame
            ui.theme.fonts.clear()
            ui.theme.fonts.update(real_fonts)
            try:
                page.destroy()
            except Exception:
                pass

    def test_settings_note_stays_one_line_when_host_measures_text_wider(self):
        # 15R4B-7: a host whose Tk font draws the About note wider than the
        # card (Windows Microsoft YaHei UI measures the CJK note ~20% wider
        # than the macOS font; CI X11 Tk substitutes a wider face) must cut
        # the note with an ellipsis at the card inner width instead of
        # wrapping the Label and growing the card (and the page) past the
        # window budget.  A wider face is emulated by scaling the note
        # Label's requested width; the real Tk width is the fit criterion.
        import tkinter as tk
        from scripts import launcher_theme
        app, _ = self.make_ready_lan_app(lan=False)
        ui = app.ui
        real = tk.Label.winfo_reqwidth
        tk.Label.winfo_reqwidth = lambda self: int(real(self) * 1.45)
        try:
            class ConfigureEvent(object):
                width = 348
            for code in ('zh-CN', 'zh-TW', 'en'):
                app.set_language(code, persist=False, refresh=True)
                app.open_settings()
                self.root.update_idletasks()
                ui.scroll._on_canvas(ConfigureEvent())
                self.root.update_idletasks()
                note, note_text, about = ui._settings_note
                avail = about.winfo_width() - 2 * ui.theme.px(14) - 2
                self.assertLessEqual(note.winfo_reqwidth(), avail + 1,
                                     (code, note.cget('text'), avail))
                self.assertTrue(str(note.cget('text')).endswith('…'), code)
                self.assertLessEqual(
                    ui.scroll.inner.winfo_reqheight(),
                    ui.theme.px(launcher_theme.WINDOW_HEIGHT - launcher_theme.HEADER_HEIGHT - 1),
                    code)
        finally:
            tk.Label.winfo_reqwidth = real

    def test_dense_guidance_pages_scroll_in_compact_window(self):
        app, _ = self.new_app(make_snapshot(sharpcap=True, bridge=False))
        self.assertEqual(app.page, 'missing_bridge')
        self.assertIsNotNone(app.ui.scroll)
        app2, _ = self.make_ready_lan_app(lan=False)
        app2.on_card_phone()
        self.wait_idle(app2)
        self.assertEqual(app2.page, 'phone_permission')
        self.assertIsNotNone(app2.ui.scroll)

    # 1-4: idle / checking / missing script / SharpCap states
    def test_idle_page_is_minimal_and_has_one_touch_primary(self):
        app, backend = self.new_app(make_snapshot())
        self.assertEqual(app.page, 'idle')
        self.assertEqual(app.runtime_state, 'idle')
        self.assertEqual(app.primary_button.cget('text'), '一键启动')
        self.assertEqual(str(app.primary_button.cget('state')), 'normal')
        self.assertGreaterEqual(app.primary_button.winfo_reqheight(),
                                int(60 * app.ui.theme.scale) - 1)
        self.assertLessEqual(app.primary_button.winfo_reqheight(),
                             int(72 * app.ui.theme.scale) + 2)
        joined = '\n'.join(self.texts())
        for forbidden in ('Bridge', 'Gateway', 'PID', '端口', '127.0.0.1',
                          '连接码', 'token', '版本', '日志'):
            self.assertNotIn(forbidden, joined)
        self.assertIsNotNone(app.ui.settings_button)
        self.assertIsNone(app.ui.back_button)

    def test_checking_page_has_no_start_button_and_keeps_ui_responsive(self):
        import threading
        import time
        gate = threading.Event()
        class SlowBackend(FakeLauncherBackend):
            def probe(inner):
                gate.wait(2.0)
                return FakeLauncherBackend.probe(inner)
        backend = SlowBackend(self.temp.name, make_snapshot())
        app = launcher.LauncherApp(self.root, backend)
        app.smoke = True
        self.apps.append(app)
        self.assertTrue(self.wait_for(lambda: app.busy and app.page == 'checking'))
        self.assertIsNone(app.primary_button)
        self.assertIsNotNone(app.ui.start_spinner)
        ticked = []
        self.root.after(40, lambda: ticked.append(True))
        end = time.time() + 1.0
        while time.time() < end and not ticked:
            self.root.update()
            time.sleep(0.01)
        self.assertTrue(ticked)
        gate.set()
        self.wait_idle(app)
        self.assertEqual(app.page, 'idle')

    def test_missing_bridge_guidance_rechecks_real_state_without_killing(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=False))
        self.assertEqual(app.page, 'missing_bridge')
        self.assertEqual(app.primary_button.cget('text'), '已完成，重新连接')
        joined = '\n'.join(self.texts())
        self.assertIn('Scripting', joined)
        self.assertIn('sharpcap_start.py', joined)
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertEqual(app.page, 'missing_bridge')
        self.assertNotIn('stop_owned_gateway', backend.calls)
        backend.snapshot = make_ready_snapshot(lan=False)
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertEqual(app.page, 'ready')
        with mock.patch.object(launcher.os, 'startfile', create=True) as started, \
                mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.open_script_folder()
        self.assertIn('打开脚本所在文件夹', '\n'.join(
            app._log_text(e) for e in app._log_entries))

    def test_gateway_stopped_starts_service_then_reaches_ready(self):
        app, backend = self.new_app(make_snapshot(sharpcap=True, bridge=True))
        self.assertEqual(app.page, 'gateway_stopped')
        self.assertEqual(app.primary_button.cget('text'), '启动控制服务')
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertIn('start_gateway', backend.calls)
        self.assertEqual(app.page, 'ready')
        self.assertIn('SharpCap 已连接', '\n'.join(self.texts()))

    def test_ready_dual_entry_cards_are_full_touch_cards(self):
        app, backend = self.make_ready_lan_app(lan=False)
        self.assertEqual(app.page, 'ready')
        self.assertGreaterEqual(app.ui.local_card.winfo_reqheight(),
                                int(140 * app.ui.theme.scale))
        self.assertGreaterEqual(app.ui.phone_card.winfo_reqheight(),
                                int(140 * app.ui.theme.scale))
        self.assertIn('当前仅允许本机访问', '\n'.join(self.texts()))
        app.ui.local_card.invoke()
        self.assertEqual(app.page, 'local')
        self.assertIn('本机登录', '\n'.join(self.texts()))
        app.go_back()
        self.assertEqual(app.page, 'ready')
        app.ui.phone_card.invoke()
        self.assertEqual(app.page, 'phone_permission')

    # 5-12: start flow
    def test_duplicate_start_clicks_blocked_and_interactive_start_keeps_dual_entry(self):
        import threading
        gate = threading.Event()
        app, backend = self.new_app(make_snapshot())
        backend.start_all_gate = gate
        with mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.start_all()
            app.start_all()
            self.root.update()
            self.assertEqual(backend.calls.count('start_all'), 1)
            self.assertTrue(app.busy)
            gate.set()
            self.wait_idle(app)
        self.assertEqual(app.page, 'ready')
        opened.assert_not_called()

    def test_start_all_progress_stages_are_driven_by_backend(self):
        app, backend = self.new_app(make_snapshot())
        seen = []
        original = app._on_start_progress
        def record(stage):
            original(stage)
            seen.append((stage, app.ui.start_stage_label.cget('text')
                         if app.ui.start_stage_label else None))
        app._on_start_progress = record
        app.start_all()
        self.wait_idle(app)
        self.assertEqual([s[0] for s in seen],
                         ['sharpcap', 'bridge', 'gateway', 'console'])
        self.assertIn('正在启动控制服务', dict(seen)['gateway'])
        self.assertEqual(app.page, 'ready')

    def test_start_failure_timeout_and_retry_recovery(self):
        app, backend = self.new_app(make_snapshot())
        backend.start_all_result = {
            'ok': False, 'action': 'sharpcap_timeout',
            'message': 'timeout detail for log'}
        app.start_all()
        self.wait_idle(app)
        self.assertEqual(app.page, 'error')
        self.assertEqual(app.primary_button.cget('text'), '重新尝试')
        joined = '\n'.join(self.texts())
        self.assertIn('未能连接 SharpCap', joined)
        self.assertIn('timeout detail for log', '\n'.join(
            app._log_text(e) for e in app._log_entries))
        backend.start_all_result = {'ok': True, 'action': 'ready', 'message': 'ok'}
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertEqual(app.page, 'ready')
        self.assertEqual(backend.calls.count('start_all'), 2)

    def test_start_failure_spawn_and_not_found_guidance(self):
        app, backend = self.new_app(make_snapshot())
        backend.start_all_result = {'ok': False, 'action': 'sharpcap_spawn_failed',
                                    'message': 'spawn detail'}
        app.start_all()
        self.wait_idle(app)
        self.assertEqual(app.page, 'error')
        self.assertIn('SharpCap 启动失败', '\n'.join(self.texts()))
        app.go_back()
        self.assertEqual(app.page, 'idle')
        backend.start_all_result = {'ok': False,
                                    'action': 'sharpcap_sharpcap_not_found',
                                    'message': 'missing exe'}
        app.start_all()
        self.wait_idle(app)
        self.assertIn('未找到 SharpCap', '\n'.join(self.texts()))

    def test_start_all_and_local_selection_never_open_browser_early(self):
        app, backend = self.new_app(make_snapshot())
        with mock.patch.object(launcher.webbrowser, 'open', return_value=True) as opened:
            app.start_all()
            self.wait_idle(app)
            self.assertEqual(app.page, 'ready')
            self.assertEqual(opened.call_count, 0)
            app.on_card_local()
            self.assertEqual(app.page, 'local')
            self.assertEqual(opened.call_count, 0)
            app.primary_button.invoke()
            self.assertEqual(app.page, 'desktop')
        opened.assert_called_once_with('http://127.0.0.1:8080/control')

    # 13-20: local login and code
    def test_local_code_masking_show_hide_copy_and_no_secret_log(self):
        from bridge.config import short_code
        code = short_code(TOKEN)
        app, _ = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        self.assertEqual(app.ui.pin_label.cget('text'), '••• •••')
        app.toggle_pin()
        self.assertEqual(app.ui.pin_label.cget('text'),
                         '%s %s' % (code[:3], code[3:]))
        app.toggle_pin()
        self.assertEqual(app.ui.pin_label.cget('text'), '••• •••')
        app.copy_short_code()
        self.assertEqual(app.ui.pin_feedback.cget('text'), '已复制')
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn(code, log_text)
        with mock.patch.object(app.root, 'clipboard_clear',
                               side_effect=RuntimeError('no clipboard')):
            app.copy_short_code()
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('复制页面短码失败', log_text)

    def test_open_local_console_success_does_not_claim_login_and_failure_recovers(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        with mock.patch.object(launcher.webbrowser, 'open', return_value=False):
            app.primary_button.invoke()
        self.assertEqual(app.page, 'error')
        self.assertIn('无法打开浏览器', '\n'.join(self.texts()))
        with mock.patch.object(launcher.webbrowser, 'open', return_value=True) as opened:
            app.primary_button.invoke()
        opened.assert_called_once_with('http://127.0.0.1:8080/control')
        self.assertEqual(app.page, 'desktop')
        joined = '\n'.join(self.texts())
        self.assertIn('已请求打开本机控制台', joined)
        self.assertNotIn('成功登录', joined)
        self.assertIn('请在浏览器中输入连接码', joined)
        app.go_back()
        self.assertEqual(app.page, 'ready')

    def test_open_native_console_from_local_page_does_not_open_browser(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        self.assertIsNotNone(app.ui.native_console_button)
        with mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.ui.native_console_button.invoke()
        opened.assert_not_called()
        self.assertIn('open_native_console', backend.calls)
        joined = '\n'.join(self.texts())
        self.assertIn('原生控制台已打开；关闭本启动器不会自动关闭它。', joined)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('原生控制台已启动（PID 9876）', log_text)
        self.assertNotIn(TOKEN, log_text)

    def test_open_usb_pairing_from_local_page(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        self.assertIsNotNone(app.ui.usb_pairing_button)
        self.assertTrue(backend.usb_auto_started)
        with mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.ui.usb_pairing_button.invoke()
        opened.assert_not_called()
        self.assertIn('open_usb_pairing', backend.calls)
        joined = '\n'.join(self.texts())
        self.assertIn('USB 触控屏配对窗口已打开。', joined)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('USB 触控屏配对窗口已打开。', log_text)
        self.assertNotIn(TOKEN, log_text)
        self.assertIsNotNone(app._usb_dialog)
        app._usb_dialog.close()
        self.assertIsNone(app._usb_dialog)
        self.root.update()

    def test_open_usb_pairing_failure_shows_retry_and_recovers(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        backend.usb_pairing_result = {
            'ok': False, 'action': 'usb_pairing_unavailable',
            'message': '启动 USB 触控屏配对失败：OSError'}
        app.ui.usb_pairing_button.invoke()
        self.assertEqual(app.page, 'error')
        self.assertIn('无法打开 USB 触控屏配对', '\n'.join(self.texts()))
        self.assertEqual((app.error_state or {}).get('retry_action'),
                         'open_usb_pairing')
        backend.usb_pairing_result = None
        app.retry_from_error()
        self.assertNotEqual(app.page, 'error')
        self.assertIn('USB 触控屏配对窗口已打开。', '\n'.join(self.texts()))
        self.assertIsNotNone(app._usb_dialog)
        app._usb_dialog.close()
        self.root.update()

    def test_pairing_window_close_keeps_relay_reopen_reuses_window_and_revoke(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        manager = backend.usb_manager
        manager.pending_list = [{
            'device_id': 'p4-device-00000001', 'code': '654321',
            'expires': 9999999999.0}]
        manager.status_result.update(enabled=True, state='unpaired',
                                     port='COM4', protocol_seen=True)
        app.ui.usb_pairing_button.invoke()
        dialog = app._usb_dialog
        self.assertIsNotNone(dialog)
        self.root.update()
        self.assertEqual(dialog.code.cget('text'), '654321')
        dialog.label_entry.delete(0, 'end')
        dialog.label_entry.insert(0, 'Scope screen')
        dialog._confirm()
        self.root.update()
        self.assertIn('p4-device-00000001', manager.paired_map)
        self.assertEqual(manager.calls[-1][0], 'confirm')
        # Closing only the pairing window must not stop the relay.
        dialog.close()
        self.root.update()
        self.assertIsNone(app._usb_dialog)
        self.assertEqual(manager.shutdown_calls, 0)
        self.assertTrue(manager.status_result['enabled'])
        # Reopen reuses the same launcher-owned manager and window.
        app.ui.usb_pairing_button.invoke()
        first = app._usb_dialog
        self.assertIsNotNone(first)
        opens = backend.calls.count('open_usb_pairing')
        app.ui.usb_pairing_button.invoke()
        self.assertIs(app._usb_dialog, first)
        self.assertEqual(backend.calls.count('open_usb_pairing'), opens)
        # Revoke removes the device and keeps the window usable.
        first._revoke('p4-device-00000001')
        self.root.update()
        self.assertNotIn('p4-device-00000001', manager.paired_map)
        self.assertEqual(manager.calls[-1][0], 'revoke')
        first.close()
        self.root.update()
        # Compact launcher status reflects the manager after the window closes.
        manager.status_result.update(enabled=True, state='connected',
                                     port='COM4')
        app._usb_poll_counter = 4
        app._poll_usb_status()
        self.root.update()
        joined = '\n'.join(self.texts())
        self.assertIn('USB 触控屏已连接', joined)
        self.assertNotIn(TOKEN, joined)

    def test_pairing_dialog_offers_enable_when_relay_disabled(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        manager = backend.usb_manager
        manager.status_result.update(enabled=False, state='disabled')
        app.ui.usb_pairing_button.invoke()
        dialog = app._usb_dialog
        self.assertIsNotNone(dialog)
        self.root.update()
        self.assertEqual(dialog.status.cget('text'), 'USB 中继已关闭')
        self.assertTrue(dialog.enable_btn.winfo_manager())
        dialog._enable()
        self.root.update()
        self.assertIn(('set_enabled', True), manager.calls)
        self.assertEqual(manager.status_result['state'], 'waiting_device')
        self.assertFalse(dialog.enable_btn.winfo_manager())
        dialog.close()
        self.root.update()

    def test_launcher_toggles_usb_relay_and_updates_compact_status(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        button = app.ui.usb_toggle_button
        self.assertIsNotNone(button)
        self.assertEqual(button.cget('text'), '关闭 USB 中继')
        button.invoke()
        self.wait_for(lambda: not app._usb_busy and
                     ('set_usb_enabled', False) in backend.calls)
        self.root.update()
        self.assertEqual(app.ui.usb_toggle_button.cget('text'), '启用 USB 中继')
        self.assertIn('USB 中继已关闭', '\n'.join(self.texts()))
        app.ui.usb_toggle_button.invoke()
        self.wait_for(lambda: not app._usb_busy and
                     ('set_usb_enabled', True) in backend.calls)
        self.root.update()
        self.assertEqual(app.ui.usb_toggle_button.cget('text'), '关闭 USB 中继')
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('USB 中继已启用。', log_text)
        self.assertNotIn(TOKEN, log_text)

    def test_minimizing_launcher_keeps_usb_relay_and_pairing_window(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        app.open_usb_pairing()
        dialog = app._usb_dialog
        self.assertIsNotNone(dialog)
        self.root.withdraw()
        self.root.update()
        app._usb_poll_counter = 4
        app._poll_usb_status()
        self.root.update()
        self.assertEqual(backend.usb_manager.shutdown_calls, 0)
        self.assertIs(app._usb_dialog, dialog)
        self.assertFalse(backend.usb_shutdown)
        dialog.close()
        self.root.update()

    def test_close_launcher_releases_owned_usb_relay_only_after_confirmation(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.smoke = False
        app.open_usb_pairing()
        dialog = app._usb_dialog
        self.assertIsNotNone(dialog)
        with mock.patch('tkinter.messagebox.askyesno', return_value=False), \
                mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_not_called()
        self.assertFalse(backend.usb_shutdown)
        self.assertEqual(backend.usb_manager.shutdown_calls, 0)
        self.assertIs(app._usb_dialog, dialog)
        with mock.patch('tkinter.messagebox.askyesno', return_value=True), \
                mock.patch('tkinter.messagebox.showinfo'), \
                mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        self.assertTrue(backend.usb_shutdown)
        self.assertEqual(backend.usb_manager.shutdown_calls, 1)
        self.assertIsNone(app._usb_dialog)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('USB 中继已停止并释放串口。', log_text)
        self.assertNotIn(TOKEN, log_text)
        self.root.unbind_all('<MouseWheel>')

    def test_open_native_console_failure_shows_retry_and_recovers(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        backend.native_console_result = {
            'ok': False, 'action': 'native_spawn_failed',
            'message': '启动原生控制台失败：OSError'}
        app.ui.native_console_button.invoke()
        self.assertEqual(app.page, 'error')
        self.assertIn('无法打开原生控制台', '\n'.join(self.texts()))
        self.assertEqual((app.error_state or {}).get('retry_action'),
                         'open_native_console')
        backend.native_console_result = None
        app.retry_from_error()
        self.assertNotEqual(app.page, 'error')
        self.assertIn('原生控制台已打开；关闭本启动器不会自动关闭它。',
                      '\n'.join(self.texts()))

    def test_open_native_console_requires_healthy_gateway(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_local()
        app.snapshot = make_snapshot(sharpcap=True, bridge=True, gateway=False)
        app.ui.native_console_button.invoke()
        self.assertEqual(app.page, 'error')
        self.assertIn('原生控制台不可用', '\n'.join(self.texts()))
        self.assertNotIn('open_native_console', backend.calls)
        app.retry_from_error()
        self.assertEqual(app.page, 'error')
        self.assertIn('Gateway 未运行', '\n'.join(self.texts()))

    def test_open_local_console_uses_one_time_local_login_without_logging_code(self):
        app, backend = self.make_ready_lan_app(lan=False)
        code = 'LOCALLOGIN_0123456789abcdef'
        backend.local_login_result = {
            'url': backend.page_url() + '#local=' + code,
            'auto_login': True,
            'error': None,
        }
        app.on_card_local()
        with mock.patch.object(launcher.webbrowser, 'open', return_value=True) as opened:
            app.primary_button.invoke()
        opened.assert_called_once_with('http://127.0.0.1:8080/control#local=' + code)
        self.assertEqual(app.page, 'desktop')
        joined = '\n'.join(self.texts())
        self.assertIn('本机控制台已自动登录，无需输入连接码。', joined)
        self.assertNotIn('请在浏览器中输入连接码', joined)
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertIn('打开控制页：http://127.0.0.1:8080/control（本机自动登录）', log_text)
        self.assertNotIn(code, log_text)
        self.assertNotIn('#local=', log_text)

    # 21-30: LAN permission, QR, expiry, refresh, pairing confirmation
    def test_lan_permission_is_explicit_and_cancel_makes_no_changes(self):
        app, backend = self.make_ready_lan_app(lan=False)
        backend.allow_lan = False
        app.on_card_phone()
        self.assertEqual(app.page, 'phone_permission')
        self.assertIn('允许手机连接？', '\n'.join(self.texts()))
        self.assertFalse(any(isinstance(c, tuple) and c[0] == 'set_allow_lan'
                             for c in backend.calls))
        app.back_button_invoke = None
        app.go_back()
        self.assertEqual(app.page, 'ready')
        self.assertFalse(any(isinstance(c, tuple) and c[0] == 'set_allow_lan'
                             for c in backend.calls))

    def test_allow_lan_confirm_auto_generates_real_qr(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.on_card_phone()
        app.confirm_enable_lan()
        self.wait_idle(app)
        self.assertIn(('set_allow_lan', True), backend.calls)
        self.assertEqual(backend.pair_create_calls, 1)
        self.assertEqual(app.page, 'phone_qr')
        self.assertIsNotNone(app.pairing)
        self.assertTrue(app.pairing.get('flow_id'))
        self.assertIsNotNone(app.ui.qr_canvas)
        self.assertGreater(len(app.ui.qr_canvas.find_all()), 20)
        width = int(app.ui.qr_canvas.cget('width'))
        self.assertGreaterEqual(width, int(190 * app.ui.theme.scale))
        self.assertLessEqual(width, int(290 * app.ui.theme.scale))
        self.assertIn('一次有效', app.ui.pair_countdown_label.cget('text'))
        log_text = '\n'.join(app._log_text(e) for e in app._log_entries)
        self.assertNotIn(TOKEN, log_text)
        self.assertNotIn('PAIRCODE_0123456789abcdef', log_text)
        self.assertNotIn('pair=', log_text)

    def test_lan_enable_failure_stays_honest_without_qr_or_success(self):
        app, backend = self.make_ready_lan_app(lan=False)
        backend.set_allow_lan_result = {
            'ok': False, 'action': 'external_gateway',
            'message': '运行中的 Gateway 不是本启动器启动的；请由操作者重启它以应用局域网设置。启动器不会自动结束它。'}
        app.on_card_phone()
        app.confirm_enable_lan()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_enabling')
        self.assertTrue(app.phone_error)
        joined = '\n'.join(self.texts())
        self.assertIn('无法开启手机连接', joined)
        self.assertIn('不是本启动器启动的', joined)
        self.assertEqual(backend.pair_create_calls, 0)
        self.assertFalse(app.paired_confirmed)
        self.assertNotIn('stop_owned_gateway', backend.calls)

    def test_lan_enable_requires_verified_gateway_health_before_qr(self):
        app, backend = self.make_ready_lan_app(lan=False)
        backend.set_allow_lan_result = {'ok': True, 'action': 'restarted',
                                        'message': 'ok'}
        # Simulate backend claim without actual LAN becoming effective.
        backend.snapshot['gateway']['lan_enabled'] = False
        app.on_card_phone()
        app.confirm_enable_lan()
        self.wait_idle(app)
        self.assertTrue(app.phone_error)
        self.assertEqual(backend.pair_create_calls, 0)

    def test_lan_already_enabled_goes_directly_to_qr(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(backend.pair_create_calls, 1)
        self.assertFalse(any(isinstance(c, tuple) and c[0] == 'set_allow_lan'
                             for c in backend.calls))

    def test_pairing_create_failure_and_retry(self):
        app, backend = self.make_ready_lan_app(lan=True)
        backend.pairing_create_result = {
            'ok': False, 'action': 'no_lan_address',
            'message': '未找到本机局域网地址；请确认电脑已连接路由器 Wi-Fi 或网线。'}
        app.on_card_phone()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        self.assertTrue(app.pair_error)
        self.assertIsNone(app.ui.qr_canvas)
        self.assertIn('无法生成配对二维码', '\n'.join(self.texts()))
        backend.pairing_create_result = None
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertIsNone(app.pair_error)
        self.assertIsNotNone(app.ui.qr_canvas)
        self.assertEqual(backend.pair_create_calls, 2)

    def test_qr_refresh_replaces_old_pairing_and_old_result_cannot_win(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        first = dict(app.pairing)
        backend.pairing_url = 'http://192.168.1.50:8080/control#pair=NEWCODE_0123456789abcdef'
        backend.pairing_flow_id = 'flow_new_0123456789abcdef'
        app.request_pairing(refresh=True)
        self.wait_idle(app)
        self.assertEqual(backend.pair_create_calls, 2)
        self.assertNotEqual(app.pairing['generation'], first['generation'])
        self.assertEqual(app.pairing['flow_id'], 'flow_new_0123456789abcdef')
        # Late callbacks from the old generation must be ignored.
        old_url = first['url']
        old_gen = first['generation']
        old_flow = first['flow_id']
        app._on_pairing_link({'ok': True, 'url': old_url, 'expires_in': 600,
                              'flow_id': old_flow}, old_gen)
        self.assertEqual(app.pairing['flow_id'], 'flow_new_0123456789abcdef')
        app._on_pair_status({'ok': True, 'state': 'redeemed'},
                            old_flow, old_gen)
        self.assertEqual(app.page, 'phone_qr')
        self.assertFalse(app.paired_confirmed)

    def test_qr_expiry_hides_code_and_refresh_creates_new_pairing(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        app.pairing['deadline'] = 0
        app._pair_tick()
        self.assertEqual(app.page, 'phone_expired')
        self.assertIsNone(app.pairing)
        joined = '\n'.join(self.texts())
        self.assertIn('二维码已过期', joined)
        self.assertIsNone(app.ui.qr_canvas)
        app.primary_button.invoke()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(backend.pair_create_calls, 2)

    def test_qr_pages_reenter_without_reissuing_and_help_returns(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        pairing_before = dict(app.pairing)
        count = backend.pair_create_calls
        app.open_settings()
        self.assertEqual(app.page, 'settings')
        app.go_back()
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(backend.pair_create_calls, count)
        self.assertEqual(app.pairing['flow_id'], pairing_before['flow_id'])
        app.show_phone_help()
        self.assertEqual(app.page, 'phone_help')
        self.assertIn('手机打不开页面？', '\n'.join(self.texts()))
        app.return_to_qr()
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(backend.pair_create_calls, count)
        app.go_back()
        self.assertEqual(app.page, 'ready')
        self.assertIsNone(app.pairing)

    def test_pairing_success_requires_redeemed_status_and_updates_footer(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        self.assertFalse(app.paired_confirmed)
        backend.pairing_status_result = {'ok': True, 'state': 'pending',
                                         'expires_in': 500}
        app._cancel_pair_poll()
        app._pair_poll_inflight = False
        app._pair_poll_tick()
        self.assertTrue(self.wait_for(lambda: any(
            isinstance(c, tuple) and c[0] == 'pairing_status'
            for c in backend.calls)))
        self.root.update()
        self.assertEqual(app.page, 'phone_qr')
        backend.pairing_status_result = {'ok': True, 'state': 'redeemed',
                                         'expires_in': 500}
        app._cancel_pair_poll()
        app._pair_poll_inflight = False
        app._pair_poll_tick()
        self.assertTrue(self.wait_for(lambda: app.page == 'phone_paired'))
        self.assertEqual(app.page, 'phone_paired')
        self.assertTrue(app.paired_confirmed)
        self.assertIsNone(app.pairing)
        self.assertIn('手机配对成功', '\n'.join(self.texts()))
        app.finish_paired()
        self.assertEqual(app.page, 'ready')
        self.assertIn('已完成手机配对', '\n'.join(self.texts()))
        # Pair another device creates a fresh code after success.
        backend.pairing_status_result = {'ok': True, 'state': 'pending',
                                         'expires_in': 500}
        app.on_card_phone()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(backend.pair_create_calls, 2)

    def test_pairing_status_unknown_after_gateway_restart_expires_qr(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        backend.pairing_status_result = {'ok': False, 'state': 'unknown',
                                         'error': 'pairing_unknown'}
        app._cancel_pair_poll()
        app._pair_poll_inflight = False
        app._pair_poll_tick()
        self.assertTrue(self.wait_for(lambda: app.page == 'phone_expired'))
        self.assertEqual(app.page, 'phone_expired')
        self.assertIsNone(app.pairing)

    def test_gateway_restart_snapshot_invalidates_unredeemed_pairing(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        changed = make_ready_snapshot(lan=True, pid=9999)
        app._update_snapshot(changed)
        self.assertIsNone(app.pairing)
        self.assertEqual(app.page, 'phone_expired')

    def test_close_during_qr_generation_is_safe_and_ignores_late_result(self):
        import threading
        app, backend = self.make_ready_lan_app(lan=True)
        gate = threading.Event()
        backend.pair_create_gate = gate
        app.on_card_phone()
        self.root.update()
        self.assertTrue(app.busy)
        with mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        self.assertTrue(app.closed)
        gate.set()
        self.root.update()
        self.assertTrue(app.closed)

    def test_pairing_cancel_while_generating_ignores_late_link(self):
        import threading
        app, backend = self.make_ready_lan_app(lan=True)
        gate = threading.Event()
        backend.pair_create_gate = gate
        app.on_card_phone()
        self.root.update()
        app.go_back()
        self.assertEqual(app.page, 'ready')
        gate.set()
        self.root.update()
        self.assertIsNone(app.pairing)
        self.assertEqual(app.page, 'ready')

    # 31-38: disable LAN, settings, diagnostics, logs, advanced
    def test_disable_lan_cancel_and_confirm_reprobe_actual_state(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.paired_confirmed = True
        app.ask_disable_lan()
        self.assertEqual(app.page, 'disable_lan')
        self.assertIn('关闭手机访问？', '\n'.join(self.texts()))
        app.cancel_disable_lan()
        self.assertEqual(app.page, 'ready')
        self.assertFalse(any(isinstance(c, tuple) and c[0] == 'set_allow_lan'
                             for c in backend.calls))
        app.ask_disable_lan()
        app.confirm_disable_lan()
        self.wait_idle(app)
        self.assertIn(('set_allow_lan', False), backend.calls)
        self.assertEqual(app.page, 'ready')
        self.assertFalse(app.paired_confirmed)
        joined = '\n'.join(self.texts())
        self.assertIn('当前仅允许本机访问', joined)
        self.assertNotIn('局域网访问已开启', joined)

    def test_disable_lan_failure_does_not_fake_local_state(self):
        app, backend = self.make_ready_lan_app(lan=True)
        backend.set_allow_lan_result = {
            'ok': False, 'action': 'external_gateway',
            'message': '运行中的 Gateway 不是本启动器启动的；请由操作者重启它以应用局域网设置。启动器不会自动结束它。'}
        app.ask_disable_lan()
        app.confirm_disable_lan()
        self.wait_idle(app)
        self.assertEqual(app.page, 'error')
        self.assertIn('无法关闭手机访问', '\n'.join(self.texts()))
        self.assertTrue(app.snapshot['gateway']['lan_enabled'])

    def test_settings_returns_and_does_not_restart_or_regenerate(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        calls_before = len(backend.calls)
        pair_before = dict(app.pairing)
        app.open_settings()
        self.assertEqual(app.page, 'settings')
        self.assertIsNotNone(app.ui.language_button)
        self.assertEqual(app.ui.language_button.cget('text'), '简体中文')
        joined = '\n'.join(self.texts())
        for label in ('设置', '连接', '帮助与诊断', '关于'):
            self.assertIn(label, joined)
        self.assertNotIn('界面语言', joined)
        self.assertEqual(len(backend.calls), calls_before)
        app.go_back()
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(app.pairing['flow_id'], pair_before['flow_id'])
        self.assertEqual(backend.pair_create_calls, 1)

    def test_language_switch_updates_immediately_without_reset_or_reissue(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        snapshot = app.snapshot
        pairing = dict(app.pairing)
        calls_before = list(backend.calls)
        app.set_language('en', persist=True)
        self.assertEqual(app.page, 'phone_qr')
        self.assertIn('Scan with your phone camera', '\n'.join(self.texts()))
        self.assertIn('One-time use', app.ui.pair_countdown_label.cget('text'))
        self.assertEqual(app.pairing['flow_id'], pairing['flow_id'])
        self.assertIs(app.snapshot, snapshot)
        self.assertEqual(backend.calls, calls_before)
        self.save_mock.assert_called_with('en')
        app.set_language('zh-TW', persist=True)
        self.assertIn('用手機相機掃碼連線', '\n'.join(self.texts()))
        self.assertEqual(backend.pair_create_calls, 1)
        self.assertEqual(app.pairing['flow_id'], pairing['flow_id'])
        # Language switch while busy preserves busy and snapshot.
        app.set_language('en', persist=False)
        app.set_busy_for_test = None
        app.busy = True
        app.busy_kind = 'probe'
        app.set_language('zh-CN', persist=False)
        self.assertTrue(app.busy)
        self.assertIs(app.snapshot, snapshot)
        app.busy = False
        app._render()

    def test_default_english_and_header_language_menu_switches_qr_in_place(self):
        with mock.patch.object(launcher, 'load_ui_language', return_value='en'):
            app, backend = self.new_app(make_ready_snapshot(lan=True), language='')
        self.assertEqual(app.language, 'en')
        self.assertEqual(app.ui.language_button.cget('text'), 'English')
        self.assertIn('Where would you like to control SharpCap?',
                      '\n'.join(self.texts()))
        app.on_card_phone()
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        pairing = dict(app.pairing)
        snapshot = app.snapshot
        calls = list(backend.calls)
        create_calls = backend.pair_create_calls
        app.toggle_language_menu()
        self.assertTrue(app.language_menu_open)
        self.assertEqual(set(app.ui.language_menu_buttons),
                         {'zh-CN', 'zh-TW', 'en'})
        self.assertEqual(app.ui.language_menu_buttons['zh-CN'].cget('text'),
                         '简体中文')
        self.assertEqual(app.ui.language_menu_buttons['zh-TW'].cget('text'),
                         '繁體中文')
        self.assertEqual(app.ui.language_menu_buttons['en'].cget('text'),
                         'English')
        self.assertIn('Language', '\n'.join(self.texts()))
        app.ui.language_menu_buttons['zh-CN'].invoke()
        self.assertFalse(app.language_menu_open)
        self.assertIsNone(app.ui.language_menu)
        self.assertEqual(app.language, 'zh-CN')
        self.assertEqual(app.page, 'phone_qr')
        self.assertIn('用手机相机扫码连接', '\n'.join(self.texts()))
        self.assertEqual(app.ui.language_button.cget('text'), '简体中文')
        self.assertEqual(app.pairing['flow_id'], pairing['flow_id'])
        self.assertIs(app.snapshot, snapshot)
        self.assertEqual(backend.calls, calls)
        self.assertEqual(backend.pair_create_calls, create_calls)
        self.save_mock.assert_called_with('zh-CN')

    def test_header_language_button_visible_on_pages_and_escape_closes_menu(self):
        app, _ = self.new_app(make_ready_snapshot(lan=False))
        self.assertIsNotNone(app.ui.language_button)
        self.assertEqual(app.ui.language_button.cget('text'), '简体中文')
        app.open_settings()
        self.assertEqual(app.page, 'settings')
        self.assertIsNotNone(app.ui.language_button)
        app.go_back()
        self.assertEqual(app.page, 'ready')
        app.show_diagnostics()
        self.assertEqual(app.page, 'diagnostics')
        self.assertIsNotNone(app.ui.language_button)
        app.go_back()
        app.show_logs()
        self.assertEqual(app.page, 'logs')
        self.assertIsNotNone(app.ui.language_button)
        app.go_back()
        app.open_settings()
        app.show_advanced()
        self.assertEqual(app.page, 'advanced')
        self.assertIsNotNone(app.ui.language_button)
        app.go_back()
        self.assertEqual(app.page, 'settings')
        self.assertIsNotNone(app.ui.language_button)
        app.go_back()
        app.on_card_phone()
        self.assertEqual(app.page, 'phone_permission')
        self.assertIsNotNone(app.ui.language_button)
        app.toggle_language_menu()
        self.assertTrue(app.language_menu_open)
        self.assertIsNotNone(app.ui.language_menu)
        app.toggle_language_menu()
        self.assertFalse(app.language_menu_open)
        self.assertIsNone(app.ui.language_menu)
        app.toggle_language_menu()
        app.busy = True
        app.busy_kind = 'probe'
        app.handle_escape()
        self.assertFalse(app.language_menu_open)
        self.assertEqual(app.page, 'phone_permission')
        self.assertTrue(app.busy)
        app.busy = False

    def test_language_menu_stays_available_on_missing_bridge_page(self):
        app, _ = self.new_app(make_snapshot(sharpcap=True, bridge=False))
        self.assertEqual(app.page, 'missing_bridge')
        self.assertIsNotNone(app.ui.language_button)
        app.toggle_language_menu()
        self.assertTrue(app.language_menu_open)
        self.assertEqual(set(app.ui.language_menu_buttons),
                         {'zh-CN', 'zh-TW', 'en'})

    def test_diagnostics_show_technical_details_without_credentials(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.show_diagnostics()
        self.assertEqual(app.page, 'diagnostics')
        joined = '\n'.join(self.texts())
        self.assertIn('PID 4321', joined)
        self.assertIn('test-build', joined)
        self.assertIn('SharpCap', joined)
        self.assertIn('Bridge', joined)
        self.assertIn('Gateway', joined)
        self.assertNotIn(TOKEN, joined)
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'diagnostics')
        app.go_back()
        self.assertEqual(app.page, 'ready')

    def test_logs_page_shows_entries_and_returns(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.log('unit log line')
        app.show_logs()
        self.assertEqual(app.page, 'logs')
        self.assertIsNotNone(app.ui.log_box)
        content = app.ui.log_box.get('1.0', 'end')
        self.assertIn('unit log line', content)
        self.assertNotIn(TOKEN, content)
        app.log('second line')
        self.assertIn('second line', app.ui.log_box.get('1.0', 'end'))
        with mock.patch.object(launcher.os, 'startfile', create=True) as started, \
                mock.patch.object(launcher.webbrowser, 'open') as opened:
            app.open_logs()
        app.go_back()
        self.assertEqual(app.page, 'ready')

    def test_advanced_keeps_all_features_and_ownership_guards(self):
        app, backend = self.new_app(make_ready_snapshot(lan=False, owned=False), capabilities={'observing': True})
        app.open_settings()
        app.show_advanced()
        self.assertEqual(app.page, 'advanced')
        self.assertIsNotNone(app.ui.observing_button)
        self.assertNotEqual(str(app.ui.stop_button.cget('state')), 'normal')
        self.assertIn('底座停止请在控制页操作', app.ui.stop_hint.cget('text'))
        # Stop button requires ownership.
        app.stop_gateway()
        self.assertNotIn('stop_owned_gateway', backend.calls)
        # Owned Gateway shows stop enabled and asks before stopping.
        backend.snapshot = make_ready_snapshot(lan=False, owned=True)
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'advanced')
        self.assertEqual(str(app.ui.stop_button.cget('state')), 'normal')
        with mock.patch.object(launcher.webbrowser, 'open', return_value=True) as opened:
            app.open_observing_page()
        opened.assert_called_once_with('http://127.0.0.1:8080/observing')
        with mock.patch('tkinter.messagebox.askyesno', return_value=True):
            app.stop_gateway()
        self.wait_idle(app)
        self.assertIn('stop_owned_gateway', backend.calls)

    def test_observing_entry_absent_without_capability(self):
        app, backend = self.new_app(make_ready_snapshot(lan=False),
                                    capabilities={'observing': False})
        app.open_settings()
        app.show_advanced()
        self.assertIsNone(app.ui.observing_button)
        self.assertFalse(any('观测' in t for t in self.texts()))

    def test_refresh_status_does_not_navigate_away_from_current_page(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        pairing_id = app.pairing['flow_id']
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_qr')
        self.assertEqual(app.pairing['flow_id'], pairing_id)
        app.show_phone_help()
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'phone_help')
        app.open_settings()
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'settings')
        app.show_diagnostics()
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        self.assertEqual(app.page, 'diagnostics')

    # close, minimized, resource cleanup, late callbacks
    def test_close_owned_vs_external_and_phone_warning(self):
        app, backend = self.new_app(make_snapshot())
        with mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        self.assertNotIn('stop_owned_gateway', backend.calls)
        self.assertTrue(any('notice' in app._log_text(e) for e in app._log_entries))
        # Free shared root state for next app.
        self.root.unbind_all('<MouseWheel>')
        app2, backend2 = self.make_ready_lan_app(lan=False)
        gateway = backend2.snapshot['gateway']
        gateway['owned'] = True
        with mock.patch.object(self.root, 'destroy') as destroyed:
            app2.on_close()
        self.assertIn('stop_owned_gateway', backend2.calls)
        destroyed.assert_called_once()
        self.root.unbind_all('<MouseWheel>')
        app3, backend3 = self.make_ready_lan_app(lan=True)
        app3.smoke = False
        with mock.patch('tkinter.messagebox.askyesno', return_value=False) as asked, \
                mock.patch('tkinter.messagebox.showinfo') as shown, \
                mock.patch.object(self.root, 'destroy') as destroyed:
            app3.on_close()
        asked.assert_called_once()
        destroyed.assert_not_called()
        self.assertFalse(app3.closed)
        self.assertNotIn('stop_owned_gateway', backend3.calls)
        with mock.patch('tkinter.messagebox.askyesno', return_value=True), \
                mock.patch('tkinter.messagebox.showinfo') as shown, \
                mock.patch.object(self.root, 'destroy') as destroyed:
            app3.on_close()
        destroyed.assert_called_once()
        self.assertTrue(app3.closed)

    def test_minimized_background_start_completes(self):
        app, backend = self.new_app(make_snapshot())
        self.root.withdraw()
        app.start_all()
        self.wait_idle(app)
        self.assertEqual(app.page, 'ready')
        self.root.withdraw()

    def test_repeated_page_switching_does_not_leak_widgets_or_timers(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        parent_children = len(self.root.winfo_children())
        for _ in range(8):
            app.open_settings()
            app.go_back()
            app.show_phone_help()
            app.return_to_qr()
        self.assertEqual(len(self.root.winfo_children()), parent_children)
        self.assertEqual(backend.pair_create_calls, 1)
        self.assertIsNotNone(app.pairing)
        app.go_back()
        self.assertIsNone(app.pairing)

    def test_closed_window_ignores_late_worker_callbacks(self):
        import threading
        gate = threading.Event()
        app, backend = self.new_app(make_snapshot())
        backend.start_all_gate = gate
        app.start_all()
        self.root.update()
        with mock.patch.object(self.root, 'destroy') as destroyed:
            app.on_close()
        destroyed.assert_called_once()
        gate.set()
        self.root.update()
        self.assertTrue(app.closed)
        self.assertEqual(app.page, 'starting')

    def test_stale_probe_and_action_results_do_not_overwrite_new_state(self):
        app, backend = self.new_app(make_snapshot())
        old_op = app._probe_op
        app._probe_op += 1
        app._on_probe(make_ready_snapshot(lan=False), old_op)
        self.assertEqual(app.page, 'idle')
        app._start_op += 1
        app._on_start_all({'ok': True, 'action': 'ready', 'message': 'late'},
                          app._start_op - 1)
        self.assertEqual(app.page, 'idle')

    def test_stop_gateway_uses_ownership_and_probes_after(self):
        app, backend = self.new_app(make_ready_snapshot(lan=False, owned=False))
        app.open_settings()
        app.show_advanced()
        app.stop_gateway()
        self.assertNotIn('stop_owned_gateway', backend.calls)
        backend.snapshot = make_ready_snapshot(lan=False, owned=True)
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        with mock.patch('tkinter.messagebox.askyesno', return_value=True):
            app.stop_gateway()
        self.wait_idle(app)
        self.assertIn('stop_owned_gateway', backend.calls)
        self.assertEqual(app.page, 'advanced')
        self.assertEqual(app.runtime_state, 'gateway_stopped')

    def test_diagnostics_refresh_and_exception_error(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.show_diagnostics()
        backend.probe_error = 'boom'
        app.refresh(clear_failure=True)
        self.wait_idle(app)
        # Probe exceptions surface in the log without a crash.
        self.assertEqual(app.page, 'diagnostics')
        self.assertIn('操作失败', '\n'.join(
            app._log_text(e) for e in app._log_entries))

    def test_settings_lan_row_and_local_entry(self):
        app, backend = self.make_ready_lan_app(lan=False)
        app.open_settings()
        app.settings_lan_action()
        self.assertEqual(app.page, 'phone_permission')
        app.go_back()
        self.assertEqual(app.page, 'settings')
        app.open_local_from_settings()
        self.assertEqual(app.page, 'local')
        app.go_back()
        self.assertEqual(app.page, 'settings')
        app.show_troubleshooting()
        self.assertEqual(app.page, 'troubleshooting')
        self.assertIn('故障排除', '\n'.join(self.texts()))
        app.go_back()
        self.assertEqual(app.page, 'settings')

    def test_escape_returns_or_cancels_without_bypassing_busy(self):
        app, backend = self.make_ready_lan_app(lan=True)
        app.on_card_phone()
        self.wait_idle(app)
        app.handle_escape()
        self.assertEqual(app.page, 'ready')
        app.ask_disable_lan()
        app.handle_escape()
        self.assertEqual(app.page, 'ready')
        self.assertFalse(any(isinstance(c, tuple) and c[0] == 'set_allow_lan'
                             for c in backend.calls))


if __name__ == '__main__':
    unittest.main()
