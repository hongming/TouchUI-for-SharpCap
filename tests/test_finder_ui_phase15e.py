"""Phase 15E L1 simulation tests: explicit Solve & Sync + protected SyncTo.

All tests are in-process isolated simulation: in-memory serial/iUSB frames,
isolated loopback HTTP servers on ephemeral ports, fake Dispatcher, fake
camera/solver/provider/mapping, and the recording Phase 15A fake ASCOM mount.
No real serial port, existing service, camera, mount, setup/profile, NVS,
credential or device is touched.
"""
import copy
import json
import math
import os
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
import bridge.finder_sync as finder_sync
import bridge.main_axis as main_axis
import bridge.usb_link as usb_link
from bridge.core import BridgeError

TOKEN = 'phase15e-sim-token-0123456789abcdef'
DEVICE_ID = 'phase15e-sim-device-0001'
SECRET = b'\x6c' * 32
SESSION_ID = 'e' * 32
EVIDENCE_DIR = os.environ.get('PHASE15E_EVIDENCE_DIR')
OP_ID = 'ab' * 16
OP_ID_2 = 'cd' * 16
INTENT_ID = 'ef' * 16
SOLUTION_ID = 'sol-15e-1'
_EVIDENCE = {}


def write_evidence(name, payload):
    if not EVIDENCE_DIR:
        return
    directory = Path(EVIDENCE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / name, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write('\n')


def prepare_data(**overrides):
    data = {
        'job_id': 'job-15e-1',
        'ra_hours': 7.956958062373855,
        'dec_deg': 29.84842999592012,
        'epoch': 'J2000',
        'preview': {
            'profile_id': 'default', 'profile_name': 'Default',
            'mount_name': 'Phase15E Sim Mount',
            'solve_age_seconds': 1.25,
        },
        'solve_age_seconds': 1.25,
        'solve_expires_in_seconds': 88.0,
        'binding': {
            'camera_id': 'sim-camera', 'camera_device_id': 'sim-device',
            'connection_generation': 3, 'geometry_key': 'geom-1',
            'wcs_digest': 'wcs-1', 'profile_id': 'default',
            'optics_generation': 5, 'calibration_digest': 'cal-1',
            'mount_binding': {'device_key': 'mount-1',
                              'mount_generation': 2},
            'write_generation': 0, 'stop_serial': 0,
        },
    }
    data.update(overrides)
    return data


def make_authority(clock=None, token_factory=None):
    calls = {'clock': clock or [100.0]}

    def current():
        return calls['clock'][0]

    ids = [INTENT_ID, '12' * 16, '34' * 16, '56' * 16]
    state = {'next': 0}

    def token():
        value = ids[state['next'] % len(ids)]
        state['next'] += 1
        return value

    authority = finder_sync.FinderSyncAuthority(
        {'device_id': DEVICE_ID, 'session_id': SESSION_ID},
        clock=current, token_factory=token_factory or token)
    return authority, calls['clock']


class Phase15EProtocolTests(unittest.TestCase):
    def test_strict_parameter_shapes_and_default_closed_surfaces(self):
        # Phase 15R2: every Finder Sync request carries the capability
        # binding (finder_sim_version + finder_sim_request, 32 hex).
        bind = {'finder_sim_version': 1, 'finder_sim_request': 'a1' * 16}
        prepare = dict({'solution_id': SOLUTION_ID, 'operation_id': OP_ID}, **bind)
        confirm = dict({'intent_id': INTENT_ID, 'operation_id': OP_ID}, **bind)
        cancel_i = dict({'intent_id': INTENT_ID, 'operation_id': OP_ID}, **bind)
        cancel_s = dict({'solution_id': SOLUTION_ID, 'operation_id': OP_ID}, **bind)
        status = dict({'operation_id': OP_ID}, **bind)
        self.assertEqual(finder_sync.validate_prepare_params(prepare), prepare)
        self.assertEqual(finder_sync.validate_confirm_params(confirm), confirm)
        self.assertEqual(finder_sync.validate_cancel_params(cancel_i), cancel_i)
        self.assertEqual(finder_sync.validate_cancel_params(cancel_s), cancel_s)
        self.assertEqual(finder_sync.validate_status_params(status), status)
        self.assertEqual(finder_sync.parse_sync_document(
            {'command': finder_sync.FINDER_SYNC_PREPARE_COMMAND,
             'params': prepare}),
            (finder_sync.FINDER_SYNC_PREPARE_COMMAND, prepare))

        bad_prepare = [
            dict(prepare, ra_hours=7.9), dict(prepare, dec_deg=29.8),
            dict(prepare, mount='sim'), dict(prepare, device_id=DEVICE_ID),
            dict(prepare, session_id=SESSION_ID), dict(prepare, sim=True),
            dict(prepare, trusted=True), dict(prepare, source='test'),
            dict(prepare, priority=1), {'solution_id': SOLUTION_ID},
            # Phase 15R2 binding field shape is exact and mandatory.
            {k: v for k, v in prepare.items() if k != 'finder_sim_version'},
            {k: v for k, v in prepare.items() if k != 'finder_sim_request'},
            dict(prepare, finder_sim_version=2),
            dict(prepare, finder_sim_version='1'),
            dict(prepare, finder_sim_version=True),
            dict(prepare, finder_sim_request='A1' * 16),
            dict(prepare, finder_sim_request='a1' * 15),
            dict(prepare, finder_sim_request=None),
            dict(prepare, solution_id=''), dict(prepare, solution_id='bad id'),
            dict(prepare, solution_id='bad"id'), dict(prepare, solution_id='x' * 129),
            dict(prepare, solution_id='-leading'), dict(prepare, solution_id=123),
            dict(prepare, solution_id=True),
            dict(prepare, operation_id=OP_ID.upper()),
            dict(prepare, operation_id='11' * 15),
            dict(prepare, operation_id=OP_ID + '00'),
            dict(prepare, operation_id=True), dict(prepare, operation_id=int(OP_ID, 16)),
        ]
        for item in bad_prepare:
            with self.subTest(prepare=item):
                with self.assertRaises(finder_sync.FinderSyncProtocolError):
                    finder_sync.validate_prepare_params(item)
        bad_confirm = [
            dict(confirm, ra_hours=7.9), dict(confirm, intent_id='nothex'),
            dict(confirm, intent_id=INTENT_ID.upper()),
            dict({'intent_id': INTENT_ID}, **bind),
            dict({'operation_id': OP_ID}, **bind),
            dict(confirm, solution_id=SOLUTION_ID),
            dict({'operation_id': OP_ID, 'intent_id': INTENT_ID,
                  'solution_id': SOLUTION_ID}, **bind),
            dict(confirm, operation_id='zz' * 16),
            dict(confirm, operation_id=True), dict(confirm, extra=1),
            {k: v for k, v in confirm.items() if k != 'finder_sim_request'},
            dict(confirm, finder_sim_request='a1' * 15),
        ]
        for item in bad_confirm:
            with self.subTest(confirm=item):
                with self.assertRaises(finder_sync.FinderSyncProtocolError):
                    finder_sync.validate_confirm_params(item)
        bad_cancel = [
            dict({'operation_id': OP_ID}, **bind),
            dict({'intent_id': INTENT_ID}, **bind),
            dict({'solution_id': SOLUTION_ID}, **bind),
            dict({'operation_id': OP_ID, 'intent_id': INTENT_ID,
                  'solution_id': SOLUTION_ID}, **bind),
            {k: v for k, v in cancel_i.items() if k != 'finder_sim_version'},
            dict(cancel_i, intent_id='33' * 15), dict(cancel_i, extra=1),
            dict(cancel_s, solution_id='bad/id'), dict(cancel_s, sim=True),
            dict(cancel_s, operation_id=None),
        ]
        for item in bad_cancel:
            with self.subTest(cancel=item):
                with self.assertRaises(finder_sync.FinderSyncProtocolError):
                    finder_sync.validate_cancel_params(item)
        for item in ({}, dict({'operation_id': OP_ID, 'intent_id': INTENT_ID}, **bind),
                     dict({'operation_id': OP_ID.upper()}, **bind),
                     dict({'operation_id': OP_ID, 'extra': 1}, **bind),
                     {'operation_id': OP_ID}):
            with self.subTest(status=item):
                with self.assertRaises(finder_sync.FinderSyncProtocolError):
                    finder_sync.validate_status_params(item)
        for document in (
                {'command': 'finder.sync.confirm', 'params': confirm, 'priority': 1},
                {'command': 'finder.sync.prepare', 'params': prepare, 'sim': True},
                {'command': 'mount.sync',
                 'params': {'ra_hours': 1.0, 'dec_deg': 2.0, 'epoch': 'J2000'}},
                {'command': 'finder.sync.confirm', 'params': confirm,
                 'token': TOKEN},
                {'command': 'finder.sync.prepare', 'params': []},
                {'params': prepare}, []):
            with self.subTest(document=document):
                with self.assertRaises(finder_sync.FinderSyncProtocolError):
                    finder_sync.parse_sync_document(document)

        from bridge import control_api
        for command in finder_sync.FINDER_SYNC_COMMANDS:
            self.assertNotIn(command, control_api.CONTROL_ALLOWED_COMMANDS)
            self.assertNotIn(command, control_api.CONTROL_ADAPTER_COMMANDS)
            self.assertNotIn(command, usb_link.DEVICE_ALLOWED_COMMANDS)
        forwarder = usb_link.GatewayForwarder(TOKEN, '127.0.0.1', 1)
        for command in finder_sync.FINDER_SYNC_COMMANDS:
            params = prepare if command.endswith('prepare') else (
                confirm if command.endswith('confirm') else (
                    cancel_i if command.endswith('cancel') else status))
            body = json.dumps({'command': command, 'params': params}).encode()
            self.assertIn('command not allowed',
                          forwarder.check_request('POST', '/api/command', body))
        write_evidence('strict_protocol_and_default_closed.json', {
            'commands': sorted(finder_sync.FINDER_SYNC_COMMANDS),
            'rejected_prepare_cases': len(bad_prepare),
            'rejected_confirm_cases': len(bad_confirm),
            'rejected_cancel_cases': len(bad_cancel),
            'default_surfaces_closed': True,
            'device_cannot_supply_coordinates_or_identity': True,
        })

    def test_authority_intent_ttl_once_cancel_replay_and_generation(self):
        authority, clock = make_authority()
        data = prepare_data()
        data['solve_expires_in_seconds'] = 4.5
        prepared = authority.prepare(OP_ID, SOLUTION_ID, data)
        self.assertTrue(prepared['ready'])
        self.assertEqual(prepared['state'], 'prepared')
        self.assertEqual(prepared['intent_id'], INTENT_ID)
        self.assertEqual(prepared['ra_hours'], 7.956958062373855)
        self.assertEqual(prepared['dec_deg'], 29.84842999592012)
        self.assertEqual(prepared['epoch'], 'J2000')
        self.assertAlmostEqual(prepared['expires_in_seconds'], 4.5, places=6)
        self.assertLess(prepared['expires_in_seconds'], 15.0)
        self.assertEqual(prepared['preview']['label'],
                         'Main scope center \u00b7 J2000')
        self.assertEqual(prepared['preview']['will_update'],
                         'Mount pointing coordinates will be updated')
        self.assertTrue(prepared['preview']['cancel_default'])
        # Mutating the caller's dict cannot change the stored intent.
        original = copy.deepcopy(authority.status(OP_ID))
        data['ra_hours'] = 1.0
        data['binding']['profile_id'] = 'other'
        data['preview']['mount_name'] = 'changed'
        self.assertEqual(authority.status(OP_ID), original)
        # Operation id cannot be reused for a second intent.
        reuse = authority.prepare(OP_ID, SOLUTION_ID, prepare_data())
        self.assertFalse(reuse['ready'])
        self.assertEqual(reuse['reason'], 'operation_reused')
        # TTL capped at 15 seconds, never extends solve lifetime.
        data2 = prepare_data()
        data2['solve_expires_in_seconds'] = 88.0
        authority2, _clock2 = make_authority()
        prepared2 = authority2.prepare(OP_ID, SOLUTION_ID, data2)
        self.assertEqual(prepared2['expires_in_seconds'], 15.0)
        self.assertEqual(prepared2['confirm_ttl_seconds'], 15.0)
        # Expiry by monotonic clock; confirm cannot consume after expiry.
        clock[0] += 4.6
        status = authority.status(OP_ID)
        self.assertEqual(status['state'], 'expired')
        self.assertEqual(status['reason'], 'confirmation_expired')
        self.assertFalse(status['accepted'])
        self.assertFalse(status['unconfirmed'])
        claim = authority.claim_confirm(OP_ID, INTENT_ID)
        self.assertFalse(claim['claimed'])
        self.assertEqual(claim['result']['state'], 'expired')
        self.assertEqual(authority.status(OP_ID)['sync_to_calls'], 0)
        # Cancel by flow id revokes prepared intent; second cancel is inert.
        authority3, _c3 = make_authority()
        authority3.prepare(OP_ID, SOLUTION_ID, prepare_data())
        cancelled = authority3.cancel(OP_ID, solution_id=SOLUTION_ID)
        self.assertTrue(cancelled['cancelled'])
        self.assertEqual(cancelled['state'], 'cancelled')
        self.assertEqual(cancelled['sync_to_calls'], 0)
        again = authority3.cancel(OP_ID, intent_id=INTENT_ID)
        self.assertFalse(again['cancelled'])
        self.assertEqual(again['state'], 'cancelled')
        mismatch = authority3.cancel(OP_ID, intent_id='99' * 16)
        self.assertFalse(mismatch['cancelled'])
        self.assertFalse(mismatch['accepted'])
        # Double claim / double submission / replay.
        authority4, _c4 = make_authority()
        p4 = authority4.prepare(OP_ID, SOLUTION_ID, prepare_data())
        intent_id = p4['intent_id']
        c1 = authority4.claim_confirm(OP_ID, intent_id)
        self.assertTrue(c1['claimed'])
        c2 = authority4.claim_confirm(OP_ID, intent_id)
        self.assertFalse(c2['claimed'])
        self.assertEqual(c2['result']['reason'], 'intent_consumed')
        ok, reason = authority4.mark_submitting(
            intent_id, OP_ID, p4['write_generation'], p4['stop_serial'])
        self.assertTrue(ok, reason)
        rejected, reason2 = authority4.mark_submitting(
            intent_id, OP_ID, p4['write_generation'], p4['stop_serial'])
        self.assertFalse(rejected)
        self.assertNotEqual(reason2, None)
        final = authority4.finish(
            intent_id, OP_ID, 'accepted',
            native_target={'input_ra_hours': 7.956958062373855,
                           'input_dec_deg': 29.84842999592012,
                           'input_epoch': 'J2000', 'epoch': 'JNOW'})
        self.assertTrue(final['accepted'])
        self.assertEqual(final['message'], 'Sync accepted \u00b7 Solve again')
        self.assertEqual(final['sync_to_calls'], 1)
        self.assertTrue(final['native_call']['entered'])
        self.assertTrue(final['invalidated_solve'])
        self.assertFalse(final['unconfirmed'])
        replay = authority4.claim_confirm(OP_ID, intent_id)
        self.assertFalse(replay['claimed'])
        self.assertEqual(replay['result']['state'], 'accepted')
        self.assertEqual(authority4.status(OP_ID)['sync_to_calls'], 1)
        after_cancel = authority4.cancel(OP_ID, intent_id=intent_id)
        self.assertFalse(after_cancel['cancelled'])
        self.assertEqual(after_cancel['state'], 'accepted')
        # Generation and STOP serial are unified; STOP after submit is
        # honestly reported as submitted_not_revoked, never cancelled.
        inv = authority4.invalidate('finder_stop', stop=True)
        self.assertEqual(inv['cancelled'], 0)
        self.assertEqual(inv['submitted_not_revoked'], 1)
        self.assertEqual(authority4.status(OP_ID)['state'], 'accepted')
        # STOP before claim cancels a prepared/claimed intent.
        authority5, _c5 = make_authority()
        p5 = authority5.prepare(OP_ID, SOLUTION_ID, prepare_data())
        self.assertTrue(authority5.claim_confirm(OP_ID, p5['intent_id'])['claimed'])
        inv5 = authority5.invalidate('finder_stop', stop=True)
        self.assertEqual(inv5['cancelled'], 1)
        self.assertEqual(inv5['write_generation'], 1)
        self.assertEqual(authority5.status(OP_ID)['state'], 'cancelled')
        ok5, why5 = authority5.mark_submitting(
            p5['intent_id'], OP_ID, p5['write_generation'], p5['stop_serial'])
        self.assertFalse(ok5)
        self.assertIn(why5, ('generation_changed', 'finder_stop'))
        self.assertEqual(authority5.status(OP_ID)['sync_to_calls'], 0)
        # Late prepare with an old generation is rejected and creates nothing.
        late = authority5.prepare(OP_ID_2, 'sol-late', prepare_data(),
                                  expected_generation=0)
        self.assertFalse(late['ready'])
        self.assertEqual(late['reason'], 'generation_changed')
        self.assertEqual(authority5.pending_count(), 0)
        # Unconfirmed outcome and unknown operation status never re-execute.
        authority6, _c6 = make_authority()
        p6 = authority6.prepare(OP_ID, SOLUTION_ID, prepare_data())
        authority6.claim_confirm(OP_ID, p6['intent_id'])
        authority6.mark_submitting(p6['intent_id'], OP_ID,
                                   p6['write_generation'], p6['stop_serial'])
        unc = authority6.finish(p6['intent_id'], OP_ID, 'unconfirmed',
                                reason='driver_uncertain')
        self.assertTrue(unc['unconfirmed'])
        self.assertEqual(unc['message'], 'Sync unconfirmed \u00b7 Check mount')
        self.assertEqual(unc['sync_to_calls'], 1)
        with self.assertRaises(finder_sync.FinderSyncError):
            authority6.status(OP_ID_2)
        write_evidence('authority_lifecycle.json', {
            'ttl_capped_seconds': prepared2['expires_in_seconds'],
            'ttl_bounded_by_solve_seconds': prepared['expires_in_seconds'],
            'expired_state': status['state'],
            'expired_sync_to_calls': status['sync_to_calls'],
            'cancel_state': cancelled['state'],
            'accepted_message': final['message'],
            'accepted_sync_to_calls': final['sync_to_calls'],
            'unconfirmed_message': unc['message'],
            'stop_before_submit_cancelled': inv5['cancelled'],
            'stop_after_submit_submitted_not_revoked':
                inv['submitted_not_revoked'],
            'late_prepare_reason': late['reason'],
        })


if __name__ == '__main__':
    unittest.main()


# --- E2E L1 fixture: fake camera/provider/mapping + real adapter/env --------

from bridge import finder_stop as _finder_stop_module
from bridge import finder_sim as _finder_sim_module
from bridge import mount as mount_module
from bridge.eyepiece_fov import wcs_values as _wcs_values, world_to_pixel as _world_to_pixel
from bridge.main_axis import ALLOWED_WCS_SOURCE
from bridge.optics_profiles import OpticsProfileStore
from bridge.solve_validity import SolveValidityTracker, binding_from_frame

CAMERA_NAME = 'Phase15E Sim Camera'
CAMERA_DEVICE_ID = 'phase15e-sim-camera-0001'
# Independent Phase 15D reference constants for the synthetic 1000x800 TAN WCS.
G1_RA_HOURS = 7.956958062373855
G1_DEC_DEG = 29.84842999592012
G2_RA_HOURS = 0.121673651
G2_DEC_DEG = 75.252036890
G3_RA_HOURS = 23.913046290
G3_DEC_DEG = -68.143176306
CAMERA_CENTER_RA_HOURS = 8.0
CAMERA_CENTER_DEC_DEG = 30.0
LOCKED_TARGET_RA_HOURS = 9.876543
LOCKED_TARGET_DEC_DEG = 41.234567
MOUNT_REPORTED_RA_HOURS = 10.0
MOUNT_REPORTED_DEC_DEG = 20.0


class _AxesEpochValue(object):
    def __init__(self, name):
        self.name = str(name)

    def __str__(self):
        return self.name


class _AxesEpochType(object):
    J2000 = _AxesEpochValue('J2000')
    JNOW = _AxesEpochValue('JNOW')


class _AxesPosition(object):
    adjust_calls = []

    def __init__(self, ra, dec, epoch, normalize):
        self.RightAscension = float(ra)
        self.Declination = float(dec)
        self.Epoch = epoch
        self.normalize = normalize

    def AdjustToEpoch(self, epoch, normalize):
        _AxesPosition.adjust_calls.append({
            'from_epoch': str(self.Epoch), 'to_epoch': str(epoch),
            'ra_hours': float(self.RightAscension),
            'dec_deg': float(self.Declination),
        })
        return _AxesPosition(self.RightAscension + 0.5,
                             self.Declination + 0.5, epoch, normalize)


def install_fake_sharpcap_base(testcase):
    old_sharpcap = sys.modules.get('SharpCap')
    old_base = sys.modules.get('SharpCap.Base')
    sharpcap = old_sharpcap or types.ModuleType('SharpCap')
    base = types.ModuleType('SharpCap.Base')
    base.Epoch = _AxesEpochType
    base.RADecPosition = _AxesPosition
    sharpcap.Base = base
    sys.modules['SharpCap'] = sharpcap
    sys.modules['SharpCap.Base'] = base
    _AxesPosition.adjust_calls = []

    def restore():
        if old_sharpcap is None:
            sys.modules.pop('SharpCap', None)
        else:
            sys.modules['SharpCap'] = old_sharpcap
        if old_base is None:
            sys.modules.pop('SharpCap.Base', None)
        else:
            sys.modules['SharpCap.Base'] = old_base
    testcase.addCleanup(restore)


def _ensure_fake_system_with_environment():
    p15b = __import__('test_finder_ui_phase15b')
    p15b._ensure_fake_system()
    system = sys.modules['System']
    if not hasattr(system, 'Environment'):
        class Environment(object):
            ProcessId = 4242
        system.Environment = Environment


class _Control(object):
    Available = True
    ReadOnly = False
    Connected = True
    ManualAvailable = True
    AutoAvailable = False
    Automatic = False

    def __init__(self, value, choices=None, gain=False, exposure=False):
        self.Value = value
        self.AvailableValues = list(choices or [])
        self.ExposureMs = float(value) if exposure else 0.0
        self.MinExposureMs = 0.01
        self.MaxExposureMs = 10000.0
        self.ResolutionMs = 0.01
        self.Minimum = 0.0
        self.Maximum = 1000.0
        self.Step = 1
        self.GainType = 'Linear' if gain else 'Unknown'


class _Controls(object):
    def __init__(self, binning=1):
        self.Exposure = _Control(50.0, exposure=True)
        self.Gain = _Control(100.0, gain=True)
        self.Binning = _Control(binning, choices=['1', '2'])
        self.ColourSpace = _Control('RGB24', choices=['RGB24', 'MONO16'])
        self.OutputFormat = _Control('PNG', choices=['PNG', 'FITS'])


class _Timestamp(object):
    def ToUniversalTime(self):
        return self

    def ToString(self, fmt):
        return '2026-12-28T12:00:00.0000000Z'


class _FrameInfo(object):
    def __init__(self, width, height, binning):
        self.EndTimeStamp = _Timestamp()
        self.Width = int(width)
        self.Height = int(height)
        self.BitDepth = 8
        self.ColourSpaceName = 'RGB24'
        self.ExposureMs = 50.0


class _Frame(object):
    def __init__(self, width, height, binning, index):
        self.Index = int(index)
        self.Info = _FrameInfo(width, height, binning)


class _FrameRef(object):
    def __init__(self, frame):
        self.Frame = frame
        self.disposed = False

    def Dispose(self):
        self.disposed = True


class Phase15ECamera(object):
    def __init__(self, width=1000, height=800, binning=1):
        self.width = int(width)
        self.height = int(height)
        self.binning = binning
        self.IsOpen = True
        self.IsTestCamera = False
        self.Capturing = False
        self.CapturingSingleFrame = False
        self.DeviceName = CAMERA_NAME
        self.VideoDeviceId = CAMERA_DEVICE_ID
        self.Controls = _Controls(binning)
        self.frame_index = 10
        self._name = CAMERA_NAME

    def __str__(self):
        return self._name

    def GetDisplayedFrame(self):
        self.frame_index += 1
        return _FrameRef(_Frame(self.width, self.height,
                                self.binning, self.frame_index))


class _Point(object):
    def __init__(self, x, y):
        self.X = float(x)
        self.Y = float(y)


class Phase15EMapping(object):
    def __init__(self, header, width, height):
        self.wcs = _wcs_values(header, width, height)
        self.HasMapping = self.wcs is not None
        self.calls = 0
        self.fail = False

    def MapCoordinate(self, position):
        self.calls += 1
        if self.fail:
            raise RuntimeError('simulated MappingData failure')
        ra_deg = float(position.RightAscension) * 15.0
        dec_deg = float(position.Declination)
        x, y = _world_to_pixel(self.wcs, ra_deg, dec_deg)
        return _Point(x, y)


class Phase15EDistortedMapping(Phase15EMapping):
    """Mimics real SharpCap ExactMappingData vs TAN residual (~1.4e-6 r^2 px)."""

    def __init__(self, header, width, height, radial=1.4e-6):
        Phase15EMapping.__init__(self, header, width, height)
        self.width = float(width)
        self.height = float(height)
        self.radial = float(radial)

    def MapCoordinate(self, position):
        base = Phase15EMapping.MapCoordinate(self, position)
        x, y = float(base.X), float(base.Y)
        cx = self.width / 2.0
        cy = self.height / 2.0
        dx = x - cx
        dy = y - cy
        radius = math.hypot(dx, dy)
        if radius <= 1e-9:
            return _Point(x, y)
        delta = self.radial * radius * radius
        return _Point(x + delta * dx / radius, y + delta * dy / radius)


class Phase15EProvider(object):
    def __init__(self, header):
        self.header = copy.deepcopy(header)
        self.can_map = True
        self.raise_header = False

    def CanMapPixel(self):
        return bool(self.can_map)

    def GetCDHeaderInfo(self, epoch):
        if self.raise_header:
            raise RuntimeError('provider unavailable')
        return copy.deepcopy(self.header)


def make_axis_header(crval=(120.0, 30.0), crpix=(499.5, 399.5),
                     width=1000, height=800):
    return {
        'CTYPE1': 'RA---TAN', 'CTYPE2': 'DEC--TAN',
        'CUNIT1': 'deg', 'CUNIT2': 'deg',
        'RADESYS': 'ICRS', 'EQUINOX': 2000.0,
        'PIXEL_ORIGIN': '0-based', 'PIXEL_CENTER': 'center',
        'PIXEL_Y_AXIS': 'down',
        'NAXIS1': int(width), 'NAXIS2': int(height),
        'CRPIX1': float(crpix[0]), 'CRPIX2': float(crpix[1]),
        'CRVAL1': float(crval[0]), 'CRVAL2': float(crval[1]),
        'CD1_1': -0.010, 'CD1_2': 0.003,
        'CD2_1': 0.001, 'CD2_2': 0.010,
    }


class BlockingSyncMount(p15a.Phase15FakeMount):
    """Fake mount whose SyncTo records entry then blocks before returning."""

    def __init__(self, *args, **kwargs):
        p15a.Phase15FakeMount.__init__(self, *args, **kwargs)
        self.sync_entered = threading.Event()
        self.sync_release = threading.Event()

    def SyncTo(self, position):
        args = (getattr(position, 'RightAscension', None),
                getattr(position, 'Declination', None),
                str(getattr(position, 'Epoch', None)))
        self.sync_calls.append(position)
        self._record('method', 'SyncTo', *args)
        self.RA = getattr(position, 'RightAscension', self.RA)
        self.Dec = getattr(position, 'Declination', self.Dec)
        self.sync_entered.set()
        if not self.sync_release.wait(5.0):
            raise RuntimeError('simulated SyncTo timeout')


class RaisingSyncMount(p15a.Phase15FakeMount):
    def SyncTo(self, position):
        args = (getattr(position, 'RightAscension', None),
                getattr(position, 'Declination', None),
                str(getattr(position, 'Epoch', None)))
        self.sync_calls.append(position)
        self._record('method', 'SyncTo', *args)
        self.native_error = RuntimeError('simulated driver Sync failure')
        raise self.native_error


class Phase15EApp(object):
    def __init__(self, mount, camera, provider, simulated, camera_list=None):
        self.Mounts = p15a.Phase15FakeMountCollection(mount)
        self.SelectedCamera = camera
        self.Dispatcher = p15b_dispatcher(simulated)
        self.Cameras = None
        self.DisplayStretch = None
        self.ZoomPercent = None
        self.CaptureFolder = ''
        self.TargetName = 'Locked Target Alpha'
        self.LockedTarget = {
            'ra_hours': LOCKED_TARGET_RA_HOURS,
            'dec_deg': LOCKED_TARGET_DEC_DEG,
            'epoch': 'J2000',
        }
        self.Focusers = None
        self.IsLiveStacking = False
        self.LiveStacking = None
        self.NightModeControl = None
        self.KeepAwake = None
        self.DeepSkyAnnotation = None
        self.PixelPositionProvider = provider
        self.camera_list = camera_list


def p15b_dispatcher(simulated):
    class Dispatcher(object):
        def Invoke(self, callback):
            return simulated.invoke(callback)
    return Dispatcher()


class Phase15EFixture(object):
    def __init__(self, testcase, mount=None, camera=None, header=None,
                 axis_point=(549.5, 379.5), calibrate=True, job_id='sol-15e-1',
                 provider=None, mapping=True, ttl=90.0, mount_epoch='J2000',
                 solve_expires_manual=None, device_id=DEVICE_ID,
                 session_id=SESSION_ID):
        self.t = testcase
        install_fake_sharpcap_base(testcase)
        _ensure_fake_system_with_environment()
        self.module = p15b_adapter_module()
        self.temp = tempfile.TemporaryDirectory(prefix='phase15e-sim-')
        testcase.addCleanup(self.temp.cleanup)
        # On Windows LOCALAPPDATA would otherwise point the optics store at
        # the real per-user PocketHC directory instead of this temp fixture.
        original_default_config_path = self.module.default_config_path
        self.module.default_config_path = lambda: None
        testcase.addCleanup(
            setattr, self.module, 'default_config_path',
            original_default_config_path)
        self.mount = mount or p15a.Phase15FakeMount()
        if mount is None:
            self.mount.Epoch = _AxesEpochValue(mount_epoch)
            self.mount.RA = MOUNT_REPORTED_RA_HOURS
            self.mount.Dec = MOUNT_REPORTED_DEC_DEG
        self.mount_reported_before = {
            'ra_hours': float(self.mount.RA),
            'dec_deg': float(self.mount.Dec),
            'epoch': str(self.mount.Epoch),
        }
        self.camera = camera or Phase15ECamera()
        self.header = make_axis_header() if header is None else copy.deepcopy(header)
        self.provider = provider or Phase15EProvider(self.header)
        self.simulated = p15a.SimulatedDispatcher()
        testcase.addCleanup(self.simulated.close)
        self.app = Phase15EApp(self.mount, self.camera, self.provider,
                               self.simulated)
        self.binding = {'device_id': device_id, 'session_id': session_id}
        self.adapter = self.module.SharpCapControlAdapter(
            self.app, self.temp.name, sim_finder_stop=self.binding)
        testcase.addCleanup(self.adapter.close)
        temp_root = os.path.abspath(self.temp.name)
        store_root = os.path.dirname(os.path.abspath(
            self.adapter.optics_store.path))
        if os.path.normcase(temp_root) != os.path.normcase(store_root):
            raise AssertionError(
                'optics profile store escaped temp fixture: %r' % store_root)
        self.solve_clock = [100.0]
        self.intent_clock = [1000.0]
        self.adapter._finder_sync_authority._clock = lambda: self.intent_clock[0]
        self.geometry = self.adapter._current_optics_geometry()
        if self.geometry is None:
            raise AssertionError('fixture geometry unavailable')
        if calibrate:
            self.adapter.optics_calibration_save({
                'profile_id': 'default',
                'point': {'x': float(axis_point[0]), 'y': float(axis_point[1])},
                'geometry_key': self.geometry['geometry_key'],
            })
        self.job_id = str(job_id)
        self.mapping_obj = None
        self.ttl = float(ttl)
        self.solve_expires_manual = solve_expires_manual
        if job_id:
            self.install_solve()
        self.env = _finder_sim_module.FinderStopSimulationEnvironment(
            TOKEN, self.adapter, self.binding,
            allowed_commands=finder_sync.FINDER_SYNC_COMMANDS)
        testcase.addCleanup(self.env.close)
        # Phase 15R2: the explicit simulation channel binds its capability
        # through the signed challenge/announcement exchange; every Sync/
        # STOP write must carry the bound request key.
        self.env.channel.bind_simulation_capability(SECRET, 1)

    def install_solve(self, job_id=None, mapping=None, mapping_fail=False,
                      result_position=None):
        if job_id is not None:
            self.job_id = str(job_id)
        meta = self.adapter.invoke(self.adapter._capture_solve_axis_meta_native)
        self.adapter._identify_axis_meta = meta
        frame = self.adapter.invoke(lambda: self.adapter._sky_frame_native()['frame'])
        binding = binding_from_frame(frame)
        clock = self.solve_clock
        tracker = SolveValidityTracker(
            ttl_seconds=self.ttl if self.solve_expires_manual is None
            else max(300.0, self.solve_expires_manual + 60.0),
            clock=lambda: clock[0], wall_clock=lambda: 1700000000.0)
        tracker.solve_started(binding, self.job_id)
        solved_mono = clock[0]
        if self.solve_expires_manual is not None:
            # Force remaining validity to be computed as a short window.
            tracker.ttl_seconds = 60.0
            solved_mono = clock[0] - (60.0 - float(self.solve_expires_manual))
        tracker.solve_succeeded(
            self.job_id, mapping_source=ALLOWED_WCS_SOURCE,
            solved_at_utc='2026-12-28T12:00:01Z', solved_monotonic=solved_mono)
        self.adapter.solution_validity = tracker
        self.adapter._solution_mount_baseline = self.adapter.invoke(
            self.adapter._read_mount_observation_native)
        if mapping is None:
            mapping = Phase15EMapping(self.provider.header,
                                      self.camera.width, self.camera.height)
        if mapping_fail:
            mapping.fail = True
        self.mapping_obj = mapping
        position = result_position or {
            'right_ascension_raw': CAMERA_CENTER_RA_HOURS,
            'declination_raw': CAMERA_CENTER_DEC_DEG,
            'epoch': 'J2000',
        }
        self.adapter.identify.current = {
            'id': self.job_id,
            'state': 'succeeded',
            'result': {
                'success': True,
                'stars_found': 42,
                'downscaled': False,
                'hi_res': False,
                'field_size_degrees': [10.0, 8.0],
                'orientation_raw': 0.0,
                'error_message': None,
                'position': position,
            },
            'mapping': mapping,
            'finished': clock[0],
            'finished_at_utc': '2026-12-28T12:00:01Z',
            'before': {},
            'after': {},
        }
        return self.adapter.identify.current

    def advance_solve(self, seconds):
        self.solve_clock[0] += float(seconds)

    def advance_intent(self, seconds):
        self.intent_clock[0] += float(seconds)

    def binding_fields(self):
        return {'finder_sim_version': 1,
                'finder_sim_request': self.env.channel.bound_request_key()}

    def prepare(self, operation_id=OP_ID, solution_id=None, raw=False):
        params = {'solution_id': self.job_id if solution_id is None else solution_id,
                  'operation_id': operation_id}
        if raw:
            return self.adapter.command_handlers[
                finder_sync.FINDER_SYNC_PREPARE_COMMAND](
                    dict(params, **self.binding_fields()))
        status, _headers, data = self.env.channel.forward_sync(
            finder_sync.FINDER_SYNC_PREPARE_COMMAND,
            dict(params, **self.binding_fields()))
        if status != 200:
            raise AssertionError('prepare HTTP %s: %r' % (status, data))
        document = json.loads(data.decode('utf-8'))
        if not document.get('ok'):
            raise AssertionError('prepare error: %r' % document)
        return document['result']

    def confirm(self, intent_id, operation_id=OP_ID, raw=False):
        params = dict({'intent_id': intent_id, 'operation_id': operation_id},
                      **self.binding_fields())
        if raw:
            return self.adapter.command_handlers[
                finder_sync.FINDER_SYNC_CONFIRM_COMMAND](params)
        status, _headers, data = self.env.channel.forward_sync(
            finder_sync.FINDER_SYNC_CONFIRM_COMMAND, params)
        if status != 200:
            return {'http_status': status, 'error_document': json.loads(data.decode('utf-8'))}
        document = json.loads(data.decode('utf-8'))
        if not document.get('ok') or 'result' not in document:
            return {'http_status': status, 'error_document': document}
        return document['result']

    def cancel(self, operation_id=OP_ID, intent_id=None, solution_id=None):
        params = {'operation_id': operation_id}
        if intent_id is not None:
            params['intent_id'] = intent_id
        if solution_id is not None:
            params['solution_id'] = solution_id
        status, _headers, data = self.env.channel.forward_sync(
            finder_sync.FINDER_SYNC_CANCEL_COMMAND,
            dict(params, **self.binding_fields()))
        if status != 200:
            return {'http_status': status, 'error_document': json.loads(data.decode('utf-8'))}
        return json.loads(data.decode('utf-8'))['result']

    def status(self, operation_id=OP_ID):
        status, _headers, data = self.env.channel.forward_sync(
            finder_sync.FINDER_SYNC_STATUS_COMMAND,
            dict({'operation_id': operation_id}, **self.binding_fields()))
        if status != 200:
            return {'http_status': status, 'error_document': json.loads(data.decode('utf-8'))}
        return json.loads(data.decode('utf-8'))['result']

    def stop(self, stop_id='ab' * 16, link_generation=3):
        params = {'stop_id': stop_id, 'device_id': self.binding['device_id'],
                  'session_id': self.binding['session_id'],
                  'link_generation': link_generation,
                  'finder_sim_version': 1,
                  'finder_sim_request': self.env.channel.bound_request_key()}
        status, _headers, data = self.env.channel.forward_stop(params)
        if status != 200:
            raise AssertionError('stop HTTP %s: %r' % (status, data))
        return json.loads(data.decode('utf-8'))['result']

    def sync_args(self):
        return [((float(item[0]) if item[0] is not None else None),
                 (float(item[1]) if item[1] is not None else None), item[2])
                for item in self.mount.arguments('SyncTo')]

    def four_values(self, sync_args=None):
        args = self.sync_args() if sync_args is None else sync_args
        return {
            'camera_solve_center': {
                'ra_hours': CAMERA_CENTER_RA_HOURS,
                'dec_deg': CAMERA_CENTER_DEC_DEG,
            },
            'locked_target': {
                'ra_hours': LOCKED_TARGET_RA_HOURS,
                'dec_deg': LOCKED_TARGET_DEC_DEG,
                'name': self.app.TargetName,
            },
            'mount_reported_position': dict(self.mount_reported_before),
            'actual_sync_main_axis_center': {
                'ra_hours': G1_RA_HOURS,
                'dec_deg': G1_DEC_DEG,
                'epoch': 'J2000',
                'driver_arguments': [
                    {'ra_hours': item[0], 'dec_deg': item[1], 'epoch': item[2]}
                    for item in args],
            },
        }


def p15b_adapter_module():
    p15b = __import__('test_finder_ui_phase15b')
    return p15b._adapter_module()


def request_frame(seq, command, params=None, device_id=DEVICE_ID,
                  secret=SECRET):
    request = {
        'device_id': device_id,
        'method': 'POST',
        'path': '/api/command',
        'body': {'command': command, 'params': params or {}},
        'headers': {},
    }
    return usb_link.encode_request(seq, device_id, request, secret)


def decode_responses(transport, secret=SECRET):
    responses = []
    decoder = usb_link.FrameDecoder()
    for payload in decoder.feed(transport.sent_bytes()):
        frame_type, seq, flags, body = usb_link.parse_frame(payload, secret=secret)
        parsed = json.loads(body.decode('utf-8')) if body else None
        responses.append({'type': frame_type, 'seq': seq, 'flags': flags,
                          'body': parsed})
    return responses


def stop_params(stop_id='ab' * 16, link_generation=3, device_id=DEVICE_ID,
                session_id=SESSION_ID, request_key=None):
    params = {'stop_id': stop_id, 'device_id': device_id,
              'session_id': session_id, 'link_generation': link_generation,
              'finder_sim_version': 1,
              'finder_sim_request': request_key or ('a2' * 16)}
    return params


def bind_channel_over_relay(testcase, relay, transport, channel, seq=5,
                            timeout=4.0):
    """Phase 15R2: bind an explicit simulation channel through the REAL
    relay dispatch with a signed host.diagnostics challenge.  Returns the
    signed capability dict (with the bound request key)."""
    epoch = relay._transport_epoch
    key = channel.finder_sim_connection_key(epoch)
    challenge = {'version': 1, 'seq': seq, 'link_generation': 1,
                 'device_id': channel.device_id,
                 'session_id': channel.session_id,
                 'transport_epoch': epoch, 'nonce': 'ef' * 16,
                 'request_key': key}
    transport.feed(request_frame(
        seq, 'host.diagnostics', {'finder_sim_challenge': challenge}))
    reply = wait_for_seq(testcase, transport, seq, timeout=timeout)
    result = reply['body']['body']['result']
    capability = result.get('finder_sim')
    testcase.assertIsNotNone(capability, result)
    testcase.assertEqual(capability['request_key'], key)
    return capability


def sync_params(channel, **fields):
    params = dict(fields)
    params.update({'finder_sim_version': 1,
                   'finder_sim_request': channel.bound_request_key()})
    return params


def start_sim_relay(testcase, fixture=None, transport=None, store_extra=False,
                    device_id=DEVICE_ID, secret=SECRET, channel=None,
                    second_transport=None):
    p15b = __import__('test_finder_ui_phase15b')
    gateway = p15a.BlockingGateway(blocked=())
    testcase.addCleanup(gateway.close)
    forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1',
                                          gateway.port, timeout=5.0)
    temp = tempfile.TemporaryDirectory(prefix='phase15e-relay-')
    testcase.addCleanup(temp.cleanup)
    store = usb_link.DeviceStore(os.path.join(temp.name, 'usb_devices.json'))
    store.add(device_id, 'Phase15E simulator', secret)
    transport = transport or p15a.ScriptedSerialTransport('phase15e-relay')
    testcase.addCleanup(transport.close)
    logs = []
    kwargs = {
        'reopen': (lambda: second_transport) if second_transport is not None else None,
        'log': lambda name, **kw: logs.append((name, dict(kw))),
    }
    if channel is None and fixture is not None:
        channel = fixture.env.channel
    if channel is not None:
        kwargs['finder_stop_channel'] = channel
    relay = usb_link.UsbLinkRelay(transport, forwarder, store, **kwargs)
    testcase.addCleanup(relay.stop)
    relay.start()
    return relay, transport, logs


def wait_for_seq(testcase, transport, seq, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        frames = decode_responses(transport)
        for frame in frames:
            if frame['seq'] == seq:
                return frame
        time.sleep(0.01)
    raise AssertionError('no response for seq %s; got %r' %
                         (seq, [f['seq'] for f in decode_responses(transport)]))


class Phase15ESuccessAndRejectionTests(unittest.TestCase):
    def test_confirm_accepts_sub_tolerance_provider_wcs_jitter_and_writes_intent_target(self):
        fixture = Phase15EFixture(self, mount_epoch='J2000')
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        # Real SharpCap provider CRVAL1 jitter observed in L2: a few
        # microdegrees between identical same-solve reads.
        fixture.provider.header['CRVAL1'] = (
            float(fixture.provider.header['CRVAL1']) + 2e-6)
        confirmed = fixture.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(confirmed['sync_to_calls'], 1)
        self.assertEqual(len(fixture.mount.sync_calls), 1)
        args = fixture.sync_args()
        self.assertEqual(args[0][2], 'J2000')
        self.assertEqual(args[0][0], prepared['ra_hours'])
        self.assertEqual(args[0][1], prepared['dec_deg'])

    def test_confirm_rejects_material_wcs_change_with_matching_new_mapping(self):
        fixture = Phase15EFixture(self, mount_epoch='J2000')
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        fixture.provider.header['CRVAL1'] = (
            float(fixture.provider.header['CRVAL1']) + 0.001)
        fixture.mapping_obj = Phase15EMapping(
            fixture.provider.header, fixture.camera.width, fixture.camera.height)
        fixture.adapter.identify.current['mapping'] = fixture.mapping_obj
        result = fixture.confirm(prepared['intent_id'])
        self.assertFalse(result['accepted'], result)
        self.assertEqual(result['reason'], 'sync_target_changed')
        self.assertEqual(fixture.mount.sync_calls, [])
        self.assertEqual(result['sync_to_calls'], 0)

    def test_center_clustered_evidence_tolerates_real_mapping_distortion(self):
        fixture = Phase15EFixture(self)
        distorted = Phase15EDistortedMapping(
            fixture.provider.header, fixture.camera.width, fixture.camera.height)
        fixture.install_solve(mapping=distorted)
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        self.assertGreater(distorted.calls, 0)
        confirmed = fixture.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(confirmed['sync_to_calls'], 1)
        self.assertEqual(len(fixture.mount.sync_calls), 1)

    def test_real_sharpcap_provider_cdelt_crota_header_is_adapted_and_syncs_once(self):
        strict = make_axis_header()
        raw = copy.deepcopy(strict)
        for key in ('NAXIS1', 'NAXIS2', 'PIXEL_ORIGIN', 'PIXEL_CENTER',
                    'PIXEL_Y_AXIS'):
            raw.pop(key)
        raw.update({
            'CDELT1': math.hypot(strict['CD1_1'], strict['CD2_1']),
            'CDELT2': math.hypot(strict['CD1_2'], strict['CD2_2']),
            'CROTA1': 267.129, 'CROTA2': 267.129,
            'Solver': None, 'Warning': None,
        })
        fixture = Phase15EFixture(self)
        # MappingData was built from the equivalent strict WCS; the provider
        # now returns the raw SharpCap GetCDHeaderInfo(J2000) shape.
        fixture.provider.header = raw
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        confirmed = fixture.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(confirmed['sync_to_calls'], 1)
        self.assertEqual(len(fixture.mount.sync_calls), 1)

    def test_g1_success_j2000_no_conversion_and_four_distinct_values(self):
        fixture = Phase15EFixture(self, mount_epoch='J2000')
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        self.assertEqual(prepared['state'], 'prepared')
        self.assertEqual(prepared['epoch'], 'J2000')
        self.assertEqual(prepared['message'], None)
        self.assertEqual(prepared['preview']['label'],
                         'Main scope center \u00b7 J2000')
        self.assertEqual(prepared['preview']['mount_name'],
                         fixture.mount.Name)
        self.assertEqual(prepared['preview']['profile_id'], 'default')
        self.assertAlmostEqual(prepared['preview']['camera_center_offset_deg'],
                               0.5797215378, places=6)
        self.assertIn('mount_separation_deg', prepared['preview'])
        self.assertLessEqual(prepared['expires_in_seconds'], 15.0)
        self.assertEqual(fixture.mount.sync_calls, [])
        confirmed = fixture.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertFalse(confirmed['unconfirmed'])
        self.assertEqual(confirmed['state'], 'accepted')
        self.assertEqual(confirmed['message'], 'Sync accepted \u00b7 Solve again')
        self.assertEqual(confirmed['sync_to_calls'], 1)
        self.assertTrue(confirmed['native_call']['entered'])
        self.assertEqual(len(fixture.mount.sync_calls), 1)
        self.assertEqual(len(_AxesPosition.adjust_calls), 0)
        args = fixture.sync_args()
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0][2], 'J2000')
        self.assertAlmostEqual(args[0][0], G1_RA_HOURS, places=12)
        self.assertAlmostEqual(args[0][1], G1_DEC_DEG, places=12)
        target = confirmed['native_call']['target']
        self.assertEqual(target['input_epoch'], 'J2000')
        self.assertEqual(target['input_ra_hours'], prepared['ra_hours'])
        self.assertEqual(target['input_dec_deg'], prepared['dec_deg'])
        self.assertEqual(target['mount_epoch'], 'J2000')
        # Old solve invalidated after write; calibration + target identity stay.
        self.assertEqual(fixture.adapter.solution_validity.state, 'STALE')
        self.assertEqual(fixture.adapter.solution_validity.snapshot()['reason'],
                         'finder_sync')
        self.assertIsNotNone(fixture.adapter.optics_store.describe(
            fixture.geometry)['active']['active_point'])
        self.assertEqual(fixture.app.TargetName, 'Locked Target Alpha')
        # Read-only status never re-executes.
        status = fixture.status(prepared['operation_id'])
        self.assertTrue(status['read_only'])
        self.assertTrue(status['accepted'])
        self.assertEqual(status['sync_to_calls'], 1)
        self.assertEqual(len(fixture.mount.sync_calls), 1)
        values = fixture.four_values(args)
        self.assertNotEqual(
            values['camera_solve_center']['ra_hours'],
            values['actual_sync_main_axis_center']['ra_hours'])
        self.assertNotEqual(
            values['mount_reported_position']['ra_hours'],
            values['actual_sync_main_axis_center']['ra_hours'])
        self.assertNotEqual(
            values['locked_target']['ra_hours'],
            values['actual_sync_main_axis_center']['ra_hours'])
        _EVIDENCE['g1_success'] = {
            'four_values': values,
            'native_driver_arguments': args,
            'driver_epoch_conversion_count': len(_AxesPosition.adjust_calls),
            'sync_to_calls': len(fixture.mount.sync_calls),
            'accepted_message': confirmed['message'],
            'solve_invalidated_after_write': True,
            'calibration_preserved': True,
            'target_identity_preserved': fixture.app.TargetName,
        }
        write_evidence('g1_driver_args_and_four_values.json',
                       _EVIDENCE['g1_success'])

    def test_jnow_converts_once_and_unknown_epoch_zero_calls(self):
        fixture = Phase15EFixture(self, mount_epoch='JNOW')
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        confirmed = fixture.confirm(prepared['intent_id'])
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(len(_AxesPosition.adjust_calls), 1)
        adjustment = _AxesPosition.adjust_calls[0]
        self.assertEqual(adjustment['from_epoch'], 'J2000')
        self.assertEqual(adjustment['to_epoch'], 'JNOW')
        self.assertAlmostEqual(adjustment['ra_hours'], G1_RA_HOURS, places=12)
        self.assertAlmostEqual(adjustment['dec_deg'], G1_DEC_DEG, places=12)
        args = fixture.sync_args()
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0][2], 'JNOW')
        # Phase 15A fake position AdjustToEpoch adds 0.5 h / 0.5 deg once.
        self.assertAlmostEqual(args[0][0], G1_RA_HOURS + 0.5, places=12)
        self.assertAlmostEqual(args[0][1], G1_DEC_DEG + 0.5, places=12)
        target = confirmed['native_call']['target']
        self.assertEqual(target['input_epoch'], 'J2000')
        self.assertEqual(target['mount_epoch'], 'JNOW')
        self.assertEqual(target['epoch'], 'JNOW')
        self.assertEqual(target['input_ra_hours'], G1_RA_HOURS)
        self.assertEqual(target['input_dec_deg'], G1_DEC_DEG)
        _EVIDENCE['jnow_conversion'] = {
            'adjust_calls': list(_AxesPosition.adjust_calls),
            'driver_arguments': args,
            'conversion_count': len(_AxesPosition.adjust_calls),
            'target': target,
        }
        write_evidence('jnow_conversion_once.json', _EVIDENCE['jnow_conversion'])

        # UNKNOWN mount epoch: zero driver calls and zero conversion attempts.
        _AxesPosition.adjust_calls = []
        unknown = Phase15EFixture(
            self, mount=p15a.Phase15FakeMount(),
            mount_epoch='UNKNOWN')
        unknown.mount.Epoch = _AxesEpochValue('UNKNOWN')
        unknown.mount.RA = MOUNT_REPORTED_RA_HOURS
        unknown.mount.Dec = MOUNT_REPORTED_DEC_DEG
        prepared2 = unknown.prepare()
        self.assertFalse(prepared2['ready'])
        self.assertEqual(prepared2['reason'], 'mount_epoch_unknown')
        self.assertEqual(unknown.mount.sync_calls, [])
        self.assertEqual(_AxesPosition.adjust_calls, [])
        _EVIDENCE['epoch_unknown'] = {
            'prepare_ready': prepared2['ready'],
            'reason': prepared2['reason'],
            'sync_to_calls': len(unknown.mount.sync_calls),
            'conversion_count': len(_AxesPosition.adjust_calls),
        }
        write_evidence('epoch_unknown_zero_calls.json', _EVIDENCE['epoch_unknown'])

    def test_g2_g3_wrap_boundary_driver_coordinates(self):
        cases = []
        for name, crval, point, expected_ra, expected_dec in (
                ('G2_north_wrap', (359.9, 75.0), (459.5, 429.5),
                 G2_RA_HOURS, G2_DEC_DEG),
                ('G3_south_wrap', (0.2, -68.0), (549.5, 379.5),
                 G3_RA_HOURS, G3_DEC_DEG)):
            header = make_axis_header(crval=crval)
            fixture = Phase15EFixture(
                self, header=header, axis_point=point, mount_epoch='J2000')
            prepared = fixture.prepare()
            self.assertTrue(prepared['ready'], (name, prepared))
            confirmed = fixture.confirm(prepared['intent_id'])
            self.assertTrue(confirmed['accepted'], (name, confirmed))
            args = fixture.sync_args()
            self.assertEqual(len(args), 1)
            self.assertEqual(args[0][2], 'J2000')
            self.assertAlmostEqual(args[0][0], expected_ra, places=6)
            self.assertAlmostEqual(args[0][1], expected_dec, places=6)
            self.assertGreaterEqual(args[0][0], 0.0)
            self.assertLess(args[0][0], 24.0)
            cases.append({
                'case': name,
                'expected_ra_hours': expected_ra,
                'expected_dec_deg': expected_dec,
                'driver_arguments': args,
                'conversion_count': len(_AxesPosition.adjust_calls),
            })
            _AxesPosition.adjust_calls = []
        _EVIDENCE['g2_g3'] = {'cases': cases}
        write_evidence('g2_g3_boundary.json', _EVIDENCE['g2_g3'])


class Phase15ERejectionAndBindingTests(unittest.TestCase):
    def test_prepare_rejections_never_write(self):
        samples = []
        # Uncalibrated active profile -> explicit calibration prompt/reject.
        f = Phase15EFixture(self, calibrate=False)
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'profile_uncalibrated')
        self.assertEqual(r['message'], 'Sync unavailable \u2014 no trusted WCS')
        self.assertEqual(f.mount.sync_calls, [])
        samples.append({'case': 'uncalibrated', 'reason': r['reason'],
                        'message': r['message'], 'sync_to_calls': 0})

        # Provider cannot map / overlay-only mapping: fixed message, zero call.
        f = Phase15EFixture(self)
        f.provider.can_map = False
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'provider_cannot_map')
        self.assertEqual(r['message'], 'Sync unavailable \u2014 no trusted WCS')
        self.assertEqual(f.mount.sync_calls, [])
        samples.append({'case': 'provider_cannot_map', 'reason': r['reason'],
                        'message': r['message'], 'sync_to_calls': 0})

        f = Phase15EFixture(self, mapping=True)
        f.mapping_obj.fail = True
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'mapping_evidence_missing')
        self.assertEqual(r['message'], 'Sync unavailable \u2014 no trusted WCS')
        self.assertEqual(f.mount.sync_calls, [])
        samples.append({'case': 'mapping_evidence_missing',
                        'reason': r['reason'], 'message': r['message'],
                        'sync_to_calls': 0})

        # Tracking false -> exact host-confirm-tracking hint; never write it.
        f = Phase15EFixture(self)
        f.mount._tracking = False
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'tracking_required')
        self.assertEqual(r['message'], finder_sync.SYNC_TRACKING_REQUIRED_MESSAGE)
        self.assertEqual(f.mount.tracking_writes, [])
        self.assertEqual(f.mount.sync_calls, [])
        samples.append({'case': 'tracking_false', 'reason': r['reason'],
                        'message': r['message'], 'tracking_writes': [],
                        'sync_to_calls': 0})

        # Required mount state unreadable/false -> refuse.
        for case, configure, reasons in (
                ('slewing_true', lambda m: setattr(m, '_slewing_state', True),
                 ('mount_slewing',)),
                ('slewing_unreadable', lambda m: m.set_read_failure('Slewing', True),
                 ('slewing_unreadable',)),
                ('tracking_unreadable', lambda m: m.set_read_failure('Tracking', True),
                 ('tracking_unreadable',)),
                ('parked_true', lambda m: setattr(m, 'Parked', True),
                 ('mount_parked',)),
                ('can_sync_false', lambda m: setattr(m, 'CanSync', False),
                 ('capability_unavailable',)),
                ('can_sync_missing', lambda m: delattr(m, 'CanSync'),
                 ('capability_unavailable',)),
                ('disconnected',
                 lambda m: (setattr(m, 'Connected', False),
                            setattr(m.AscomMount, 'Connected', False)),
                 ('mount_not_allowed', 'mount_disconnected',
                  'connection_unreadable'))):
            f = Phase15EFixture(self)
            configure(f.mount)
            r = f.prepare()
            self.assertFalse(r['ready'], case)
            self.assertIn(r['reason'], reasons, (case, r))
            self.assertEqual(f.mount.sync_calls, [], case)
            self.assertEqual(f.mount.tracking_writes, [], case)
            samples.append({'case': case, 'reason': r['reason'],
                            'message': r['message'], 'sync_to_calls': 0})
        # Solve Assist active -> explicit refusal, no auto-wait/exposure write.
        f = Phase15EFixture(self)
        f.adapter.solve_assist._job = {'state': 'SOLVING'}
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'solve_assist_active')
        self.assertEqual(f.mount.sync_calls, [])
        f.adapter.solve_assist._job = None
        samples.append({'case': 'solve_assist_active', 'reason': r['reason'],
                        'sync_to_calls': 0})
        # Adaptive solve clock expired before prepare.
        f = Phase15EFixture(self, ttl=90.0)
        f.advance_solve(91.0)
        r = f.prepare()
        self.assertFalse(r['ready'])
        self.assertEqual(r['reason'], 'solve_not_fresh')
        self.assertEqual(f.mount.sync_calls, [])
        samples.append({'case': 'solve_expired', 'reason': r['reason'],
                        'sync_to_calls': 0})
        # Other explicit refusal branches: wrong solution id, running solve,
        # active capture, manual-move admission and provider/header error.
        for case, configure, solution_id, reasons in (
                ('wrong_solution_id', lambda f: None, 'other-solve',
                 ('solve_not_current',)),
                ('solve_still_running',
                 lambda f: setattr(
                     f.adapter.identify, 'current',
                     {'id': 'job-15e-running', 'state': 'running',
                      'task': types.SimpleNamespace(IsCompleted=False),
                      'source': types.SimpleNamespace(
                          IsCancellationRequested=False),
                      'before': {}, 'started': time.monotonic()}), None,
                 ('solve_in_progress',)),
                ('capture_active',
                 lambda f: setattr(f.camera, 'Capturing', True), None,
                 ('capture_active',)),
                ('manual_move_busy',
                 lambda f: f.adapter.control_priority.set(), None,
                 ('busy',)),
                ('provider_header_error',
                 lambda f: setattr(f.provider, 'raise_header', True), None,
                 ('wcs_unavailable', 'provider_unavailable',
                  'provider_error', 'mapping_evidence_mismatch',
                  'mapping_evidence_missing', 'solve_not_fresh'))):
            f = Phase15EFixture(self)
            configure(f)
            r = f.prepare(solution_id=solution_id)
            self.assertFalse(r['ready'], case)
            self.assertIn(r['reason'], reasons, (case, r))
            self.assertEqual(r['sync_to_calls'], 0, case)
            self.assertEqual(f.mount.sync_calls, [], case)
            f.adapter.control_priority.clear()
            f.camera.Capturing = False
            samples.append({'case': case, 'reason': r['reason'],
                            'message': r.get('message'),
                            'sync_to_calls': 0})
        _EVIDENCE['prepare_rejections'] = {'samples': samples}
        write_evidence('prepare_rejections_zero_calls.json',
                       _EVIDENCE['prepare_rejections'])

    def test_cancel_expiry_replay_and_unknown_never_write(self):
        fixture = Phase15EFixture(self)
        prepared = fixture.prepare()
        cancelled = fixture.cancel(operation_id=prepared['operation_id'],
                                   intent_id=prepared['intent_id'])
        self.assertTrue(cancelled['cancelled'])
        self.assertEqual(cancelled['state'], 'cancelled')
        late = fixture.confirm(prepared['intent_id'])
        self.assertFalse(late['accepted'])
        self.assertEqual(late['state'], 'cancelled')
        self.assertEqual(late['sync_to_calls'], 0)
        self.assertEqual(fixture.mount.sync_calls, [])

        fixture2 = Phase15EFixture(self)
        prep2 = fixture2.prepare()
        fixture2.advance_intent(16.0)
        expired = fixture2.confirm(prep2['intent_id'])
        self.assertFalse(expired['accepted'])
        self.assertEqual(expired['state'], 'expired')
        self.assertEqual(expired['reason'], 'confirmation_expired')
        self.assertEqual(fixture2.mount.sync_calls, [])
        status = fixture2.status(prep2['operation_id'])
        self.assertEqual(status['state'], 'expired')
        self.assertEqual(status['sync_to_calls'], 0)

        # Unknown/mismatched intent and operation cannot execute.
        fixture3 = Phase15EFixture(self)
        prep3 = fixture3.prepare()
        wrong_intent = fixture3.confirm('99' * 16,
                                        operation_id=prep3['operation_id'])
        self.assertFalse(wrong_intent['accepted'])
        self.assertEqual(wrong_intent['reason'], 'intent_mismatch')
        self.assertEqual(fixture3.mount.sync_calls, [])
        # Confirming with another operation ID whose intent differs.
        fixture3.prepare(operation_id=OP_ID_2)
        mismatch = fixture3.confirm(prep3['intent_id'], operation_id=OP_ID_2)
        self.assertFalse(mismatch['accepted'])
        self.assertEqual(fixture3.mount.sync_calls, [])
        # Router-level strict shape/unauth rejection before any host action.
        router = fixture3.env.bridge.router
        bad = router.handle({
            'token': TOKEN,
            'command': finder_sync.FINDER_SYNC_CONFIRM_COMMAND,
            'params': {'intent_id': prep3['intent_id'],
                       'operation_id': prep3['operation_id'],
                       'ra_hours': 1.0},
        })
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['error']['code'], 'invalid_params')
        unauth = router.handle({
            'token': 'wrong-token-0123456789abcdef',
            'command': finder_sync.FINDER_SYNC_CANCEL_COMMAND,
            'params': {'intent_id': prep3['intent_id'],
                       'operation_id': prep3['operation_id']},
        })
        self.assertFalse(unauth['ok'])
        self.assertEqual(unauth['error']['code'], 'unauthorized')
        channel_err = fixture3.env.channel.check_sync_request(
            finder_sync.FINDER_SYNC_CONFIRM_COMMAND,
            {'intent_id': prep3['intent_id'],
             'operation_id': prep3['operation_id']},
            'different-device-0001')
        self.assertIn('authenticated device mismatch', channel_err)
        self.assertEqual(fixture3.mount.sync_calls, [])
        _EVIDENCE['cancel_expiry_replay'] = {
            'cancel_state': cancelled['state'],
            'cancel_late_confirm_sync_to_calls': late['sync_to_calls'],
            'expired_state': expired['state'],
            'expired_reason': expired['reason'],
            'wrong_intent_reason': wrong_intent['reason'],
            'router_bad_params': bad['error']['code'],
            'router_unauthorized': unauth['error']['code'],
            'channel_auth_mismatch': channel_err,
            'sync_to_calls_total': 0,
        }
        write_evidence('cancel_expiry_replay_zero_calls.json',
                       _EVIDENCE['cancel_expiry_replay'])

    def test_confirm_revalidates_all_binding_changes_with_zero_writes(self):
        cases = []

        def prepare_then_mutate(name, mutate, expected_reasons,
                                expected_msg=None):
            f = Phase15EFixture(self)
            prep = f.prepare()
            self.assertTrue(prep['ready'], (name, prep))
            mutate(f, prep)
            result = f.confirm(prep['intent_id'])
            self.assertFalse(result['accepted'], (name, result))
            self.assertIn(result.get('reason'), expected_reasons, (name, result))
            if expected_msg is not None:
                self.assertEqual(result.get('message'), expected_msg, (name, result))
            self.assertEqual(f.mount.sync_calls, [], name)
            self.assertEqual(result.get('sync_to_calls', 0), 0, (name, result))
            # Replaying the consumed intent cannot revive it.
            replay = f.confirm(prep['intent_id'])
            self.assertFalse(replay['accepted'], name)
            self.assertEqual(f.mount.sync_calls, [], name)
            cases.append({'case': name, 'reason': result.get('reason'),
                          'state': result.get('state'),
                          'message': result.get('message'),
                          'sync_to_calls': len(f.mount.sync_calls)})

        # WCS header changed after confirmation was shown (stale evidence/WCS).
        prepare_then_mutate(
            'wcs_changed_after_prepare',
            lambda f, p: f.provider.header.__setitem__('CRVAL1', 120.05),
            ('mapping_evidence_mismatch', 'wcs_solution_mismatch',
             'sync_target_changed', 'stale_wcs'))
        # WCS + mapping both changed -> resolver yields a new main-axis coord;
        # host refuses silently switching coordinates and requires new solve.
        def change_wcs_and_mapping(f, prep):
            f.provider.header['CRVAL1'] = 120.05
            f.mapping_obj = Phase15EMapping(
                f.provider.header, f.camera.width, f.camera.height)
            f.adapter.identify.current['mapping'] = f.mapping_obj
        prepare_then_mutate('wcs_and_mapping_changed', change_wcs_and_mapping,
                            ('sync_target_changed',))

        # Electronic coaxial calibration changed after prepare (file edit,
        # bypassing host invalidation so final resolver recheck is what fails).
        def change_calibration(f, prep):
            path = f.adapter.optics_store.path
            with open(path, 'r', encoding='utf-8') as stream:
                doc = json.load(stream)
            entry = doc['profiles'][0]['calibration']
            entry['point'] = {'x': 499.5, 'y': 399.5}
            entry['normalized'] = {'x': 499.5 / f.camera.width,
                                   'y': 399.5 / f.camera.height}
            with open(path, 'w', encoding='utf-8') as stream:
                json.dump(doc, stream)
        prepare_then_mutate(
            'calibration_point_changed', change_calibration,
            ('calibration_changed', 'sync_target_changed'),
            'Sync unavailable \u2014 no trusted WCS')

        # Active profile selection (even same profile id/name) cancels intent.
        prepare_then_mutate(
            'profile_selected_same_name',
            lambda f, p: f.adapter.optics_profile_select(
                {'profile_id': 'default'}),
            ('optics_profile_changed', 'finder_stop', 'cancelled',
             'profile_changed', 'sync_target_changed', 'optics_changed',
             'solve_not_fresh'))

        # Camera geometry changed after prepare.
        def change_camera_geometry(f, prep):
            f.camera.width = 960
            f.buffer_width = f.camera.width
        prepare_then_mutate('camera_width_changed', change_camera_geometry,
                            ('geometry_changed', 'camera_changed',
                             'sync_target_changed', 'solve_not_fresh'))
        # Camera reconnect/device connection generation changed.
        def change_camera_generation(f, prep):
            f.adapter._device_state['generation'] = int(
                f.adapter._device_state.get('generation') or 0) + 1
        prepare_then_mutate('camera_reconnected', change_camera_generation,
                            ('camera_reconnected', 'sync_target_changed'))

        # New solve after prepare (even same coordinates) cannot confirm old.
        def replace_solve(f, prep):
            old_solution = f.job_id
            f.install_solve(job_id='sol-15e-new', mapping=f.mapping_obj)
            self.assertNotEqual(old_solution, f.job_id)
        prepare_then_mutate('new_solve_after_prepare', replace_solve,
                            ('solve_not_current', 'solve_not_fresh',
                             'solve_mismatch', 'sync_target_changed'))

        # Tracking turned off after prepare: never auto-enable, zero write.
        f_track = Phase15EFixture(self)
        prep_track = f_track.prepare()
        f_track.mount._tracking = False
        res_track = f_track.confirm(prep_track['intent_id'])
        self.assertFalse(res_track['accepted'])
        self.assertEqual(res_track['reason'], 'tracking_required')
        self.assertEqual(res_track['message'],
                         finder_sync.SYNC_TRACKING_REQUIRED_MESSAGE)
        self.assertEqual(f_track.mount.tracking_writes, [])
        self.assertEqual(f_track.mount.sync_calls, [])
        cases.append({'case': 'tracking_off_after_prepare',
                      'reason': res_track['reason'],
                      'message': res_track['message'],
                      'tracking_writes': [],
                      'sync_to_calls': 0})

        # Unreadable tracking / slewing after prepare.
        for name, mutate, reason in (
                ('tracking_unreadable_after_prepare',
                 lambda f: f.mount.set_read_failure('Tracking', True),
                 'tracking_unreadable'),
                ('slewing_unreadable_after_prepare',
                 lambda f: f.mount.set_read_failure('Slewing', True),
                 'slewing_unreadable'),
                ('slewing_true_after_prepare',
                 lambda f: setattr(f.mount, '_slewing_state', True),
                 'mount_slewing'),
                ('mount_epoch_unknown_after_prepare',
                 lambda f: setattr(f.mount, 'Epoch', _AxesEpochValue('UNKNOWN')),
                 'mount_epoch_unknown')):
            f = Phase15EFixture(self)
            prep = f.prepare()
            mutate(f)
            result = f.confirm(prep['intent_id'])
            self.assertFalse(result['accepted'], name)
            self.assertEqual(result['reason'], reason, (name, result))
            self.assertEqual(f.mount.sync_calls, [], name)
            cases.append({'case': name, 'reason': result['reason'],
                          'state': result['state'], 'sync_to_calls': 0})

        # Capture conflict started after prepare.
        f = Phase15EFixture(self)
        prep = f.prepare()
        f.camera.Capturing = True
        result = f.confirm(prep['intent_id'])
        self.assertFalse(result['accepted'])
        self.assertEqual(result['reason'], 'capture_active')
        self.assertEqual(f.mount.sync_calls, [])
        f.camera.Capturing = False
        cases.append({'case': 'capture_active_after_prepare',
                      'reason': result['reason'], 'sync_to_calls': 0})

        # Display transform / Target Lock enable-off-name must not change the
        # main-axis value or invalidate the numbered result.
        f = Phase15EFixture(self)
        prep = f.prepare()
        f.app.TargetName = 'Another Locked Target'
        f.app.LockedTarget = {'ra_hours': 1.0, 'dec_deg': 2.0,
                              'epoch': 'J2000'}
        f.app.ZoomPercent = 400
        accepted = f.confirm(prep['intent_id'])
        self.assertTrue(accepted['accepted'], accepted)
        args = f.sync_args()
        self.assertAlmostEqual(args[0][0], G1_RA_HOURS, places=12)
        self.assertAlmostEqual(args[0][1], G1_DEC_DEG, places=12)
        cases.append({'case': 'display_and_target_lock_name_ignored',
                      'accepted': True, 'driver_arguments': args})
        _EVIDENCE['confirm_binding_changes'] = {'cases': cases}
        write_evidence('confirm_binding_changes_zero_calls.json',
                       _EVIDENCE['confirm_binding_changes'])

    def test_sync_to_exception_is_unconfirmed_no_auto_retry(self):
        mount = RaisingSyncMount(tracking=True, slewing=False)
        mount.Epoch = _AxesEpochValue('J2000')
        mount.RA = MOUNT_REPORTED_RA_HOURS
        mount.Dec = MOUNT_REPORTED_DEC_DEG
        fixture = Phase15EFixture(self, mount=mount)
        prepared = fixture.prepare()
        self.assertTrue(prepared['ready'], prepared)
        result = fixture.confirm(prepared['intent_id'])
        self.assertFalse(result['accepted'])
        self.assertTrue(result['unconfirmed'])
        self.assertEqual(result['message'], 'Sync unconfirmed \u00b7 Check mount')
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['sync_to_calls'], 1)
        self.assertEqual(len(mount.sync_calls), 1)
        self.assertEqual(fixture.adapter.solution_validity.state, 'STALE')
        # Replay and status cannot trigger a second native call.
        replay = fixture.confirm(prepared['intent_id'])
        self.assertFalse(replay['accepted'])
        self.assertEqual(len(mount.sync_calls), 1)
        status = fixture.status(prepared['operation_id'])
        self.assertEqual(status['state'], 'unconfirmed')
        self.assertEqual(status['sync_to_calls'], 1)
        _EVIDENCE['sync_unconfirmed'] = {
            'result': {k: result.get(k) for k in
                       ('state', 'accepted', 'unconfirmed', 'message',
                        'reason', 'sync_to_calls')},
            'sync_to_calls': len(mount.sync_calls),
            'replay_sync_to_calls': len(mount.sync_calls),
            'solve_invalidated': fixture.adapter.solution_validity.state,
        }
        write_evidence('sync_unconfirmed_no_retry.json',
                       _EVIDENCE['sync_unconfirmed'])


class Phase15EE4StopRaceTests(unittest.TestCase):
    """E4: STOP/Sync interleavings with explicit submit boundary."""

    def _block_dispatcher(self, fixture):
        entered = threading.Event()
        release = threading.Event()

        def blocker():
            entered.set()
            if not release.wait(6.0):
                raise RuntimeError('simulated dispatcher blocker timeout')
            return 'released'

        thread = threading.Thread(
            target=lambda: fixture.adapter.invoke(blocker),
            name='phase15e-dispatcher-blocker', daemon=True)
        thread.start()
        self.assertTrue(entered.wait(2.0))
        return release, thread

    def _wait_until(self, predicate, timeout=4.0, what='condition'):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        raise AssertionError('timed out waiting for %s' % what)

    def test_e4_1_stop_during_solve_then_late_success_cannot_open_confirm(self):
        f = Phase15EFixture(self)
        frame = f.adapter.invoke(
            lambda: f.adapter._sky_frame_native()['frame'])
        binding = binding_from_frame(frame)
        f.adapter._after_identify_started(binding)
        f.adapter.identify.current = {
            'id': 'job-15e-running', 'state': 'running', 'result': None,
            'finished': None, 'finished_at_utc': None,
        }
        self.assertEqual(f.adapter.solution_validity.state, 'SOLVING')
        stopped = f.stop(stop_id='a1' * 16)
        self.assertTrue(stopped['accepted'])
        self.assertTrue(stopped['stopped'])
        self.assertEqual(stopped['state'], 'stopped')
        self.assertEqual(f.mount.stop_calls, 1)
        # The solve finishes successfully after STOP.
        f.adapter.identify.current = {
            'id': 'job-15e-running', 'state': 'succeeded',
            'result': {
                'success': True, 'stars_found': 42,
                'downscaled': False, 'hi_res': False,
                'field_size_degrees': [10.0, 8.0],
                'orientation_raw': 0.0, 'error_message': None,
                'position': {
                    'right_ascension_raw': CAMERA_CENTER_RA_HOURS,
                    'declination_raw': CAMERA_CENTER_DEC_DEG,
                    'epoch': 'J2000'},
            },
            'mapping': f.mapping_obj,
            'finished': f.solve_clock[0],
            'finished_at_utc': '2026-12-28T12:00:01Z',
        }
        f.adapter._sync_solution_from_identify()
        validity = f.adapter.solution_validity.snapshot()
        self.assertNotEqual(validity['state'], 'FRESH')
        late = f.prepare(solution_id='job-15e-running', operation_id=OP_ID_2)
        self.assertFalse(late['ready'])
        self.assertIn(late['reason'], ('solve_not_fresh', 'solve_not_current',
                                       'solve_not_ready'))
        self.assertEqual(late['sync_to_calls'], 0)
        self.assertEqual(f.adapter._finder_sync_authority.pending_count(), 0)
        self.assertEqual(f.mount.sync_calls, [])
        write_evidence('e4_1_stop_during_solve.json', {
            'stop_result': {k: stopped.get(k) for k in
                            ('accepted', 'stopped', 'state', 'reason')},
            'validity_after_late_success': {
                'state': validity.get('state'), 'reason': validity.get('reason')},
            'late_prepare': {'ready': late['ready'],
                             'reason': late['reason']},
            'pending_intents': 0,
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_e4_2_stop_after_displayed_center_cancels_late_confirm_touch(self):
        f = Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        stopped = f.stop(stop_id='a2' * 16)
        self.assertTrue(stopped['accepted'])
        self.assertTrue(stopped['stopped'])
        self.assertTrue(stopped['pending_sync_cancelled'])
        self.assertEqual(stopped['cancelled_sync_intents'], 1)
        # Late confirmation touch after STOP reached host.
        late = f.confirm(prepared['intent_id'])
        self.assertFalse(late['accepted'])
        self.assertEqual(late['state'], 'cancelled')
        self.assertEqual(late['sync_to_calls'], 0)
        self.assertEqual(f.mount.sync_calls, [])
        # Late prepare carrying the old solve after STOP creates no intent.
        late_prepare = f.prepare(operation_id=OP_ID_2,
                                 solution_id=prepared['solution_id'])
        self.assertFalse(late_prepare['ready'])
        self.assertEqual(late_prepare['sync_to_calls'], 0)
        self.assertEqual(f.adapter._finder_sync_authority.pending_count(), 0)
        write_evidence('e4_2_stop_then_late_touch.json', {
            'stop_result': {k: stopped.get(k) for k in
                            ('accepted', 'stopped', 'pending_sync_cancelled',
                             'cancelled_sync_intents', 'write_generation',
                             'stop_serial')},
            'late_confirm': {'accepted': late['accepted'],
                             'state': late['state'],
                             'reason': late.get('reason'),
                             'sync_to_calls': late['sync_to_calls']},
            'late_prepare': {'ready': late_prepare['ready'],
                             'reason': late_prepare.get('reason')},
            'pending_intents': 0,
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_e4_3_confirm_queued_before_dispatcher_stop_accepted_first_zero_write(self):
        f = Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        generation_before_stop = \
            f.adapter._finder_sync_authority.current_generation
        baseline_actions = len([
            item for item in f.simulated.snapshot()
            if item['kind'] == 'queued' and item['label'] == 'action'])
        release, block_thread = self._block_dispatcher(f)
        confirm_box = {}

        def run_confirm():
            confirm_box['result'] = f.confirm(prepared['intent_id'])

        confirm_thread = threading.Thread(target=run_confirm,
                                          name='phase15e-confirm', daemon=True)
        confirm_thread.start()
        # Confirm has passed admission and is queued behind the dispatcher
        # barrier, but has not entered native submission.
        self._wait_until(
            lambda: len([item for item in f.simulated.snapshot()
                         if item['kind'] == 'queued' and
                         item['label'] == 'action']) >= baseline_actions + 1,
            what='confirm queued on dispatcher')
        stop_box = {}
        stop_thread = threading.Thread(
            target=lambda: stop_box.setdefault('result', f.stop(stop_id='a3' * 16)),
            name='phase15e-stop', daemon=True)
        stop_thread.start()
        authority = f.adapter._finder_sync_authority
        self._wait_until(
            lambda: authority.current_stop_serial >= 1,
            what='STOP accepted by authority before dispatcher release')
        # STOP has been accepted/revoked at the authority while confirm is
        # still waiting for the dispatcher; no native SyncTo yet.
        self.assertEqual(f.mount.sync_calls, [])
        self.assertEqual(authority.status(prepared['operation_id'])['state'],
                         'cancelled')
        release.set()
        block_thread.join(timeout=2.0)
        confirm_thread.join(timeout=4.0)
        stop_thread.join(timeout=4.0)
        self.assertIn('result', confirm_box)
        self.assertIn('result', stop_box)
        result = confirm_box['result']
        stopped = stop_box['result']
        self.assertFalse(result['accepted'], result)
        self.assertEqual(result['sync_to_calls'], 0)
        self.assertEqual(result.get('reason'), 'finder_stop')
        self.assertFalse(result['native_call']['attempted'])
        self.assertEqual(f.mount.sync_calls, [])
        self.assertTrue(stopped['accepted'], stopped)
        self.assertTrue(stopped['stopped'], stopped)
        self.assertEqual(stopped['write_generation'],
                         generation_before_stop + 1)
        self.assertEqual(stopped['stop_serial'], 1)
        write_evidence('e4_3_confirm_queued_stop_first.json', {
            'authority_stop_serial_before_release': 1,
            'generation_before_stop': generation_before_stop,
            'generation_after_stop': stopped['write_generation'],
            'confirm_result': {k: result.get(k) for k in
                               ('accepted', 'state', 'reason', 'sync_to_calls',
                                'native_call')},
            'stop_result': {k: stopped.get(k) for k in
                            ('accepted', 'stopped', 'state',
                             'write_generation', 'stop_serial')},
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_e4_4_prepare_late_after_stop_old_solution_no_intent(self):
        f = Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        f.cancel(operation_id=prepared['operation_id'],
                 intent_id=prepared['intent_id'])
        stopped = f.stop(stop_id='a4' * 16)
        self.assertTrue(stopped['stopped'])
        authority = f.adapter._finder_sync_authority
        gen_before = authority.current_generation
        late = f.prepare(operation_id=OP_ID_2,
                         solution_id=prepared['solution_id'])
        self.assertFalse(late['ready'])
        self.assertIn(late.get('reason'),
                      ('solve_not_fresh', 'generation_changed',
                       'solve_not_current', 'finder_stop'))
        self.assertEqual(late['sync_to_calls'], 0)
        self.assertEqual(authority.pending_count(), 0)
        self.assertEqual(authority.current_generation, gen_before)
        self.assertEqual(f.mount.sync_calls, [])
        write_evidence('e4_4_late_prepare_after_stop.json', {
            'late_prepare': {'ready': late['ready'],
                             'reason': late.get('reason'),
                             'sync_to_calls': late['sync_to_calls']},
            'pending_intents': authority.pending_count(),
            'generation_unchanged': authority.current_generation == gen_before,
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_e4_5_concurrent_confirm_and_lost_response_replay_single_write(self):
        mount = BlockingSyncMount(tracking=True, slewing=False)
        mount.Epoch = _AxesEpochValue('J2000')
        mount.RA = MOUNT_REPORTED_RA_HOURS
        mount.Dec = MOUNT_REPORTED_DEC_DEG
        f = Phase15EFixture(self, mount=mount)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        barrier = threading.Barrier(3)
        results = []

        def run_confirm():
            barrier.wait(3.0)
            try:
                results.append(f.confirm(prepared['intent_id']))
            except Exception as error:
                results.append({'exception': type(error).__name__ + ': ' + str(error)})

        threads = [threading.Thread(target=run_confirm, daemon=True)
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait(3.0)
        self.assertTrue(mount.sync_entered.wait(3.0))
        # While SyncTo is in flight, a third retry/status cannot submit again.
        in_flight = f.confirm(prepared['intent_id'])
        status_in_flight = f.status(prepared['operation_id'])
        self.assertEqual(len(mount.sync_calls), 1)
        self.assertFalse(in_flight['accepted'])
        self.assertEqual(in_flight['sync_to_calls'], 1)
        self.assertEqual(status_in_flight['state'], 'submitting')
        self.assertEqual(status_in_flight['sync_to_calls'], 1)
        mount.sync_release.set()
        for thread in threads:
            thread.join(timeout=4.0)
        self.assertEqual(len(results), 2, results)
        accepted = [item for item in results if item.get('accepted')]
        refused = [item for item in results if not item.get('accepted')]
        self.assertEqual(len(accepted), 1, results)
        self.assertEqual(len(refused), 1, results)
        self.assertEqual(accepted[0]['state'], 'accepted')
        self.assertEqual(len(mount.sync_calls), 1)
        # Lost success response replay returns the stored terminal result.
        replay = f.confirm(prepared['intent_id'])
        self.assertTrue(replay['accepted'])
        self.assertEqual(replay['sync_to_calls'], 1)
        self.assertEqual(len(mount.sync_calls), 1)
        status = f.status(prepared['operation_id'])
        self.assertTrue(status['accepted'])
        self.assertEqual(status['sync_to_calls'], 1)
        self.assertEqual(len(mount.sync_calls), 1)
        write_evidence('e4_5_concurrent_confirm_replay.json', {
            'concurrent_results': [
                {k: item.get(k) for k in
                 ('state', 'accepted', 'reason', 'sync_to_calls')}
                for item in results],
            'in_flight_retry': {k: in_flight.get(k) for k in
                                ('state', 'accepted', 'reason',
                                 'sync_to_calls')},
            'replay_after_success': {k: replay.get(k) for k in
                                     ('state', 'accepted', 'message',
                                      'sync_to_calls')},
            'status_state': status['state'],
            'sync_to_calls': len(mount.sync_calls),
        })

    def test_e4_6_stop_after_syncto_entered_driver_reports_both_no_reversal(self):
        mount = BlockingSyncMount(tracking=True, slewing=False)
        mount.Epoch = _AxesEpochValue('J2000')
        mount.RA = MOUNT_REPORTED_RA_HOURS
        mount.Dec = MOUNT_REPORTED_DEC_DEG
        f = Phase15EFixture(self, mount=mount)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        confirm_box = {}
        confirm_thread = threading.Thread(
            target=lambda: confirm_box.setdefault('result',
                                                  f.confirm(prepared['intent_id'])),
            name='phase15e-sync-entered', daemon=True)
        confirm_thread.start()
        self.assertTrue(mount.sync_entered.wait(3.0))
        self.assertEqual(len(mount.sync_calls), 1)
        stop_box = {}
        stop_thread = threading.Thread(
            target=lambda: stop_box.setdefault('result', f.stop(stop_id='a6' * 16)),
            name='phase15e-stop-after-sync', daemon=True)
        stop_thread.start()
        authority = f.adapter._finder_sync_authority
        self._wait_until(
            lambda: authority.current_stop_serial >= 1,
            what='STOP accepted while SyncTo is in driver')
        mid = authority.status(prepared['operation_id'])
        self.assertEqual(mid['state'], 'submitting')
        self.assertEqual(mid['sync_to_calls'], 1)
        self.assertFalse(mount.sync_release.is_set())
        # Driver returns; STOP then runs on the dispatcher. No rollback call.
        mount.sync_release.set()
        confirm_thread.join(timeout=4.0)
        stop_thread.join(timeout=4.0)
        self.assertIn('result', confirm_box)
        self.assertIn('result', stop_box)
        sync_result = confirm_box['result']
        stop_result = stop_box['result']
        self.assertTrue(sync_result['accepted'], sync_result)
        self.assertEqual(sync_result['state'], 'accepted')
        self.assertEqual(sync_result['sync_to_calls'], 1)
        self.assertTrue(stop_result['accepted'], stop_result)
        self.assertTrue(stop_result['stopped'], stop_result)
        self.assertEqual(stop_result['state'], 'stopped')
        self.assertEqual(stop_result['submitted_sync_not_revoked'], 1)
        self.assertFalse(stop_result['pending_sync_cancelled'])
        final = f.status(prepared['operation_id'])
        self.assertEqual(final['state'], 'accepted')
        self.assertEqual(final['sync_to_calls'], 1)
        self.assertEqual(len(mount.sync_calls), 1)
        methods = mount.methods()
        self.assertLess(methods.index('SyncTo'), methods.index('Stop'))
        self.assertEqual(methods.count('SyncTo'), 1)
        write_evidence('e4_6_stop_after_driver_entered.json', {
            'mid_status': {k: mid.get(k) for k in
                           ('state', 'accepted', 'sync_to_calls')},
            'sync_result': {k: sync_result.get(k) for k in
                            ('state', 'accepted', 'message', 'sync_to_calls')},
            'stop_result': {k: stop_result.get(k) for k in
                            ('state', 'accepted', 'stopped',
                             'submitted_sync_not_revoked',
                             'pending_sync_cancelled', 'stop_serial')},
            'final_state': final['state'],
            'methods_order': methods,
            'sync_to_calls': len(mount.sync_calls),
        })

    def test_e4_7_unconfirmed_stop_replacement_reconnect_no_revival(self):
        samples = []
        # (a) STOP accepted but unconfirmed (driver still reports Slewing).
        class StickySlewingMount(p15a.Phase15FakeMount):
            keep_slewing_after_stop = True

            def Stop(self):
                p15a.Phase15FakeMount.Stop(self)
                if self.keep_slewing_after_stop:
                    self._slewing_state = True

        mount = StickySlewingMount(tracking=True, slewing=False)
        mount.Epoch = _AxesEpochValue('J2000')
        mount.RA = MOUNT_REPORTED_RA_HOURS
        mount.Dec = MOUNT_REPORTED_DEC_DEG
        f = Phase15EFixture(self, mount=mount)
        prep = f.prepare()
        self.assertTrue(prep['ready'], prep)
        stop = f.stop(stop_id='a7' * 16)
        self.assertTrue(stop['accepted'], stop)
        self.assertFalse(stop['stopped'])
        self.assertEqual(stop['state'], 'unconfirmed')
        self.assertTrue(stop['pending_sync_cancelled'])
        late = f.confirm(prep['intent_id'])
        self.assertFalse(late['accepted'])
        # Even if a later read reports Slewing false, the prior unconfirmed
        # stop blocks new Sync until an explicit STOP confirms stopped.
        mount._slewing_state = False
        blocked = f.prepare(operation_id=OP_ID_2, solution_id=f.job_id)
        self.assertFalse(blocked['ready'])
        self.assertEqual(blocked['reason'], 'stop_unconfirmed')
        self.assertEqual(f.mount.sync_calls, [])
        # Explicit STOP now confirms stopped and clears the gate.
        mount.keep_slewing_after_stop = False
        mount._slewing_state = True
        cleared = f.stop(stop_id='a8' * 16)
        self.assertTrue(cleared['accepted'], cleared)
        self.assertTrue(cleared['stopped'], cleared)
        self.assertIsNone(f.adapter._finder_stop_unconfirmed_reason())
        samples.append({
            'case': 'stop_unconfirmed',
            'stop': {k: stop.get(k) for k in
                     ('state', 'accepted', 'stopped', 'pending_sync_cancelled')},
            'prepare_while_unconfirmed': {
                'reason': blocked['reason'], 'ready': blocked['ready']},
            'cleared_by_confirmed_stop': cleared['stopped'],
            'sync_to_calls': len(f.mount.sync_calls),
        })

        # (b) Connection interrupted then restored: old intent unreachable.
        f2 = Phase15EFixture(self)
        prep2 = f2.prepare()
        self.assertTrue(prep2['ready'], prep2)
        f2.mount.Connected = False
        f2.mount.AscomMount.Connected = False
        f2.adapter._finder_note_mount_snapshot_locked(
            mount_module.read_mount_snapshot(f2.app))
        interrupted = f2.confirm(prep2['intent_id'])
        self.assertFalse(interrupted['accepted'])
        self.assertEqual(interrupted['sync_to_calls'], 0)
        self.assertEqual(f2.mount.sync_calls, [])
        # Reconnect the same mount object; the consumed intent never revives.
        f2.mount.Connected = True
        f2.mount.AscomMount.Connected = True
        f2.adapter._finder_note_mount_snapshot_locked(
            mount_module.read_mount_snapshot(f2.app))
        revived = f2.confirm(prep2['intent_id'])
        self.assertFalse(revived['accepted'])
        self.assertEqual(revived['sync_to_calls'], 0)
        self.assertEqual(f2.mount.sync_calls, [])
        self.assertEqual(
            f2.adapter._finder_sync_authority.pending_count(), 0)
        samples.append({
            'case': 'connection_interrupted_reconnect',
            'confirm_interrupted': {
                'state': interrupted.get('state'),
                'reason': interrupted.get('reason'),
                'accepted': interrupted.get('accepted')},
            'confirm_after_reconnect': {
                'state': revived.get('state'),
                'reason': revived.get('reason'),
                'accepted': revived.get('accepted')},
            'pending_intents': 0,
            'sync_to_calls': len(f2.mount.sync_calls),
        })

        # (c) Mount replaced then switched back (same object/name): observed
        # binding transitions cancel the intent; old confirm cannot revive.
        f3 = Phase15EFixture(self)
        prep3 = f3.prepare()
        self.assertTrue(prep3['ready'], prep3)
        replacement = p15a.Phase15FakeMount(
            name=f3.mount.Name, tracking=True, slewing=False)
        replacement.Epoch = _AxesEpochValue('J2000')
        replacement.RA = MOUNT_REPORTED_RA_HOURS
        replacement.Dec = MOUNT_REPORTED_DEC_DEG
        f3.app.Mounts.SelectedMount = replacement
        f3.adapter._finder_note_mount_snapshot_locked(
            mount_module.read_mount_snapshot(f3.app))
        swapped = f3.adapter._finder_sync_authority.status(
            prep3['operation_id'])
        self.assertEqual(swapped['state'], 'cancelled')
        f3.app.Mounts.SelectedMount = f3.mount
        f3.adapter._finder_note_mount_snapshot_locked(
            mount_module.read_mount_snapshot(f3.app))
        old_confirm = f3.confirm(prep3['intent_id'])
        self.assertFalse(old_confirm['accepted'])
        self.assertEqual(old_confirm['sync_to_calls'], 0)
        self.assertEqual(f3.mount.sync_calls, [])
        self.assertEqual(replacement.sync_calls, [])
        self.assertEqual(replacement.stop_calls, 0)
        fresh = f3.prepare(operation_id=OP_ID_2, solution_id=f3.job_id)
        self.assertFalse(fresh['ready'])
        self.assertEqual(f3.mount.sync_calls, [])
        self.assertEqual(replacement.sync_calls, [])
        samples.append({
            'case': 'mount_replaced_and_switched_back',
            'state_after_replacement': swapped['state'],
            'old_confirm': {
                'state': old_confirm.get('state'),
                'reason': old_confirm.get('reason'),
                'accepted': old_confirm.get('accepted')},
            'fresh_prepare_ready': fresh['ready'],
            'fresh_prepare_reason': fresh.get('reason'),
            'old_mount_sync_calls': len(f3.mount.sync_calls),
            'replacement_sync_calls': len(replacement.sync_calls),
            'replacement_stop_calls': replacement.stop_calls,
        })

        # (d) Old device/session STOP binding cannot reach a new device.
        f4 = Phase15EFixture(
            self, device_id='phase15e-sim-device-0002',
            session_id='f' * 32)
        old_stop = {'stop_id': 'a9' * 16, 'device_id': DEVICE_ID,
                    'session_id': SESSION_ID, 'link_generation': 3}
        relay4, transport4, _logs4 = start_sim_relay(
            self, f4, device_id=f4.binding['device_id'])
        transport4.feed(request_frame(
            51, 'finder.stop', old_stop,
            device_id=f4.binding['device_id']))
        old_reply = wait_for_seq(self, transport4, 51)
        self.assertEqual(old_reply['body']['status'], 403)
        self.assertEqual(f4.mount.stop_calls, 0)
        new_stop = f4.stop(stop_id='aa' * 16)
        self.assertTrue(new_stop['stopped'], new_stop)
        self.assertEqual(f4.mount.stop_calls, 1)
        samples.append({
            'case': 'old_stop_binding_new_device',
            'old_stop_http_status': old_reply['body']['status'],
            'old_stop_response': old_reply['body']['body'],
            'new_device_stop_calls_after_old': 0,
            'new_stop_stopped': new_stop['stopped'],
            'new_device_stop_calls_after_new': f4.mount.stop_calls,
        })
        write_evidence('e4_7_unconfirmed_replace_reconnect.json',
                       {'samples': samples})


class Phase15ERelayIntegrationTests(unittest.TestCase):
    """Real UsbLinkRelay dispatch: default closed, sync worker, STOP bypass."""

    def test_default_stop_only_relay_and_environment_refuse_sync(self):
        f = Phase15EFixture(self)
        adapter = f.adapter
        # Re-create an explicit STOP-only simulation environment (default).
        stop_only = _finder_sim_module.FinderStopSimulationEnvironment(
            TOKEN, adapter, f.binding, allowed_commands=None)
        self.addCleanup(stop_only.close)
        self.assertFalse(stop_only.channel.supports_sync)
        self.assertEqual(stop_only.allowed_commands,
                         frozenset(('finder.stop',)))
        with self.assertRaises(finder_sync.FinderSyncProtocolError):
            stop_only.channel.forward_sync(
                finder_sync.FINDER_SYNC_PREPARE_COMMAND,
                {'solution_id': SOLUTION_ID, 'operation_id': OP_ID})
        relay, transport, logs = start_sim_relay(
            self, fixture=None, channel=stop_only.channel)
        params = {'solution_id': SOLUTION_ID, 'operation_id': OP_ID}
        transport.feed(request_frame(71, 'finder.sync.prepare', params))
        reply = wait_for_seq(self, transport, 71)
        self.assertEqual(reply['body']['status'], 403)
        self.assertEqual(reply['body']['body'],
                         {'error': 'finder sync path disabled'})
        self.assertEqual(f.mount.sync_calls, [])
        self.assertNotIn('forward_sync', repr(logs))
        write_evidence('relay_default_closed.json', {
            'environment_allowed_commands':
                sorted(stop_only.allowed_commands),
            'environment_supports_sync': stop_only.channel.supports_sync,
            'relay_sync_reply_status': reply['body']['status'],
            'relay_sync_reply_body': reply['body']['body'],
            'sync_to_calls': len(f.mount.sync_calls),
        })

    def test_relay_strict_validation_and_prepare_confirm_once(self):
        f = Phase15EFixture(self)
        relay, transport, logs = start_sim_relay(self, f)
        capability = bind_channel_over_relay(self, relay, transport,
                                             f.env.channel, seq=5)
        self.assertEqual((capability['stop'], capability['sync']),
                         (True, True))
        ch = f.env.channel
        bad = sync_params(ch, solution_id=SOLUTION_ID, operation_id=OP_ID,
                          ra_hours=7.95)
        transport.feed(request_frame(72, 'finder.sync.prepare', bad))
        bad_reply = wait_for_seq(self, transport, 72)
        self.assertEqual(bad_reply['body']['status'], 403)
        self.assertEqual(f.mount.sync_calls, [])
        # A request without the capability binding is refused at the relay.
        transport.feed(request_frame(
            76, 'finder.sync.prepare',
            {'solution_id': SOLUTION_ID, 'operation_id': OP_ID}))
        unbound_reply = wait_for_seq(self, transport, 76)
        self.assertEqual(unbound_reply['body']['status'], 403)
        transport.feed(request_frame(
            73, 'finder.sync.prepare',
            sync_params(ch, solution_id=SOLUTION_ID, operation_id=OP_ID)))
        prep_reply = wait_for_seq(self, transport, 73)
        self.assertEqual(prep_reply['body']['status'], 200)
        prepared = prep_reply['body']['body']['result']
        self.assertTrue(prepared['ready'], prepared)
        transport.feed(request_frame(
            74, 'finder.sync.confirm',
            sync_params(ch, intent_id=prepared['intent_id'],
                        operation_id=OP_ID)))
        conf_reply = wait_for_seq(self, transport, 74)
        self.assertEqual(conf_reply['body']['status'], 200)
        confirmed = conf_reply['body']['body']['result']
        self.assertTrue(confirmed['accepted'], confirmed)
        self.assertEqual(confirmed['sync_to_calls'], 1)
        self.assertEqual(len(f.mount.sync_calls), 1)
        self.assertEqual(f.mount.sync_calls[0].RightAscension,
                         prepared['ra_hours'])
        # Serial-style replay of the same confirm over the relay cannot write
        # a second time.
        transport.feed(request_frame(
            75, 'finder.sync.confirm',
            sync_params(ch, intent_id=prepared['intent_id'],
                        operation_id=OP_ID)))
        replay = wait_for_seq(self, transport, 75)
        self.assertEqual(replay['body']['status'], 200)
        replay_result = replay['body']['body']['result']
        self.assertTrue(replay_result['accepted'])
        self.assertEqual(replay_result['sync_to_calls'], 1)
        self.assertEqual(len(f.mount.sync_calls), 1)
        write_evidence('relay_sync_dispatch.json', {
            'bad_extra_field_status': bad_reply['body']['status'],
            'bad_extra_field_body': bad_reply['body']['body'],
            'prepare_ready': prepared['ready'],
            'confirm_state': confirmed['state'],
            'confirm_message': confirmed['message'],
            'replay_state': replay_result['state'],
            'replay_sync_to_calls': replay_result['sync_to_calls'],
            'mount_sync_calls': len(f.mount.sync_calls),
        })

    def test_relay_confirm_blocked_before_host_stop_overtakes_zero_write(self):
        f = Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)

        class BlockingConfirmChannel(_finder_stop_module.FinderStopSimulationChannel):
            def __init__(self, inner, gate, entered):
                _finder_stop_module.FinderStopSimulationChannel.__init__(
                    self, inner.token, inner.host, inner.port,
                    {'device_id': inner.device_id,
                     'session_id': inner.session_id}, enable_sync=True)
                self.gate = gate
                self.entered = entered

            def forward_sync(self, command, params, timeout=None):
                if command == finder_sync.FINDER_SYNC_CONFIRM_COMMAND:
                    self.entered.set()
                    if not self.gate.wait(5.0):
                        raise AssertionError('confirm gate timeout')
                return _finder_stop_module.FinderStopSimulationChannel.forward_sync(
                    self, command, params, timeout=timeout)

        gate = threading.Event()
        entered = threading.Event()
        channel = BlockingConfirmChannel(f.env.channel, gate, entered)
        # The adapter checks Finder writes against the channel it is bound to
        # (same as FinderStopSimulationEnvironment does for its own channel).
        f.adapter._finder_sim_channel_ref = channel
        relay, transport, logs = start_sim_relay(
            self, fixture=None, channel=channel)
        capability = bind_channel_over_relay(self, relay, transport, channel,
                                             seq=5)
        self.assertEqual((capability['stop'], capability['sync']),
                         (True, True))
        transport.feed(request_frame(
            81, 'finder.sync.confirm',
            sync_params(channel, intent_id=prepared['intent_id'],
                        operation_id=OP_ID)))
        self.assertTrue(entered.wait(3.0))
        # Confirm is parked in the sync worker before reaching the host.
        self.assertEqual(f.mount.sync_calls, [])
        self.assertEqual(
            f.adapter._finder_sync_authority.status(
                prepared['operation_id'])['state'], 'prepared')
        transport.feed(request_frame(
            82, 'finder.stop',
            stop_params(stop_id='b2' * 16, link_generation=4,
                        request_key=channel.bound_request_key())))
        stop_reply = wait_for_seq(self, transport, 82)
        self.assertEqual(stop_reply['body']['status'], 200)
        stop_result = stop_reply['body']['body']['result']
        self.assertTrue(stop_result['accepted'], stop_result)
        self.assertTrue(stop_result['stopped'], stop_result)
        self.assertTrue(stop_result['pending_sync_cancelled'])
        self.assertEqual(stop_result['cancelled_sync_intents'], 1)
        self.assertEqual(f.mount.sync_calls, [])
        # Release the parked confirm: it reaches the host after STOP and is
        # refused without a native call.
        gate.set()
        conf_reply = wait_for_seq(self, transport, 81)
        self.assertEqual(conf_reply['body']['status'], 200)
        result = conf_reply['body']['body']['result']
        self.assertFalse(result['accepted'], result)
        self.assertEqual(result['state'], 'cancelled')
        self.assertEqual(result['sync_to_calls'], 0)
        self.assertEqual(f.mount.sync_calls, [])
        write_evidence('relay_stop_overtakes_blocked_confirm.json', {
            'stop_result': {k: stop_result.get(k) for k in
                            ('accepted', 'stopped', 'pending_sync_cancelled',
                             'cancelled_sync_intents', 'write_generation')},
            'late_confirm_result': {k: result.get(k) for k in
                                    ('accepted', 'state', 'reason',
                                     'sync_to_calls')},
            'mount_sync_calls': len(f.mount.sync_calls),
        })

    def test_relay_stale_sync_worker_reconnect_dropped_no_resend(self):
        f = Phase15EFixture(self)
        prepared = f.prepare()
        self.assertTrue(prepared['ready'], prepared)
        gate = threading.Event()
        entered = threading.Event()
        probe_error = RuntimeError('gateway unavailable')

        class GateChannel(_finder_stop_module.FinderStopSimulationChannel):
            pass

        # Use a channel whose forward_sync fails slowly for confirm; it is
        # still the production class, so relay validation is real.
        original_forward_sync = f.env.channel.forward_sync

        def delayed_forward_sync(command, params, timeout=None):
            if command == finder_sync.FINDER_SYNC_CONFIRM_COMMAND:
                entered.set()
                if not gate.wait(5.0):
                    raise probe_error
            return original_forward_sync(command, params, timeout=timeout)

        f.env.channel.forward_sync = delayed_forward_sync
        first = p15a.ScriptedSerialTransport('first-sync')
        second = p15a.ScriptedSerialTransport('second-sync')
        relay, transport, logs = start_sim_relay(
            self, fixture=f, transport=first, second_transport=second)
        capability = bind_channel_over_relay(self, relay, first,
                                             f.env.channel, seq=5)
        self.assertEqual((capability['stop'], capability['sync']),
                         (True, True))
        first.feed(request_frame(
            91, 'finder.sync.confirm',
            sync_params(f.env.channel, intent_id=prepared['intent_id'],
                        operation_id=OP_ID)))
        self.assertTrue(entered.wait(3.0))
        # USB reconnect while the sync worker is still awaiting the host.
        first.feed(('error', OSError('simulated unplug sync')))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not any(
                name == 'usb_link_reopened' for name, _kw in logs):
            time.sleep(0.01)
        self.assertTrue(any(name == 'usb_link_reopened' for name, _kw in logs))
        gate.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not any(
                name == 'usb_link_stale_response' for name, _kw in logs):
            time.sleep(0.01)
        # The late sync response is dropped and never written to the new USB.
        self.assertTrue(any(name == 'usb_link_stale_response'
                            for name, _kw in logs), logs)
        self.assertEqual(second.writes, [])
        # Host-side intent state: at most one SyncTo, and a new request on the
        # new link still works.
        status = f.status(prepared['operation_id'])
        self.assertLessEqual(status['sync_to_calls'], 1)
        self.assertLessEqual(len(f.mount.sync_calls), 1)
        # A new solve + fresh prepare after reconnect still works over the
        # relay (and no automatic re-send of the old confirm occurred).
        f.install_solve(job_id='sol-15e-2')
        self.assertEqual(f.adapter.solution_validity.state, 'FRESH')
        first.close()
        # Phase 15R2: the reconnect cleared the old binding; on the new link
        # an unbound Sync request is refused (zero write, zero replay)...
        second.feed(request_frame(
            93, 'finder.sync.prepare',
            {'solution_id': 'sol-15e-2', 'operation_id': OP_ID_2}))
        unbound = wait_for_seq(self, second, 93)
        self.assertEqual(unbound['body']['status'], 403)
        self.assertEqual(len(f.mount.sync_calls), status['sync_to_calls'])
        # ...and a fresh signed binding on the new connection is required.
        capability2 = bind_channel_over_relay(self, relay, second,
                                              f.env.channel, seq=6)
        self.assertNotEqual(capability2['request_key'],
                            capability['request_key'])
        second.feed(request_frame(
            92, 'finder.sync.prepare',
            sync_params(f.env.channel, solution_id='sol-15e-2',
                        operation_id=OP_ID_2)))
        reply = wait_for_seq(self, second, 92)
        self.assertEqual(reply['body']['status'], 200)
        self.assertTrue(reply['body']['body']['result']['ready'])
        self.assertEqual(len(f.mount.sync_calls),
                         status['sync_to_calls'])
        write_evidence('relay_sync_stale_reconnect.json', {
            'log_names': [name for name, _kw in logs],
            'second_transport_writes_after_late_response': 0,
            'host_confirm_sync_to_calls': status['sync_to_calls'],
            'mount_sync_calls': len(f.mount.sync_calls),
            'new_prepare_after_reconnect_ready':
                reply['body']['body']['result']['ready'],
        })


class Phase15EFirmwareSimUiTests(unittest.TestCase):
    """Firmware SIM-only E1/E4 UI/workflow: actual C module + static wiring."""

    def test_firmware_sync_ui_pure_c_host_tests(self):
        import shutil
        import subprocess
        fw = ROOT / 'firmware'
        main_dir = fw / 'main'
        cc = _host_cc()
        if cc is None:
            self.skipTest('no host C compiler (cc/clang/gcc) available; required for Phase 15E host C tests')
        temp = tempfile.TemporaryDirectory(prefix='phase15e-c-')
        self.addCleanup(temp.cleanup)
        exe = os.path.join(temp.name, 'test_finder_sync_ui')
        cmd = [cc, '-std=c99', '-Wall', '-Wextra', '-Werror',
               '-I', str(main_dir), str(main_dir / 'finder_sync_ui.c'),
               str(fw / 'host_tests' / 'test_finder_sync_ui.c'),
               '-o', exe, '-lm']
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        run = subprocess.run([exe], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('finder_sync_ui: all checks passed (130)', run.stdout)
        src = (main_dir / 'finder_sync_ui.c').read_text(encoding='utf-8')
        hdr = (main_dir / 'finder_sync_ui.h').read_text(encoding='utf-8')
        for forbidden in ('malloc', 'free(', 'calloc(', 'realloc(',
                          'heap_caps_', 'xSemaphore', 'tinyusb', 'mbedtls',
                          'lv_', 'SyncTo', 'mount.sync'):
            self.assertNotIn(forbidden, src)
        for forbidden in ('malloc', 'free(', 'calloc(', 'realloc(',
                          'heap_caps_', 'xSemaphore', 'tinyusb', 'mbedtls',
                          'lv_', '#include <stdio.h>'):
            self.assertNotIn(forbidden, hdr)
        for token in ('FINDER_SYNC_LABEL_TEXT',
                      'Main scope center \\xC2\\xB7 J2000',
                      'Sync accepted \\xC2\\xB7 Solve again',
                      'Sync unconfirmed \\xC2\\xB7 Check mount',
                      'Mount pointing coordinates will be updated',
                      'FINDER_SYNC_TRACKING_REQUIRED_TEXT'):
            self.assertIn(token, hdr)
        write_evidence('firmware_host_c_test.json', {
            'command': 'cc -std=c99 -Wall -Wextra -Werror '
                       'firmware/main/finder_sync_ui.c '
                       'firmware/host_tests/test_finder_sync_ui.c -lm',
            'exit_code': 0,
            'output': run.stdout.strip(),
            'checks': 130,
            'pure_c_no_hardware_or_allocation_symbols': True,
        })

    def test_firmware_sim_gate_wiring_and_default_task_count(self):
        fw = ROOT / 'firmware'
        main_c = (fw / 'main' / 'main.c').read_text(encoding='utf-8')
        cmake = (fw / 'main' / 'CMakeLists.txt').read_text(encoding='utf-8')
        usb_c = (fw / 'main' / 'usb_link.c').read_text(encoding='utf-8')
        cfg = (fw / 'main' / 'finder_config.h').read_text(encoding='utf-8')
        # Default task count unchanged; no new tasks in SIM Sync flow.
        # Phase 15R1: the only extra task is the SIM-only key-scan task
        # (finder_stop_scan, compiled/created inside #if FINDER_SIM_STOP_ENABLED);
        # the default build keeps exactly the two original tasks.
        creates = (main_c.count('xTaskCreate(') +
                   main_c.count('xTaskCreateWithCaps('))
        self.assertEqual(creates, 3)
        scan_idx = main_c.index('xTaskCreate(stop_scan_tick')
        gate_open = main_c.rfind('#if FINDER_SIM_STOP_ENABLED', 0, scan_idx)
        gate_close = main_c.index('#endif', scan_idx)
        self.assertGreater(gate_open, 0)
        self.assertLess(gate_open, scan_idx)
        self.assertGreater(gate_close, scan_idx)
        default_part = main_c[:gate_open] + main_c[gate_close:]
        self.assertEqual(default_part.count('xTaskCreate(') +
                         default_part.count('xTaskCreateWithCaps('), 2)
        self.assertNotIn('xTaskCreate(sync', main_c)
        self.assertNotIn('xTaskCreateWithCaps(sync', main_c)
        # CMake includes both SIM modules only inside the default-off gate.
        gate = cmake[cmake.index('if(CONFIG_TOUCHUI_FINDER_SIM_STOP)'):
                     cmake.index('endif()', cmake.index(
                         'if(CONFIG_TOUCHUI_FINDER_SIM_STOP)')) + len('endif()')]
        self.assertIn('list(APPEND TOUCHUI_FINDER_SRCS "finder_stop.c")', gate)
        self.assertIn('list(APPEND TOUCHUI_FINDER_SRCS "finder_sync_ui.c")', gate)
        kconfig = (fw / 'main' / 'Kconfig.projbuild').read_text(encoding='utf-8')
        self.assertRegex(kconfig, r'config TOUCHUI_FINDER_SIM_STOP[\s\S]*?default n')
        self.assertIn('CONFIG_TOUCHUI_FINDER_SIM_STOP', cfg)
        # Entry/modal/buttons only built in SIM mode; STOP remains top-layer.
        self.assertIn('#if FINDER_SIM_STOP_ENABLED\n    build_sync_ui(scr);\n#endif',
                      main_c)
        build = main_c[main_c.index('static void build_ui(void)'):
                       main_c.index('static void update_ui(')]
        self.assertLess(build.index('build_sleep_overlay();'),
                        build.index('build_stop_controls();'))
        # Phase 15R1: the SIM STOP/Sync section is introduced by the shared
        # STOP interaction comment header (one #if block up to build_ui).
        sim_start = main_c.index('#if FINDER_SIM_STOP_ENABLED\n/* ---- Phase 15R1 shared STOP interaction judgement')
        sim_end = main_c.index('#endif\n\nstatic void build_ui(void)')
        sim = main_c[sim_start:sim_end]
        for token in ('"Solve & Sync"', '"Sync mount"', '"Cancel"',
                      'FINDER_SYNC_LABEL_TEXT', 'FINDER_SYNC_WILL_UPDATE_TEXT',
                      'finder_sync_confirm_press', 'finder_sync_confirm_release',
                      'finder_sync_confirm_disarm', 'LV_EVENT_PRESSED',
                      'LV_EVENT_RELEASED', 'LV_EVENT_PRESS_LOST',
                      'finder_sync_on_stop', 'finder_sync_on_link_lost',
                      'finder_sync_on_external_change', 'finder_sync_cancel',
                      'FINDER_SYNC_UNCALIBRATED_TEXT',
                      '"finder.sync.prepare"', '"finder.sync.confirm"',
                      '"finder.sync.cancel"',
                      'finder_sync_format_prepare_params',
                      'finder_sync_format_confirm_params',
                      'finder_sync_format_cancel_params',
                      'finder_sync_on_prepare_result',
                      'finder_sync_on_confirm_result'):
            self.assertIn(token, sim, token)
        # The USB side never sends mount.sync/SyncTo or accepts coordinates.
        self.assertNotIn('mount.sync', main_c)
        self.assertNotIn('mount.sync', usb_c)
        self.assertNotIn('SyncTo', main_c)
        self.assertNotIn('SyncTo', usb_c)
        # The SIM Sync section only sends the four narrow exact-key requests;
        # any ra_hours/dec_deg in it are read-only host response display data.
        for request_key in ('"device_id"', '"session_id"', '"trusted"',
                            '"sim"', '"priority"'):
            self.assertNotIn(request_key, sim)
        # STOP trigger invalidates the flow before priority STOP is queued.
        trigger_start = sim.index('static finder_stop_press_result_t stop_button_trigger(int count)')
        trigger = sim[trigger_start:
                      sim.index('static void stop_touch_deliver(', trigger_start)]
        self.assertIn('finder_sync_on_stop(&g_sync_ctx', trigger)
        self.assertIn('usb_link_stop_press();', trigger)
        # Preview/touch guards include the entry rectangle; modal blocks taps.
        self.assertIn('finder_sync_entry_rect_contains(x, y)',
                      main_c[main_c.index('static bool preview_point_allowed'):
                              main_c.index('static void alignment_page_open_cb')])
        self.assertIn('sync_page = sync_modal_visible();', main_c)
        self.assertIn('stop_ui_refresh();\n    sync_ui_refresh();', main_c)
        # Confirm button geometry remains separated from STOP and Solve dock.
        hdr = (fw / 'main' / 'finder_sync_ui.h').read_text(encoding='utf-8')
        self.assertIn('#define FINDER_STOP_BTN_X        510', cfg)
        self.assertIn('#define FINDER_STOP_BTN_Y        2', cfg)
        self.assertIn('#define FINDER_STOP_BTN_W        180', cfg)
        # Phase 15R1 trial size: 180x80 visible STOP at (510,2).
        self.assertIn('#define FINDER_STOP_BTN_H        80', cfg)
        self.assertIn('#define FINDER_SYNC_CONFIRM_X    48', hdr)
        self.assertIn('#define FINDER_SYNC_CONFIRM_Y    468', hdr)
        self.assertIn('#define FINDER_SYNC_CONFIRM_W    184', hdr)
        self.assertIn('#define FINDER_SYNC_CONFIRM_H    60', hdr)
        self.assertLess(48 + 184, 532)
        self.assertLess(468 + 60, 592 + 4)
        # E4 wiring: STOP/link loss/new solve/camera/optics invalidate flow.
        self.assertIn('sync_ui_link_lost();', main_c)
        self.assertIn('sync_ui_invalidate_external("new_solve");', main_c)
        self.assertIn('sync_ui_invalidate_external("camera_changed");', main_c)
        self.assertIn('sync_ui_invalidate_external("optics_changed");', main_c)
        self.assertIn('sync_after_solve_poll();', main_c)
        self.assertIn('case CMD_SYNC_START:', main_c)
        self.assertIn('case CMD_SYNC_CONFIRM:', main_c)
        self.assertIn('case CMD_SYNC_CANCEL:', main_c)
        write_evidence('firmware_sim_wiring.json', {
            'default_task_count': creates,
            'cmake_sim_gate_includes_sync_ui': True,
            'entry_label': 'Solve & Sync',
            'confirm_label': 'Sync mount',
            'confirm_rect': [48, 468, 184, 60],
            'stop_rect': [510, 2, 180, 48],
            'solve_dock_rect': [8, 596, 229, 84],
            'separated_from_stop_and_solve_dock': True,
            'no_mount_sync_or_syncto_in_firmware': True,
            'new_touch_press_release_callbacks': True,
            'stop_invalidates_before_priority_stop': True,
            'sim_code_compiles_in_esp_idf_build': 'verified outside pytest (see build logs)',
        })


class Phase15EDefaultClosedTests(unittest.TestCase):
    def test_default_adapter_registers_no_finder_sync_or_stop_handlers(self):
        f = Phase15EFixture(self)
        plain = f.module.SharpCapControlAdapter(f.app, f.temp.name)
        self.addCleanup(plain.close)
        self.assertIsNone(plain.finder_stop_simulation_binding())
        self.assertIsNone(plain.finder_sync_simulation_binding())
        self.assertEqual(plain.finder_write_generation, 0)
        for command in finder_sync.FINDER_SYNC_COMMANDS:
            self.assertNotIn(command, plain.command_handlers)
            self.assertNotIn(command, f.module.SharpCapControlAdapter.allowed_commands)
        self.assertNotIn('finder.stop', plain.command_handlers)
        # Existing desktop mount.sync stays registered; compatibility intact.
        self.assertIn('mount.sync', plain.command_handlers)
        write_evidence('default_adapter_closed.json', {
            'finder_stop_binding': None,
            'finder_sync_binding': None,
            'finder_sync_handlers_registered': 0,
            'finder_stop_handler_registered': False,
            'write_generation': plain.finder_write_generation,
            'desktop_mount_sync_compatible': True,
        })
