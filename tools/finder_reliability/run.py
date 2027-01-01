#!/usr/bin/env python3
"""V0.4 Phase 13 reliability / soak test runner (development-only).

Default mode is ``simulated``: everything runs in-process against synthetic
USB/Gateway/SharpCap/camera fakes.  No real token, serial port, TCP port,
SharpCap process or system credential file is touched.  Outputs are written
under ``artifacts/finder-reliability/<run-id>/`` by default.

Exit codes:
  0   PASS / WARNING / SKIPPED / NOT_TESTED (no FAIL, not interrupted)
  1   at least one scenario FAIL (or critical failure)
  2   CLI/usage/mode/configuration error
  130 interrupted (outputs written and marked INCOMPLETE)
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import platform
import signal
import sys
import time

# Allow direct execution: python tools/finder_reliability/run.py
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.finder_reliability import assertions as assertions_module
from tools.finder_reliability import report as report_module
from tools.finder_reliability import scenarios as scenarios_module
from tools.finder_reliability.assertions import (FAIL, INCOMPLETE, PASS,
                                                 WARNING, ScenarioContext,
                                                 ScenarioResult, ScenarioTimeout)
from tools.finder_reliability.metrics import MetricStore
from tools.finder_reliability.report import EventLog, build_summary, write_outputs

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130
DEFAULT_SEED = 1337
BENCH_ENV = 'FINDER_RELIABILITY_ALLOW_BENCH'


class UsageError(Exception):
    pass


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def default_run_id(profile, seed):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y%m%dT%H%M%SZ')
    return '%s-%s-s%d' % (stamp, profile, seed)


def unique_output_dir(path):
    if not os.path.exists(path):
        return path
    counter = 2
    while True:
        candidate = '%s-%d' % (path, counter)
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog='python tools/finder_reliability/run.py',
        description=('TouchUI Finder reliability / soak test harness '
                     '(development-only; default Level 1 simulated).'))
    parser.add_argument('--profile', default='smoke',
                        choices=['smoke', 'standard', 'overnight',
                                 'fault_injection', 'performance'],
                        help='test profile (default: smoke)')
    parser.add_argument('--duration', type=float, default=None,
                        help='override wall-clock soak duration in seconds')
    parser.add_argument('--scenario', action='append', default=None,
                        help='run only this scenario id (repeatable)')
    parser.add_argument('--seed', type=int, default=DEFAULT_SEED,
                        help='deterministic seed (default: %d)' % DEFAULT_SEED)
    parser.add_argument('--output', default=None,
                        help='output directory (default: '
                             'artifacts/finder-reliability/<run-id>)')
    parser.add_argument('--mode', default='simulated',
                        choices=['simulated', 'bench', 'real'],
                        help='execution mode; default simulated')
    parser.add_argument('--device-id', default=None,
                        help=('explicit device identity required for bench '
                              'mode; never used in simulated mode'))
    parser.add_argument('--scenario-timeout', type=float, default=None,
                        help='per-scenario wall-clock timeout in seconds')
    parser.add_argument('--list-profiles', action='store_true',
                        help='list profiles and exit')
    parser.add_argument('--list-scenarios', action='store_true',
                        help='list scenario ids and exit')
    return parser


def validate_args(parser, args):
    if args.list_profiles or args.list_scenarios:
        return
    if args.duration is not None:
        if args.duration <= 0:
            raise UsageError('--duration must be > 0')
    if args.seed < 0:
        raise UsageError('--seed must be >= 0')
    if args.scenario_timeout is not None and args.scenario_timeout <= 0:
        raise UsageError('--scenario-timeout must be > 0')
    if args.scenario:
        for scenario_id in args.scenario:
            if scenario_id not in scenarios_module.SCENARIOS:
                raise UsageError('unknown scenario: %s (available: %s)' %
                                 (scenario_id, ', '.join(
                                     scenarios_module.SCENARIO_ORDER)))
    if args.mode == 'simulated':
        if args.device_id:
            raise UsageError('--device-id is only valid with --mode bench')
        # Never read real token or system paths for simulated tests.
        return
    if args.mode == 'real':
        raise UsageError(
            '--mode real (Level 3 REAL HARDWARE) is forbidden by default and '
            'is not enabled by this harness; real telescope motion tests are '
            'never run automatically. Use explicit supervised procedures with '
            'separate authorization.')
    if args.mode == 'bench':
        if not args.device_id or not str(args.device_id).strip():
            raise UsageError('--mode bench requires explicit --device-id '
                             'identity check')
        if os.environ.get(BENCH_ENV) != '1':
            raise UsageError(
                '--mode bench requires explicit environment gate %s=1' %
                BENCH_ENV)
        if platform.system() != 'Windows':
            raise UsageError('--mode bench requires Windows with SharpCap '
                             'Test Camera and a real paired ESP32')
        _bench_identity_check(args.device_id)


def _bench_identity_check(device_id):
    """Check the explicit bench device id against the paired device store.

    Only device IDs/labels are read; secret bytes are never displayed or
    written into reports.  This runs only after explicit --mode bench, the
    environment gate and a Windows host check.
    """
    try:
        from bridge.usb_session import default_store_path
        from bridge.usb_link import DeviceStore
    except Exception as error:
        raise UsageError('bench dependencies unavailable: %s' % error)
    store_path = default_store_path()
    try:
        devices = DeviceStore(store_path).list()
    except Exception as error:
        raise UsageError('bench device store unreadable: %s' %
                         type(error).__name__)
    if device_id not in devices:
        raise UsageError('bench device identity not paired/known: %s' %
                         device_id)
    return True


def list_profiles_text():
    lines = []
    for name in ('smoke', 'standard', 'overnight', 'fault_injection',
                 'performance'):
        profile = scenarios_module.PROFILES[name]
        lines.append('%s: duration=%ss scenarios=%s' % (
            name, profile.get('duration_s'),
            ','.join(profile.get('scenarios', []))))
    return '\n'.join(lines)


def list_scenarios_text():
    lines = []
    for scenario_id in scenarios_module.SCENARIO_ORDER:
        title, _, simulated = scenarios_module.SCENARIOS[scenario_id]
        lines.append('%s [%s]: %s' % (
            scenario_id, 'simulated_clock' if simulated else 'wall_clock',
            title))
    return '\n'.join(lines)


def _install_signal_handlers():
    def handler(signum, frame):
        raise KeyboardInterrupt('signal %s' % signum)
    previous = {}
    for name in ('SIGINT', 'SIGTERM'):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass
    return previous


def _restore_signal_handlers(previous):
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass


def run_scenario(scenario_id, config, seed, event_log):
    title, func, simulated_clock = scenarios_module.SCENARIOS[scenario_id]
    world, time_basis = scenarios_module.make_world_for_scenario(
        scenario_id, seed)
    store = MetricStore()
    world.attach_store(store)
    result = ScenarioResult(scenario_id, title)
    result.level = scenarios_module.LEVEL_SIMULATED
    result.time_basis = time_basis
    scenario_cfg = copy.deepcopy(config.get('loop', {})
                                 if scenario_id == 'resilience_loop'
                                 else {})
    if scenario_id == 'resilience_loop':
        scenario_cfg['duration_s'] = float(config.get('duration_s', 0.0))
    if config.get('scenario_timeout_s') is not None and not simulated_clock:
        scenario_cfg['scenario_timeout_s'] = float(
            config['scenario_timeout_s'])
    elif not simulated_clock and scenario_cfg.get('duration_s'):
        scenario_cfg.setdefault(
            'scenario_timeout_s',
            max(30.0, float(scenario_cfg['duration_s']) + 30.0))
    ctx = ScenarioContext(world, store, world.clock, result, scenario_cfg)
    event_log.emit('scenario_started', scenario_id=scenario_id, title=title,
                   level=result.level, time_basis=time_basis,
                   simulated_clock=bool(simulated_clock))
    started_perf = time.perf_counter()
    interrupted = False
    try:
        func(ctx, scenario_cfg)
    except ScenarioTimeout as error:
        result.fail('scenario_timeout', str(error))
        event_log.emit('scenario_timeout', scenario_id=scenario_id,
                       detail=str(error))
    except KeyboardInterrupt as error:
        interrupted = True
        result.fail('interrupted', str(error) or 'interrupted')
        result.status = INCOMPLETE
        result.notes.append('运行被中断；本场景未完成，不得视为通过。')
    except Exception as error:  # noqa: BLE001 - report any scenario crash
        result.unexpected_error('scenario_exception',
                                '%s: %s' % (type(error).__name__, error))
        event_log.emit('scenario_exception', scenario_id=scenario_id,
                       error='%s: %s' % (type(error).__name__, error))
    finally:
        result.duration_s = time.perf_counter() - started_perf
        if hasattr(world.clock, 'value'):
            result.simulated_duration_s = round(
                world.clock.value - 100.0, 4)
        try:
            from tools.finder_reliability.metrics import analyze_memory_trend
            trend = analyze_memory_trend(store.resources, value_key='rss_bytes')
            result.metrics['memory_trend'] = trend.get('classification')
            result.metrics['memory_trend_confirmed_leak'] = False
        except Exception:
            pass
        try:
            world.shutdown()
        except Exception as error:
            result.unexpected_error('cleanup_exception',
                                    '%s: %s' % (type(error).__name__, error))
        event_log.emit('scenario_finished', scenario_id=scenario_id,
                       status=result.status,
                       duration_s=round(result.duration_s, 4),
                       simulated_duration_s=result.simulated_duration_s,
                       checks=len(result.checks),
                       failures=len(result.failures),
                       expected_faults=dict(result.expected_faults))
        for failure in result.failures:
            event_log.emit('scenario_failure', scenario_id=scenario_id,
                           name=failure.get('name'),
                           detail=failure.get('detail'),
                           critical=failure.get('critical'))
        for warning in result.warnings:
            event_log.emit('scenario_warning', scenario_id=scenario_id,
                           name=warning.get('name'),
                           detail=warning.get('detail'))
    return result, store, world, interrupted


def run_bench_preflight(args):
    """Explicit Windows bench gate + identity preflight (no simulated pass).

    This harness does not claim automated hardware validation.  After the
    explicit gate, environment variable and paired-device identity check it
    records a Level 2 BENCH preflight result as NOT_TESTED and lists the
    controlled manual bench steps; it never auto-switches from simulated.
    """
    started_utc = utc_now()
    started = time.monotonic()
    run_id = default_run_id('bench', args.seed)
    output_dir = args.output or unique_output_dir(os.path.join(
        _REPO_ROOT, 'artifacts', 'finder-reliability', run_id))
    os.makedirs(output_dir, exist_ok=True)
    event_log = EventLog(os.path.join(output_dir, 'events.jsonl'))
    ports = []
    try:
        from bridge.usb_session import discover_ports
        ports = discover_ports()
    except Exception:
        ports = []
    result = ScenarioResult(
        'bench_preflight',
        'Level 2 BENCH 显式模式、设备身份与安全前置检查')
    result.level = 'Level 2 — BENCH (preflight only; manual hardware steps)'
    result.time_basis = 'wall_clock'
    result.check(os.environ.get(BENCH_ENV) == '1',
                 'explicit bench environment gate set')
    result.check(platform.system() == 'Windows', 'Windows host')
    result.check(bool(args.device_id), 'explicit bench device identity provided')
    result.check(isinstance(ports, list),
                 'serial port discovery callable',
                 'ports_detected=%d' % len(ports))
    result.status = assertions_module.NOT_TESTED
    result.note('受控 BENCH 预检通过；自动化 Level 2 硬件场景未在本工具中执行，'
                '请在 Windows 上按 README 的人工步骤核对 SharpCap Test Camera '
                '与真实 ESP32 后再记录真实结果。')
    result.duration_s = time.perf_counter() - started
    config = {'profile': args.profile, 'mode': 'bench', 'seed': args.seed,
              'duration_s': 0.0, 'scenarios': ['bench_preflight'],
              'device_id_present': True, 'loop': {}}
    event_log.emit('run_started', profile=args.profile, mode='bench',
                   seed=args.seed, config=config)
    event_log.emit('scenario_started', scenario_id='bench_preflight',
                   level=result.level)
    event_log.emit('scenario_finished', scenario_id='bench_preflight',
                   status=result.status)
    run_meta = build_run_meta(args, config, output_dir, started_utc,
                              time.perf_counter() - started, [result],
                              False, None)
    run_meta['test_level'] = 'Level 2 — BENCH (preflight only; hardware steps manual)'
    store = MetricStore()
    summary = build_summary(run_meta, [result], store)
    write_outputs(output_dir, summary, store, events=event_log.events)
    event_log.emit('run_finished', status=summary.get('status'),
                   interrupted=False)
    with open(os.path.join(output_dir, 'events.jsonl'), 'w',
              encoding='utf-8') as stream:
        for event in report_module.sanitize(event_log.events):
            stream.write(json.dumps(event, ensure_ascii=False,
                                    sort_keys=True) + '\n')
    print('profile=%s mode=bench status=%s output=%s' %
          (args.profile, summary['status'], output_dir))
    return EXIT_OK


def build_run_meta(args, config, output_dir, started_utc, duration_s,
                   results, interrupted, interrupt_reason):
    simulated = [r.simulated_duration_s for r in results
                 if r.simulated_duration_s is not None]
    time_bases = sorted(set(getattr(r, 'time_basis', 'wall_clock')
                            for r in results))
    if time_bases == ['simulated']:
        time_basis = 'simulated'
    elif time_bases == ['wall_clock']:
        time_basis = 'wall_clock'
    else:
        time_basis = 'mixed (wall_clock + simulated separately reported)'
    clean_config = copy.deepcopy(config)
    clean_config['output_dir'] = os.path.basename(os.path.normpath(output_dir))
    return {
        'run_id': os.path.basename(os.path.normpath(output_dir)),
        'profile': args.profile,
        'seed': args.seed,
        'mode': args.mode,
        'started_utc': started_utc,
        'finished_utc': utc_now(),
        'duration_s': duration_s,
        'simulated_duration_s': (round(sum(simulated), 4)
                                 if simulated else None),
        'time_basis': time_basis,
        'config': clean_config,
        'repo_root': _REPO_ROOT,
        'interrupted': interrupted,
        'interruption_reason': interrupt_reason,
    }


def run_cli(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_profiles:
        print(list_profiles_text())
        return EXIT_OK
    if args.list_scenarios:
        print(list_scenarios_text())
        return EXIT_OK
    try:
        validate_args(parser, args)
    except UsageError as error:
        print('error: %s' % error, file=sys.stderr)
        return EXIT_USAGE

    if args.mode == 'bench':
        return run_bench_preflight(args)
    profile_cfg = scenarios_module.profile_config(args.profile, args.duration)
    if args.scenario:
        selected = list(args.scenario)
    else:
        selected = list(profile_cfg['scenarios'])
    loop_cfg = copy.deepcopy(profile_cfg['loop'])
    if args.profile != 'fault_injection':
        loop_cfg['duration_s'] = float(profile_cfg['duration_s'])
    config = {
        'profile': args.profile,
        'mode': args.mode,
        'seed': args.seed,
        'duration_s': profile_cfg['duration_s'],
        'scenarios': selected,
        'loop': loop_cfg,
        'scenario_timeout_s': args.scenario_timeout,
    }
    if args.duration is not None:
        config['duration_s'] = float(args.duration)
        if args.profile != 'fault_injection':
            config['loop']['duration_s'] = float(args.duration)
    run_id = default_run_id(args.profile, args.seed)
    if args.output:
        output_dir = args.output
    else:
        output_dir = unique_output_dir(os.path.join(
            _REPO_ROOT, 'artifacts', 'finder-reliability', run_id))
    if args.output:
        os.makedirs(output_dir, exist_ok=True)
    else:
        os.makedirs(output_dir, exist_ok=True)
    event_log = EventLog(os.path.join(output_dir, 'events.jsonl'))
    started_utc = utc_now()
    started_monotonic = time.monotonic()
    event_log.emit('run_started', profile=args.profile, mode=args.mode,
                   seed=args.seed, duration_s=config['duration_s'],
                   scenarios=selected, config=config)
    results = []
    combined_store = MetricStore()
    world_counters = {}
    interrupted = False
    interrupt_reason = None
    previous_handlers = _install_signal_handlers()
    try:
        for scenario_id in selected:
            result, store, world, was_interrupted = run_scenario(
                scenario_id, config, args.seed, event_log)
            results.append(result)
            for name, samples in store.latencies.items():
                for sample in samples:
                    combined_store.record_latency(name, sample)
            for sample in store.resources:
                combined_store.record_resources(sample)
            for key, value in store.counters.items():
                combined_store.increment(key, value)
            # preserve per-scenario world counters with scenario prefix
            for key, value in world.counters_snapshot().items():
                world_counters['%s.%s' % (scenario_id, key)] = value
            if was_interrupted:
                interrupted = True
                interrupt_reason = 'KeyboardInterrupt / signal'
                event_log.emit('run_interrupted', scenario_id=scenario_id,
                               reason=interrupt_reason)
                break
    except KeyboardInterrupt as error:
        interrupted = True
        interrupt_reason = str(error) or 'KeyboardInterrupt'
        event_log.emit('run_interrupted', reason=interrupt_reason)
    finally:
        _restore_signal_handlers(previous_handlers)
    duration_s = time.monotonic() - started_monotonic
    clean_config = copy.deepcopy(config)
    clean_config['output_dir'] = os.path.basename(
        os.path.normpath(output_dir))
    run_meta = build_run_meta(args, clean_config, output_dir, started_utc,
                              duration_s, results, interrupted,
                              interrupt_reason)
    summary = build_summary(run_meta, results, combined_store,
                            world_counters=world_counters)
    paths = write_outputs(output_dir, summary, combined_store,
                          events=event_log.events)
    event_log.emit('run_finished', status=summary.get('status'),
                   interrupted=interrupted,
                   duration_s=round(duration_s, 4))
    # Rewrite events with the final run_finished event included.
    with open(paths['events'], 'w', encoding='utf-8') as stream:
        for event in report_module.sanitize(event_log.events):
            stream.write(json.dumps(event, ensure_ascii=False,
                                    sort_keys=True) + '\n')
    print('profile=%s mode=%s seed=%s status=%s complete=%s duration=%.3fs' %
          (args.profile, args.mode, args.seed, summary['status'],
           summary['complete'], duration_s))
    for result in results:
        print('  %-36s %-10s %.3fs' % (
            result.scenario_id, result.status, result.duration_s))
    print('output=%s' % output_dir)
    print('report=%s' % paths['report'])
    if interrupted:
        return EXIT_INTERRUPTED
    if summary['status'] == FAIL:
        return EXIT_FAIL
    return EXIT_OK


def main(argv=None):
    return run_cli(argv)


if __name__ == '__main__':
    sys.exit(main())
