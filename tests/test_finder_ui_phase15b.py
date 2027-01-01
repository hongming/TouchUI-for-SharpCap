"""Phase 15B L1 simulation tests: preemptible SIM-only Finder STOP chain.

All tests run in-process with scripted in-memory serial, isolated loopback
HTTP servers on ephemeral ports, fake Dispatcher, fake camera/context and the
recording Phase 15A fake ASCOM mount.  No real serial port, existing service,
camera, mount, profile or credential is used.  The production firmware,
relay, Gateway and adapter keep finder.stop closed unless the explicit
simulation switch/binding is supplied.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path


def _host_cc():
    """15R4B-7: path of the host C compiler (shared lookup: Windows MSYS2
    UCRT64 MinGW-w64 on PATH, else the known MinGW/cc directories)."""
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        '_p15_bench_loader',
        str(root / 'tests' / 'fixtures' / 'esp32_finder' / 'bench' / 'bench.py'))
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    cc = module.find_compiler()
    return cc[0] if cc else None

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_finder_ui_phase15a as p15a
import bridge.finder_stop as finder_stop
import bridge.usb_link as usb_link
from bridge.core import BridgeError
from bridge.finder_sim import FinderStopSimulationEnvironment

TOKEN = 'phase15b-sim-token-0123456789abcdef'
DEVICE_ID = 'phase15b-sim-device-0001'
SECRET = b'\x7b' * 32
SESSION_ID = 'd' * 32
EVIDENCE_DIR = os.environ.get('PHASE15B_EVIDENCE_DIR')
FW = ROOT / 'firmware'
MAIN = FW / 'main'


def write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


def request_frame(seq, command, params=None):
    request = {
        'device_id': DEVICE_ID,
        'method': 'POST',
        'path': '/api/command',
        'body': {'command': command, 'params': params or {}},
        'headers': {},
    }
    return usb_link.encode_request(seq, DEVICE_ID, request, SECRET)


def decode_responses(transport):
    responses = []
    decoder = usb_link.FrameDecoder()
    for payload in decoder.feed(transport.sent_bytes()):
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=SECRET)
        parsed = json.loads(body.decode('utf-8')) if body else None
        responses.append({'type': frame_type, 'seq': seq, 'flags': flags,
                          'body': parsed})
    return responses


def _ensure_fake_system():
    system = sys.modules.get('System')
    if system is None or not hasattr(system, 'Action'):
        system = types.ModuleType('System')
        system.Action = lambda callback: callback
        sys.modules['System'] = system
    threading_mod = sys.modules.get('System.Threading')
    if threading_mod is None or not hasattr(threading_mod,
                                           'CancellationTokenSource'):
        threading_mod = types.ModuleType('System.Threading')

        class CancellationTokenSource(object):
            def __init__(self):
                self.IsCancellationRequested = False
                self.Token = object()

            def Cancel(self):
                self.IsCancellationRequested = True

            def Dispose(self):
                pass

        threading_mod.CancellationTokenSource = CancellationTokenSource
        sys.modules['System.Threading'] = threading_mod


def _adapter_module():
    _ensure_fake_system()
    import importlib
    system = sys.modules['System']
    module = sys.modules.get('bridge.sharpcap_control')
    if module is None:
        import bridge
        module = getattr(bridge, 'sharpcap_control', None)
    if module is None:
        module = importlib.import_module('bridge.sharpcap_control')
    elif getattr(module, 'Action', None) is not system.Action:
        # An earlier test may have imported the adapter with mock.patch.dict
        # and a non-callable System.Action that was later removed (including
        # removing the sys.modules entry).  Reload under this test's fake
        # System.Action so invoke() works reliably.
        sys.modules['bridge.sharpcap_control'] = module
        module = importlib.reload(module)
    return module


class AdapterDispatcher(object):
    """Upper-case .Invoke shim around the Phase 15A single-thread dispatcher."""

    def __init__(self, simulated):
        self.simulated = simulated

    def Invoke(self, callback):
        return self.simulated.invoke(callback)


class BlockingWriteSerial(p15a.ScriptedSerialTransport):
    def __init__(self, hold_after=0):
        super(BlockingWriteSerial, self).__init__('blocking-write')
        self.write_entered = threading.Event()
        self.release = threading.Event()
        self._hold = True
        self._passes = int(hold_after)

    def write(self, data):
        if self._passes > 0:
            self._passes -= 1
        elif self._hold:
            self._hold = False
            self.write_entered.set()
            if not self.release.wait(3.0):
                raise OSError('simulated blocked write')
        return super(BlockingWriteSerial, self).write(data)


class Phase15BHostTests(unittest.TestCase):
    def _start_adapter(self, mount=None, session=SESSION_ID, device_id=DEVICE_ID):
        module = _adapter_module()
        mount = mount or p15a.Phase15FakeMount(tracking=True, slewing=True)
        simulated = p15a.SimulatedDispatcher()
        self.addCleanup(simulated.close)
        app = p15a.Phase15FakeApplication(mount, AdapterDispatcher(simulated))
        for name in ('Cameras', 'DisplayStretch', 'ZoomPercent', 'CaptureFolder',
                     'TargetName', 'Focusers', 'IsLiveStacking', 'LiveStacking',
                     'NightModeControl', 'KeepAwake', 'DeepSkyAnnotation',
                     'PixelPositionProvider'):
            if not hasattr(app, name):
                setattr(app, name, None)
        app.CaptureFolder = ''
        app.TargetName = ''
        app.IsLiveStacking = False
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        binding = {'device_id': device_id, 'session_id': session}
        adapter = module.SharpCapControlAdapter(
            app, temp.name, sim_finder_stop=binding)
        return adapter, app, mount, simulated, binding

    def _start_env(self, adapter, binding, **kwargs):
        env = FinderStopSimulationEnvironment(TOKEN, adapter, binding, **kwargs)
        self.addCleanup(env.close)
        # Phase 15R2: an explicit simulation channel is only bound after the
        # authenticated challenge/announcement exchange; bind it here with a
        # synthetic challenge and the same secret the firmware harness holds.
        env.channel.bind_simulation_capability(SECRET, 1)
        return env

    def _stop_result(self, env, stop_id='ab' * 16, link_generation=7,
                     session_id=SESSION_ID, device_id=DEVICE_ID,
                     extra_front=None):
        params = {'stop_id': stop_id, 'device_id': device_id,
                  'session_id': session_id,
                  'link_generation': link_generation,
                  'finder_sim_version': 1,
                  'finder_sim_request': env.channel.bound_request_key()}
        if extra_front:
            params.update(extra_front)
        status, _headers, data = env.channel.forward_stop(params)
        self.assertEqual(status, 200)
        document = json.loads(data.decode('utf-8'))
        self.assertTrue(document.get('ok'), document)
        return document['result']

    # -- closed-by-default and strict protocol ------------------------------

    def test_default_surfaces_keep_finder_stop_closed(self):
        from bridge import control_api
        adapter, _app, mount, _sim, binding = self._start_adapter()
        # Recreate a production-like adapter with no simulation binding.
        module = _adapter_module()
        default_adapter = module.SharpCapControlAdapter(
            _app, tempfile.mkdtemp())
        self.assertNotIn(finder_stop.FINDER_STOP_COMMAND,
                         default_adapter.command_handlers)
        self.assertIsNone(default_adapter.finder_stop_simulation_binding())
        self.assertNotIn(finder_stop.FINDER_STOP_COMMAND,
                         control_api.CONTROL_ALLOWED_COMMANDS)
        self.assertNotIn(finder_stop.FINDER_STOP_COMMAND,
                         control_api.CONTROL_ADAPTER_COMMANDS)
        self.assertNotIn(finder_stop.FINDER_STOP_COMMAND,
                         usb_link.DEVICE_ALLOWED_COMMANDS)
        self.assertIsNotNone(binding)
        self.assertNotIn(finder_stop.FINDER_STOP_COMMAND,
                         adapter.allowed_commands)
        with self.assertRaises(ValueError):
            FinderStopSimulationEnvironment(TOKEN, default_adapter, binding)
        # Default Router rejects the command and never reaches the mount.
        router = __import__('bridge.core', fromlist=['Router']).Router(
            TOKEN, default_adapter)
        response = router.handle({
            'token': TOKEN, 'command': finder_stop.FINDER_STOP_COMMAND,
            'params': {'stop_id': 'ab' * 16, 'device_id': DEVICE_ID,
                       'session_id': SESSION_ID, 'link_generation': 1}})
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'unknown_command')
        self.assertEqual(mount.stop_calls, 0)
        # Ordinary relay forwarder refuses finder.stop even with exact JSON.
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1', 1)
        body = json.dumps({'command': 'finder.stop', 'params': {
            'stop_id': 'ab' * 16, 'device_id': DEVICE_ID,
            'session_id': SESSION_ID, 'link_generation': 1}}).encode()
        self.assertIn('command not allowed',
                      forwarder.check_request('POST', '/api/command', body))
        write_evidence('default_closed.json', {
            'default_handler_present': False,
            'default_binding': None,
            'router_code': response['error']['code'],
            'relay_check': forwarder.check_request('POST', '/api/command', body),
            'mount_stop_calls': mount.stop_calls,
        })

    def test_stop_protocol_shape_and_simulation_binding_are_exact(self):
        stop_id = '0123456789abcdef0123456789abcdef'
        bound_key = 'e1' * 16
        params = {'stop_id': stop_id, 'device_id': DEVICE_ID,
                  'session_id': SESSION_ID, 'link_generation': 4294967295,
                  'finder_sim_version': 1, 'finder_sim_request': bound_key}
        self.assertEqual(finder_stop.validate_stop_params(params), params)
        self.assertEqual(finder_stop.parse_stop_document(
            {'command': 'finder.stop', 'params': params}), params)
        self.assertFalse(finder_stop.is_stop_document(
            {'command': 'finder.stop', 'params': params, 'priority': 1}))
        bad_list = [
            dict(params, priority=1),
            dict(params, driver='sim'),
            dict(params, address='127.0.0.1'),
            {key: value for key, value in params.items() if key != 'stop_id'},
            # Phase 15R2: capability binding fields are mandatory exact shape.
            {key: value for key, value in params.items()
             if key != 'finder_sim_version'},
            {key: value for key, value in params.items()
             if key != 'finder_sim_request'},
            dict(params, finder_sim_version=2),
            dict(params, finder_sim_version='1'),
            dict(params, finder_sim_version=True),
            dict(params, finder_sim_request='E1' * 16),
            dict(params, finder_sim_request='e1' * 15),
            dict(params, finder_sim_request=None),
            dict(params, stop_id=stop_id.upper()),
            dict(params, stop_id='ab' * 15),
            dict(params, link_generation=True),
            dict(params, link_generation=-1),
            dict(params, link_generation=2 ** 32),
            dict(params, session_id='bad space'),
            dict(params, device_id='short'),
        ]
        for item in bad_list:
            with self.subTest(item=item):
                with self.assertRaises(finder_stop.FinderStopProtocolError):
                    finder_stop.validate_stop_params(item)
        with self.assertRaises(finder_stop.FinderStopProtocolError):
            finder_stop.parse_stop_document({
                'command': 'finder.stop', 'params': params, 'priority': 1})
        with self.assertRaises(finder_stop.FinderStopProtocolError):
            finder_stop.parse_stop_document({
                'command': 'mount.stop', 'params': params})
        self.assertEqual(finder_stop.make_session_id(lambda: bytes(16)),
                         '00' * 16)
        channel = finder_stop.FinderStopSimulationChannel(
            TOKEN, '127.0.0.1', 1, {'device_id': DEVICE_ID,
                                    'session_id': SESSION_ID})
        # Phase 15R2: no capability bound yet -> every request is refused.
        self.assertEqual(channel.check_request(params, DEVICE_ID),
                         'request binding mismatch')
        # Bound via the authenticated challenge path with this exact key.
        answer = channel.bind_simulation_capability(SECRET, 1000,
                                                    request_key=bound_key)
        self.assertEqual(answer['request_key'], bound_key)
        self.assertIsNone(channel.check_request(params, DEVICE_ID,
                                                request_key=bound_key))
        self.assertIn('device binding mismatch',
                      channel.check_request(dict(params, device_id='other-device'),
                                            DEVICE_ID, request_key=bound_key))
        self.assertIn('session binding mismatch',
                      channel.check_request(dict(params, session_id='e' * 32),
                                            DEVICE_ID, request_key=bound_key))
        self.assertIn('authenticated device mismatch',
                      channel.check_request(params, 'other-device',
                                            request_key=bound_key))
        # A different key (e.g. from another challenge/connection) is refused.
        self.assertIn('request binding mismatch',
                      channel.check_request(dict(params,
                                                 finder_sim_request='e2' * 16),
                                            DEVICE_ID, request_key=bound_key))
        self.assertIn('request binding mismatch',
                      channel.check_request(params, DEVICE_ID,
                                            request_key='e2' * 16))

    # -- host adapter: preemption, invalidation, tracking, honest states ----

    def test_adapter_stop_bypasses_task_locks_cancels_sync_and_invalidates_solve(self):
        adapter, _app, mount, _sim, binding = self._start_adapter(
            p15a.Phase15FakeMount(tracking=True, slewing=True))
        env = self._start_env(adapter, binding)
        cancelled = threading.Event()
        adapter._register_pending_finder_sync({'cancel': cancelled.set})
        adapter.control_priority.set()
        adapter.solves.lock.acquire()
        adapter.preview_lock.acquire()
        try:
            result = self._stop_result(env, stop_id='11' * 16,
                                       link_generation=9)
        finally:
            adapter.preview_lock.release()
            adapter.solves.lock.release()
            adapter.control_priority.clear()
        self.assertTrue(result['accepted'])
        self.assertTrue(result['stopped'])
        self.assertEqual(result['state'], 'stopped')
        self.assertEqual(result['write_generation'], 1)
        self.assertTrue(result['pending_sync_cancelled'])
        self.assertTrue(cancelled.is_set())
        self.assertEqual(mount.stop_calls, 1)
        self.assertEqual(mount.methods('Stop'), ['Stop'])
        self.assertEqual(mount.sync_calls, [])
        self.assertIn('timings', result)
        self.assertIn('request_received_to_callback_ms', result['timings'])

        # FRESH -> STALE and in-flight SOLVING cannot become FRESH after STOP.
        import bridge.solve_validity as validity
        binding_obj = {'image_identity': {'camera_id': 'sim'},
                       'geometry_key': 'g1'}
        adapter.solution_validity = validity.SolveValidityTracker()
        adapter.solution_validity.solve_started(binding_obj, 'sol-fresh')
        adapter.solution_validity.solve_succeeded(
            'sol-fresh', mapping_source='test', solved_at_utc='2026-12-28T00:00:00Z')
        self.assertEqual(adapter.solution_validity.state, 'FRESH')
        self._stop_result(env, stop_id='12' * 16)
        self.assertEqual(adapter.solution_validity.state, 'STALE')
        self.assertEqual(adapter.solution_validity.snapshot()['reason'],
                         'finder_stop')

        adapter.solution_validity.solve_started(binding_obj, 'sol-inflight')
        self.assertEqual(adapter.solution_validity.state, 'SOLVING')
        self._stop_result(env, stop_id='13' * 16)
        self.assertEqual(adapter.solution_validity.state, 'SOLVING')
        self.assertTrue(adapter.solution_validity.solve_succeeded(
            'sol-inflight', mapping_source='test',
            solved_at_utc='2026-12-28T00:00:01Z'))
        self.assertEqual(adapter.solution_validity.state, 'STALE')
        self.assertEqual(adapter.solution_validity.snapshot()['reason'],
                         'finder_stop')
        write_evidence('host_adapter_locks_invalidation.json', {
            'stop_result': {k: result.get(k) for k in
                            ('accepted', 'stopped', 'state', 'write_generation',
                             'pending_sync_cancelled', 'tracking', 'timings',
                             'slewing', 'slewing_readable')},
            'native_methods': mount.methods(),
            'tracking_writes': mount.tracking_writes,
            'final_validity': adapter.solution_validity.snapshot(),
            'held_locks': ['solves.lock', 'preview_lock', 'control_priority'],
        })

    def test_adapter_tracking_audit_never_auto_enables_and_reports_restore(self):
        samples = []
        # 1. Originally True, driver clears on Stop -> explicit restore, verified.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.clear_tracking_on_stop = True
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='21' * 16)
        self.assertTrue(result['stopped'])
        self.assertEqual(mount.tracking_writes, [True])
        tracking = result['tracking']
        self.assertTrue(tracking['tracking_before'])
        self.assertFalse(tracking['tracking_after_stop'])
        self.assertTrue(tracking['tracking_write_attempted'])
        self.assertTrue(tracking['tracking_write_succeeded'])
        self.assertTrue(tracking['tracking_preserved'])
        self.assertEqual(mount.methods(), ['Stop', 'Tracking.write'])
        samples.append({'case': 'true_cleared_restored', 'tracking': tracking,
                        'writes': list(mount.tracking_writes),
                        'events': mount.methods()})

        # 2. Originally False -> no write.
        mount = p15a.Phase15FakeMount(tracking=False, slewing=True)
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='22' * 16)
        self.assertTrue(result['stopped'])
        self.assertEqual(mount.tracking_writes, [])
        self.assertTrue(result['tracking']['tracking_preserved'])
        self.assertFalse(result['tracking']['tracking_write_attempted'])
        samples.append({'case': 'false_unchanged', 'tracking': result['tracking'],
                        'writes': []})

        # 3. Unreadable -> no write, preserved unknown, never auto-enabled.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.set_read_failure('Tracking', True)
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='23' * 16)
        self.assertTrue(result['stopped'])
        self.assertEqual(mount.tracking_writes, [])
        tracking = result['tracking']
        self.assertFalse(tracking['tracking_before_readable'])
        self.assertIsNone(tracking['tracking_preserved'])
        self.assertEqual(tracking['error'], 'tracking_unreadable_no_write')
        samples.append({'case': 'unreadable_no_write', 'tracking': tracking,
                        'writes': []})

        # 4. Restore write raises -> preserved False + error reported.
        class RestoreFailsMount(p15a.Phase15FakeMount):
            @property
            def Tracking(self):
                return p15a.Phase15FakeMount.Tracking.fget(self)

            @Tracking.setter
            def Tracking(self, value):
                value = bool(value)
                self.tracking_writes.append(value)
                self._record('method', 'Tracking.write', value)
                raise RuntimeError('simulated tracking write failure')

        mount = RestoreFailsMount(tracking=True, slewing=True)
        mount.clear_tracking_on_stop = True
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='24' * 16)
        self.assertTrue(result['stopped'])
        tracking = result['tracking']
        self.assertTrue(tracking['tracking_write_attempted'])
        self.assertFalse(tracking['tracking_write_succeeded'])
        self.assertFalse(tracking['tracking_preserved'])
        self.assertIn('tracking_restore_failed', tracking['error'])
        samples.append({'case': 'restore_raises', 'tracking': tracking,
                        'writes': list(mount.tracking_writes)})

        # 5. Restore write silently ignored -> unconfirmed, not preserved.
        class RestoreIgnoredMount(p15a.Phase15FakeMount):
            @property
            def Tracking(self):
                return p15a.Phase15FakeMount.Tracking.fget(self)

            @Tracking.setter
            def Tracking(self, value):
                value = bool(value)
                self.tracking_writes.append(value)
                self._record('method', 'Tracking.write', value)

        mount = RestoreIgnoredMount(tracking=True, slewing=True)
        mount.clear_tracking_on_stop = True
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='25' * 16)
        self.assertTrue(result['stopped'])
        tracking = result['tracking']
        self.assertEqual(tracking['tracking_write_succeeded'], False)
        self.assertEqual(tracking['tracking_preserved'], False)
        self.assertEqual(tracking['error'], 'tracking_restore_unconfirmed')
        samples.append({'case': 'restore_ignored', 'tracking': tracking,
                        'writes': list(mount.tracking_writes)})
        write_evidence('adapter_tracking_audit.json', {'samples': samples})

    def test_adapter_never_reports_stopped_on_unknown_still_true_changed_or_disconnected(self):
        samples = []
        # Slewing raises -> unconfirmed (3 s observation window).
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.stop_leaves_slewing = True
        mount.set_read_failure('Slewing', True)
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='31' * 16)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['reason'], 'slewing_unreadable')
        self.assertEqual(mount.stop_calls, 1)
        samples.append({'case': 'slewing_raise', 'result': result})

        # Slewing None -> unconfirmed.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.stop_leaves_slewing = True
        mount._slewing_read_mode = 'none'
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='32' * 16)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['reason'], 'slewing_unreadable')
        samples.append({'case': 'slewing_none', 'result': result})

        # Slewing stays true -> unconfirmed.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.stop_leaves_slewing = True
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='33' * 16)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['reason'], 'still_slewing')
        samples.append({'case': 'still_slewing', 'result': result})

        # Mount replaced during native Stop -> original stop attempted, replacement untouched.
        replacement = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)

        class SwapOnStopMount(p15a.Phase15FakeMount):
            def Stop(self):
                super(SwapOnStopMount, self).Stop()
                self.parent_app.Mounts.SelectedMount = replacement

        swap_mount = SwapOnStopMount(tracking=True, slewing=True)
        adapter, app, swap_mount, _sim, binding = self._start_adapter(swap_mount)
        swap_mount.parent_app = app
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='34' * 16)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['reason'], 'mount_changed')
        self.assertEqual(swap_mount.stop_calls, 1)
        self.assertEqual(replacement.stop_calls, 0)
        samples.append({'case': 'mount_replaced_during_stop', 'result': result,
                        'replacement_stop_calls': replacement.stop_calls})

        # Connection drops during/after native Stop: Slewing=False from a
        # disconnected mount must not confirm stopped.
        class DropAfterStopMount(p15a.Phase15FakeMount):
            def Stop(self):
                p15a.Phase15FakeMount.Stop(self)
                self.Connected = False
                self.IsConnected = False
                self.AscomMount.Connected = False

        drop_mount = DropAfterStopMount(tracking=True, slewing=True)
        adapter, app, drop_mount, _sim, binding = self._start_adapter(drop_mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='33' * 16)
        self.assertTrue(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['reason'], 'mount_disconnected')
        self.assertEqual(drop_mount.stop_calls, 1)
        samples.append({'case': 'disconnected_after_native_stop',
                        'result': result})

        # Disconnected / missing -> unavailable, no native Stop call.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        mount.AscomMount.Connected = False
        mount.Connected = False
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        env = self._start_env(adapter, binding)
        result = self._stop_result(env, stop_id='35' * 16)
        self.assertFalse(result['accepted'])
        self.assertFalse(result['stopped'])
        self.assertEqual(result['state'], 'unavailable')
        self.assertEqual(mount.stop_calls, 0)
        samples.append({'case': 'disconnected', 'result': result})

        # Binding mismatch and extra priority are rejected with no Stop call.
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        adapter, app, mount, _sim, binding = self._start_adapter(mount)
        base = {'stop_id': '36' * 16, 'device_id': DEVICE_ID,
                'session_id': SESSION_ID, 'link_generation': 1}
        # Test the adapter directly (no simulation channel attached to this
        # adapter): the capability binding of the explicit simulation path
        # is enforced by the channel/relay, so use a syntactically valid
        # binding key here.
        base.update({'finder_sim_version': 1,
                     'finder_sim_request': 'ab' * 16})
        with self.assertRaises(BridgeError) as raised:
            adapter._finder_stop(dict(base, priority=1))
        self.assertEqual(raised.exception.code, 'invalid_params')
        with self.assertRaises(BridgeError) as raised:
            adapter._finder_stop(dict(base, session_id='e' * 32))
        self.assertEqual(raised.exception.code, 'forbidden')
        self.assertEqual(mount.stop_calls, 0)
        write_evidence('adapter_stop_honesty.json', {'samples': samples})


class Phase15BWindowsTransportTests(unittest.TestCase):
    """Windows serial transport must allow read/write overlap for STOP."""

    def _make_transport(self, fake):
        import ctypes
        from unittest import mock
        dll_patch = mock.patch.object(
            ctypes, 'WinDLL', lambda *a, **k: fake, create=True)
        error_patch = mock.patch.object(
            ctypes, 'get_last_error',
            lambda: getattr(fake, 'last_error', 0), create=True)
        dll_patch.start()
        error_patch.start()
        self.addCleanup(dll_patch.stop)
        self.addCleanup(error_patch.stop)
        return usb_link.WindowsSerialTransport('COM7', baud=115200)

    def test_read_and_write_overlap_across_blocking_io_and_close_invalidates_generation(self):
        try:
            import test_usb_link as usb_tests
        except ImportError as error:
            self.skipTest('Windows serial test fixture unavailable: %s' % error)
        read_entered = threading.Event()
        read_release = threading.Event()
        write_entered = threading.Event()
        write_release = threading.Event()
        self.addCleanup(read_release.set)
        self.addCleanup(write_release.set)

        class BlockingFake(usb_tests._FakeWin32):
            def _read_file(self, handle, buf, size, read_ptr, overlapped):
                read_entered.set()
                if not read_release.wait(3.0):
                    raise RuntimeError('fake read release timeout')
                return usb_tests._FakeWin32._read_file(
                    self, handle, buf, size, read_ptr, overlapped)

            def _write_file(self, handle, data, size, written_ptr, overlapped):
                write_entered.set()
                if not write_release.wait(3.0):
                    raise RuntimeError('fake write release timeout')
                return usb_tests._FakeWin32._write_file(
                    self, handle, data, size, written_ptr, overlapped)

        fake = BlockingFake()
        fake.read_results = [(1, b'inbound-stop'), (1, b'second-read')]
        fake.write_results = [(1, 5), (1, len(b'jpeg-bin-block'))]
        transport = self._make_transport(fake)
        evidence = {}

        # A blocked read must not hold the write path used to send a STOP
        # reply or any other frame.
        read_result = []
        read_error = []
        read_thread = threading.Thread(
            target=lambda: self._capture(transport.read, (0.1,),
                                         read_result, read_error),
            daemon=True)
        read_thread.start()
        self.assertTrue(read_entered.wait(2.0))
        write_thread = threading.Thread(
            target=lambda: transport.write(b'hello'), daemon=True)
        write_thread.start()
        write_overlapped = write_entered.wait(0.5)
        evidence['write_entered_while_read_blocked'] = bool(write_overlapped)
        write_release.set()
        write_thread.join(2.0)
        self.assertTrue(write_overlapped)
        self.assertFalse(write_thread.is_alive())
        self.assertTrue(read_thread.is_alive())
        read_release.set()
        read_thread.join(2.0)
        self.assertEqual(read_error, [])
        self.assertEqual(read_result, [b'inbound-stop'])
        evidence['read_completed'] = read_result[0].decode('ascii')

        # A blocked (large BIN-style) write must not hold the read path used
        # to receive an inbound STOP frame.
        read_entered.clear()
        write_entered.clear()
        read_release.clear()
        write_release.clear()
        write_thread = threading.Thread(
            target=lambda: transport.write(b'jpeg-bin-block'), daemon=True)
        write_thread.start()
        self.assertTrue(write_entered.wait(2.0))
        read_thread = threading.Thread(
            target=lambda: self._capture(transport.read, (0.1,),
                                         read_result, read_error),
            daemon=True)
        read_result.clear()
        read_error.clear()
        read_thread.start()
        read_overlapped = read_entered.wait(0.5)
        evidence['read_entered_while_write_blocked'] = bool(read_overlapped)
        read_release.set()
        read_thread.join(2.0)
        write_release.set()
        write_thread.join(2.0)
        self.assertTrue(read_overlapped)
        self.assertFalse(read_thread.is_alive())
        self.assertEqual(read_result, [b'second-read'])

        # Close during an active read advances the port generation; the
        # in-flight read cannot return stale bytes as success.
        read_entered.clear()
        write_entered.clear()
        read_release.clear()
        write_release.clear()
        fake.read_results = [(1, b'stale-bytes')]
        read_result.clear()
        read_error.clear()
        read_thread = threading.Thread(
            target=lambda: self._capture(transport.read, (0.1,),
                                         read_result, read_error),
            daemon=True)
        read_thread.start()
        self.assertTrue(read_entered.wait(2.0))
        close_thread = threading.Thread(target=transport.close, daemon=True)
        close_thread.start()
        time.sleep(0.05)
        close_waits_for_active_io = close_thread.is_alive()
        read_release.set()
        read_thread.join(2.0)
        close_thread.join(2.0)
        self.assertTrue(close_waits_for_active_io)
        self.assertEqual(read_result, [])
        self.assertTrue(read_error)
        self.assertIsInstance(read_error[0], usb_link.SerialTransportError)
        self.assertIn('closed', str(read_error[0]))
        self.assertEqual(fake.closed, [0x1234])
        with self.assertRaises(usb_link.SerialTransportError):
            transport.write(b'x')
        evidence.update({
            'close_waited_for_active_read': True,
            'stale_read_result_count': len(read_result),
            'stale_read_error': str(read_error[0]),
            'close_handle_count': len(fake.closed),
        })
        write_evidence('windows_transport_concurrency.json', evidence)

    @staticmethod
    def _capture(function, args, results, errors):
        try:
            results.append(function(*args))
        except Exception as error:
            errors.append(error)


class Phase15BRelaySimulationTests(unittest.TestCase):
    def _setup_priority(self, mount=None, blocked=('camera.get',),
                        transport=None, session=SESSION_ID, reopen=None):
        adapter, app, mount, simulated, binding = \
            Phase15BHostTests._start_adapter(self, mount, session=session)
        env = FinderStopSimulationEnvironment(TOKEN, adapter, binding)
        self.addCleanup(env.close)
        gateway = p15a.BlockingGateway(blocked=blocked)
        self.addCleanup(gateway.close)
        for command in blocked:
            self.addCleanup(gateway.release, command)
        forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1',
                                             gateway.port, timeout=5.0)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = usb_link.DeviceStore(os.path.join(temp.name, 'usb_devices.json'))
        store.add(DEVICE_ID, 'Phase15B simulator', SECRET)
        transport = transport or p15a.ScriptedSerialTransport('priority-serial')
        self.addCleanup(transport.resume_reads)
        logs = []
        relay = usb_link.UsbLinkRelay(
            transport, forwarder, store,
            reopen=reopen,
            finder_stop_channel=env.channel,
            log=lambda name, **kwargs: logs.append((name, dict(kwargs))))
        self.addCleanup(relay.stop)
        relay.start()
        return relay, env, mount, adapter, app, simulated, gateway, transport, logs

    def _bind_capability(self, relay, transport, env, seq=2):
        """Phase 15R2: bind the explicit simulation channel to this
        connection by the real signed challenge/announcement exchange
        (host.diagnostics with finder_sim_challenge).  Returns the signed
        capability dict from the relay reply."""
        channel = env.channel
        epoch = relay._transport_epoch
        key = channel.finder_sim_connection_key(epoch)
        challenge = {'version': 1, 'seq': seq, 'link_generation': 1,
                     'device_id': DEVICE_ID, 'session_id': SESSION_ID,
                     'transport_epoch': epoch, 'nonce': 'ab' * 16,
                     'request_key': key}
        transport.feed(request_frame(seq, 'host.diagnostics',
                                     {'finder_sim_challenge': challenge}))
        frames = self._wait_responses(transport, 99, timeout=1e9) if False else None
        deadline = time.monotonic() + 3.0
        frame = None
        while time.monotonic() < deadline:
            for item in decode_responses(transport):
                if item['seq'] == seq and isinstance(item.get('body'), dict):
                    body = item['body']
                    if isinstance(body.get('body'), dict) and \
                            'result' in body.get('body', {}) and \
                            'protocol_version' in body['body']['result']:
                        frame = item
                        break
            if frame is not None:
                break
            time.sleep(0.01)
        self.assertIsNotNone(frame, 'capability challenge reply missing')
        return frame['body']['body']['result'].get('finder_sim')

    def _stop_params(self, env=None, stop_id='ab' * 16, session_id=SESSION_ID,
                     link_generation=3, extra=None):
        params = {'stop_id': stop_id, 'device_id': DEVICE_ID,
                  'session_id': session_id,
                  'link_generation': link_generation,
                  'finder_sim_version': 1,
                  'finder_sim_request': (env.channel.bound_request_key()
                                         if env is not None else
                                         'cd' * 16)}
        if extra:
            params.update(extra)
        return params

    def _wait_responses(self, transport, count, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frames = decode_responses(transport)
            if len(frames) >= count:
                return frames
            time.sleep(0.01)
        return decode_responses(transport)

    def _wait_for_seqs(self, transport, seqs, timeout=3.0):
        deadline = time.monotonic() + timeout
        wanted = set(seqs)
        frames = {}
        while time.monotonic() < deadline:
            frames = {item['seq']: item for item in decode_responses(transport)}
            if wanted <= set(frames):
                return frames
            time.sleep(0.01)
        return frames

    def _reply_seq(self, transport, seq, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in decode_responses(transport):
                if item['seq'] == seq:
                    return item
            time.sleep(0.01)
        return None

    def _wait_log(self, logs, name, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(item[0] == name for item in logs):
                return True
            time.sleep(0.01)
        return any(item[0] == name for item in logs)

    def test_vertical_stop_reaches_mount_before_blocked_ordinary_request_releases(self):
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        (relay, env, mount, adapter, _app, simulated, gateway,
         transport, _logs) = self._setup_priority(mount=mount,
                                                  blocked=('camera.get',))
        events = []
        # HELLO reply carries the per-relay session binding the STOP echoes.
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'sim'}).encode()
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 9, hello_body))
        frames = self._wait_responses(transport, 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]['seq'], 9)
        self.assertEqual(frames[0]['body']['session_id'], SESSION_ID)
        events.append({'event': 'hello_reply_session_matched',
                       'at': time.monotonic()})
        # Phase 15R2: capability bound via the signed challenge before the
        # queue saturates; STOP then does not depend on diagnostics.
        capability = self._bind_capability(relay, transport, env, seq=2)
        self.assertEqual((capability['stop'], capability['sync']),
                         (True, False))

        ordinary_fed = time.monotonic()
        transport.feed(request_frame(50, 'camera.get'))
        self.assertTrue(gateway.wait_entered('camera.get'))
        ordinary_entered = time.monotonic()
        events.append({'event': 'ordinary_http_entered', 'at': ordinary_entered})
        self.assertEqual(mount.stop_calls, 0)
        self.assertFalse(gateway.wait_event('http_reply', 'camera.get',
                                            timeout=0.05))

        stop_fed = time.monotonic()
        transport.feed(request_frame(
            51, 'finder.stop', self._stop_params(env, stop_id='51' * 16,
                                                 link_generation=1)))
        events.append({'event': 'stop_request_fed', 'at': stop_fed})
        deadline = time.monotonic() + 3.0
        while mount.stop_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(mount.stop_calls, 1)
        native_events = mount.native_events()
        stop_event = [item for item in native_events
                      if item['kind'] == 'method' and item['name'] == 'Stop'][0]
        stop_native_entered = stop_event['at']
        events.append({'event': 'stop_native_entered', 'at': stop_native_entered})
        # Barrier is still closed when the native Stop has already run.
        self.assertFalse(gateway.wait_event('http_reply', 'camera.get',
                                            timeout=0.05))
        self.assertEqual(gateway.commands(), ['camera.get'])
        self.assertLess(ordinary_entered, stop_native_entered)

        stop_frames = []
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            stop_frames = [item for item in decode_responses(transport)
                           if item['seq'] == 51]
            if stop_frames:
                break
            time.sleep(0.01)
        self.assertEqual(len(stop_frames), 1)
        stop_reply = stop_frames[0]['body']
        self.assertEqual(stop_reply['status'], 200)
        result = stop_reply['body']['result']
        self.assertTrue(result['accepted'])
        self.assertTrue(result['stopped'])
        self.assertEqual(result['state'], 'stopped')
        self.assertEqual(result['stop_id'], '51' * 16)
        self.assertEqual(result['session_id'], SESSION_ID)
        stop_reply_at = time.monotonic()
        events.append({'event': 'stop_response_received_while_ordinary_blocked',
                       'at': stop_reply_at})
        self.assertFalse(gateway.wait_event('http_reply', 'camera.get',
                                            timeout=0.05))

        release_at = time.monotonic()
        gateway.release('camera.get')
        events.append({'event': 'ordinary_barrier_release', 'at': release_at})
        by_seq = self._wait_for_seqs(transport, {50, 51})
        self.assertTrue({50, 51} <= set(by_seq), sorted(by_seq))
        self.assertEqual(by_seq[50]['body']['status'], 200)
        self.assertEqual(by_seq[50]['body']['body']['result']['sim_command'],
                         'camera.get')
        ordinary_reply_at = time.monotonic()
        events.append({'event': 'ordinary_response_received', 'at': ordinary_reply_at})
        self.assertLess(stop_reply_at, release_at)
        self.assertLess(stop_native_entered, release_at)

        # Next ordinary request works after the STOP-owned priority path.
        transport.feed(request_frame(52, 'scope.status'))
        by_seq = self._wait_for_seqs(transport, {50, 51, 52})
        self.assertTrue({50, 51, 52} <= set(by_seq), sorted(by_seq))
        self.assertEqual(by_seq[52]['body']['status'], 200)
        events.append({'event': 'next_ordinary_response', 'at': time.monotonic()})
        write_evidence('vertical_stop_preemption.json', {
            'samples': 1,
            'ordinary_first': True,
            'ordinary_gateway_entered_at': ordinary_entered,
            'stop_request_fed_at': stop_fed,
            'stop_native_entered_at': stop_native_entered,
            'stop_response_received_at': stop_reply_at,
            'ordinary_barrier_release_at': release_at,
            'ordinary_response_received_at': ordinary_reply_at,
            'ordinary_entered_to_stop_native_ms':
                round((stop_native_entered - ordinary_entered) * 1000, 3),
            'stop_fed_to_native_ms':
                round((stop_native_entered - stop_fed) * 1000, 3),
            'stop_native_before_ordinary_release':
                bool(stop_native_entered < release_at),
            'stop_reply_while_ordinary_blocked': True,
            'mount_stop_calls': mount.stop_calls,
            'gateway_commands': gateway.commands(),
            'response_seqs': sorted(by_seq),
            'stop_result': {k: result.get(k) for k in
                            ('stop_id', 'accepted', 'stopped', 'state',
                             'reason', 'pending_sync_cancelled')},
            'events': events,
        })

    def test_priority_relay_rejects_extra_fields_wrong_session_and_default_relay(self):
        mount = p15a.Phase15FakeMount(tracking=True, slewing=False)
        (relay, env, mount, adapter, _app, _sim, gateway,
         transport, _logs) = self._setup_priority(mount=mount, blocked=())
        # Phase 15R2: the explicit channel is bound by the signed challenge.
        capability = self._bind_capability(relay, transport, env, seq=2)
        self.assertEqual(capability['stop'], True)
        # Extra forbidden priority field must be rejected before Stop.
        transport.feed(request_frame(
            60, 'finder.stop', self._stop_params(
                env, stop_id='60' * 16, extra={'priority': 1})))
        reply = self._reply_seq(transport, 60)
        self.assertIsNotNone(reply)
        self.assertEqual(reply['body']['status'], 403)
        self.assertEqual(mount.stop_calls, 0)
        # Wrong session binding must be rejected before Stop.
        transport.feed(request_frame(
            61, 'finder.stop', self._stop_params(env, stop_id='61' * 16,
                                                 session_id='f' * 32)))
        reply = self._reply_seq(transport, 61)
        self.assertIsNotNone(reply)
        self.assertEqual(reply['body']['status'], 403)
        self.assertEqual(mount.stop_calls, 0)
        # Missing/foreign capability binding key is rejected before Stop.
        transport.feed(request_frame(
            63, 'finder.stop', self._stop_params(
                env, stop_id='63' * 16, extra={'finder_sim_request': 'ee' * 16})))
        reply = self._reply_seq(transport, 63)
        self.assertIsNotNone(reply)
        self.assertEqual(reply['body']['status'], 403)
        self.assertEqual(mount.stop_calls, 0)
        # The valid request still succeeds afterwards.
        transport.feed(request_frame(
            62, 'finder.stop', self._stop_params(env, stop_id='62' * 16)))
        reply = self._reply_seq(transport, 62)
        self.assertIsNotNone(reply)
        self.assertEqual(reply['body']['status'], 200)
        self.assertTrue(reply['body']['body']['result']['accepted'])
        self.assertEqual(mount.stop_calls, 1)

        # Default relay (no simulation channel) refuses finder.stop entirely.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = usb_link.DeviceStore(os.path.join(temp.name, 'devices.json'))
        store.add(DEVICE_ID, 'default relay', SECRET)
        default_gateway = p15a.BlockingGateway()
        self.addCleanup(default_gateway.close)
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1',
                                             default_gateway.port, timeout=2.0)
        default_transport = p15a.ScriptedSerialTransport('default-relay')
        default_relay = usb_link.UsbLinkRelay(default_transport, forwarder, store)
        self.addCleanup(default_relay.stop)
        default_relay.start()
        default_transport.feed(request_frame(
            70, 'finder.stop', self._stop_params(stop_id='70' * 16)))
        frames = self._wait_responses(default_transport, 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]['body']['status'], 403)
        self.assertEqual(default_gateway.commands(), [])
        self.assertEqual(mount.stop_calls, 1)
        write_evidence('relay_rejection.json', {
            'extra_priority_status': 403,
            'wrong_session_status': 403,
            'foreign_binding_key_status': 403,
            'valid_after_reject_status': 200,
            'default_relay_status': frames[0]['body']['status'],
            'default_gateway_commands': default_gateway.commands(),
            'mount_stop_calls': mount.stop_calls,
        })

    def test_stale_stop_worker_after_reconnect_never_writes_new_session_or_resends(self):
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        first_transport = p15a.ScriptedSerialTransport('first')
        second_transport = p15a.ScriptedSerialTransport('second')
        self.addCleanup(second_transport.resume_reads)
        (relay, env, mount, adapter, _app, _sim, _gateway,
         transport, logs2) = self._setup_priority(
            mount=mount, blocked=(), transport=first_transport,
            reopen=lambda: second_transport)
        original = env.channel.forward_stop
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(params, timeout=None):
            entered.set()
            if not release.wait(3.0):
                raise RuntimeError('delayed stop timeout')
            return original(params, timeout=timeout)

        env.channel.forward_stop = delayed
        capability = self._bind_capability(relay, first_transport, env, seq=2)
        self.assertEqual(capability['stop'], True)
        first_transport.feed(request_frame(
            80, 'finder.stop', self._stop_params(env, stop_id='80' * 16)))
        self.assertTrue(entered.wait(2.0))
        first_transport.feed(('error', OSError('simulated USB unplug')))
        self.assertTrue(self._wait_log(logs2, 'usb_link_reopened'))
        release.set()
        self.assertTrue(self._wait_log(logs2, 'usb_link_stale_response'))
        time.sleep(0.1)
        self.assertEqual(second_transport.writes, [])
        self.assertEqual(mount.stop_calls, 1)
        stale_frames = decode_responses(second_transport)
        self.assertEqual(stale_frames, [])
        # After reconnect the old binding is invalid: a STOP without a new
        # signed binding is refused and writes nothing (zero replay).
        second_transport.feed(request_frame(
            81, 'finder.stop', self._stop_params(stop_id='81' * 16,
                                                 link_generation=2)))
        frames = self._wait_responses(second_transport, 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]['seq'], 81)
        self.assertEqual(frames[0]['body']['status'], 403)
        self.assertEqual(mount.stop_calls, 1)
        # A fresh binding + request on the new link works (no auto replay).
        capability2 = self._bind_capability(relay, second_transport, env,
                                            seq=3)
        self.assertEqual(capability2['stop'], True)
        self.assertNotEqual(capability2['request_key'],
                            capability['request_key'])
        second_transport.feed(request_frame(
            82, 'finder.stop', self._stop_params(env, stop_id='82' * 16,
                                                 link_generation=2)))
        frames = self._wait_responses(second_transport, 3)
        fresh = [f for f in frames if f['seq'] == 82]
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]['seq'], 82)
        self.assertEqual(fresh[0]['body']['status'], 200)
        self.assertTrue(fresh[0]['body']['body']['result']['accepted'])
        self.assertEqual(mount.stop_calls, 2)
        self.assertTrue(any(name == 'usb_link_stale_response'
                            for name, _kw in logs2))
        write_evidence('relay_stale_reconnect.json', {
            'logs': [name for name, _kw in logs2],
            'stale_seconds_transport_writes': len(second_transport.writes),
            'mount_stop_calls_after_stale': 1,
            'mount_stop_calls_after_fresh': mount.stop_calls,
            'fresh_response_seq': fresh[0]['seq'],
            'refused_unbound_after_reconnect_status': 403,
            'rebound_key_changed': capability2['request_key'] != capability['request_key'],
            'no_automatic_resend': True,
        })

    def test_bounded_outbox_prioritizes_stop_response_at_next_write_boundary(self):
        # Phase 15R2: let the signed capability exchange write (HELLO reply +
        # capability reply = 2 frames), then block the writer on the next.
        transport = BlockingWriteSerial(hold_after=2)
        mount = p15a.Phase15FakeMount(tracking=True, slewing=True)
        (relay, env, mount, adapter, _app, _sim, _gateway,
         _transport, logs) = self._setup_priority(mount=mount, blocked=(),
                                                  transport=transport)
        capability = self._bind_capability(relay, transport, env, seq=2)
        self.assertEqual(capability['stop'], True)
        hello_body = json.dumps({'device_id': DEVICE_ID, 'fw': 'sim'}).encode()
        transport.feed(usb_link.encode_frame(usb_link.FRAME_HELLO, 1, hello_body))
        # The HELLO reply is the second allowed write; the following HELLO
        # flood blocks the writer on its next write.
        for seq in range(2, 42):
            transport.feed(usb_link.encode_frame(
                usb_link.FRAME_HELLO, seq, hello_body))
        self.assertTrue(transport.write_entered.wait(2.0))
        self.assertTrue(self._wait_log(logs, 'usb_link_outbox_full', timeout=3.0))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with relay._lock:
                outbox_len = len(relay._outbox)
            if outbox_len >= usb_link.PRIORITY_OUTBOX_MAX:
                break
            time.sleep(0.01)
        with relay._lock:
            self.assertLessEqual(len(relay._outbox),
                                 usb_link.PRIORITY_OUTBOX_MAX)
            self.assertIn('usb_link_outbox_full',
                          [name for name, _kw in logs])
        transport.feed(request_frame(
            100, 'finder.stop', self._stop_params(
                env, stop_id='100'.ljust(32, 'a'), link_generation=1)))
        deadline = time.monotonic() + 3.0
        while mount.stop_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(mount.stop_calls, 1)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with relay._lock:
                if len(relay._priority_outbox) >= 1:
                    break
            time.sleep(0.01)
        with relay._lock:
            self.assertEqual(len(relay._priority_outbox), 1)
            self.assertLessEqual(len(relay._outbox),
                                 usb_link.PRIORITY_OUTBOX_MAX)
        transport.release.set()
        deadline = time.monotonic() + 3.0
        frames = []
        while time.monotonic() < deadline:
            frames = decode_responses(transport)
            if any(item['seq'] == 100 for item in frames):
                break
            time.sleep(0.01)
        # Frames decoded so far: capability reply (seq 2), HELLO reply
        # (seq 1), the one ordinary HELLO reply the writer had already
        # popped when it blocked, then the priority STOP reply (seq 100)
        # written before the remaining queued ordinary HELLO replies.
        seqs = [item['seq'] for item in frames]
        self.assertEqual(seqs[:2], [2, 1])
        self.assertIn(100, seqs)
        self.assertLessEqual(seqs.index(100), 3,
                             'STOP reply must precede the queued ordinary backlog')
        self.assertGreater(len(seqs), 4,
                           'queued ordinary replies follow the priority STOP reply')
        stop_reply = [item for item in frames if item['seq'] == 100][0]
        self.assertEqual(stop_reply['body']['status'], 200)
        self.assertTrue(stop_reply['body']['body']['result']['accepted'])
        self.assertEqual(stop_reply['body']['body']['result']['stop_id'],
                         '100'.ljust(32, 'a'))
        write_evidence('relay_outbox_priority.json', {
            'ordinary_outbox_max': usb_link.PRIORITY_OUTBOX_MAX,
            'priority_outbox_max': usb_link.PRIORITY_OUTBOX_PRIORITY_MAX,
            'first_decoded_seq': frames[0]['seq'],
            'second_decoded_seq': frames[1]['seq'],
            'stop_reply_index': seqs.index(100),
            'stop_before_queued_ordinary_after_blocked_frame': True,
            'outbox_full_logged': True,
            'decoded_frame_count': len(frames),
            'logs': [name for name, _kw in logs],
        })


class Phase15BFirmwareStaticAndHostTests(unittest.TestCase):
    def read_main(self, name):
        return (MAIN / name).read_text(encoding='utf-8')

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_finder_stop_pure_c_state_and_touch_policy(self):
        cc = _host_cc()
        if cc is None:
            self.skipTest('no host C compiler available')
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'test_finder_stop'
            cmd = [cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                   '-I', str(MAIN), str(MAIN / 'finder_stop.c'),
                   str(FW / 'host_tests' / 'test_finder_stop.c'),
                   '-o', str(exe)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('finder_stop: all checks passed', run.stdout)
        src = self.read_main('finder_stop.c')
        for forbidden in ('malloc', 'free(', 'heap_caps_', 'xSemaphore',
                          'tinyusb', 'mbedtls', 'lv_'):
            self.assertNotIn(forbidden, src)

    def test_sim_switch_is_opt_in_and_default_task_count_is_unchanged(self):
        kconfig = self.read_main('Kconfig.projbuild')
        self.assertRegex(
            kconfig,
            r'config TOUCHUI_FINDER_SIM_STOP[\s\S]*?default n')
        cfg = self.read_main('finder_config.h')
        self.assertIn('CONFIG_TOUCHUI_FINDER_SIM_STOP', cfg)
        self.assertIn('#define FINDER_SIM_STOP_ENABLED', cfg)
        self.assertIn('#define FINDER_STOP_BTN_X        510', cfg)
        self.assertIn('#define FINDER_STOP_BTN_Y        2', cfg)
        self.assertIn('#define FINDER_STOP_BTN_W        180', cfg)
        # Phase 15R1 SIM trial geometry: 180x80 block at (510,2).
        self.assertIn('#define FINDER_STOP_BTN_H        80', cfg)
        cmake = self.read_main('CMakeLists.txt')
        self.assertIn('"finder_stop.c"', cmake)
        main_c = self.read_main('main.c')
        # Phase 15R1 SIM build adds exactly one key-scan task guarded by
        # FINDER_SIM_STOP_ENABLED; the default (SIM off) keeps 2 tasks.
        # The guarded block is the #if FINDER_SIM_STOP_ENABLED region that
        # contains the stop_scan_tick creation (its #else/#endif balance is
        # counted, not the first #endif, because the block has nested #if).
        creates = (main_c.count('xTaskCreate(') +
                   main_c.count('xTaskCreateWithCaps('))
        self.assertEqual(creates, 3)
        scan_at = main_c.index('xTaskCreate(stop_scan_tick, "finder_stop_scan",')
        guard_at = main_c.rindex('#if FINDER_SIM_STOP_ENABLED', 0, scan_at)
        depth = 0
        end_at = None
        for m in re.finditer(r'^#(if|endif)\b.*$', main_c[guard_at:], re.M):
            if m.group(1) == 'if':
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    end_at = guard_at + m.start()
                    break
        self.assertIsNotNone(end_at)
        self.assertGreater(end_at, scan_at)
        default_creates = (main_c[:guard_at] + main_c[end_at:])
        self.assertEqual(default_creates.count('xTaskCreate(') +
                         default_creates.count('xTaskCreateWithCaps('), 2)
        # the default (SIM off) build also has no second LVGL timer
        self.assertEqual(default_creates.count('lv_timer_create('), 1)
        self.assertNotIn('xTaskCreate(usb_link_stop_task', main_c)

    def test_firmware_stop_path_uses_priority_tx_and_no_request_lock(self):
        usb_c = self.read_main('usb_link.c')
        usb_h = self.read_main('usb_link.h')
        for token in ('bool usb_link_stop_press(void);',
                      'bool usb_link_stop_active(void);',
                      'bool usb_link_stop_available(void);',
                      'void usb_link_stop_status(usb_link_stop_status_t *out);',
                      'void usb_link_stop_ui_observed(uint32_t generation);'):
            self.assertIn(token, usb_h)
        stop_src = self.section(
            usb_c, '#if FINDER_SIM_STOP_ENABLED\n\nstatic int64_t stop_now_ms(void)',
            '#else /* !FINDER_SIM_STOP_ENABLED */')
        self.assertNotIn('s_req_lock', stop_src)
        self.assertNotIn('xQueueSendToFront', stop_src)
        self.assertNotIn('portMAX_DELAY);\n            vTaskDelay', stop_src)
        self.assertIn('usb_link_stop_handle_response', stop_src)
        self.assertIn('send_frame(LINK_TYPE_REQ, seq, 0,', stop_src)
        self.assertIn('true, true)', stop_src)
        # Phase 15R3: the STOP task judges at the absolute deadline; the
        # wait loop still computes the remaining time from stop_now_ms().
        self.assertIn('finder_stop_timeout(&s_stop_ctx,\n                                              s_stop_ctx.deadline_ms)', stop_src)
        self.assertIn('remain = s_stop_ctx.deadline_ms - now;', stop_src)
        self.assertIn('FINDER_STOP_TIMEOUT_MS', stop_src)
        task = self.section(usb_c,
                            'static void usb_link_stop_task(void *arg)\n{\n',
                            '#else /* !FINDER_SIM_STOP_ENABLED */')
        # Phase 15R2: the STOP task builds the bound request (capability
        # version + per-connection request key) with the _ex formatter.
        self.assertIn('finder_stop_format_request_ex(', task)
        self.assertNotIn('s_req_lock', task)
        handle = self.section(usb_c, 'static void handle_payload(',
                              'static void link_task(')
        self.assertIn('usb_link_stop_handle_response(type, seq, frame_authenticated,',
                      handle)
        self.assertIn('frame_authenticated = true;', handle)
        start = self.section(usb_c, 'esp_err_t usb_link_start(void)',
                             'esp_err_t usb_link_request(')
        self.assertIn('xTaskCreateStatic(usb_link_stop_task', start)
        self.assertIn('s_stop_task_handle == NULL', start)
        self.assertIn('s_tx_lock = xSemaphoreCreateMutexStatic(&s_tx_lock_storage);',
                      start)
        self.assertIn('s_seq_lock = xSemaphoreCreateMutexStatic(&s_seq_lock_storage);',
                      start)
        # TX arbitration wraps complete send_frame (HELLO + ordinary + STOP)
        # and prioritizes a waiting STOP between frames, never mid-COBS frame.
        send = self.section(usb_c, 'static void tx_release(bool priority)',
                            '/* ---- NVS identity ---- */')
        self.assertIn('finder_stop_tx_request_priority(&s_tx_gate);', send)
        self.assertIn('finder_stop_tx_complete_priority(&s_tx_gate);', send)
        self.assertIn('if (!finder_stop_tx_ordinary_allowed(&s_tx_gate)) {',
                      send)
        self.assertIn('xSemaphoreTake(s_tx_lock, portMAX_DELAY);', send)
        self.assertIn('tx_release(priority);', send)
        self.assertIn('while (offset < encoded_len) {', send)
        self.assertIn('(void)send_frame(LINK_TYPE_HELLO, seq, 0, (const uint8_t *)body, strlen(body), false, false);',
                      usb_c)
        self.assertIn('uint16_t alloc_seq(void)', usb_c)
        self.assertIn('s_seq_recent', usb_c)
        # Default stubs remain no-op/false without the SIM switch.
        stubs = usb_c[usb_c.index('#else /* !FINDER_SIM_STOP_ENABLED */'):
                      usb_c.index('/* ---- inbound frames ---- */')]
        self.assertIn('bool usb_link_stop_press(void) { return false; }', stubs)
        self.assertIn('bool usb_link_stop_active(void) { return false; }', stubs)

    def test_stop_reuses_16k_response_boundary_and_bounded_static_budget(self):
        usb_h = self.read_main('usb_link.h')
        usb_c = self.read_main('usb_link.c')
        cmake = self.read_main('CMakeLists.txt')
        self.assertIn('#define LINK_RESP_BODY_MAX 16384', usb_h)
        self.assertIn('#define LINK_RESPONSE_SLOTS 17', usb_h)
        self.assertIn('if(CONFIG_TOUCHUI_FINDER_SIM_STOP)', cmake)
        self.assertIn('list(APPEND TOUCHUI_FINDER_SRCS "finder_stop.c")', cmake)
        stop_src = self.section(
            usb_c, '#if FINDER_SIM_STOP_ENABLED\n\nstatic int64_t stop_now_ms(void)',
            '#else /* !FINDER_SIM_STOP_ENABLED */')
        # STOP uses only small fixed buffers/static sync objects; it neither
        # allocates a second response pool nor touches UI response slots.
        for forbidden in ('malloc(', 'calloc(', 'realloc(', 'heap_caps_',
                          'LINK_RESPONSE_SLOTS', 'usb_link_response_buffer'):
            self.assertNotIn(forbidden, stop_src)
        for token in ('static char s_stop_json[768];',
                      'static uint8_t s_stop_body[896];',
                      'static StackType_t s_stop_task_stack[FINDER_STOP_TASK_STACK_BYTES];',
                      'static StaticTask_t s_stop_task_tcb;',
                      'static StaticSemaphore_t s_stop_lock_storage;',
                      'static StaticSemaphore_t s_stop_sem_storage;',
                      'static StaticSemaphore_t s_stop_done_storage;'):
            self.assertIn(token, usb_c)
        handle = self.section(usb_c, 'static void handle_payload(',
                              'static void link_task(')
        self.assertLess(handle.index('if (s_rx_text == NULL || body_len >= LINK_RESP_BODY_MAX)'),
                        handle.index('usb_link_stop_handle_response(type, seq, frame_authenticated,'))
        # SIM-only task: fixed 4096-byte stack, lower priority than the link
        # task; default compile gate excludes finder_stop.c from CMake.
        cfg = self.read_main('finder_config.h')
        self.assertIn('#define FINDER_STOP_TASK_STACK_BYTES 4096', cfg)
        start = self.section(usb_c, 'esp_err_t usb_link_start(void)',
                             'esp_err_t usb_link_request(')
        self.assertIn('xTaskCreateStatic(usb_link_stop_task, "finder_stop",',
                      usb_c)
        self.assertIn('FINDER_STOP_TASK_STACK_BYTES, NULL, 7,', usb_c)
        self.assertIn('s_stop_task_handle == NULL', start)

    def test_main_stop_button_visibility_state_and_pause_wiring(self):
        main_c = self.read_main('main.c')
        # Phase 15R1: the single shared judgement (finder_stop.c) owns the
        # visibility/result label and the touch latch; main.c delivers raw
        # contacts through stop_touch_deliver -> stop_button_trigger(count).
        for token in ('"SIM ONLY"', 'lv_layer_top()', 'build_stop_controls',
                      'finder_stop_touch_update_gated', 'finder_stop_touch_reset',
                      'finder_stop_view_eval(&g_stop_in, &g_stop_view)',
                      'lv_label_set_text(g_stop_status_label, g_stop_view.label)',
                      'finder_stop_press_judge(blockers, count)',
                      'stop_touch_deliver(', 'stop_button_trigger(count)',
                      'stop_invalidate_local_projection',
                      'usb_link_stop_press', 'usb_link_stop_active',
                      'usb_link_stop_ui_observed'):
            self.assertIn(token, main_c)
        self.assertNotIn('finder_stop_state_label', main_c)
        build = self.section(main_c, 'static void build_ui(void)',
                             'static void update_ui(')
        self.assertIn('build_stop_controls();', build)
        self.assertLess(build.index('build_sleep_overlay();'),
                        build.index('build_stop_controls();'))
        ui = self.section(
            main_c, '#if FINDER_SIM_STOP_ENABLED\n/* ---- Phase 15R1 shared STOP interaction judgement',
            '#endif\n\nstatic void build_ui(void)')
        ui = ui[ui.index('static void build_stop_controls(void)'):]
        for token in ('lv_button_create(lv_layer_top())', '"SIM ONLY"',
                      '"STOP"', 'finder_stop_touch_reset',
                      'lv_obj_move_foreground(g_stop_btn)', 'stop_invalidate_local_projection',
                      'lock_clear_position_locked(&s_state.lock)',
                      's_state.lock.seq++', 's_overlay_epoch++',
                      's_state.overlay_valid = false', 's_state.target_n = 0',
                      's_preview_force_gen++', 'usb_link_stop_press',
                      'usb_link_stop_ui_observed'):
            self.assertIn(token, ui)
        self.assertNotIn('target_lock_clear()', ui)
        self.assertNotIn('mount.tracking', ui)
        touch = self.section(main_c, '/* ---- touch gesture state machine',
                             '/* ---- auto screen off')
        self.assertIn('stop_touch_deliver(stop_n, stop_xs, stop_ys, false);',
                      touch)
        self.assertIn('bool stop_consume = g_stop_dr.consume_gesture || '
                      'stop_quick;', touch)
        self.assertIn('if (!stop_consume)', touch)
        # Single trigger entry with the contact count (Phase 15R1).
        self.assertIn('static finder_stop_press_result_t stop_button_trigger(int count)',
                      main_c)
        # The touch block delivers through stop_touch_deliver (which calls
        # stop_button_trigger(count) once per trigger edge); no second
        # trigger call exists in the touch block itself.
        self.assertNotIn('stop_button_trigger(', touch)
        self.assertIn('(void)stop_button_trigger(count);', main_c)
        self.assertNotIn('(void)stop_button_trigger();', main_c)
        # Wake swallow resets the STOP touch latch (anti-mistouch).
        wake = touch[touch.index('} else if (g_wake_swallow) {'):
                     touch.index('} else {\n            if (count > 0)')]
        self.assertIn('finder_stop_touch_reset(&g_stop_touch);', wake)
        allowed = self.section(main_c, 'static bool preview_point_allowed(int x, int y)',
                               'static void alignment_page_open_cb')
        # Preview gestures stay out of the visible STOP rectangle through the
        # same shared hit test (g_stop_in carries X/Y/W/H from finder_config.h).
        self.assertIn('finder_stop_hit_test(&g_stop_in', allowed)
        self.assertIn('return false;', allowed)
        self.assertIn('g_stop_in.x = FINDER_STOP_BTN_X;', main_c)
        self.assertIn('g_stop_in.y = FINDER_STOP_BTN_Y;', main_c)
        self.assertIn('g_stop_in.w = FINDER_STOP_BTN_W;', main_c)
        self.assertIn('g_stop_in.h = FINDER_STOP_BTN_H;', main_c)
        preview = self.section(main_c, 'static void preview_task',
                               '/* ---------- UI ---------- */')
        self.assertIn('if (usb_link_stop_active())', preview)
        self.assertIn('Pause new preview requests while STOP is in flight', preview)
        cmd = self.section(main_c, 'static void cmd_task(',
                           'static void preview_task(')
        self.assertIn('if (usb_link_stop_active())', cmd)
        self.assertIn('Solve Assist', cmd)
        self.assertLess(cmd.index('poll_solve_assist_once();'),
                        cmd.index('if (usb_link_stop_active())'))
        # No prohibited device-side movement commands were introduced.
        blob = main_c + self.read_main('usb_link.c')
        for forbidden in ('mount.goto', 'mount.sync', 'mount.tracking',
                          'mount.jog', 'mount.stop', 'mount.connect',
                          'mount.disconnect', 'focuser.move', 'focuser.stop'):
            self.assertNotIn(forbidden, blob)


if __name__ == '__main__':
    unittest.main()
