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


if __name__ == '__main__':
    unittest.main()
