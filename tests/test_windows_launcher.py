"""Launcher model tests; no GUI, no device commands, no real network required."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import windows_launcher as launcher

TOKEN = 'launcher-test-token-0123456789'


def make_root(build='test-build'):
    directory = tempfile.TemporaryDirectory()
    root = Path(directory.name)
    (root / 'bridge').mkdir()
    (root / 'bridge' / 'gateway.py').write_text(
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
                'backend': 'fake', 'error': None},
            process_finder=lambda names: [{'pid': 20828, 'name': 'sharpcap.exe',
                                           'create_time': 1.0}],
            process_lookup=lambda pid: {'pid': pid, 'create_time': 10.0,
                                        'cmdline': ['python', '-m',
                                                    'bridge.gateway',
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
        return {'json': {'gateway': 'up', 'build': 'test-build'},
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
        self.assertIn('bridge.gateway', joined)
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
        self.assertIn('继续运行', backend.shutdown_notice())

    def test_gateway_command_has_no_token(self):
        joined = ' '.join(self.backend().gateway_command())
        self.assertNotIn(TOKEN, joined)
        self.assertIn('--host 127.0.0.1', joined)
        self.assertIn('--preview-fps 12', joined)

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
        self.assertIn("text='打开控制页'", text)
        self.assertIn("text='打开观测页'", text)

    def test_ui_offers_hidden_short_code_controls(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        self.assertIn("text='••••••'", text)
        self.assertIn("text='显示'", text)
        self.assertIn("text='复制短码'", text)
        self.assertIn("text=self.short_code if self.pin_visible.get() else '••••••'", text)

    def test_ui_offers_one_click_start(self):
        text = Path(launcher.__file__).read_text(encoding='utf-8')
        self.assertIn("text='一键启动'", text)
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


if __name__ == '__main__':
    unittest.main()
