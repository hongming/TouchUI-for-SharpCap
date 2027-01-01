#!/usr/bin/env python3
"""Phase 15R development-only capture tool (offline simulated by default).

This tool is NEVER packaged and never runs automatically.  It orchestrates
software-only trials against the in-process L1 fixtures (FakeMount,
FinderStopSimulationEnvironment, real UsbLinkRelay, real firmware C code
compiled on the host).  No serial port is opened, no board is touched, no
SharpCap/Gateway is launched and no credential is read.

Commands (all write a redacted JSONL event file under --session-dir):

  python3 tools/phase15r_capture.py preflight   --session-dir DIR [--mode simulated]
  python3 tools/phase15r_capture.py start       --session-dir DIR [--mode simulated]
  python3 tools/phase15r_capture.py ready       --session-dir DIR --trial T
  python3 tools/phase15r_capture.py counts      --session-dir DIR
  python3 tools/phase15r_capture.py export      --session-dir DIR --trial T --out FILE
  python3 tools/phase15r_capture.py stop        --session-dir DIR
  python3 tools/phase15r_capture.py cleanup     --session-dir DIR
  python3 tools/phase15r_capture.py replay      --input FILE|- [--run-id R --trial T]
                                                  [--clock-id C] [--boot-alias B]
                                                  [--json] [--out FILE]

`replay` (Phase 15R4A-5) is a purely offline analysis of local ordinary
files (or `--input -` stdin): it never opens a device, pipe, network address
or serial port, never falls back to live capture, and never triggers a new
STOP or Sync.  It reads redacted observation records (board-side export from
the real host C code, L1 simulated events or synthetic negative samples),
reconstructs each operation round and reports where a STOP stopped advancing
plus the loss counts.  `--mode real` is refused with exit code 2 for every
command, including replay.

Events use only short aliases (trial id, op_alias), enum names and monotonic
timestamps.  They never contain device ids, secrets, session ids, tokens,
HMAC tags, request keys or raw wire frames.

Real-board mode (`--mode real --board <id> --char-port <CH343> --cdc-port
<CDC> --host <isolated test host> --authorize-stage 15R5|15R6|15R7`) is
explicitly NOT implemented here: the task book requires the operator to send
the 15R5 real-board instruction naming the specific board and isolated test
host first.  Without that authorization every real-mode call is refused with
exit code 2 and no serial port code exists in this file.  The real-board
steps planned for that stage are documented at the bottom of this file
(preflight -> start capture -> per-trial ready prompt -> counts -> export
trial -> stop -> cleanup), with the CH343 UART reserved for flash/diagnostic
capture and the TinyUSB CDC product port held by the single test relay.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / 'tests', ROOT / 'tools'):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

TOOL_VERSION = 'phase15r-capture-1'


def _now_ms():
    return int(time.monotonic() * 1000)


def _event(run_id, trial, source, op_alias, side, event, result, reason=''):
    return {
        'run_id': run_id,
        'trial': trial,
        'source': source,
        'op_alias': op_alias,
        'side': side,
        'event': event,
        'monotonic_ms': _now_ms(),
        'result': result,
        'reason': reason,
    }


class Session(object):
    def __init__(self, session_dir, mode):
        self.dir = Path(session_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.dir / 'session.json'
        self.events_path = self.dir / 'events.jsonl'
        self.meta = self._load() or {}
        self.mode = mode or self.meta.get('mode') or 'simulated'

    def _load(self):
        if not self.meta_path.is_file():
            return None
        try:
            return json.loads(self.meta_path.read_text(encoding='utf-8'))
        except ValueError:
            return None

    def save(self):
        self.meta_path.write_text(json.dumps(self.meta, indent=1, sort_keys=True) + '\n',
                                  encoding='utf-8')

    def append(self, ev):
        with self.events_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(ev, sort_keys=True) + '\n')

    def events(self):
        if not self.events_path.is_file():
            return []
        out = []
        for line in self.events_path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return out

    @property
    def run_id(self):
        return self.meta.get('run_id', 'run')


def _refuse_real(args):
    sys.stderr.write(
        'real-board mode is not available: Phase 15R requires explicit '
        'operator authorization for the specific board, port and isolated '
        'test host (see the 15R phase record); this tool opens no serial '
        'port and requires --mode simulated or replay.\n')
    return 2


def cmd_preflight(args):
    if args.mode == 'real':
        return _refuse_real(args)
    session = Session(args.session_dir, 'simulated')
    checks = []
    ok = True
    # 1. host C compiler for the real firmware C state machines
    import shutil
    cc = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    checks.append({'check': 'host_cc', 'ok': bool(cc)})
    ok = ok and bool(cc)
    # 2. firmware sources present
    for rel in ('firmware/main/finder_stop.c', 'firmware/main/usb_link.c',
                'firmware/main/finder_obs.c', 'firmware/main/finder_sync_ui.c'):
        present = (ROOT / rel).is_file()
        checks.append({'check': 'source:' + rel, 'ok': present})
        ok = ok and present
    # 3. default product gate: the SIM flag must stay off unless explicitly
    # enabled.  The committed sdkconfig.defaults has no SIM line and the
    # Kconfig entry defaults to n.  A generated firmware/sdkconfig is not
    # committed; if one is present (a developer's local build), it may hold
    # the documented opt-in SIM build (CONFIG_TOUCHUI_FINDER_SIM_STOP=y), so
    # it is reported for information only.  No serial port is opened and no
    # board is contacted, so a local SIM build never reaches hardware here.
    defaults_path = ROOT / 'firmware' / 'sdkconfig.defaults'
    defaults = defaults_path.read_text(encoding='utf-8') if defaults_path.is_file() else ''
    sim_defaults = any(line.strip().startswith('CONFIG_TOUCHUI_FINDER_SIM_STOP=')
                       and line.strip() != 'CONFIG_TOUCHUI_FINDER_SIM_STOP=n'
                       for line in defaults.splitlines())
    kcfg_path = ROOT / 'firmware' / 'main' / 'Kconfig.projbuild'
    kcfg = kcfg_path.read_text(encoding='utf-8') if kcfg_path.is_file() else ''
    sim_kconfig_default = None
    kidx = kcfg.find('config TOUCHUI_FINDER_SIM_STOP')
    if kidx >= 0:
        for line in kcfg[kidx:kidx + 400].splitlines()[1:]:
            st = line.strip()
            if st.startswith('default '):
                sim_kconfig_default = st.split()[1]
                break
            if st.startswith('config ') or st.startswith('choice') or st.startswith('endchoice'):
                break
    sim_default_off = (not sim_defaults) and sim_kconfig_default in ('n', 'false', '0')
    local_path = ROOT / 'firmware' / 'sdkconfig'
    local_sim_on = False
    if local_path.is_file():
        local_sim_on = any(line.strip() == 'CONFIG_TOUCHUI_FINDER_SIM_STOP=y'
                           for line in local_path.read_text(encoding='utf-8').splitlines())
    checks.append({'check': 'repo_sdkconfig_sim_off', 'ok': sim_default_off})
    ok = ok and sim_default_off
    # A local developer tree may hold the documented opt-in SIM-only build
    # (CONFIG_TOUCHUI_FINDER_SIM_STOP=y).  That is allowed here because the
    # simulated mode opens no serial port and contacts no board; it is
    # reported separately and never mounted, flashed or sent to hardware.
    checks.append({'check': 'local_sim_build_simulated_only',
                   'ok': True, 'sim_enabled': local_sim_on})
    local_note = {'local_sdkconfig_present': local_path.is_file(),
                  'local_sdkconfig_sim_on': local_sim_on}
    # 4. simulated mode only: no serial ports opened here by design
    checks.append({'check': 'no_serial_ports', 'ok': True})
    result = {'tool': TOOL_VERSION, 'mode': 'simulated', 'ok': ok,
              'checks': checks, 'serial_opened': False, 'board_contacted': False}
    result.update(local_note)
    (session.dir / 'preflight.json').write_text(json.dumps(result, indent=1) + '\n',
                                                encoding='utf-8')
    session.meta.update({'tool': TOOL_VERSION, 'mode': 'simulated',
                         'preflight_ok': ok, 'preflight_at_ms': _now_ms()})
    session.save()
    print(json.dumps(result))
    return 0 if ok else 1


def cmd_start(args):
    if args.mode == 'real':
        return _refuse_real(args)
    session = Session(args.session_dir, 'simulated')
    if not session.meta.get('preflight_ok'):
        sys.stderr.write('preflight must pass before start\n')
        return 1
    if session.meta.get('running'):
        sys.stderr.write('session already running (pid %s)\n' % session.meta.get('owner_pid'))
        return 1
    run_id = session.meta.get('run_id') or ('sim-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()))
    session.meta.update({'run_id': run_id, 'mode': 'simulated', 'running': True,
                         'owner_pid': os.getpid(), 'started_at_ms': _now_ms()})
    session.save()
    session.append(_event(run_id, 0, 'capture', 'session', 'host', 'session_started',
                          'ok', 'simulated'))
    print(json.dumps({'run_id': run_id, 'running': True, 'mode': 'simulated'}))
    return 0


# ---------------------------------------------------------------------------
# Simulated trials: reuse the in-process L1 fixtures (real firmware C state
# machine + real relay + FakeMount + isolated loopback fake host).
# ---------------------------------------------------------------------------

def _trial_setup(testcase):
    import test_finder_ui_phase15a as p15a
    import test_finder_ui_phase15b as p15b
    import bridge.finder_stop as finder_stop
    import bridge.usb_link as usb_link
    import tempfile
    import threading
    temp = tempfile.TemporaryDirectory(prefix='phase15r-capture-')
    testcase.addCleanup(temp.cleanup)
    store = usb_link.DeviceStore(os.path.join(temp.name, 'usb_devices.json'))
    store.add(p15b.DEVICE_ID, 'phase15r capture', p15b.SECRET)
    fake_host = p15a.BlockingGateway(blocked=('camera.select',))
    testcase.addCleanup(fake_host.close)
    channel = finder_stop.FinderStopSimulationChannel(
        p15b.TOKEN, '127.0.0.1', fake_host.port,
        {'device_id': p15b.DEVICE_ID, 'session_id': p15b.SESSION_ID},
        enable_sync=False)
    channel.token = p15a.TOKEN
    forwarder = usb_link.GatewayForwarder(p15a.TOKEN, '127.0.0.1', fake_host.port,
                                          timeout=8.0)
    transport = p15a.ScriptedSerialTransport('phase15r-capture')
    testcase.addCleanup(transport.close)
    relay = usb_link.UsbLinkRelay(transport, forwarder, store,
                                  finder_stop_channel=channel)
    testcase.addCleanup(relay.stop)
    relay.start()
    epoch = relay._transport_epoch
    key = channel.finder_sim_connection_key(epoch)
    challenge = {'version': 1, 'seq': 2, 'link_generation': 1,
                 'device_id': channel.device_id, 'session_id': channel.session_id,
                 'transport_epoch': epoch, 'nonce': 'ef' * 16, 'request_key': key}
    transport.feed(p15b.request_frame(2, 'host.diagnostics',
                                      {'finder_sim_challenge': challenge}))
    capability = None
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        for item in p15b.decode_responses(transport):
            body = item.get('body')
            if (item['seq'] == 2 and isinstance(body, dict) and
                    isinstance(body.get('body'), dict) and
                    isinstance(body['body'].get('result'), dict) and
                    body['body']['result'].get('finder_sim')):
                capability = body['body']['result']['finder_sim']
        if capability:
            break
        time.sleep(0.01)
    return channel, transport, fake_host, relay, capability


def _run_trial(run_id, trial, session, kind):
    """One simulated trial.  kind: 'stop' | 'stop_preempts_camera' |
    'sync_cancelled_by_stop' | 'no_capability' | 'stop_timeout_unconfirmed'."""
    import test_finder_ui_phase15r3 as r3
    run_id = run_id
    events = []
    result = {'trial': trial, 'kind': kind}

    class _T(object):
        def __init__(self_inner):
            self_inner._cleanups = []

        def addCleanup(self_inner, fn, *a, **k):
            self_inner._cleanups.append((fn, a, k))

        def close(self_inner):
            for fn, a, k in reversed(self_inner._cleanups):
                try:
                    fn(*a, **k)
                except Exception:
                    pass

    holder = _T()
    try:
        channel, transport, fake_host, relay, capability = _trial_setup(holder)
        events.append(_event(run_id, trial, 'relay', 'stop', 'host', 'capability',
                             'declared' if capability else 'missing',
                             'bound' if capability and capability.get('request_key') == channel.bound_request_key() else 'unbound'))
        if kind == 'no_capability':
            # A relay without any simulation channel: zero writes.
            params = {'stop_id': 'aa' * 16, 'device_id': r3.p15b.DEVICE_ID,
                      'session_id': r3.p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1, 'finder_sim_request': 'bb' * 16}
            transport.feed(r3.p15b.request_frame(9, 'finder.stop', params))
            reply = None
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                for item in r3.p15b.decode_responses(transport):
                    if item['seq'] == 9:
                        reply = item
                if reply:
                    break
                time.sleep(0.01)
            status = reply['body']['status'] if reply and isinstance(reply.get('body'), dict) else 0
            result.update({'status': status,
                           'host_commands': [c['command'] for c in fake_host.calls]})
            events.append(_event(run_id, trial, 'relay', 'stop', 'host',
                                 'foreign_stop_reply', str(status), 'rejected'))
        elif kind == 'stop':
            params = {'stop_id': 'c%031x' % trial, 'device_id': r3.p15b.DEVICE_ID,
                      'session_id': r3.p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1,
                      'finder_sim_request': channel.bound_request_key()}
            press_at = time.monotonic()
            transport.feed(r3.p15b.request_frame(11, 'finder.stop', params))
            status = 0
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                for item in r3.p15b.decode_responses(transport):
                    body = item.get('body')
                    if (item['seq'] == 11 and isinstance(body, dict) and
                            isinstance(body.get('body'), dict) and
                            isinstance(body['body'].get('result'), dict)):
                        status = body['status']
                if status:
                    break
                time.sleep(0.01)
            done_at = time.monotonic()
            result.update({'status': status, 'press_to_reply_ms':
                           round((done_at - press_at) * 1000, 2),
                           'host_commands': [c['command'] for c in fake_host.calls]})
            events.append(_event(run_id, trial, 'relay', 'stop', 'host',
                                 'stop_reply', str(status), 'sim_command=fake'))
        elif kind == 'stop_preempts_camera':
            transport.feed(r3.p15b.request_frame(10, 'camera.select', {'camera': 1}))
            fake_host.wait_entered('camera.select', 3.0)
            params = {'stop_id': 'd%031x' % trial, 'device_id': r3.p15b.DEVICE_ID,
                      'session_id': r3.p15b.SESSION_ID, 'link_generation': 1,
                      'finder_sim_version': 1,
                      'finder_sim_request': channel.bound_request_key()}
            press_at = time.monotonic()
            transport.feed(r3.p15b.request_frame(11, 'finder.stop', params))
            entered = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                for call in list(fake_host.calls):
                    if call['command'] == 'finder.stop':
                        entered = call['entered_at']
                if entered:
                    break
                time.sleep(0.005)
            fake_host.release('camera.select')
            time.sleep(0.05)
            result.update({'preempted': entered is not None,
                           'press_to_host_ms': (round((entered - press_at) * 1000, 2)
                                                if entered else None)})
            events.append(_event(run_id, trial, 'relay', 'stop', 'host',
                                 'preempt', 'ok' if entered else 'failed',
                                 'camera_select_blocked'))
        elif kind == 'sync_cancelled_by_stop':
            # Real channel with Sync disabled: prepare is refused 403.
            params = {'solution_id': 's%031x' % trial, 'operation_id': '1' * 32,
                      'finder_sim_version': 1,
                      'finder_sim_request': channel.bound_request_key()}
            transport.feed(r3.p15b.request_frame(12, 'finder.sync.prepare', params))
            status = 0
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                for item in r3.p15b.decode_responses(transport):
                    if item['seq'] == 12 and isinstance(item.get('body'), dict):
                        status = item['body'].get('status', 0)
                if status:
                    break
                time.sleep(0.01)
            result.update({'status': status, 'host_commands': [c['command'] for c in fake_host.calls]})
            events.append(_event(run_id, trial, 'relay', 'sync', 'host',
                                 'sync_prepare', str(status), 'sync_disabled'))
        elif kind == 'sync_confirmed_once':
            # Real adapter simulation fixture: one explicit confirmed Sync
            # writes exactly once to the FakeMount (SyncTo call count == 1).
            import test_finder_ui_phase15e as p15e
            f = p15e.Phase15EFixture(holder)
            prepared = f.prepare()
            confirmed = f.confirm(prepared['intent_id']) if prepared.get('ready') else {}
            result.update({'prepared_ready': bool(prepared.get('ready')),
                           'accepted': bool(confirmed.get('accepted')),
                           'state': confirmed.get('state'),
                           'sync_to_calls': int(confirmed.get('sync_to_calls', 0)),
                           'mount_sync_calls': len(f.mount.sync_calls)})
            events.append(_event(run_id, trial, 'adapter', 'sync', 'host',
                                 'sync_confirm', str(result['state']),
                                 'sync_to_calls=%d' % result['sync_to_calls']))
        elif kind == 'stop_timeout_unconfirmed':
            # Real firmware finder_stop.c via ctypes: reply at deadline+1 ms.
            lib = r3._stop_lib()
            ctx = r3._ctx(seq=1234, link_generation=1, requested_ms=1000, timeout_ms=5000)
            applied = r3._apply(ctx, r3._rx(seq=1234, link_generation=1), 6001)
            promoted = r3._promote(ctx)
            result.update({'applied': applied, 'promoted': promoted,
                           'label': r3._label(ctx)})
            events.append(_event(run_id, trial, 'firmware', 'stop', 'board',
                                 'late_reply', r3._label(ctx), 'deadline+1ms'))
        else:
            raise ValueError('unknown trial kind ' + kind)
    finally:
        holder.close()
    return result, events


def _kind_for(trial):
    kinds = ['stop', 'stop_preempts_camera', 'sync_cancelled_by_stop',
             'stop_timeout_unconfirmed', 'no_capability', 'sync_confirmed_once']
    return kinds[(trial - 1) % len(kinds)]


def cmd_ready(args):
    session = Session(args.session_dir, 'simulated')
    if not session.meta.get('running'):
        sys.stderr.write('session is not running (run start first)\n')
        return 1
    kind = args.kind or _kind_for(args.trial)
    result, events = _run_trial(session.run_id, args.trial, session, kind)
    for ev in events:
        session.append(ev)
    (session.dir / ('trial_%03d.json' % args.trial)).write_text(
        json.dumps(result, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps(result))
    return 0


def cmd_counts(args):
    session = Session(args.session_dir, 'simulated')
    events = session.events()
    by_event = {}
    by_trial = {}
    for ev in events:
        key = ev.get('event')
        by_event[key] = by_event.get(key, 0) + 1
        by_trial[str(ev.get('trial'))] = by_trial.get(str(ev.get('trial')), 0) + 1
    out = {'run_id': session.run_id, 'events': len(events),
           'by_event': by_event, 'by_trial': by_trial}
    print(json.dumps(out, sort_keys=True))
    return 0


def cmd_export(args):
    session = Session(args.session_dir, 'simulated')
    events = [ev for ev in session.events()
              if args.trial is None or ev.get('trial') == args.trial]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', encoding='utf-8') as handle:
        for ev in events:
            handle.write(json.dumps(ev, sort_keys=True) + '\n')
    print(json.dumps({'exported': len(events), 'out': str(out)}))
    return 0


def cmd_stop(args):
    session = Session(args.session_dir, 'simulated')
    if not session.meta.get('running'):
        print(json.dumps({'running': False, 'already_stopped': True}))
        return 0
    session.meta['running'] = False
    session.meta['stopped_at_ms'] = _now_ms()
    session.save()
    session.append(_event(session.run_id, 0, 'capture', 'session', 'host',
                          'session_stopped', 'ok', ''))
    print(json.dumps({'running': False}))
    return 0


# ---------------------------------------------------------------------------
# Phase 15R4A-5: offline replay of redacted observation records.
#
# `replay` reads ONLY local ordinary files (or stdin with --input -); there
# is no serial/pipe/network code path and no live-capture fallback.  It never
# sends a STOP or Sync and never produces PHYSICAL_VERIFIED.  Board-side and
# host-side records are merged only through explicit correlation evidence
# (same run/trial + operation alias + operation generation, and for board
# records with link generation the same link generation); otherwise the
# merged verdict is NOT_VERIFIED.  No clock subtraction is performed across
# clocks: records keep their own clock_id and monotonic_ms.
# ---------------------------------------------------------------------------

REPLAY_SCHEMA = 'u4.obs.v1'
REPLAY_TOOL = 'phase15r-capture-replay-2'
REPLAY_SOURCES = ('HOST_C', 'L1_SIM', 'REPLAY')
# canonical stage order of a STOP operation; verdicts never report
# PHYSICAL_VERIFIED (replay is an offline tool)
REPLAY_STAGE_ORDER = ['bsp_valid_edge', 'ui_hidden', 'ui_visible', 'ui_hit', 'ui_suppress',
                      'press_merge', 'press_reject', 'press_accepted',
                      'request_registered', 'sent', 'relay_verify',
                      'relay_dispatch', 'dispatcher_accepted', 'mount_native',
                      'slewing_fresh', 'reply_verdict', 'ui_commit']
REPLAY_REPORT_STAGES = ['request_registered', 'sent', 'relay_verify',
                        'relay_dispatch', 'dispatcher_accepted', 'mount_native',
                        'slewing_fresh', 'reply_verdict', 'ui_commit']
REPLAY_VERDICTS = ('CONFIRMED_STOPPED', 'UNCONFIRMED', 'NORMAL_REJECTION',
                   'SUPPRESSED_MERGED', 'UNVERIFIED_EVIDENCE_MISSING',
                   'NOT_A_STOP_ATTEMPT', 'NOT_VERIFIED', 'CONFLICTING')
# record events accepted in replay input (board export vocabulary)
REPLAY_ALLOWED_EVENTS = {
    'obs_init', 'boot', 'touch', 'bsp', 'ui_render', 'press', 'cap', 'sent',
    'send_failed', 'resp_uplink', 'resp_apply', 'final', 'ui_commit',
    'gateway_forwarded', 'dispatch_accepted', 'mount_enter', 'mount_return',
    'slewing_fresh', 'sync_state', 'heartbeat', 'export_gap', 'export_truncated',
    'frame_response', 'frame_request', 'boot_lost', 'export_dropped',
    'relay_verify', 'adapter_result',
}
# relay side failures of the host-originated STOP frame (class
# NORMAL_REJECTION, never rounded up to 'sent') and of the relay reply
REPLAY_SEND_REJECT_RESULTS = ('refused', 'rejected', 'not_auth', 'unauthenticated')
REPLAY_RELAY_REJECT_RESULTS = ('not_auth', 'rejected', 'refused', 'mismatch',
                               'bad_key', 'timeout', 'unavailable', 'error', 'failed')
REPLAY_FINAL_REJECT_STATES = ('unavailable',)
# admission refusals emitted by usb_link.c as press not_ready/<reason>
REPLAY_ADMISSION_REJECT_REASONS = ('lock_busy',)
REPLAY_FINAL_NOT_ACCEPTED_REASONS = (
    'sync_cancelled', 'blocked', 'not_ready', 'not_paired', 'no_capability',
    'no_bound_capability', 'rejected', 'refused', 'lock_busy', 'capability',
    'not_permitted', 'busy', 'safety')
# board source names (finder_obs.c source_name) -> protocol families
_REPLAY_SRC_BSP = ('bsp', 'touch_sm')
_REPLAY_SRC_PRESS = ('stop_trigger',)
_REPLAY_SRC_TASK = ('stop_task',)
_REPLAY_SRC_UI = ('ui',)
# L1_SIM (synthesized) vocabulary -> board event naming; the case keeps the
# origin visible (e.g. 'MountEnter' vs 'mount_enter') so a simulated stage
# can never be mistaken for a board/HOST_C record
_REPLAY_L1_EVENT = {
    'touch': 'touch', 'bsp': 'bsp', 'ui_render': 'ui_render', 'press': 'press',
    'relay_verify': 'relay_verify', 'adapter_result': 'adapter_result',
    'cap': 'cap', 'sent': 'sent', 'send_failed': 'send_failed',
    'resp_uplink': 'resp_uplink', 'resp_apply': 'resp_apply', 'final': 'final',
    'ui_commit': 'ui_commit', 'gateway_forwarded': 'gateway_forwarded',
    'dispatch_accepted': 'dispatch_accepted', 'mount_enter': 'MountEnter',
    'mount_return': 'MountReturn', 'slewing_fresh': 'SlewingReadback',
    'sync_state': 'sync_state', 'heartbeat': 'heartbeat',
    'obs_init': 'obs_init', 'boot': 'boot',
}
_REPLAY_ID_KEYS = ('run_id', 'trial', 'clock_id', 'boot_alias', 'link_generation',
                   'op_alias', 'op_generation', 'event_index', 'event',
                   'monotonic_ms', 'result', 'reason')
_REPLAY_PRESS_RESULTS = ('started', 'already_active', 'unavailable', 'not_ready',
                         'ignored', 'wake_only')
_REPLAY_SECRET_RE = None
_REPLAY_MAX_BYTES = 16 * 1024 * 1024
_REPLAY_MAX_ALIAS = 64
_REPLAY_MAX_RECORDS = 200000
_REPLAY_MAX_GROUPS = 4096


def _replay_secret_re():
    global _REPLAY_SECRET_RE
    if _REPLAY_SECRET_RE is None:
        import re
        # key=value / key: value (identifier keys only, any credential-ish
        # word) and RFC 6750 bearer / basic tokens
        _REPLAY_SECRET_RE = re.compile(
            r'(?i)(?P<pre>(?:^|[^a-z0-9_])(?:"?[a-z0-9_-]*(?:pass|token|secret|auth|'
            r'credential|key|device[_-]?id|session[_-]?id|mac|hmac|hwinfo)[a-z0-9_-]*"?\s*'
            r'[:=]\s*))(?P<val>"(?:[^"\\]|\\.)*"|[^\s,;}\]]+)'
            r'|\b(?P<scheme>bearer|basic)\s+(?P<tok>[A-Za-z0-9._~+/=-]{4,})')
    return _REPLAY_SECRET_RE


def _replay_redact(text, limit=400):
    """Never echo raw sensitive markers: redact key=value / key: value
    secrets (JSON and plain), bearer/basic tokens and raw hex/base64-like
    runs (auth frames, MACs, digests) before anything is stored in output or
    error logs."""
    import re
    s = ''.join(ch if (0x20 <= ord(ch) < 0x7f) else '?' for ch in str(text))
    s = _replay_secret_re().sub(
        lambda m: (m.group('pre') + '<redacted>') if m.group('pre') is not None
        else (m.group('scheme') + ' <redacted>'), s)
    # raw frame / hex / base64-like runs (auth frames, MACs, digests)
    s = re.sub(r'\b[A-Fa-f0-9]{16,}\b', '<redacted>', s)
    s = re.sub(r'(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])',
               '<redacted>', s)
    return s[:limit]


def _replay_scrub(obj, loose=False):
    """Deep copy of a verdict structure with every string passed through
    the redactor.  Output/log text (loose=False) is redacted strictly.  Test
    fixtures often put fake markers into free-text reason fields: for the
    --json / --out verdict (loose=True) a non-structured fragment is redacted
    further with every key=value / key: value pair."""
    if isinstance(obj, str):
        import re
        t = _replay_redact(obj, 4000)
        if loose:
            t = re.sub(r'(?i)(?<![a-z0-9_])(?:[a-z0-9_-]*_)?(?:token|secret|password|'
                       r'passwd|pass|auth|credential|api_?key|device_?id|session_?id|hmac)'
                       r'(?:_[a-z0-9_-]+)?\s*[=:]\s*(?:"[^"]*"|[^\s,;}\]]+)',
                       '<redacted>', t)
            # token-like free-text markers that name a credential even without
            # key=value syntax (e.g. 'FICTIONAL-PASS-xyz'): any word carrying a
            # token/secret/pass/auth/key/cred/hmac/devi keyword is redacted
            # status words keep their shape: 'unattributed', 'unauthorized'
            # are not credential values.  Any other word that carries a
            # token/secret/pass/auth/key/cred/hmac/devid keyword is redacted.
            parts = re.split(r'([^A-Za-z0-9_-]+)', t)
            kw = re.compile(r'(?i)(?:token|secret|passwd|pass|password|auth|api_?key|cred|'
                            r'hmac|devid|device_?id)')
            keep = ('unattributed', 'unauthorized', 'authenticated', 'unauthenticated',
                    'authorized')
            for _i in range(len(parts)):
                _part = parts[_i]
                if _part and _i % 2 == 0 and kw.search(_part):
                    if _part.lower() not in keep:
                        parts[_i] = '<redacted>'
            t = ''.join(parts)
            t = re.sub(r'(?<![A-Za-z0-9])[A-Za-z0-9_-]{8,}-[A-Za-z0-9_-]{3,}(?![A-Za-z0-9])',
                       '<redacted>', t)
        return t
    if isinstance(obj, list):
        return [_replay_scrub(x, loose) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _replay_scrub(v, loose) for k, v in obj.items()}
    return obj


def _replay_ident(rep, obj, key, default=None):
    """Read one identity field from a record or from the replay-level
    identity (--run-id/--trial/--clock-id).  Returns (value, problem)."""
    if key in obj and obj.get(key) is not None:
        return obj.get(key), None
    ident = (rep or {}).get('ident') or {}
    for alt in ((rep or {}).get('alias') or {}).get(key, ()):
        if alt in obj and obj.get(alt) is not None:
            return obj.get(alt), None
    if key in ident and ident.get(key) is not None:
        return ident.get(key), None
    return default, None


def _replay_clock_of(obj, source, rep):
    cid, _ = _replay_ident(rep, obj, 'clock_id')
    if isinstance(cid, str) and 0 < len(cid) <= 32:
        return cid
    return 'board_mono' if source == 'HOST_C' else 'host_mono'


def _replay_load(path):
    """Read a local ordinary file (or stdin) as JSON or JSON Lines.  Only a
    regular local file (or stdin for '-') is accepted: directories, devices,
    FIFOs, pipes and sockets are refused before any read."""
    import stat as _stat
    if path == '-':
        text = sys.stdin.read(_REPLAY_MAX_BYTES + 1)
        if len(text) > _REPLAY_MAX_BYTES:
            raise ValueError('replay input exceeds %d bytes' % _REPLAY_MAX_BYTES)
        return text.splitlines(), 'stdin'
    p = Path(path)
    try:
        st = os.stat(p)
    except OSError as exc:
        raise ValueError('cannot read input file: %s' % exc.strerror)
    if not _stat.S_ISREG(st.st_mode):
        raise ValueError('replay input must be a local regular file')
    if st.st_size > _REPLAY_MAX_BYTES:
        raise ValueError('replay input exceeds %d bytes' % _REPLAY_MAX_BYTES)
    fd = os.open(str(p), os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
    try:
        fst = os.fstat(fd)
        if not _stat.S_ISREG(fst.st_mode):
            raise ValueError('replay input must be a local regular file')
        data = b''
        while len(data) <= _REPLAY_MAX_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    if len(data) > _REPLAY_MAX_BYTES:
        raise ValueError('replay input exceeds %d bytes' % _REPLAY_MAX_BYTES)
    return data.decode('utf-8', errors='replace').splitlines(), str(p)


def _replay_parse(rep):
    """Parse JSON Lines (or one JSON document) into raw (line, object) pairs.
    Never raises on bad content: bad lines are collected with a redacted
    preview."""
    records = []
    bad = []
    lines = rep['lines']
    objs = [ln for ln in lines if ln.strip()]
    doc = None
    if len(objs) == 1:
        try:
            doc = json.loads(objs[0])
        except ValueError:
            doc = None
    if isinstance(doc, list):
        for i, o in enumerate(doc):
            if isinstance(o, dict):
                records.append((i + 1, o))
            else:
                bad.append({'line': i + 1, 'error': 'not_an_object',
                            'preview': _replay_redact(o, 80)})
    elif isinstance(doc, dict) and isinstance(doc.get('frames'), list):
        for i, o in enumerate(doc['frames']):
            if isinstance(o, dict):
                records.append((i + 1, o))
            else:
                bad.append({'line': i + 1, 'error': 'not_an_object',
                            'preview': _replay_redact(o, 80)})
    elif isinstance(doc, dict):
        records.append((1, doc))
    else:
        for n, ln in enumerate(lines, 1):
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
            except ValueError as exc:
                bad.append({'line': n, 'error': 'json_error:%s' %
                            _replay_redact(str(exc), 60),
                            'preview': _replay_redact(ln, 160)})
                continue
            if not isinstance(o, dict):
                bad.append({'line': n, 'error': 'not_an_object',
                            'preview': _replay_redact(ln, 80)})
                continue
            records.append((n, o))
    return records, bad


def _replay_marker(line, rep, src, ident, evname, result, reason, value,
                   **extra):
    rec = {'line': line, 'source': src, 'is_marker': True, 'side': 'board',
           'op_alias': 'obs', 'op_generation': 0, 'event_index': 0,
           'event': evname, 'result': result, 'reason': str(reason or '')[:24],
           'monotonic_ms': int(extra.get('ms') or 0), 'value': value}
    rec.update(ident)
    rec.update(extra)
    return rec


def _replay_expand(records, bad, rep):
    """Flatten export documents (board/HOST_C) and plain records into
    observation records carrying the schema fields."""
    out = []
    for line, obj in records:
        if obj.get('type') == 'finder_obs_export':
            src = 'HOST_C'
            exp = obj.get('exp') if isinstance(obj.get('exp'), dict) else {}
            ba = obj.get('boot_alias')
            lgen = obj.get('link_generation')
            sess = obj.get('session')
            ident = {
                'run_id': obj.get('run_id', rep['ident'].get('run_id')),
                'trial': obj.get('trial', rep['ident'].get('trial')),
                'clock_id': _replay_clock_of(obj, src, rep),
                'session': sess,
                'doc_boot_alias': ba,
                'doc_reset': bool(obj.get('reset_detected')),
                'doc_build': str(obj.get('build', ''))[:32],
            }
            hdr = {'v': obj.get('v'), 'build': obj.get('build'), 'boot_ms': obj.get('boot_ms'),
                   'now_ms': obj.get('now_ms'), 'incremental': obj.get('incremental'),
                   'events_total': obj.get('events_total'),
                   'events': len(obj.get('events') or [])}
            if obj.get('ring_cap') is not None:
                hdr['ring_cap'] = obj.get('ring_cap')
            n_ev = 0
            marker_keys = ('marker', 'value', 'dropped_total', 'truncated_total',
                           'gap_first_seq', 'gap_last_seq')
            for ev in (obj.get('events') or []):
                if not isinstance(ev, dict):
                    bad.append({'line': line, 'error': 'bad_event_object',
                                'preview': _replay_redact(ev, 80), 'code': 'bad_array'})
                    continue
                if obj.get('ring_cap') is not None and (any(k in ev for k in marker_keys)
                                                        or 'event' not in ev):
                    # loss marker: no event identity, the seq space stops here
                    kind = str(ev.get('marker', '') or 'lost')
                    m = dict(ident)
                    m['boot_alias'] = ev.get('boot_alias', ba)
                    m['link_generation'] = ev.get('link_generation', lgen)
                    if kind == 'truncated':
                        m.update({'op_alias': ev.get('op_alias', 'obs'),
                                  'op_generation': ev.get('op_generation', 0),
                                  'event': 'export_truncated', 'result': 'truncated',
                                  'reason': ''})
                    elif kind == 'dropped':
                        m.update({'op_alias': ev.get('op_alias', 'obs'),
                                  'op_generation': ev.get('op_generation', 0),
                                  'event': 'export_dropped', 'result': 'dropped',
                                  'reason': str(ev.get('reason', '') or '')[:24]})
                    else:
                        m.update({'op_alias': 'obs', 'op_generation': 0,
                                  'event': 'export_gap', 'result': 'not_exported',
                                  'reason': str(ev.get('reason', '') or 'not_exported')[:24],
                                  'src_name': 'obs'})
                    out.append(_replay_marker(
                        line, rep, src, m, m['event'], m['result'], m['reason'],
                        int(ev.get('value') or 0), op_alias=m['op_alias'],
                        op_generation=m['op_generation'], ms=ev.get('ms') or 0,
                        marker_kind=kind, gap_first_seq=ev.get('gap_first_seq'),
                        gap_last_seq=ev.get('gap_last_seq'),
                        dropped_total=ev.get('dropped_total'),
                        truncated_total=ev.get('truncated_total'), hdr=hdr))
                    continue
                n_ev += 1
                ev_op = str(ev.get('op_alias', '') or '')
                ev_gen = ev.get('op_generation', 0)
                # events of a one-shot service operation ('obs', 'ui_stop',
                # 'hbt') or from boot/heartbeat/system sources belong to the
                # boot, not to a STOP operation (e.g. 'boot' warm events are
                # tagged with the previous operation alias by the firmware)
                op_scoped = bool(ev_op) and ev_op not in ('obs', 'ui_stop', 'hbt') and \
                    str(ev.get('src', '')) not in ('system', 'heartbeat', 'obs')
                if op_scoped and ev.get('src') == 'ui' and \
                        str(ev.get('event', '')) == 'ui_render':
                    op_scoped = False    # ui_render is boot-scoped UI state
                rec = {
                    'line': line, 'source': src, 'is_marker': False, 'side': 'board',
                    'run_id': ident['run_id'], 'trial': ident['trial'],
                    'clock_id': ident['clock_id'],
                    'boot_alias': ev.get('boot_alias', ba),
                    'boot_seq': sess,
                    'link_generation': ev.get('link_generation', lgen),
                    'op_alias': ev_op if op_scoped else '',
                    'op_generation': ev_gen if op_scoped else 0,
                    'src_op_alias': ev_op, 'src_op_generation': ev_gen,
                    'event_index': ev.get('seq'),
                    'event': ev.get('event', ''),
                    'result': ev.get('result', ''),
                    'reason': ev.get('reason', ''),
                    'monotonic_ms': ev.get('ms'),
                    'src_name': ev.get('src'), 'mode': ev.get('mode'),
                    'hdr': hdr, 'doc_reset': ident['doc_reset'],
                    'doc_boot_alias': ba,
                    'raw_event': None if str(ev.get('event', '')) in REPLAY_ALLOWED_EVENTS
                    else str(ev.get('event', ''))[:48],
                }
                out.append(rec)
            doc_counters = obj.get('counters') if isinstance(obj.get('counters'), dict) else None
            if n_ev == 0 and isinstance(lost_l := obj.get('lost_events'), int) and lost_l > 0:
                # the export accounts for lost events without an in-array
                # gap marker: record it as a document-level loss marker
                out.append(_replay_marker(
                    line, rep, src, dict(ident, boot_alias=ba, link_generation=lgen),
                    'export_gap', 'events_lost', 'not_exported', int(lost_l),
                    ms=obj.get('now_ms') or 0, doc_level=True,
                    hdr=hdr, doc_counters=doc_counters))
            for r in out[-n_ev:] if n_ev else []:
                r.setdefault('doc_counters', doc_counters)
            continue
        if not isinstance(obj.get('event'), str):
            if 'frames' in obj and isinstance(obj['frames'], list):
                inner = [(line, r) for r in obj['frames'] if isinstance(r, dict)]
                more, bad = _replay_expand(inner, bad, rep)
                out.extend(more)
                continue
            if 'records' in obj and isinstance(obj['records'], list):
                inner = []
                for r in obj['records']:
                    if isinstance(r, dict):
                        inner.append((line, r))
                    else:
                        bad.append({'line': line, 'error': 'bad_record', 'preview': '',
                                    'code': 'bad_array'})
                more, bad = _replay_expand(inner, bad, rep)
                out.extend(more)
                continue
            bad.append({'line': line, 'error': 'missing_event', 'code': 'schema',
                        'preview': _replay_redact(json.dumps(obj), 120)})
            continue
        src = obj.get('source')
        if src not in REPLAY_SOURCES:
            bad.append({'line': line, 'error': 'bad_source', 'code': 'schema',
                        'preview': _replay_redact(json.dumps(
                            {k: obj.get(k) for k in ('source', 'side', 'event')}), 120)})
            continue
        ev = str(obj.get('event'))
        out.append({
            'line': line, 'source': src, 'is_marker': False,
            'schema_in': obj.get('schema_version'),
            'run_id': obj.get('run_id', rep['ident'].get('run_id')),
            'trial': obj.get('trial', rep['ident'].get('trial')),
            'clock_id': _replay_clock_of(obj, src, rep),
            'boot_alias': obj.get('boot_alias', rep['ident'].get('boot_alias')),
            'link_generation': obj.get('link_generation'),
            'op_alias': str(obj.get('op_alias', obj.get('alias', '')) or ''),
            'op_generation': obj.get('op_generation', 0),
            'event_index': obj.get('event_index', obj.get('seq')),
            'event': ev, 'result': str(obj.get('result', '') or ''),
            'reason': str(obj.get('reason', '') or ''),
            'monotonic_ms': obj.get('monotonic_ms', obj.get('ms')),
            'src_name': obj.get('src'),
            'side': 'host' if src in ('L1_SIM', 'REPLAY') else 'board',
            'raw_origin': src,
        })
    return out, bad


def _replay_validate(ev):
    """Schema and value checks.  Returns a list of problems (empty = ok)."""
    problems = []
    if ev.get('source') not in REPLAY_SOURCES:
        problems.append('source')
    sin = ev.get('schema_in')
    if sin is not None and sin != REPLAY_SCHEMA:
        problems.append('schema_version')
    if ev.get('event') not in REPLAY_ALLOWED_EVENTS:
        ev['event'] = 'unrecognized_event'
        ev['result'] = ''
        ev['reason'] = ''
    if not isinstance(ev.get('monotonic_ms'), int) or isinstance(ev.get('monotonic_ms'), bool) \
            or ev.get('monotonic_ms') < 0:
        problems.append('monotonic_ms')
    for key in ('op_generation', 'event_index', 'link_generation', 'boot_alias', 'session'):
        v = ev.get(key)
        if v is None:
            continue
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            problems.append(key)
    for key in ('op_alias', 'result', 'reason'):
        v = ev.get(key)
        if v is None:
            continue
        if not isinstance(v, str) or len(v) > _REPLAY_MAX_ALIAS:
            problems.append(key)
    cid = ev.get('clock_id')
    if cid is not None and (not isinstance(cid, str) or not 0 < len(cid) <= 32 or
                            any(ord(ch) < 0x20 or ord(ch) >= 0x7f for ch in cid)):
        problems.append('clock_id')
    rid = ev.get('run_id')
    if rid is not None and (not isinstance(rid, str) or not 0 < len(rid) <= _REPLAY_MAX_ALIAS or
                            any(ord(ch) < 0x20 or ord(ch) >= 0x7f for ch in rid)):
        problems.append('run_id')
    tr = ev.get('trial')
    if tr is not None and isinstance(tr, int) and isinstance(tr, bool):
        problems.append('trial')
    if ev.get('run_id') is not None and not isinstance(ev.get('run_id'), str):
        problems.append('run_id')
    if ev.get('trial') is not None and (not isinstance(ev.get('trial'), int)
                                        or isinstance(ev.get('trial'), bool)):
        problems.append('trial')
    if ev.get('clock_id') is None:
        problems.append('clock_id')
    if ev.get('boot_alias') is None:
        problems.append('boot_alias')
    return problems


def _replay_groups(events):
    """Group records by (run_id, trial, clock_id, boot_alias).  Records
    without an explicit run_id/trial get a per-line synthetic identity
    ('unidentified#<line>', negative trial) so they can never satisfy the
    merge correlation and never borrow another record's identity."""
    keys = []
    for ev in events:
        if ev.get('run_id') is None or ev.get('trial') is None:
            # one synthetic bucket per unidentified export document/input
            # line; records keep their explicit trial if they have one
            ev['run_id'] = 'unattributed-line-%s' % ev.get('line')
            if ev.get('trial') is None:
                ev['trial'] = 0
            ev['unidentified'] = True
        k = (ev['run_id'], ev['trial'], ev['clock_id'], ev['boot_alias'])
        if k not in keys:
            keys.append(k)
    return keys


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _replay_gap_owner(ops, lo, hi, pos):
    """Round identity ('<alias>#<generation>') that a marker-declared ring
    gap belongs to, or None.  The exports carry no operation identity and a
    gap may span rounds, so strict_bracket is False when the evidence shows
    a different round before and after the gap (the gap straddles two
    rounds): then the gap is not attributed to any single round and the
    records after the gap are not judged."""
    rows = []
    for k, v in ops.items():
        for e in v:
            ei = e.get('event_index')
            if isinstance(ei, int):
                gen = e.get('src_op_generation', e.get('op_generation') or 0)
                rnd = '%s#%s' % (e.get('src_op_alias', e['op_alias']), gen)
                rows.append((ei, e['line'], rnd))
    rows.sort()
    pre = []
    ins = []
    post = []
    for row in rows:
        if row[0] < lo:
            pre.append(row[2])
        elif row[0] > hi:
            post.append(row[2])
        else:
            ins.append(row[2])
    if not pre:
        return None, False
    owner = pre[len(pre) - 1]
    for r in ins:
        if r != owner:
            return None, True
    if post:
        if post[0] != owner:
            return None, True
    return owner, False


def _replay_one_group(events, key, bad_lines):
    """Analyze one (run, trial, clock, boot) group.  Returns a verdict dict."""
    run_id, trial, clock_id, boot_alias = key
    anomalies = []
    counters_notes = []
    sources = sorted(set(e['source'] for e in events))
    by_idx = {}
    dup_count = [0]
    dup_conflict = [0]
    for ev in events:
        if ev['is_marker']:
            continue
        if isinstance(ev['monotonic_ms'], int) and ev['monotonic_ms'] < 0:
            anomalies.append({'kind': 'negative_ms', 'event_index': ev.get('event_index'),
                              'line': ev['line'], 'counts': False})
        idx = ev.get('event_index')
        if not isinstance(idx, int) or isinstance(idx, bool) or idx <= 0:
            anomalies.append({'kind': 'missing_event_index', 'line': ev['line'],
                              'event': ev['event'], 'counts': False})
            continue
        if idx in by_idx:
            prev = by_idx[idx]
            same = (prev['op_alias'] == ev['op_alias'] and
                    prev['op_generation'] == ev['op_generation'] and
                    prev['event'] == ev['event'] and prev['result'] == ev['result'] and
                    prev['reason'] == ev['reason'] and
                    prev['monotonic_ms'] == ev['monotonic_ms'] and
                    prev['source'] == ev['source'])
            anomalies.append({'kind': 'duplicate', 'event_index': idx,
                              'same': bool(same), 'line': ev['line']})
            if same:
                # repeated export lines are duplicate deliveries of the same
                # record: skipped in the sequence, counted for the loss report
                ev['_dup'] = True
                dup_count[0] += 1
                continue
            dup_conflict[0] += 1
            ev = dict(ev)
            ev['_dup'] = True
        else:
            by_idx[idx] = ev
    seq_lines = [e for e in events if not e['is_marker'] and isinstance(e.get('event_index'), int)
                 and e['event_index'] > 0 and not e.get('_dup')]
    # order anomalies are judged on the sequence distinct events; the
    # arrival position of a distinct event is the line of its first copy
    first_line = {}
    for e in seq_lines:
        first_line.setdefault(e['event_index'], e['line'])
    seen_idx = None
    conflicts = False
    for e in seq_lines:
        idx = e['event_index']
        if seen_idx is not None and idx < seen_idx:
            anomalies.append({'kind': 'out_of_order', 'event_index': idx,
                              'after': seen_idx, 'line': e['line'], 'counts': True})
            conflicts = True
        seen_idx = idx if seen_idx is None else max(seen_idx, idx)
    # same index twice with a different payload is always an ordering conflict
    conflict_dup = dup_conflict[0] > 0
    seqs = sorted(set(e['event_index'] for e in seq_lines))
    first_seq = seqs[0] if seqs else None
    if first_seq is not None and first_seq > 1:
        anomalies.append({'kind': 'unexplained_head_gap', 'first_seq': first_seq,
                          'missing': first_seq - 1})
    markers = [e for e in events if e['is_marker']]
    # per-document header event count and self-declared loss, by source line
    doc_events = []
    _seen_docs = {}
    for e in events:
        _l = e.get('line')
        if _l not in _seen_docs:
            _h = e.get('hdr') if isinstance(e.get('hdr'), dict) else None
            _decl = False
            if e['is_marker'] and (_l == e.get('line')):
                _decl = True
            _seen_docs[_l] = (_h.get('events') if _h else None, _decl)
    for _l in sorted(_seen_docs):
        _n, _decl = _seen_docs[_l]
        if isinstance(_n, int):
            doc_events.append((_l, _n, _decl))
    declared_lost = []      # (lo, hi, count) ranges owned by markers
    lost_marker_total = 0
    truncated_total = 0
    doc_lost = 0
    for m in markers:
        if m.get('event') == 'export_gap':
            v = int(m.get('value') or 0)
            lost_marker_total += v
            if m.get('doc_level'):
                doc_lost = max(doc_lost, v)
            lo, hi = m.get('gap_first_seq'), m.get('gap_last_seq')
            if isinstance(lo, int) and isinstance(hi, int) and hi >= lo - 1:
                declared_lost.append((lo, hi, v))
        elif m.get('event') == 'export_truncated':
            truncated_total = max(truncated_total, int(m.get('value') or 0))
        elif m.get('event') == 'export_dropped':
            truncated_total = max(truncated_total, int(m.get('value') or 0))
    gaps = []
    unexplained = []
    for a, b in zip(seqs, seqs[1:]):
        if b <= a + 1:
            continue
        lo, hi = a + 1, b - 1
        missing = hi - lo + 1
        covered = any(l <= lo and (h >= hi or h == l - 1) for (l, h, v) in declared_lost)
        if covered:
            gaps.append({'after': a, 'before': b, 'missing': missing, 'lost_by_marker': True})
        else:
            gaps.append({'after': a, 'before': b, 'missing': missing, 'lost_by_marker': False})
            unexplained.append({'after': a, 'before': b, 'missing': missing})
    unexplained_missing = sum(x['missing'] for x in unexplained)
    # lost accounting: the document-level lost counter minus what the markers
    # own and what is visibly missing from the seq space is unproven loss
    visible_missing = sum(x['missing'] for x in gaps if x['lost_by_marker'])
    tail_unproven = max(0, doc_lost - lost_marker_total - unexplained_missing)
    if first_seq is not None and first_seq > 1 and not any(
            l == 1 and h >= first_seq - 1 for (l, h, v) in declared_lost):
        tail_unproven += first_seq - 1
    # document/conservation checks (only where the export carries them)
    hdrs = []
    for e in events:
        h = e.get('hdr')
        if isinstance(h, dict) and h not in hdrs:
            hdrs.append(h)
    exp_docs = 0
    doc_c = {}
    for e in events:
        if e.get('doc_counters') is not None:
            doc_c = e['doc_counters']
            break
    # per-document conservation: every export document reports the ring
    # events it carries in its header; the number of distinct event records
    # expanded from that document must match unless the document declares
    # loss itself (ring-truncated export -> later recoverable)
    for _dl, _n, _decl in doc_events:
        if _decl:
            continue
        # raw (pre-dedup) records of this document: a repeated identical
        # line is a duplicate delivery and still covers its seq
        _exp = [e for e in events if not e['is_marker'] and e.get('line') == _dl]
        _m = [m for m in markers if m.get('line') == _dl]
        _covered = sum(int(m.get('value') or 0) for m in _m)
        if len(_exp) + _covered < _n:
            counters_notes.append({'jump': 'doc_events_short_events',
                                   'line': _dl, 'covered': len(_exp) + _covered,
                                   'header_events': _n})
    if hdrs:
        exp_docs = max([h.get('events_total') or 0 for h in hdrs] or [0])
        if len(seqs) + lost_marker_total + unexplained_missing < exp_docs:
            counters_notes.append({'jump': 'exported_lt_events_total',
                                   'exported': len(seqs) + lost_marker_total + unexplained_missing,
                                   'events_total': exp_docs})
        if seqs and exp_docs and seqs[-1] < exp_docs:
            counters_notes.append({'jump': 'last_seq_lt_events_total',
                                   'last_seq': seqs[-1], 'events_total': exp_docs})
        # incremental exports legitimately carry only the new events since the
        # last export ('incremental': true), so the header ring count shrinking
        # between documents is a counter note; for constant-capacity
        # reports the ring count still saturates at ring_cap
        c0 = hdrs[0].get('events')
        for h in hdrs[1:]:
            if c0 is not None and h.get('events') is not None and h['events'] < c0:
                counters_notes.append({'jump': 'ring_events_decreased',
                                       'incremental': bool(h.get('incremental')),
                                       'from': c0, 'to': h['events']})
            c0 = h.get('events', c0)
    if doc_c:
        fin = doc_c.get('final')
        finals = [e for e in events if e['event'] == 'final' and not e.get('_dup')]
        n_fin = len([f for f in finals])
        if isinstance(fin, list):
            sfin = sum(v for v in fin if isinstance(v, int))
            if sfin > n_fin:
                counters_notes.append({'jump': 'final_counter_gt_final_events',
                                       'counter': sfin, 'events': n_fin})
        pa = _num(doc_c.get('press_accepted'))
        npress = len([e for e in events if e['event'] == 'press' and e['result'] == 'started'
                      and not e.get('_dup')])
        if pa is not None and pa > npress:
            counters_notes.append({'jump': 'press_accepted_counter_gt_events',
                                   'counter': pa, 'events': npress})
    # strict order: an out-of-order arrival that reduces event_index is an
    # ordering conflict; no stage is judged from records of such a group
    # a group whose only defect is non-conflicting duplicates (same payload
    # repeated) keeps its verdict; only real ordering conflicts (an index
    # going backwards, or the same index with a different payload) block the
    # stage analysis of this group
    order_conflict = bool(conflicts) or bool(conflict_dup)
    # ---- per-operation view ----
    real = [e for e in events if not e['is_marker'] and not e.get('_dup')]
    real.sort(key=lambda e: (e['event_index'] if isinstance(e.get('event_index'), int)
                             and e['event_index'] > 0 else 0, e['line']))
    doc_ring_cap = None
    for e in events:
        h = e.get('hdr')
        if isinstance(h, dict) and h.get('ring_cap') is not None:
            doc_ring_cap = h.get('ring_cap')
            break
    ops = {}
    boot_evs = []
    for e in real:
        if e['event'] in ('obs_init', 'boot') or not e.get('op_alias'):
            boot_evs.append(e)
            continue
        # one operation round is identified by its alias and generation; the
        # link generation is attributed to the round (relay-side records of
        # one round may carry the relay's per-connection generation while
        # board/reply records carry the boot's).  Records of different links
        # never share an alias+generation, so the grouping keeps (alias, gen).
        # keyed by alias+generation only: records of one round may carry the
        # relay's per-connection link generation while board/reply records
        # carry the boot's; mixed links inside one round are flagged later.
        k = (e['op_alias'], e.get('op_generation') or 0, _link_for_round(e, real))
        ops.setdefault(k, []).append(e)
    # marker-owned loss ranges (declared by the real C export as export_gap
    # markers, value = lost count, capping the original ring): operations
    # whose sequence range contains such a range are NOT_VERIFIED with
    # checkpoint_before_gap, never stage-judged from partial records
    gap_ops = {}
    for m in markers:
        if m.get('event') != 'export_gap':
            continue
        lo, hi = m.get('gap_first_seq'), m.get('gap_last_seq')
        if not (isinstance(lo, int) and isinstance(hi, int) and hi >= lo - 1):
            continue
        # a gap is attributed to the STOP round whose exported records
        # bracket the lost seq range (see _replay_gap_owner)
        owner, straddle = _replay_gap_owner(ops, lo, hi, getattr(m, '_seq', m.get('line')))
        # rounds with a record after the gap, in export order (their verdict
        # stops being trustworthy: the lost range may hide the deciding
        # record before them)
        stale = []
        for k, v in ops.items():
            for e in v:
                ei = e.get('event_index')
                if isinstance(ei, int) and ei > hi:
                    stale.append((ei, k))
                    break
        stale.sort()
        stale_rounds = []
        for _ei, k in stale:
            if k not in stale_rounds:
                stale_rounds.append(k)
        if owner:
            for k in ops:
                for e in ops[k]:
                    r = '%s#%s' % (e.get('src_op_alias', e['op_alias']),
                                   e.get('src_op_generation', e.get('op_generation') or 0))
                    if r == owner:
                        gap_ops.setdefault(k, []).append({'loss': dict(m), 'role': 'owner'})
                        break
        if straddle:
            # records of a later round start inside the lost range: the gap
            # straddles rounds; the later round is judged NOT_VERIFIED from
            # the checkpoint before the gap (it has records inside/after)
            inside_rounds = []
            for k, v in ops.items():
                for e in v:
                    ei = e.get('event_index')
                    if isinstance(ei, int) and lo <= ei <= hi:
                        if k not in inside_rounds:
                            inside_rounds.append(k)
            for k in inside_rounds + stale_rounds:
                gap_ops.setdefault(k, []).append({'loss': dict(m), 'role': 'straddle'})
    # ops map: only STOP operation aliases (stop*) are verdict rounds; other
    # operation aliases stay out of the STOP verdict
    ops = {k: v for k, v in ops.items() if k[0] not in ('sync', 'hbt', 'ui_stop', 'obs')
           and str(k[0]).startswith('stop')}
    op_results = []
    for k in sorted(ops.keys(), key=lambda k: (min((e['event_index'] or 0, e['line'])
                                                    for e in ops[k]), k[0])):
        oalias, ogen, lgen = k
        if order_conflict:
            # conflicting/out-of-order records: which stage failed is
            # unknowable; the verdict is NOT_VERIFIED and the checkpoint is
            # the last stage whose records are all before the first conflict
            cf = [a.get('event_index') for a in anomalies
                  if a['kind'] in ('out_of_order',) or
                  (a['kind'] == 'duplicate' and not a.get('same'))]
            cf_idx = min([x for x in cf if isinstance(x, int)] or [None]) if cf else None
            if cf_idx is None and any(a['kind'] == 'duplicate' and not a.get('same')
                                      for a in anomalies):
                for a in anomalies:
                    if a['kind'] == 'duplicate' and not a.get('same'):
                        cf_idx = a['event_index']
                        break
            safe = [e for e in ops[k] if cf_idx is None or e['event_index'] < cf_idx]
            cp_ev = safe[-1] if safe else None
            stage = 'press_accepted'
            if cp_ev is not None:
                evname = cp_ev['event']
                if cp_ev['result'] == 'started' and evname == 'press':
                    stage = 'press_accepted'
                elif evname == 'cap' and _cap_bound(cp_ev):
                    stage = 'request_registered'
                elif evname == 'sent' and cp_ev['result'] in ('ok', ''):
                    stage = 'sent'
                elif evname == 'gateway_forwarded':
                    stage = 'relay_verify'
                elif evname == 'dispatch_accepted':
                    stage = 'relay_dispatch'
                elif evname == 'mount_return':
                    stage = 'mount_native'
                elif evname == 'slewing_fresh':
                    stage = 'slewing_fresh'
                elif evname in ('final', 'resp_apply'):
                    stage = 'reply_verdict'
                elif evname == 'ui_commit':
                    stage = 'ui_commit'
                elif evname == 'cap':
                    # a cap record that is not a bound/registration record:
                    # nothing was registered yet
                    stage = 'press_reject' if cp_ev['result'] == 'unbound' else 'none'
                elif evname == 'press':
                    stage = ('press_reject' if cp_ev['result'] in (
                        'unavailable', 'not_ready', 'ignored', 'wake_only') else
                        'press_merge' if cp_ev['result'] == 'already_active' else
                        'press_accepted')
                else:
                    stage = 'none'
            op_results.append({
                'op_alias': oalias, 'op_generation': ogen, 'link_generation': lgen,
                'origin': 'MIXED', 'sources': sorted(set(e['source'] for e in ops[k])),
                'classification': 'NOT_VERIFIED', 'last_checkpoint': stage,
                'unreached_stage': 'press_accepted',
                'checkpoint': {'stage': stage,
                               'unreached_stage': 'press_accepted',
                               'event': cp_ev['event'] if cp_ev else None,
                               'event_index': cp_ev['event_index'] if cp_ev else None,
                               'source': cp_ev['source'] if cp_ev else None,
                               'result': cp_ev['result'] if cp_ev else None,
                               'reason': cp_ev['reason'] if cp_ev else None,
                               'clock_id': clock_id,
                               'monotonic_ms': cp_ev['monotonic_ms'] if cp_ev else None,
                               'final_state': 'unknown',
                               'detail': 'conflicting/out-of-order records at event_index '
                                         '%s; ordering unverified, nothing after the last '
                                         'safe stage is judged' % cf_idx},
                'facts': {'order_conflict_event_index': cf_idx},
                'stages': {}, 'reached_stages': [], 'missing_stages': list(REPLAY_REPORT_STAGES),
                'is_stop_round': True})
            continue
        gop = gap_ops.get(k)
        if gop and not order_conflict:
            # records after the gap are not judged when this round owns or
            # straddles a marker-declared gap; the checkpoint is the newest
            # stage recorded before the gap
            meta = {'ring_cap': doc_ring_cap, 'doc_level': bool(gop[0]['loss'].get('doc_level'))}
            res = _replay_gap_op(oalias, ogen, lgen, ops[k], boot_evs, gop[0]['loss'],
                                 counters_notes, meta=meta)
            op_results.append(res)
            continue
        res = _replay_analyze_op(oalias, ogen, lgen, ops[k], gaps, anomalies, boot_evs,
                                 counters_notes)
        op_results.append(res)
    verdicts = op_results
    return {
        '_events': events,
        'boot_link_generation': next((e.get('link_generation') for e in events
                                      if e['source'] == 'HOST_C' and not e['is_marker'] and
                                      e.get('link_generation') is not None), None),
        'run_id': run_id, 'trial': trial, 'clock_id': clock_id,
        'boot_alias': boot_alias, 'sources': sources,
        'markers_seen': sum(1 for m in markers if m.get('event') == 'export_gap'),
        'declared_lost': lost_marker_total,
        'doc_lost': doc_lost,
        'ring_overwrite_total': 0,
        'truncated_total': truncated_total,
        'unproven_events': tail_unproven,
        'first_seq': first_seq, 'last_seq': seqs[-1] if seqs else None,
        'counters_notes': counters_notes,
        'operations': verdicts,
        'anomalies': anomalies,
        'gaps': gaps,
        'unexplained_gaps': unexplained,
        'bad_lines': bad_lines,
        'order_conflict': bool(order_conflict),
        'dup_count': dup_count[0] + dup_conflict[0],
    }


def _cap_bound(c):
    """Capability bound / request registered evidence (board export and
    synthesized vocabulary)."""
    if c['event'] != 'cap':
        return False
    return (c['result'] == 'ok' and c['reason'] == 'stop') or \
        (c['result'] == 'bound' and c['reason'] in ('registered', ''))


def _link_for_round(e, real):
    """Correlation link generation of an operation round: the generation
    carried by the request-registration / sent records (board-side token);
    relay-side bodies may carry another per-connection generation."""
    if e['source'] == 'HOST_C':
        return e.get('link_generation')
    # L1_SIM: the first record of the round in event order that carries the
    # boot/request link generation (cap/press/sent) defines the round link
    same = [r for r in real if r['op_alias'] == e['op_alias'] and
            (r.get('op_generation') or 0) == (e.get('op_generation') or 0)]
    for evname in ('sent', 'press', 'cap'):
        for r in same:
            if r['event'] == evname and r.get('link_generation') is not None:
                return r.get('link_generation')
    return e.get('link_generation')


def _first(evs, event, pred=None):
    for e in evs:
        if e['event'] == event and (pred is None or pred(e)):
            return e
    return None


def _in_order(order, first_ev, last_ev):
    """first_ev appears before last_ev in the ordered operation list."""
    if first_ev is None or last_ev is None:
        return False
    return first_ev['_pos'] < last_ev['_pos']


def _replay_before_gap_stage(last, evs, boot_evs, snap=None):
    """Last trustworthy stage from the newest record that precedes the lost
    range.  Returns (stage, ev); stage 'none' when no record precedes it."""
    if last is None:
        # no op record before the gap: the last trustworthy record is the
        # newest UI state snapshot before the gap (boot-scoped ui_render)
        if snap is not None:
            r = snap['result']
            st = 'ui_hit' if r == 'hit' else ('ui_hidden' if r == 'hidden' else 'ui_visible')
            return st, snap
        return 'none', None
    if last is None:
        return 'none', None
    sn = last.get('src_name') or ''
    ev = last['event']
    if ev == 'press':
        if last['result'] == 'started':
            return 'press_accepted', last
        if last['result'] == 'already_active':
            return 'press_merge', last
        return 'press_reject', last
    if ev == 'cap':
        return ('request_registered', last) if _cap_bound(last) else ('none', last)
    if ev == 'ui_render':
        r = last['result']
        return ('ui_hit' if r == 'hit' else 'ui_hidden' if r == 'hidden' else 'ui_visible'), last
    if ev in ('touch', 'bsp'):
        if ev == 'bsp' and last['result'] == 'read_error':
            return 'none', last
        # BSP edge without any UI hit snapshot: the edge is the checkpoint
        if not any(e['event'] == 'ui_render' and e['result'] == 'hit' for e in evs + boot_evs):
            return 'bsp_valid_edge', last
        return 'none', last
    if ev == 'sent':
        return ('sent', last) if last['result'] in ('ok', '') else ('request_registered', last)
    if ev == 'send_failed':
        return 'sent', last
    if ev == 'gateway_forwarded':
        return ('relay_verify', last) if last['result'] in ('ok', 'verified', 'forwarded',
                                                             'sent') else ('relay_verify', last)
    if ev == 'resp_uplink' and last['result'] in ('matched', 'arrived'):
        return 'relay_dispatch', last
    if ev in ('resp_uplink', 'resp_apply', 'frame_response', 'relay_verify') and \
            last['result'] not in ('ok', 'verified', 'matched', 'accepted'):
        return 'relay_verify', last
    if ev == 'relay_verify':
        return 'relay_dispatch', last
    if ev == 'dispatch_accepted':
        return ('relay_dispatch', last) if last['result'] in ('ok', 'accepted', 'handler', '') \
            else ('relay_dispatch', last)
    if ev == 'mount_enter':
        return 'mount_native', last
    if ev == 'mount_return':
        return 'mount_native', last
    if ev == 'slewing_fresh':
        return 'slewing_fresh', last
    if ev in ('final', 'resp_apply'):
        return 'reply_verdict', last
    if ev == 'ui_commit':
        return 'ui_commit', last
    return 'none', last


def _replay_gap_op(op_alias, op_generation, link_gen, evs, boot_evs, loss,
                   counters_notes, meta=None):
    """Operation whose sequence range contains a marker-declared ring gap.
    Records after the gap are not judged: loss can hide the event that
    decided the round, so the verdict is NOT_VERIFIED and the checkpoint is
    the newest stage recorded before the gap."""
    real = sorted([e for e in evs if not e.get('_dup')],
                  key=lambda e: (e['event_index'] or 0, e['line']))
    lo = loss.get('gap_first_seq')
    hi = loss.get('gap_last_seq')
    # only records before the lost range are trustworthy; records inside or
    # after it are not judged
    before = [e for e in real if isinstance(lo, int) and e['event_index'] < lo]
    after = [e for e in real if not (isinstance(lo, int) and e['event_index'] < lo)]
    # ui state snapshots are boot-scoped; for an op straddling the gap take
    # the newest render before the gap start
    snap = None
    for e in sorted(boot_evs + evs, key=lambda e: (e['event_index'] or 0, e['line'])):
        if e['event'] == 'ui_render' and not e.get('_dup') and isinstance(lo, int) and \
                isinstance(e.get('event_index'), int) and e['event_index'] < lo:
            snap = e
    stage, cp_ev = _replay_before_gap_stage(before[-1] if before else None,
                                            evs + boot_evs, boot_evs, snap=snap)
    srcs = sorted(set(e['source'] for e in evs))
    origin = srcs[0] if len(srcs) == 1 else 'MIXED'
    ring_cap = (meta or {}).get('ring_cap')
    if not ring_cap:
        ring_cap = loss.get('ring_cap')
    kind = 'document lost_events' if (meta or {}).get('doc_level') else 'export marker'
    detail = ('ring gap declared by %s: %s event(s) lost at seq %s..%s '
              '(ring cap %s); records after the gap are not judged'
              % (kind, loss.get('value'), lo, hi, ring_cap if ring_cap is not None else '?'))
    return {
        'op_alias': op_alias, 'op_generation': op_generation,
        'link_generation': link_gen, 'origin': origin, 'sources': srcs,
        'classification': 'NOT_VERIFIED',
        'last_checkpoint': stage,
        'unreached_stage': 'press_accepted' if stage in ('none', 'bsp_valid_edge',
                                                         'ui_hidden', 'ui_visible', 'ui_hit',
                                                         'ui_suppress', 'press_merge',
                                                         'press_reject') else
                           ('sent' if stage == 'press_accepted' else None),
        'checkpoint': {'stage': stage,
                       'unreached_stage': None,
                       'event': cp_ev['event'] if cp_ev else None,
                       'event_index': cp_ev['event_index'] if cp_ev else None,
                       'source': cp_ev['source'] if cp_ev else None,
                       'result': cp_ev['result'] if cp_ev else None,
                       'reason': cp_ev['reason'] if cp_ev else None,
                       'clock_id': cp_ev.get('clock_id') if cp_ev else None,
                       'monotonic_ms': cp_ev.get('monotonic_ms') if cp_ev else None,
                       'final_state': 'unknown', 'detail': detail},
        'stages': {}, 'reached_stages': [], 'missing_stages': list(REPLAY_REPORT_STAGES),
        'is_stop_round': True,
        'facts': {'gap_marker_value': loss.get('value'), 'gap_first_seq': lo,
                  'gap_last_seq': hi, 'ring_cap': ring_cap,
                  'records_before_gap': len(before), 'records_after_gap_dropped': len(after),
                  'checkpoint_before_gap': stage},
    }


def _replay_analyze_op(op_alias, op_generation, link_gen, evs, gaps, anomalies,
                       boot_evs, counters_notes):
    """Stage-by-stage classification of one operation round.  Every stage is
    judged from an explicit record in causal order; the first stage without
    trustworthy evidence becomes the last trustworthy checkpoint."""
    op_evs = sorted([e for e in evs if not e.get('_dup')],
                    key=lambda e: (e['event_index'], e['line']))
    boot_evs = sorted([e for e in boot_evs if not e.get('_dup')],
                      key=lambda e: (e['event_index'], e['line']))
    # global order: event_index is cumulative across boots, so boot-scoped
    # records (ui_render/touch/bsp) interleave by their own event_index
    ctx = sorted(boot_evs + op_evs, key=lambda e: (e['event_index'], e['line']))
    for i, e in enumerate(ctx):
        e['_pos'] = i
    evs = op_evs
    srcs = sorted(set(e['source'] for e in evs))
    origin = srcs[0] if len(srcs) == 1 else 'MIXED'
    if 'HOST_C' in srcs and len(srcs) > 1:
        origin = 'MIXED'
    touches = [e for e in ctx if e['event'] == 'touch']
    bsps = [e for e in ctx if e['event'] == 'bsp']
    renders = [e for e in ctx if e['event'] == 'ui_render' and not e.get('_dup')]
    renders = sorted(renders, key=lambda e: (e['event_index'] or 0, e['line']))
    press = [e for e in evs if e['event'] == 'press']
    cap = [e for e in evs if e['event'] == 'cap']
    sent = [e for e in evs if e['event'] == 'sent']
    send_failed = [e for e in evs if e['event'] == 'send_failed']
    gateway = [e for e in evs if e['event'] == 'gateway_forwarded']
    resp_up = [e for e in evs if e['event'] == 'resp_uplink']
    resp_apply = [e for e in evs if e['event'] == 'resp_apply']
    frame_resp = [e for e in evs if e['event'] == 'frame_response']
    # relay dispatch: either the relay's dispatch_accepted record precedes
    # the reply verification, or a 'gateway_forwarded'/'relay_verify ok'
    # record is the relay-side dispatch confirmation.  A dispatch_accepted
    # record after 'sent' is accepted regardless of relay_verify ordering.
    dispatch = [e for e in evs if e['event'] == 'dispatch_accepted']
    mount_e = [e for e in evs if e['event'] == 'mount_enter']
    mount_r = [e for e in evs if e['event'] == 'mount_return']
    slewing = [e for e in evs if e['event'] == 'slewing_fresh']
    finals = [e for e in evs if e['event'] == 'final']
    commits = [e for e in evs if e['event'] == 'ui_commit']
    syncs = [e for e in ctx if e['event'] == 'sync_state']
    # contacts arrive in order: the newest contact decides the outcome
    # the newest contact that is a real admission decision: a not_ready
    # record may trail the refusal it explains (usb_link.c: press unavailable
    # then press not_ready 'lock_busy'); the decision precedes the detail
    press = [p for p in press if not (p['result'] == 'not_ready' and p['reason'] == 'lock_busy'
                                      and any(q['result'] != 'not_ready' for q in press))]
    last_press = press[-1] if press else None
    started = [p for p in press if p['result'] == 'started']
    merged = [p for p in press if p['result'] == 'already_active']
    rejected = [p for p in press if p['result'] in ('unavailable', 'not_ready', 'wake_only',
                                                    'ignored')]
    last_kind = last_press['result'] if last_press is not None else None
    reached = []
    stage_ev = {}

    def reach(stage, e):
        if stage not in reached:
            reached.append(stage)
            stage_ev[stage] = e

    def last_rec():
        return evs[-1] if evs else None

    def ui_visible():
        hit = _first(renders, 'ui_render', lambda e: e['result'] == 'hit')
        return hit

    # ---------------- UI visibility / hit / suppression ----------------
    hit_r = ui_visible()
    vis_r = hit_r or _first(renders, 'ui_render', lambda e: e['result'] in ('miss', 'suppressed'))
    # a 'hidden' render is a recorded UI state snapshot (the STOP control was
    # rendered but not shown): it proves the UI layer was observed, not that
    # the button was visible, so it never reaches ui_visible on its own.
    hidden_r = _first(renders, 'ui_render', lambda e: e['result'] == 'hidden')
    if vis_r is not None:
        reach('ui_visible', vis_r)
    if hit_r is not None:
        reach('ui_hit', hit_r)

    def result(classification, stage, unreached, ev, final_state, detail='',
               verdict_ev=None, facts=None):
        cp = {'stage': stage, 'unreached_stage': unreached,
              'event': ev['event'] if ev else None,
              'event_index': ev.get('event_index') if ev else None,
              'source': ev['source'] if ev else None,
              'result': ev['result'] if ev else None,
              'reason': ev['reason'] if ev else None,
              'clock_id': ev.get('clock_id') if ev else None,
              'monotonic_ms': ev.get('monotonic_ms') if ev else None,
              'final_state': final_state}
        if detail:
            cp['detail'] = detail
        order = [s for s in REPLAY_STAGE_ORDER if s in reached]
        unreached_after = [s for s in REPLAY_STAGE_ORDER
                           if s not in reached and (unreached is None or
                                                    REPLAY_STAGE_ORDER.index(s) >
                                                    REPLAY_STAGE_ORDER.index(unreached) - 1)]
        out = {
            'op_alias': op_alias, 'op_generation': op_generation,
            'link_generation': link_gen, 'origin': origin, 'sources': srcs,
            'classification': classification,
            'last_checkpoint': stage,
            'unreached_stage': unreached,
            'checkpoint': cp,
            'stages': {s: (s in reached) for s in REPLAY_STAGE_ORDER},
            'reached_stages': order,
            'missing_stages': unreached_after if unreached else
                              [s for s in REPLAY_REPORT_STAGES if s not in reached],
            'is_stop_round': classification not in ('SUPPRESSED_MERGED', 'NOT_A_STOP_ATTEMPT'),
            'facts': facts or {},
        }
        if verdict_ev is not None:
            out['verdict_event'] = {'event': verdict_ev['event'],
                                    'result': verdict_ev['result'],
                                    'event_index': verdict_ev.get('event_index'),
                                    'source': verdict_ev['source']}
        return out

    press_reasons = [p['reason'] for p in press if p['reason']]
    # capability evidence vocabulary: board export 'cap/ok/stop' (bound,
    # registered) and synthesized 'cap/bound/registered'; 'cap/unbound/<why>'
    bound_caps = [c for c in cap if _cap_bound(c)]
    unbound_caps = [c for c in cap if c['result'] == 'unbound']
    # ---------------- no accepted press ----------------
    if not started or last_kind != 'started':
        if hidden_r is not None and not vis_r:
            reach('ui_hidden', hidden_r)
        if last_kind == 'already_active':
            reach('press_merge', last_press)
            ev = last_press
            return result('SUPPRESSED_MERGED', 'press_merge', None, ev,
                          'merged_into_inflight',
                          detail='second press merged while a STOP is in flight; '
                                 'not a new request (no key evidence lost)')
        if rejected and last_kind != 'started':
            ev = last_press
            why = ev['reason']
            # merged event before rejection? rejection is the later outcome
            # for the newest contact only if it is after the merge
            if ev['result'] in ('wake_only', 'ignored'):
                return result('NOT_A_STOP_ATTEMPT', 'press_reject', None, ev, ev['result'],
                              detail='press %s (not a STOP request)' % ev['result'])
            reg = None
            if ev['result'] == 'not_ready':
                # usb_link.c emits press not_ready at the outcome and again
                # (with its reason, e.g. lock_busy) when the admission lock
                # is busy; the trailing detail record is folded into one
                reach('press_reject', ev)
                if why in REPLAY_ADMISSION_REJECT_REASONS:
                    return result('NORMAL_REJECTION', 'press_reject', 'press_accepted', ev,
                                  'rejected_not_ready',
                                  detail='admission rejected before registration (not_ready/%s)'
                                         % why, facts={'reject_reason': why})
                return result('UNVERIFIED_EVIDENCE_MISSING', 'press_reject', 'press_accepted',
                              ev, 'rejected_not_ready',
                              detail='not_ready without admission-rejection evidence')
            if ev['result'] == 'unavailable' and unbound_caps:
                reach('press_reject', ev)
                reach('request_registered', unbound_caps[-1])
                return result('NORMAL_REJECTION', 'press_reject', None, ev,
                              'rejected_unavailable',
                              detail='no STOP capability bound (%s); never sent'
                                     % (unbound_caps[-1]['reason'] or 'default'),
                              facts={'capability': 'unbound'})
            if ev['result'] == 'unavailable' and not cap and why in (
                    'not_paired', 'no_bound_capability', 'capability', 'not_capable',
                    'unavailable') and 'HOST_C' not in srcs:
                # synthesized (L1_SIM/REPLAY) record: the press reason word is
                # the capability evidence.  A HOST_C board export emits the
                # cap line on every availability change (usb_link.c), so an
                # unavailable press without ANY cap record there is a missing
                # observation, not a normal rejection.
                reach('press_reject', ev)
                return result('NORMAL_REJECTION', 'press_reject', None, ev,
                              'rejected_unavailable', detail=why,
                              facts={'capability': 'unbound', 'evidence': 'press.reason'})
            if ev['result'] == 'unavailable' and any(
                    _cap_bound(c) for c in cap):
                # capability was bound in this round, yet the press reports
                # unavailable with no unbound record: not enough to tell a
                # normal rejection from a missing observation
                reach('press_reject', ev)
                return result('UNVERIFIED_EVIDENCE_MISSING', 'press_reject',
                              'request_registered', ev, 'rejected_unavailable',
                              detail='unavailable press without an unbound-capability '
                                     'record while a bound record exists')
            if ev['result'] == 'unavailable':
                reach('press_reject', ev)
                return result('UNVERIFIED_EVIDENCE_MISSING', 'press_reject', 'request_registered',
                              ev, 'rejected_unavailable',
                              detail='capability_unbound_without_cap_event: unavailable '
                                     'press without a cap evidence record')
            reach('press_reject', ev)
            return result('NORMAL_REJECTION', 'press_reject', None, ev, ev['result'],
                          detail=why)
        # no press at all
        bsp_err = [b for b in bsps if b['result'] == 'read_error']
        if bsp_err:
            # the BSP reported a READ ERROR: no valid edge was produced, so
            # bsp_valid_edge is never a checkpoint.  The last trustworthy
            # record is the latest UI render snapshot before the read error
            # (hit/visible/miss/suppressed/hidden); 'ui_hidden' is reported
            # only when that latest snapshot itself shows the UI hidden.
            ev = bsp_err[-1]
            pre = sorted([r for r in ctx if r['event'] == 'ui_render' and not r.get('_dup')
                          and r['_pos'] < ev['_pos']], key=lambda e: (e['event_index'], e['line']))
            if pre:
                lr = pre[-1]
                ev = lr
                stage = ('ui_hidden' if lr['result'] == 'hidden' else
                         'ui_hit' if lr['result'] == 'hit' else 'ui_visible')
            else:
                stage = 'none'
            return result('UNVERIFIED_EVIDENCE_MISSING', stage, 'ui_hit', ev,
                          'bsp_read_error_no_hit',
                          detail='BSP reported a read error on the tap sample; no valid '
                                 'edge -> UI hidden/no hit -> no press registered (a read '
                                 'error is not "no edge")',
                          facts={'bsp_read_error': True, 'bsp_read_error_is_not': 'no_edge',
                                 'last_checkpoint_event': {'event': ev['event'],
                                                           'event_index': ev.get('event_index'),
                                                           'result': ev['result'],
                                                           'src': ev.get('src')}})
        if bsps and not bsp_err:
            reach('bsp_valid_edge', bsps[-1])
        if touches:
            reach('bsp_valid_edge', touches[-1])
        if hit_r is not None:
            ev = last_rec() if last_rec() is not None else hit_r
            return result('UNVERIFIED_EVIDENCE_MISSING', 'ui_hit', 'press_accepted', ev,
                          'hit_but_not_registered',
                          detail='UI reported a STOP hit but no press/registration '
                                 'was recorded in this operation',
                          facts={'last_checkpoint_event': {'event': hit_r['event'],
                                                           'event_index': hit_r.get('event_index'),
                                                           'result': hit_r['result']}})
        if unbound_caps:
            return result('NORMAL_REJECTION', 'request_registered', None, unbound_caps[-1],
                          'capability_unbound',
                          detail='capability %s (%s)' % (unbound_caps[-1]['result'],
                                                         unbound_caps[-1]['reason']))
        # valid BSP edge and/or visible UI session without any hit: the STOP
        # round never progressed past the UI to a press (NOT_VERIFIED: the
        # chain cannot be confirmed; zero STOP logs do NOT prove GT911 is
        # broken -- the BSP sample counter/UI logs carry the evidence)
        ev = evs[-1] if evs else None
        if ev is None and hit_r is None:
            last_valid = bsps[-1] if bsps else (touches[-1] if touches else None)
            snap = _first(ctx, 'ui_render')
            return result('NOT_A_STOP_ATTEMPT', 'bsp_valid_edge' if last_valid else 'none',
                          'ui_hit', snap, 'no_stop_attempt',
                          detail='valid BSP edge/sample but the STOP UI was hidden; '
                                 'no hit, no press registered (absence of STOP logs is '
                                 'not evidence of a GT911 fault)',
                          facts={'zero_stop_logs_is_not': 'gt911_broken'})
        ev = ev if ev is not None else hit_r
        return result('UNVERIFIED_EVIDENCE_MISSING' if hit_r is not None else 'NOT_A_STOP_ATTEMPT',
                      'ui_hit' if hit_r is not None else ('bsp_valid_edge' if bsps or touches
                                                          else 'none'),
                      'press_accepted', ev, 'no_press_registered' if hit_r is None
                      else 'hit_but_not_registered',
                      detail='no press registered for this STOP operation; last observed '
                             'record ' + str(ev['event']) + '/' + str(ev['result']),
                      facts={'zero_stop_logs_is_not': 'gt911_broken'})

    # ---------------- accepted press: walk the chain ----------------
    acc = started[-1]
    reach('press_accepted', acc)

    def stop_unreached(stage, ev, detail, classification='UNVERIFIED_EVIDENCE_MISSING',
                       final_state='unknown', verdict_ev=None, facts=None, unreached=None):
        return result(classification, stage, unreached or stage, ev, final_state, detail=detail,
                      verdict_ev=verdict_ev, facts=facts)

    # request_registered: capability bound / request registered before 'sent'
    reg = None
    for c in cap:
        if _cap_bound(c):
            reg = c
            break
    if reg is None:
        if unbound_caps or any(r in ('not_paired', 'no_bound_capability', 'capability')
                               for r in press_reasons):
            c = unbound_caps[-1] if unbound_caps else None
            return stop_unreached('request_registered', c or acc,
                                  'no capability bound; request never registered',
                                  classification='NORMAL_REJECTION', final_state='unavailable')
        return stop_unreached('request_registered', acc,
                              'press accepted but no request-registration record '
                              '(cap bound/registered) in the export; chain unproven')
    reach('request_registered', reg)
    trailing_merge = [p for p in merged if p['_pos'] > reg['_pos']]
    if trailing_merge:
        reach('press_merge', trailing_merge[0])
    # sent
    sf = [e for e in send_failed if e['_pos'] > reg['_pos']]
    ok_sent = [e for e in sent if e['_pos'] > reg['_pos'] and e['result'] in ('ok', 'fine', '')]
    rej_sent = [e for e in sent if e['_pos'] > reg['_pos'] and e['result'] in
                REPLAY_SEND_REJECT_RESULTS]
    first_after = [e for e in evs if e['_pos'] > reg['_pos']]
    if ok_sent:
        reach('sent', ok_sent[0])
    elif rej_sent:
        return stop_unreached('sent', rej_sent[0], 'send refused: %s' % rej_sent[0]['result'],
                              classification='NORMAL_REJECTION', final_state='not_sent')
    elif sf:
        return stop_unreached('sent', sf[0], 'send failed: %s' % (sf[0]['reason'] or sf[0]['result']),
                              classification='UNCONFIRMED', final_state='not_sent')
    elif first_after:
        return stop_unreached('sent', first_after[0],
                              'no sent record after registration; next observed stage is '
                              + first_after[0]['event'] + '/' + first_after[0]['result'])
    else:
        return stop_unreached('sent', reg, 'no sent record and no later stage')
    sent_ev = ok_sent[0]
    after = lambda e: e['_pos'] > sent_ev['_pos']

    # ---- reply-side stage records (all after the sent record) ----
    # HOST_C vocabulary: gateway_forwarded (relay claims the forward) and
    # resp_uplink matched (the reply was verified).  The relay's forwarding
    # IS both relay verification and relay dispatch to the host adapter.
    # L1_SIM real-chain vocabulary: relay_verify (relay accepted the request
    # binding) -> dispatch_accepted (relay STOP worker handed it to the
    # bound channel forward) -> adapter_result -> resp_uplink/resp_apply/
    # final/ui_commit.  In the real relay the channel forward happens inside
    # the relay STOP worker, so its dispatch_accepted record precedes the
    # relay's own reply verification.
    gw_ok = [g for g in gateway if after(g) and g['result'] in ('ok', 'verified', 'forwarded', 'sent')]
    gw_bad = [g for g in gateway if after(g) and g['result'] in REPLAY_RELAY_REJECT_RESULTS]
    up_ok = [u for u in resp_up if after(u) and u['result'] in ('matched', 'arrived')]
    up_bad = [u for u in resp_up if after(u) and u['result'] in ('rejected', 'mismatch',
                                                                 'unauthenticated', 'bad_key')]
    fr_ok = [r for r in frame_resp if after(r) and r['result'] in ('sent', 'ok', 'verified')]
    rv_ok = [r for r in evs if r['event'] == 'relay_verify' and after(r) and
             r['result'] in ('ok', 'verified', 'matched')]
    rv_bad = [r for r in evs if r['event'] == 'relay_verify' and after(r) and
              r['result'] in ('rejected', 'refused', 'mismatch', 'error', 'failed')]
    apply_ok = [r for r in resp_apply if after(r) and r['result'] == 'accepted']
    apply_exp = [r for r in resp_apply if after(r) and r['result'] == 'expired']
    relay_dispatched_ev = None
    if gw_ok:
        late_rv_bad = [r for r in rv_bad if r['_pos'] > gw_ok[0]['_pos']]
        if late_rv_bad:
            b = late_rv_bad[0]
            if b['reason'] == 'request_key_mismatch':
                # wrong request key: the key is its own rejection evidence and
                # nothing was dispatched; the last trustworthy stage is sent
                return stop_unreached('sent', sent_ev, 'relay rejected the reply: %s %s '
                                      '(request key did not match the bound capability; '
                                      'zero writes)' % (b['result'], b['reason']),
                                      classification='NORMAL_REJECTION',
                                      final_state='relay_rejected',
                                      facts={'relay_rejection': b['result'],
                                             'relay_rejection_reason': b['reason']})
            return stop_unreached('relay_verify', b, 'relay rejected the reply: %s %s'
                                  % (b['result'], b['reason']),
                                  classification='NORMAL_REJECTION',
                                  final_state='relay_rejected',
                                  facts={'relay_rejection': b['result'],
                                         'relay_rejection_reason': b['reason']})
        verify_ev = gw_ok[0]
    elif rv_bad and not rv_ok:
        b = rv_bad[0]
        if b['reason'] == 'request_key_mismatch':
            # wrong request key: the key itself is the rejection evidence and
            # nothing was dispatched; last trustworthy stage is the send
            return stop_unreached('sent', sent_ev, 'relay rejected the reply: %s %s '
                                  '(request key did not match the bound capability; '
                                  'zero writes)' % (b['result'], b['reason']),
                                  classification='NORMAL_REJECTION', final_state='relay_rejected',
                                  facts={'relay_rejection': b['result'],
                                         'relay_rejection_reason': b['reason']})
        return stop_unreached('relay_verify', b, 'relay rejected the reply: %s %s'
                              % (b['result'], b['reason']),
                              classification='NORMAL_REJECTION', final_state='relay_rejected',
                              facts={'relay_rejection': b['result'],
                                     'relay_rejection_reason': b['reason']})
    elif rv_ok or fr_ok or (up_ok and not any(g for g in gateway if after(g))
                            and origin != 'HOST_C'):
        verify_ev = (rv_ok or fr_ok or up_ok)[0]
    elif gw_bad or up_bad:
        b = (gw_bad or up_bad)[0]
        return stop_unreached('relay_verify', b, 'relay rejected the reply: %s %s'
                              % (b['event'], b['result'] + ('/' + b['reason'] if b['reason'] else '')),
                              classification='NORMAL_REJECTION', final_state='relay_rejected',
                              facts={'relay_rejection': b['result'],
                                     'relay_rejection_reason': b['reason']})
    else:
        fin = [f for f in finals if after(f)]
        return stop_unreached('relay_verify', fin[0] if fin else sent_ev,
                              'sent but no relay verification / reply evidence',
                              classification='UNCONFIRMED' if fin else
                              'UNVERIFIED_EVIDENCE_MISSING', final_state='unconfirmed')
    # relay_dispatch: the relay handed the request to the host adapter.
    disp_after_sent = [d for d in dispatch if d['_pos'] > sent_ev['_pos'] and d['_pos'] > reg['_pos']]
    if origin == 'HOST_C':
        # host adapter: the forwarded frame is answered by the adapter; the
        # adapter-side dispatch proof is the adapter acceptance (dispatcher)
        # or the relay's verified forward
        if gw_ok:
            relay_dispatched_ev = gw_ok[0]
        else:
            relay_dispatched_ev = verify_ev if (gateway or up_ok) else None
    else:
        # the relay-stamped events of a real-chain round carry the relay's
        # per-connection link generation; the reply-side events are stamped
        # with the boot's link generation.  Only the events of the same op
        # alias/generation (all of them here) are considered.
        relay_dispatched_ev = (disp_after_sent[0] if disp_after_sent else
                               (fr_ok[0] if fr_ok else None))
    # contradictory relay records (forwarded/verified AND rejected in the
    # same round) never confirm dispatch
    if relay_dispatched_ev is not None and (up_bad or gw_bad or rv_bad):
        keybad = [r for r in rv_bad if r['reason'] == 'request_key_mismatch']
        if keybad:
            # a wrong request key is the key's own rejection evidence (the
            # key does not match the bound capability); the forwarding claim
            # carries no key and cannot outrank it.  Nothing was dispatched.
            return stop_unreached('sent', sent_ev, 'relay rejected the reply: %s %s '
                                  '(request key did not match the bound capability; '
                                  'zero writes)' % (keybad[0]['result'], keybad[0]['reason']),
                                  classification='NORMAL_REJECTION',
                                  final_state='relay_rejected',
                                  facts={'relay_rejection': keybad[0]['result'],
                                         'relay_rejection_reason': keybad[0]['reason']})
        return stop_unreached('relay_verify', relay_dispatched_ev,
                              'conflicting relay records: forwarded/verified and rejected '
                              'in the same round',
                              classification='UNVERIFIED_EVIDENCE_MISSING',
                              final_state='unknown')
    if relay_dispatched_ev is None:
        if gw_ok:
            # forwarded but no relay-side acceptance record
            reach('relay_verify', verify_ev)
            return stop_unreached('relay_dispatch', verify_ev,
                                  'no relay dispatch record after verification')
        if apply_ok or apply_exp or finals or mount_e or slewing:
            later = [e for e in evs if e['_pos'] > verify_ev['_pos']]
            return stop_unreached('relay_dispatch', later[0] if later else verify_ev,
                                  'no relay dispatch record after verification')
        reach('relay_verify', verify_ev)
        return stop_unreached('relay_dispatch', verify_ev,
                              'relay verified but no dispatch record')
    reach('relay_verify', relay_dispatched_ev)
    verify_ev = relay_dispatched_ev
    reach('relay_dispatch', relay_dispatched_ev)
    anchor_disp = relay_dispatched_ev
    # dispatcher_accepted: in the real relay the STOP worker's dispatch
    # record is the hand-off itself (it precedes the relay's own reply
    # verification, which was recorded before the channel forward); for the
    # host-adapter vocabulary the adapter acceptance follows the forward.
    disp_ev = None
    for d in dispatch:
        if d['_pos'] > sent_ev['_pos'] and d['result'] in ('ok', 'accepted', 'handler', ''):
            disp_ev = d
            break
    disp_bad = [d for d in dispatch if d['_pos'] > sent_ev['_pos'] and d['result'] in
                ('unavailable', 'busy', 'rejected', 'refused', 'not_found', 'expired', 'error')]
    if disp_ev is not None:
        reach('dispatcher_accepted', disp_ev)
    elif disp_bad:
        return stop_unreached('dispatcher_accepted', disp_bad[0], 'dispatcher refused: %s'
                              % disp_bad[0]['result'], classification='NORMAL_REJECTION',
                              final_state='dispatcher_refused')
    elif apply_ok or apply_exp or mount_e or slewing or any(f for f in finals if after(sent_ev)):
        later = [e for e in evs if e['_pos'] > anchor_disp['_pos']]
        fin = [f for f in finals if after(sent_ev)]
        st = 'unconfirmed' if fin else 'unknown'
        return stop_unreached('dispatcher_accepted', later[0] if later else verify_ev,
                              'no dispatcher acceptance record; later records exist: '
                              + ', '.join('%s/%s' % (e['event'], e['result']) for e in later[:4]),
                              classification='UNCONFIRMED' if fin else
                              'UNVERIFIED_EVIDENCE_MISSING', final_state=st)
    else:
        return stop_unreached('dispatcher_accepted', verify_ev,
                              'no dispatcher acceptance record')
    # mount_native
    anchor = disp_ev if disp_ev is not None else verify_ev
    me = [e for e in mount_e if e['_pos'] > anchor['_pos']]
    mr = [e for e in mount_r if e['_pos'] > anchor['_pos']]
    if me and mr and mr[0]['_pos'] > me[0]['_pos']:
        reach('mount_native', me[0])
        anchor = mr[0]
        mount_facts = {'enter': me[0]['result'], 'return': mr[0]['result']}
    elif me:
        fin = [f for f in finals if f['_pos'] > me[0]['_pos']]
        st = 'unconfirmed' if fin else 'unknown'
        return stop_unreached('mount_native', me[0],
                              'native Stop entered but no return record' if not fin else
                              'native Stop entered without return; firmware final %s/%s'
                              % (fin[0]['result'], fin[0]['reason']),
                              classification='UNCONFIRMED' if fin else
                              'UNVERIFIED_EVIDENCE_MISSING', final_state=st)
    else:
        fin = [f for f in finals if f['_pos'] > anchor['_pos']]
        if not fin:
            return stop_unreached('mount_native', anchor, 'native Stop was not reached')
        f = fin[-1]
        if f['result'] in REPLAY_FINAL_REJECT_STATES or (
                f['result'] == 'stopped' and f['reason'] in REPLAY_FINAL_NOT_ACCEPTED_REASONS):
            # a firmware verdict that the STOP never reached the mount: the
            # dispatch chain is proven but the native Stop is absent
            return stop_unreached('mount_native', anchor,
                                  'STOP did not reach the mount: firmware verdict %s/%s '
                                  '(native Stop never entered)' % (f['result'],
                                                                   f['reason'] or 'unavailable'),
                                  verdict_ev=f, facts={'not_stopped_reason':
                                                       f['reason'] or 'unavailable'},
                                  unreached='reply_verdict')
        if f['result'] == 'unconfirmed' or (f['result'] == 'stopped' and f['reason']):
            reach('reply_verdict', f)
            return result('UNCONFIRMED', 'reply_verdict', None, f, 'unconfirmed',
                          detail='firmware verdict %s/%s before native Stop was entered'
                                 % (f['result'], f['reason']),
                          verdict_ev=f)
        return stop_unreached('mount_native', anchor,
                              'firmware claims %s but the native Stop enter/return is '
                              'missing' % f['result'])
    # slewing_fresh: a fresh readback proving Slewing is false
    sl = [e for e in slewing if e['_pos'] > anchor['_pos']]
    sl_ok = [s for s in sl if (s['result'] in ('ok', 'false', 'fresh')) and
             (s['reason'] in ('', 'false') or s['result'] == 'false')]
    if sl_ok:
        reach('slewing_fresh', sl_ok[0])
        anchor = sl_ok[0]
    elif sl:
        s = sl[0]
        fin = [f for f in finals if f['_pos'] > s['_pos']]
        why = 'Slewing readback not trustworthy: %s/%s' % (s['result'], s['reason'])
        if fin:
            f = fin[-1]
            reach('reply_verdict', f)
            if f['result'] in REPLAY_FINAL_REJECT_STATES or (
                    f['result'] == 'stopped' and f['reason'] in REPLAY_FINAL_NOT_ACCEPTED_REASONS):
                return result('NORMAL_REJECTION', 'slewing_fresh', None, f,
                              'cancelled_' + (f['reason'] or 'unavailable'),
                              detail=why + '; firmware verdict %s/%s'
                                     % (f['result'], f['reason'] or 'unavailable'),
                              verdict_ev=f, facts={'cancelled': f['reason'] or 'unavailable'})
            return result('UNCONFIRMED', 'reply_verdict', None, f, 'unconfirmed',
                          detail=why + '; firmware verdict %s/%s'
                                 % (f['result'], f['reason']), verdict_ev=f)
        return stop_unreached('slewing_fresh', s, why,
                              classification='UNVERIFIED_EVIDENCE_MISSING',
                              final_state='not_confirmed')
    else:
        fin = [f for f in finals if f['_pos'] > anchor['_pos']]
        if fin:
            f = fin[-1]
            reach('reply_verdict', f)
            if f['result'] in REPLAY_FINAL_REJECT_STATES or (
                    f['result'] == 'stopped' and f['reason'] in REPLAY_FINAL_NOT_ACCEPTED_REASONS):
                return result('NORMAL_REJECTION', 'slewing_fresh', None, f,
                              'cancelled_' + (f['reason'] or 'unavailable'),
                              detail='no fresh Slewing readback; firmware verdict %s/%s'
                                     % (f['result'], f['reason'] or 'unavailable'),
                              verdict_ev=f, facts={'cancelled': f['reason'] or 'unavailable'})
            return result('UNCONFIRMED', 'reply_verdict', None, f, 'unconfirmed',
                          detail='no fresh Slewing readback; firmware verdict %s/%s'
                                 % (f['result'], f['reason']), verdict_ev=f)
        return stop_unreached('slewing_fresh', anchor,
                              'native Stop returned but no fresh Slewing readback record '
                              'and no firmware verdict')
    # reply_verdict: firmware verdict record after the readback
    fin_after = [f for f in finals if f['_pos'] > anchor['_pos']]
    # verdict precedence: an explicit rejection/cancellation or unconfirmed
    # stop verdict outranks a later legacy 'stopped' claim of the same round
    # (never claim stopped without a confirmed stop verdict)
    neg = [f for f in fin_after if f['result'] == 'unconfirmed' or
           (f['result'] == 'stopped' and f['reason']) or
           f['result'] in REPLAY_FINAL_REJECT_STATES]
    fin_after = neg or fin_after
    stop_fin = [f for f in fin_after if f['result'] == 'stopped' and
                f['reason'] in ('', 'stopped')]
    # a 'stopped' verdict with a reason word means the stop did not stand
    # (timeout/unconfirmed/readback_failed/sync_cancelled ...); a round that
    # ends with 'stopped' is still NOT CONFIRMED_STOPPED (never a confirmed
    # stop without an accepted reply) but its verdict is the firmware's word
    unconf_fin = [f for f in fin_after if f['result'] in ('unconfirmed',) or
                  (f['result'] == 'stopped' and f['reason'] not in ('', 'stopped'))]
    reject_fin = [f for f in fin_after if f['result'] in REPLAY_FINAL_REJECT_STATES or
                  (f['result'] == 'stopped' and f['reason'] in REPLAY_FINAL_NOT_ACCEPTED_REASONS)]
    if not fin_after:
        if apply_ok:
            fin_after = apply_ok
        elif apply_exp:
            return stop_unreached('reply_verdict', apply_exp[0],
                                  'late reply expired at the deadline (cannot confirm)',
                                  classification='UNCONFIRMED', final_state='unconfirmed')
        else:
            return stop_unreached('reply_verdict', anchor,
                                  'no firmware verdict record after the Slewing readback')
    # rejection / cancellation verdicts win over an earlier or later legacy claim
    if reject_fin and not stop_fin:
        f = reject_fin[-1]
        reach('reply_verdict', f)
        return result('NORMAL_REJECTION', 'reply_verdict', None, f,
                      'cancelled_' + (f['reason'] or 'unavailable'),
                      detail='STOP did not become a mount stop: %s (%s)'
                             % (f['result'], f['reason'] or 'unavailable'),
                      verdict_ev=f,
                      facts={'cancelled': f['reason'] or 'unavailable'})
    if unconf_fin and not stop_fin:
        f = unconf_fin[-1]
        reach('reply_verdict', f)
        # a later late uplink/reply never upgrades an unconfirmed verdict
        return result('UNCONFIRMED', 'reply_verdict', None, f, 'unconfirmed',
                      detail='firmware verdict %s/%s' % (f['result'], f['reason']),
                      verdict_ev=f,
                      facts={'late_reply_after_verdict': any(
                          e['_pos'] > f['_pos'] and e['event'] in ('resp_uplink', 'resp_apply')
                          for e in evs)})
    if stop_verdict_with_reason := [f for f in fin_after if f['result'] == 'stopped' and
                                     f['reason'] not in ('', 'stopped')]:
        f = stop_verdict_with_reason[-1]
        reach('reply_verdict', f)
        # stopped carried a reason: never a confirmed stop; the firmware
        # verdict speaks for itself (e.g. backend 'stopped' reported without
        # the relay's accepted reply)
        return result('UNCONFIRMED', 'reply_verdict', None, f, 'unconfirmed',
                      detail='firmware verdict stopped/%s' % f['reason'],
                      verdict_ev=f, facts={'verdict_reason': f['reason']})
    verdict_ev = stop_fin[-1] if stop_fin else fin_after[-1]
    reach('reply_verdict', verdict_ev)
    # ui_commit: the UI actually committed the stopped state
    com = [c for c in commits if c['_pos'] > verdict_ev['_pos'] and c['result'] == 'stopped']
    com_bad = [c for c in commits if c['_pos'] > verdict_ev['_pos'] and c['result'] != 'stopped']
    facts = {'verdict': verdict_ev['result'], 'verdict_reason': verdict_ev['reason'],
             'ui_renders_tail': [r['result'] + ('/' + r['reason'] if r['reason'] else '')
                                 for r in renders[-4:]]}
    if com:
        reach('ui_commit', com[-1])
        return result('CONFIRMED_STOPPED', 'ui_commit', None, com[-1], 'stopped',
                      verdict_ev=verdict_ev, facts=facts)
    # a commit claiming another state after a stopped verdict contradicts it
    if com_bad:
        c = com_bad[-1]
        return stop_unreached('ui_commit', c,
                              'firmware verdict stopped but UI commit recorded %s'
                              % c['result'], verdict_ev=verdict_ev, facts=facts)
    ev = last_rec() if last_rec() is not None else verdict_ev
    sup = [r for r in renders if r['event'] == 'ui_render' and r['result'] == 'suppressed']
    detail = 'final verdict present but no ui_commit/stopped after it'
    if any(r['_pos'] >= 0 and r['result'] == 'suppressed' and r['reason'] == 'inflight'
           for r in renders):
        detail += ' (a render was suppressed while in flight)'
    return stop_unreached('ui_commit', ev, detail, verdict_ev=verdict_ev, facts=facts)


def _replay_corr_key(g):
    gk = g['groups']
    if len(gk) != 1:
        return None
    return (gk[0].get('run_id'), gk[0].get('trial'))


def _replay_triage(merged, ops, sources):
    """Report-level classification of a group of views:
    - one view: the group's operation verdict;
    - several views and every failing view names an explicit stage with an
      explicit record (no missing/unidentified/correlated issue): CONFLICTING;
    - otherwise NOT_VERIFIED (the views could not be combined / lined up).
    A merge only succeeds on explicit correlation; there is no clock
    subtraction and no time/seq proximity."""
    if len(merged) == 1:
        return merged[0]['classification']
    if all(m.get('detail') == 'explicit_run_trial_alias_generation_link'
           for m in merged):
        classes = set(m['classification'] for m in merged)
        return classes.pop() if len(classes) == 1 else 'CONFLICTING'
    # same-side buckets (e.g. one export document per record without a
    # run_id): the trial rollup is NOT_VERIFIED even when every bucket says
    # the same thing; the per-operation verdicts stay listed
    classes = set(m['classification'] for m in merged if m['classification'] not in
                  ('NOT_A_STOP_ATTEMPT', 'SUPPRESSED_MERGED'))
    if any(m.get('detail') == 'single_side_trial_rollup' for m in merged):
        return 'NOT_VERIFIED'
    return 'NOT_VERIFIED'


def _replay_group_class(g):
    ops = [o for o in g['operations'] if o['classification'] not in
           ('SUPPRESSED_MERGED', 'NOT_A_STOP_ATTEMPT')] or g['operations']
    if not ops:
        return 'NOT_VERIFIED'
    classes = set(o['classification'] for o in ops)
    return classes.pop() if len(classes) == 1 else 'CONFLICTING'


def _replay_merge(groups):
    """Merge board-side and host-side views of the same operation round only
    on explicit correlation evidence: same run_id and trial, different sides
    (no source in common), and an identical (op_alias, op_generation,
    link_generation) triple that is unique on each side.  No time/seq
    proximity and no 'last request' heuristic is used.  Two views of a trial
    that cannot be correlated stay separate and the trial is NOT_VERIFIED."""
    out = []
    pool = list(groups)

    def view(g):
        return {'run_id': g['run_id'], 'trial': g['trial'], 'clock_id': g['clock_id'],
                'boot_alias': g['boot_alias'], 'sources': g['sources'],
                'operations': [_scrub_op(o) for o in g['operations']]}

    def _scrub_op(o):
        return {'op_alias': o['op_alias'], 'op_generation': o['op_generation'],
                'link_generation': o.get('link_generation'),
                'origin': o.get('origin'),
                'sources': o.get('sources', []),
                'classification': o['classification'], 'checkpoint': o['last_checkpoint'],
                'unreached_stage': o.get('unreached_stage'),
                'reached_stages': o.get('reached_stages', []),
                'missing_stages': o.get('missing_stages', []),
                'stages': o.get('stages', {}),
                'checkpoint_event': {k: v for k, v in o.get('checkpoint', {}).items()
                                     if k in ('event', 'event_index', 'source', 'result',
                                              'reason', 'clock_id', 'monotonic_ms',
                                              'detail', 'final_state')},
                'facts': o.get('facts', {})}

    def corr_keys(g):
        # explicit correlation key of each operation: (op_alias,
        # op_generation, link_generation).  A board/HOST_C view without a
        # link generation detail (e.g. a window that was cut before the
        # request was sent) carries the boot's link generation from the
        # export header, which is explicit evidence too.
        ks = {}
        for o in g['operations']:
            if o.get('unreached_stage') == 'relay_dispatch' or o['classification'] in (
                    'NOT_A_STOP_ATTEMPT', 'UNVERIFIED_EVIDENCE_MISSING') and not o.get(
                    'reached_stages'):
                continue    # not a STOP round (no request registered)
            lg = o.get('link_generation')
            if lg is None and 'HOST_C' in g['sources']:
                lg = g.get('boot_link_generation')
            if o['op_generation'] in (0, None) or not o['op_alias'] or lg is None:
                continue
            ks[(o['op_alias'], o['op_generation'], lg)] = o
        return ks

    keys = [corr_keys(g) for g in pool]
    partners = {}
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            a, b = pool[i], pool[j]
            if (a['run_id'], a['trial']) != (b['run_id'], b['trial']):
                continue
            if set(a['sources']) & set(b['sources']):
                continue    # same side twice: not a correlation
            common = [k for k in keys[i] if k in keys[j]]
            # unique on each side: no key shared with any other group
            for k in common:
                holders_i = [x for x in range(len(pool)) if k in keys[x]]
                if len(holders_i) != 2:
                    continue
                oa, ob = keys[i][k], keys[j][k]
                partners.setdefault(i, []).append((j, k, oa['classification'],
                                                   ob['classification'], oa['last_checkpoint'],
                                                   ob['last_checkpoint']))
                partners.setdefault(j, []).append((i, k, oa['classification'],
                                                   ob['classification'], oa['last_checkpoint'],
                                                   ob['last_checkpoint']))
    used = set()
    for gi, g in enumerate(pool):
        if gi in used:
            continue
        cands = [c for c in partners.get(gi, []) if c[0] not in used]
        partner_ids = sorted(set(c[0] for c in cands))
        if len(partner_ids) != 1:
            detail = 'ambiguous_correlation' if partner_ids else (
                'no_correlation_evidence' if len(pool) > 1 else 'single_side')
            gc = _replay_group_class(g)
            out.append({'views': [view(g)],
                        'classification': 'NOT_VERIFIED' if len(pool) > 1 else gc,
                        'last_checkpoint': gc if not partner_ids else 'none',
                        'correlated_by': [], 'detail': detail})
            continue
        gj = partner_ids[0]
        used.add(gi)
        used.add(gj)
        b = pool[gj]
        mine = sorted([c for c in cands if c[0] == gj], key=lambda c: c[1])
        a_first = 'HOST_C' in g['sources'] or 'HOST_C' not in b['sources']
        va, vb = (view(g), view(b)) if a_first else (view(b), view(g))
        pairs = []
        classes = []
        for c in mine:
            k = c[1]
            oa, ob = keys[gi][k], keys[gj][k]
            pairs.append({'op_alias': k[0], 'op_generation': k[1], 'link_generation': k[2],
                          'classification': oa['classification'] if a_first
                          else ob['classification'],
                          'checkpoint': oa['last_checkpoint'] if a_first
                          else ob['last_checkpoint']})
            classes.append(oa['classification'])
            classes.append(ob['classification'])
        cls = classes[0] if len(set(classes)) == 1 else 'CONFLICTING'
        order_idx = lambda s: REPLAY_REPORT_STAGES.index(s) if s in REPLAY_REPORT_STAGES else 99
        worst = None
        for p in pairs:
            if worst is None or order_idx(p['checkpoint']) < order_idx(worst):
                worst = p['checkpoint']
        out.append({'views': [va, vb], 'classification': cls, 'last_checkpoint': worst,
                    'correlated_by': [{'run_id': g['run_id'], 'trial': g['trial'],
                                       'op_alias': c[1][0], 'op_generation': c[1][1],
                                       'link_generation': c[1][2]} for c in mine],
                    'pairs': pairs,
                    'detail': 'explicit_run_trial_alias_generation_link'})
    out.sort(key=lambda m: json.dumps([m['views'], m.get('correlated_by')], sort_keys=True))
    return out


def _replay_text(verdict):
    lines = ['replay verdict: %s' % verdict['classification']]
    for t in verdict['trials']:
        lines.append('  trial %s (run %s) source=%s: %s' %
                     (t.get('trial'), t.get('run_id'), ','.join(t.get('sources', [])) or '-',
                      t['classification']))
        for m in t.get('merged_verdicts', []):
            corr = ','.join('%s#%s' % (c['op_alias'], c['op_generation'])
                            for c in m.get('correlated_by', [])) or '-'
            lines.append('    view [%s] %s correlated_by=%s (%s) views=%s' % (
                m['classification'], m['last_checkpoint'], corr, m.get('detail', ''),
                str([(v.get('clock_id'), v.get('sources')) for v in m['views']])))
        for op in t.get('verdict_operations', []):
            cp = op['checkpoint']
            lines.append('    %s/%s [%s] %s | last checkpoint=%s | unreached=%s | '
                         'event=%s#%s (%s/%s) | next missing: %s' % (
                             op['op_alias'], op['op_generation'], op.get('origin'),
                             op['classification'], op['last_checkpoint'],
                             op['unreached_stage'], cp['event'], cp['event_index'],
                             cp['result'], cp['reason'], ','.join(op['missing_stages'][:4])))
        lo = t['loss']
        lines.append('    loss: ring_overwrite=%s gap_markers=%s lost_events=%s '
                     'truncated=%s duplicates=%s out_of_order=%s invalid_lines=%s '
                     'counter_gaps=%s unexplained_gaps=%s unexplained_missing=%s '
                     'counter_notes=%s boots=%s' % (
                         lo['explained_ring_overwrite'], lo['gap_markers'], lo['lost_events'],
                         lo['truncated'], lo['duplicates'], lo['out_of_order'],
                         lo['invalid_lines'], lo['counter_gaps'], lo['unexplained_gaps'],
                         lo['unexplained_missing_events'], lo['counter_notes'], lo['boots_seen']))
    if verdict.get('notes_invalid'):
        lines.append('  invalid lines: %s' % json.dumps(verdict['notes_invalid'], sort_keys=True))
    return '\n'.join(lines)


def cmd_replay(args):
    if getattr(args, 'mode', 'simulated') == 'real':
        return _refuse_real(args)
    rep = {'ident': {'run_id': getattr(args, 'run_id', None),
                     'trial': getattr(args, 'trial', None),
                     'clock_id': getattr(args, 'clock_id', None),
                     'boot_alias': getattr(args, 'boot_alias', None)},
           'alias': {'op_alias': ('alias',)},
           'lines': []}
    try:
        lines, tag = _replay_load(args.input)
    except (ValueError, OSError) as exc:
        sys.stderr.write('replay input refused: %s\n' % _replay_redact(exc, 200))
        return 1
    rep['lines'] = lines
    records, bad = _replay_parse(rep)
    if len(records) > _REPLAY_MAX_RECORDS:
        sys.stderr.write('replay input refused: too many records\n')
        return 1
    flattened, bad = _replay_expand(records, bad, rep)
    valid = []
    for ev in flattened:
        problems = _replay_validate(ev)
        if problems:
            bad.append({'line': ev.get('line', 0), 'error': 'invalid:' + ','.join(problems),
                        'code': 'schema',
                        'preview': _replay_redact(json.dumps(
                            {k: ev.get(k) for k in ('event', 'result', 'reason', 'op_alias')}),
                            120)})
            continue
        valid.append(ev)
    groups_keys = _replay_groups(valid)
    # records that carry no run_id/trial: all of them form one synthetic
    # per-file/stream identity (trial 0) flagged unidentified; they are judged
    # (a single export must still replay) but can never satisfy merge
    # correlation and the overall verdict stays NOT_VERIFIED
    syn = [ev for ev in valid if ev.get('unidentified')]
    if syn:
        syn_keys = []
        for ev in syn:
            ev['run_id'] = 'unattributed-boot'
            ev['trial'] = 0
            k = (ev['run_id'], ev['trial'], ev['clock_id'], ev['boot_alias'])
            if k not in syn_keys:
                syn_keys.append(k)
        groups_keys = [k for k in groups_keys if not str(k[0]).startswith('unattributed-line-')]
        conflict_keys = [k for k in groups_keys if k in syn_keys]
        groups_keys = [k for k in groups_keys if k not in conflict_keys] + syn_keys
    if len(groups_keys) > _REPLAY_MAX_GROUPS:
        sys.stderr.write('replay input refused: too many groups\n')
        return 1
    groups = []
    for gkey in groups_keys:
        evs = [e for e in valid
               if (e['run_id'], e['trial'], e['clock_id'], e['boot_alias']) == gkey]
        groups.append(_replay_one_group(evs, gkey, []))
    trial_keys = []
    for g in groups:
        k = (g['run_id'], g['trial'])
        if k not in trial_keys:
            trial_keys.append(k)
    trials = []
    for k in trial_keys:
        gs = [g for g in groups if (g['run_id'], g['trial']) == k]
        merged = _replay_merge(gs)
        cls = _replay_triage(merged, None, None)
        views = [v for m in merged for v in m['views']]
        merged_sources = sorted(set(s for v in views for s in v['sources']))
        all_ops = [op for g in gs for op in g['operations']]
        stop_ops = sorted([op for op in all_ops if op['classification'] not in
                           ('SUPPRESSED_MERGED', 'NOT_A_STOP_ATTEMPT')],
                          key=lambda o: (REPLAY_VERDICTS.index(o['classification'])
                                         if o['classification'] in REPLAY_VERDICTS else 99,
                                         o['op_alias'], o['op_generation']))
        if not stop_ops:
            stop_ops = sorted(all_ops, key=lambda o: (o['op_alias'],
                                                      o['op_generation'] or 0))
        loss = {'explained_ring_overwrite': 0, 'gap_markers': 0, 'lost_events': 0,
                'truncated': 0, 'duplicates': 0, 'out_of_order': 0, 'invalid_lines': 0,
                'counter_gaps': 0, 'counter_notes': 0, 'unexplained_gaps': 0,
                'unexplained_missing_events': 0, 'unproven_lost': 0, 'boots_seen': len(gs),
                'order_conflict_groups': 0}
        anomalies = []
        for g in gs:
            loss['gap_markers'] += g['markers_seen']
            loss['duplicates'] += g.get('dup_count', 0)
            loss['out_of_order'] += sum(1 for a in g['anomalies']
                                        if a['kind'] == 'out_of_order')
            loss['counter_gaps'] += len([a for a in g['anomalies']
                                         if a['kind'] == 'unexplained_head_gap'])
            loss['counter_notes'] += len(g['counters_notes'])
            loss['unexplained_gaps'] += len(g['unexplained_gaps'])
            loss['unexplained_missing_events'] += sum(x['missing'] for x in g['unexplained_gaps'])
            loss['lost_events'] += g['declared_lost']
            loss['truncated'] += g['truncated_total']
            loss['unproven_lost'] += g['unproven_events']
            if g.get('order_conflict'):
                loss['order_conflict_groups'] += 1
            for a in g['anomalies']:
                anomalies.append(dict(a, boot_alias=g['boot_alias'], clock_id=g['clock_id']))
        scope_bad = bad
        if args.trial is not None and args.run_id is None and any(
                r.get('trial') is not None for r in records):
            scope_bad = []
        loss['invalid_lines'] = len(scope_bad)
        all_unattributed = all(e.get('unidentified') for g in gs for e in g['_events'])
        trials.append({
            'run_id': k[0], 'trial': k[1], 'sources': merged_sources,
            'unattributed': all_unattributed,
            'classification': cls,
            'last_checkpoint': (merged[0]['last_checkpoint'] if merged else None),
            'merged_verdicts': merged,
            'operations': all_ops,
            'verdict_operations': stop_ops,
            # explicit per-operation checkpoint evidence: reached / missing
            # stages, the record that decided the last safe stage, and the
            # derived answer "where this STOP stopped progressing"
            'checkpoint_evidence': [{
                'op_alias': o['op_alias'], 'op_generation': o['op_generation'],
                'origin': o.get('origin'),
                'classification': o['classification'],
                'last_trustworthy_checkpoint': o['last_checkpoint'],
                'stopped_advancing_at': o.get('unreached_stage'),
                'checkpoint_event': {k: o['checkpoint'].get(k) for k in (
                    'event', 'event_index', 'source', 'result', 'reason', 'clock_id',
                    'monotonic_ms')},
                'clock_id': o['checkpoint'].get('clock_id'),
                'reached_stages': o.get('reached_stages', []),
                'missing_stages': o.get('missing_stages', []),
                'detail': o['checkpoint'].get('detail', ''),
                'facts': o.get('facts', {}),
                'verdict_event': o.get('verdict_event'),
            } for o in stop_ops],
            'loss': loss,
            'anomalies': anomalies,
            'gaps': [{'boot_alias': g['boot_alias'], 'clock_id': g['clock_id'],
                      'gaps': g['gaps']} for g in gs if g['gaps']],
            'counter_notes': [{'boot_alias': g['boot_alias'], 'note': n}
                              for g in gs for n in g['counters_notes']],
            'invalid_lines': scope_bad[:20],
        })
    if not trials:
        trials.append({'run_id': rep['ident'].get('run_id'), 'trial': args.trial,
                       'sources': [], 'classification': 'NOT_VERIFIED',
                       'last_checkpoint': None, 'merged_verdicts': [], 'operations': [],
                       'loss': {'explained_ring_overwrite': 0, 'gap_markers': 0,
                                'lost_events': 0, 'truncated': 0, 'duplicates': 0,
                                'out_of_order': 0, 'invalid_lines': len(bad),
                                'counter_gaps': 0, 'counter_notes': 0, 'unexplained_gaps': 0,
                                'unexplained_missing_events': 0, 'unproven_lost': 0,
                                'boots_seen': 0},
                       'anomalies': [], 'gaps': [], 'counter_notes': [],
                       'invalid_lines': bad[:20]})
    unattributed = sum(1 for e in valid if e.get('unidentified'))
    # unidentified buckets stay listed (with unattributed=true) so the
    # per-operation verdicts are visible; the overall verdict is NOT_VERIFIED
    classes = set(t['classification'] for t in trials if not t.get('unattributed'))
    if not classes:
        overall = 'NOT_VERIFIED'
    elif len(classes) == 1 and not unattributed:
        overall = classes.pop()
    elif len(classes) == 1:
        # identified trials agree but unattributed records also exist: the
        # input as a whole is NOT_VERIFIED
        overall = 'NOT_VERIFIED'
    else:
        overall = 'CONFLICTING'
    verdict = {
        'tool': REPLAY_TOOL,
        'schema_version': REPLAY_SCHEMA,
        'classification': overall,
        'trials': trials,
        'trials_total': len(trials),
        'merged_verdicts': [m for t in trials for m in t.get('merged_verdicts', [])],
        'counts': {c: sum(1 for t in trials if t['classification'] == c)
                   for c in sorted(set(t['classification'] for t in trials))},
        # every STOP operation round (op alias/generation) with its verdict,
        # in trial order, independent of the per-trial rollup
        'operation_verdicts': [{'run_id': t['run_id'], 'trial': t['trial'],
                                'unattributed': bool(t.get('unattributed')),
                                'op_alias': o['op_alias'], 'op_generation': o['op_generation'],
                                'origin': o.get('origin'), 'sources': o['sources'],
                                'classification': o['classification'],
                                'last_checkpoint': o['last_checkpoint'],
                                'unreached_stage': o.get('unreached_stage'),
                                'event': o['checkpoint'].get('event'),
                                'event_index': o['checkpoint'].get('event_index'),
                                'detail': o['checkpoint'].get('detail', '')}
                               for t in trials for o in t.get('verdict_operations', [])],
        'records_read': len(records),
        'invalid_line_count': len(bad),
        'notes_invalid': [{'line': b.get('line'), 'error': b.get('error'),
                           'preview': _replay_redact(b.get('preview', ''), 60)}
                          for b in bad[:10]],
        'input_name': Path(tag).name if tag != 'stdin' else 'stdin',
        'unidentified_records': sum(1 for e in valid if e.get('unidentified')),
        'notes': ['replay is offline: it never opens a device or serial port, '
                  'never sends STOP or Sync and never produces PHYSICAL_VERIFIED',
                  'sources are marked HOST_C (C export), L1_SIM (synthesized) or REPLAY; '
                  'virtual time advances only by the recorded monotonic_ms values'],
    }
    verdict = _replay_scrub(verdict, loose=True)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(verdict, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    if args.json:
        print(json.dumps(verdict, sort_keys=True))
    else:
        print(_replay_text(verdict))
    return 0 if overall in ('CONFIRMED_STOPPED', 'UNCONFIRMED', 'NORMAL_REJECTION',
                            'SUPPRESSED_MERGED', 'NOT_A_STOP_ATTEMPT') else 3


def cmd_cleanup(args):
    session = Session(args.session_dir, 'simulated')
    if session.meta.get('running'):
        session.meta['running'] = False
        session.save()
    # Cleanup only removes this session's own temporary runtime files; the
    # exported redacted evidence (events.jsonl / trial_*.json) is preserved.
    removed = []
    for pattern in ('*.tmp', '*.part'):
        for path in session.dir.glob(pattern):
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    print(json.dumps({'cleaned': removed, 'evidence_preserved': True}))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # real mode is refused before argument parsing and before any input
    # access: exit code 2, even when required arguments are missing
    for idx, arg in enumerate(argv):
        if arg == '--mode' and idx + 1 < len(argv) and argv[idx + 1] == 'real':
            return _refuse_real(None)
        if arg == '--mode=real':
            return _refuse_real(None)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('preflight', 'start', 'stop', 'cleanup', 'counts'):
        p = sub.add_parser(name)
        p.add_argument('--session-dir', required=True)
        p.add_argument('--mode', choices=('simulated', 'real'), default='simulated')
        if name == 'preflight':
            p.add_argument('--board', default=None)
            p.add_argument('--port', default=None)
            p.add_argument('--host', dest='host_arg', default=None)
            p.add_argument('--authorize-stage', default=None)
    p = sub.add_parser('ready')
    p.add_argument('--session-dir', required=True)
    p.add_argument('--trial', type=int, required=True)
    p.add_argument('--kind', default=None)
    p.add_argument('--mode', choices=('simulated', 'real'), default='simulated')
    p = sub.add_parser('export')
    p.add_argument('--session-dir', required=True)
    p.add_argument('--trial', type=int, default=None)
    p.add_argument('--out', required=True)
    p.add_argument('--mode', choices=('simulated', 'real'), default='simulated')
    p = sub.add_parser('replay', help='offline replay of redacted observation records '
                                      '(local files or stdin only; never opens a device)')
    p.add_argument('--input', required=True,
                   help='local ordinary JSON/JSONL file, or - for stdin')
    p.add_argument('--run-id', default=None,
                   help='run identity for records without one (e.g. a C export)')
    p.add_argument('--trial', type=int, default=None,
                   help='trial identity for records without one')
    p.add_argument('--clock-id', default=None,
                   help='clock identity for records without one (default board_mono/host_mono)')
    p.add_argument('--boot-alias', type=int, default=None,
                   help='boot identity for records without one')
    p.add_argument('--json', action='store_true')
    p.add_argument('--out', default=None)
    p.add_argument('--mode', choices=('simulated', 'real'), default='simulated')
    args = parser.parse_args(argv)
    handlers = {'preflight': cmd_preflight, 'start': cmd_start, 'ready': cmd_ready,
                'counts': cmd_counts, 'export': cmd_export, 'stop': cmd_stop,
                'cleanup': cmd_cleanup, 'replay': cmd_replay}
    if getattr(args, 'mode', 'simulated') == 'real':
        return _refuse_real(args)
    return handlers[args.command](args)


# ---------------------------------------------------------------------------
# Real-board mode: NOT IMPLEMENTED / REFUSED without explicit 15R5
# authorization.  Planned interface for that stage (no code here opens a
# serial port):
#   preflight --mode real --board <esp32-p4-lcd-4b> --char-port <CH343 UART>
#             --cdc-port <native OTG CDC> --host <isolated-test-host>
#             --authorize-stage 15R5
#     - verify the named board/ports, the current running image hash, no
#       process owns the ports, isolated test host SharpCap profile and
#       simulation binding; refuse on any mismatch (read-only).
#   start --mode real ...          start UART diagnostic capture (CH343) +
#                                  one test relay holding the CDC port.
#   ready --trial N                prompt the operator for the single physical
#                                  touch (never synthesize); record the trial.
#   counts / export / stop / cleanup
#     - export redacted events per trial; stop and release own processes;
#       never kill unknown processes or touch the production environment.
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    raise SystemExit(main())
