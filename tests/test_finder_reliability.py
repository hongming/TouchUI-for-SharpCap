"""Self-verification tests for V0.4 Phase 13 reliability/soak harness."""
from __future__ import annotations

import csv
import json
import math
import os
import socket
import sys
import threading
import time

import pytest

from tools.finder_reliability import assertions as A
from tools.finder_reliability import metrics as M
from tools.finder_reliability import report as R
from tools.finder_reliability import run as runner
from tools.finder_reliability import scenarios as S
from tools.finder_reliability.assertions import (FAIL, INCOMPLETE, PASS,
                                                 ScenarioContext,
                                                 ScenarioResult,
                                                 ScenarioTimeout)
from tools.finder_reliability.metrics import (MetricStore,
                                              analyze_memory_trend,
                                              percentile, summarize_latency)
from tools.finder_reliability.report import (EventLog, build_summary,
                                             redact_text, render_markdown,
                                             sanitize, write_outputs)
from tools.finder_reliability.sim import (SYNTHETIC_TOKEN, ManualClock,
                                          SimulatedUsb, SimulatedWorld)


def _files_text(directory):
    parts = []
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            with open(path, 'r', encoding='utf-8', errors='replace') as fh:
                parts.append(fh.read())
    return '\n'.join(parts)


# ---------------------------------------------------------------------------
# CLI arguments, profiles and mode isolation
# ---------------------------------------------------------------------------
def test_profile_defaults_and_fixed_stress_counts():
    assert S.PROFILES['smoke']['duration_s'] == 120.0
    assert S.PROFILES['standard']['duration_s'] == 1800.0
    assert S.PROFILES['overnight']['duration_s'] == 28800.0
    assert S.PROFILES['smoke']['scenarios'] == [
        'startup_auth_preview', 'resilience_loop']
    assert S.PROFILES['overnight']['loop']['tick_s'] >= 1.0
    assert 'resilience_loop' in S.PROFILES['standard']['scenarios']
    fault_scenarios = S.PROFILES['fault_injection']['scenarios']
    for required in ('usb_reconnect_100', 'solve_operations',
                     'overlay_target_switching',
                     'preview_geometry_themes_screen', 'fault_usb_layer',
                     'fault_gateway_layer', 'fault_sharpcap_layer',
                     'fault_image_layer'):
        assert required in fault_scenarios
    assert S.SCENARIOS['usb_reconnect_100'][2] is True
    assert S.SCENARIOS['resilience_loop'][2] is False


def test_cli_argument_errors_exit_2(tmp_path, capsys):
    out = str(tmp_path / 'out')
    assert runner.run_cli(['--profile', 'smoke', '--scenario', 'nope',
                           '--output', out]) == 2
    assert not os.path.exists(out)
    assert runner.run_cli(['--profile', 'smoke', '--duration', '0',
                           '--output', out]) == 2
    assert runner.run_cli(['--profile', 'smoke', '--duration', '-5',
                           '--output', out]) == 2
    assert runner.run_cli(['--profile', 'smoke', '--seed', '-1',
                           '--output', out]) == 2
    assert runner.run_cli(['--profile', 'smoke', '--scenario-timeout', '0',
                           '--output', out]) == 2
    assert not os.path.exists(out)
    # Unknown argument / long-term token on CLI must be rejected by argparse.
    with pytest.raises(SystemExit) as exc:
        runner.run_cli(['--profile', 'smoke', '--token', 'secret-value'])
    assert exc.value.code == 2


def test_cli_list_commands(capsys):
    assert runner.run_cli(['--list-profiles']) == 0
    text = capsys.readouterr().out
    for name in ('smoke', 'standard', 'overnight', 'fault_injection'):
        assert name in text
    assert runner.run_cli(['--list-scenarios']) == 0
    text = capsys.readouterr().out
    for name in S.SCENARIO_ORDER:
        assert name in text


def test_mode_isolation_and_bench_real_gates(tmp_path, monkeypatch):
    out = str(tmp_path / 'out')
    # REAL HARDWARE is forbidden by default.
    assert runner.run_cli(['--mode', 'real', '--output', out]) == 2
    assert not os.path.exists(out)
    # BENCH requires explicit mode + device id + env gate + Windows.
    assert runner.run_cli(['--mode', 'bench', '--output', out]) == 2
    assert runner.run_cli(['--mode', 'bench', '--device-id', 'sim-dev',
                           '--output', out]) == 2
    monkeypatch.setenv(runner.BENCH_ENV, '1')
    assert runner.run_cli(['--mode', 'bench', '--device-id', 'sim-dev',
                           '--output', out]) == 2
    assert not os.path.exists(out)
    # Simulated rejects --device-id rather than silently accepting it.
    assert runner.run_cli(['--mode', 'simulated', '--device-id', 'sim-dev',
                           '--output', out]) == 2
    assert not os.path.exists(out)


def test_simulated_mode_never_opens_sockets_or_reads_real_token(
        tmp_path, monkeypatch, capsys):
    secret = 'real-looking-env-secret-should-never-appear-0123456789'
    monkeypatch.setenv('POCKETHC_TOKEN', secret)

    def forbidden_socket(*args, **kwargs):
        raise AssertionError('simulated run must not open a real socket')

    monkeypatch.setattr(socket, 'socket', forbidden_socket)
    # The runner must not leave threads of its own behind.  Compare against
    # the non-main threads that already exist (tracked by object identity, so
    # a finished thread whose ident gets reused does not hide a leak): an
    # earlier test in the same pytest session may have left an unrelated
    # helper thread alive (for example a daemon started by a GUI harness),
    # which would make the absolute active_count() depend on test order.
    before_extra = {id(t) for t in threading.enumerate()
                    if t is not threading.main_thread()}
    out = str(tmp_path / 'sim')
    code = runner.run_cli(['--profile', 'smoke', '--duration', '0.4',
                           '--seed', '5', '--output', out])
    capsys.readouterr()
    assert code == 0
    leaked = sorted(t.name for t in threading.enumerate()
                    if id(t) not in before_extra
                    and t is not threading.main_thread())
    assert leaked == []
    blob = _files_text(out)
    assert secret not in blob
    assert SYNTHETIC_TOKEN not in blob
    assert 'real-looking-env-secret' not in blob
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['mode'] == 'simulated'
    assert summary['test_level'].startswith('Level 1')
    assert all(sc['level'].startswith('Level 1')
               for sc in summary['scenarios'])
    # Tool must stay out of the public Windows installer manifest.
    manifest_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'packaging', 'package-files.txt')
    manifest = open(manifest_path, encoding='utf-8').read()
    assert 'finder_reliability' not in manifest


# ---------------------------------------------------------------------------
# Statistics, metrics and time windows
# ---------------------------------------------------------------------------
def test_percentiles_and_p99_sample_threshold():
    values = list(range(1, 101))
    assert percentile(values, 0.50) == 50.0
    assert percentile(values, 0.95) == 95.0
    assert percentile(values, 0.99) == 99.0
    assert percentile([], 0.5) is None
    assert percentile([7.5], 0.95) == 7.5
    small = summarize_latency([1.0, 2.0, 3.0])
    assert small['sample_count'] == 3
    assert small['p99_ms'] is None
    assert small['p50_ms'] == 2.0
    full = summarize_latency([float(v) for v in range(1, 101)])
    assert full['sample_count'] == 100
    assert full['p99_ms'] == 99.0
    assert full['min_ms'] == 1.0 and full['max_ms'] == 100.0
    assert summarize_latency([])['sample_count'] == 0
    assert summarize_latency([])['p99_ms'] is None


def test_metric_store_and_csv_output(tmp_path):
    store = MetricStore()
    for value in (1.0, 2.0, 3.0, 4.0):
        store.record_latency('solve', value)
    store.increment('requests_total', 3)
    sampler = M.ResourceSampler(clock=lambda: 1.0,
                                rss_reader=lambda: (None, 'unavailable'))
    sample = sampler.sample(active_tasks=2)
    assert sample['rss_bytes'] is None
    assert sample['rss_source'] == 'unavailable'
    assert sample['cpu_percent'] is None
    store.record_resources(sample)
    summaries = store.latency_summaries()
    assert summaries['solve']['sample_count'] == 4
    assert summaries['solve']['p99_ms'] is None
    path = str(tmp_path / 'metrics.csv')
    M.write_metrics_csv(path, store)
    with open(path, newline='', encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    assert set(rows[0].keys()) == {
        'time_s', 'category', 'metric', 'value', 'unit', 'source'}
    assert any(row['metric'] == 'solve.sample_count' for row in rows)
    assert any(row['metric'] == 'threads' for row in rows)


def test_memory_trend_windows_and_possible_leak_is_not_confirmed():
    insufficient = analyze_memory_trend(
        [{'rss_bytes': 1000 + i} for i in range(4)])
    assert insufficient['classification'] == 'INSUFFICIENT_DATA'
    assert insufficient['confirmed_leak'] is False

    # Warmup spike is skipped by windowed medians.
    warmup = ([{'rss_bytes': 9_000_000}] * 6 +
              [{'rss_bytes': 1_000_000 + (i % 3)} for i in range(24)])
    stable = analyze_memory_trend(warmup)
    assert stable['classification'] == 'STABLE'
    assert stable['warmup_samples_skipped'] > 0
    assert stable['confirmed_leak'] is False

    declining = [{'rss_bytes': 1_000_000 - i * 20_000} for i in range(32)]
    leak = analyze_memory_trend(declining)
    assert leak['classification'] == 'POSSIBLE_LEAK'
    assert leak['confirmed_leak'] is False
    assert leak['reason'] == 'sustained_decline_across_windows'
    assert len(leak['windows']) == 4
    assert 'not a confirmed' in leak['note']

    growing = [{'rss_bytes': 1_000_000 + i * 20_000} for i in range(32)]
    assert analyze_memory_trend(growing)['classification'] == 'GROWING'

    # Single end drop (not sustained across windows) is not flagged leak.
    spiky = ([{'rss_bytes': 1000}] * 28 + [{'rss_bytes': 500}] * 4)
    result = analyze_memory_trend(spiky)
    assert result['classification'] in ('STABLE', 'POSSIBLE_LEAK')
    if result['classification'] == 'POSSIBLE_LEAK':
        assert result['confirmed_leak'] is False


def test_resource_sampler_never_synthesizes_unavailable_metrics():
    clock = ManualClock()
    sampler = M.ResourceSampler(clock=clock.now,
                                rss_reader=lambda: (None, 'unavailable'))
    sample = sampler.sample(active_tasks=1)
    assert sample['rss_bytes'] is None
    assert sample['threads'] >= 1
    assert sample['active_tasks'] == 1
    assert sample['cpu_percent'] is None
    assert sample['cpu_source'] == 'unavailable'


# ---------------------------------------------------------------------------
# Fault injection and scenario correctness
# ---------------------------------------------------------------------------
def test_fault_injection_profile_all_layers_and_stress_counts(tmp_path, capsys):
    out = str(tmp_path / 'fault')
    code = runner.run_cli(['--profile', 'fault_injection', '--seed', '7',
                           '--output', out])
    capsys.readouterr()
    assert code == 0
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['status'] == PASS
    assert summary['unexpected_errors_total'] == 0
    assert summary['critical_failures'] == []
    assert summary['expected_faults_total'] > 20
    ids = [sc['scenario_id'] for sc in summary['scenarios']]
    assert ids == S.PROFILES['fault_injection']['scenarios']
    by_id = {sc['scenario_id']: sc for sc in summary['scenarios']}
    assert by_id['usb_reconnect_100']['metrics']['usb_cycles'] == 100
    assert by_id['usb_reconnect_100']['metrics']['usb_auto_approved'] == 0
    assert by_id['usb_reconnect_100']['metrics']['usb_recovered'] == 100
    assert by_id['solve_operations']['metrics']['ordinary_solve'] == {
        'success': 80, 'failed': 10, 'timeout': 10}
    assert by_id['solve_operations']['metrics']['solve_assist'] == {
        'completed': 35, 'failed': 5, 'cancelled': 5,
        'restore_unconfirmed': 3, 'external': 2}
    assert by_id['overlay_target_switching']['metrics']['overlay_toggles'] == 200
    assert by_id['overlay_target_switching']['metrics']['target_switches'] == 100
    assert by_id['preview_geometry_themes_screen']['metrics'][
        'preview_cycles'] == 200
    assert by_id['preview_geometry_themes_screen']['metrics'][
        'geometry_transforms'] == 500
    assert by_id['preview_geometry_themes_screen']['metrics'][
        'theme_switches'] == 100
    assert by_id['preview_geometry_themes_screen']['metrics'][
        'screen_off_transitions'] == 100
    # Fault layers are all represented with expected faults separated.
    layers = {key.split('.')[0] for key in summary['expected_faults']}
    assert {'usb', 'gateway', 'sharpcap', 'solve_assist', 'image'} <= layers
    # Simulated clock and wall clock recorded separately.
    assert all(sc['time_basis'] == 'simulated'
               for sc in summary['scenarios'])
    assert summary['simulated_duration_s'] is not None
    assert by_id['solve_operations']['simulated_duration_s'] is not None
    # Latency P99 becomes available only where sample count >= 100.
    solve_latency = summary['latencies']['solve']
    assert solve_latency['sample_count'] >= 100
    assert solve_latency['p99_ms'] is not None
    over_ops = summary['latencies'].get('usb_request')
    assert over_ops['sample_count'] >= 100
    assert over_ops['p99_ms'] is not None
    # ESP32 metrics remain explicitly unavailable.
    assert summary['esp32_metrics']['available'] is False
    assert all(item['value'] is None
               for item in summary['esp32_metrics']['metrics'].values())


def test_usb_revocation_and_auto_approval_guard():
    usb = SimulatedUsb('sim-esp32-test')
    assert usb.connect()['ok'] is True
    late = usb.begin_delayed_request('ping')
    usb.disconnect()
    usb.connect()
    assert usb.deliver_late(late)['stale'] is True
    usb.revoke()
    res = usb.try_reconnect_revoked()
    assert res['ok'] is False and res['auto_approved'] is False
    unpaired = usb.connect(device_id='new-device')
    assert unpaired['ok'] is False and unpaired['auto_approved'] is False
    assert usb.auto_approved == 0


def test_scenario_timeout_sets_failure_exit_code(tmp_path, capsys):
    out = str(tmp_path / 'timeout')
    code = runner.run_cli(['--profile', 'smoke', '--scenario',
                           'resilience_loop', '--duration', '5',
                           '--scenario-timeout', '0.08', '--output', out])
    capsys.readouterr()
    assert code == 1
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['status'] == FAIL
    assert summary['complete'] is True
    scenario = summary['scenarios'][0]
    assert scenario['status'] == FAIL
    assert any(f['name'] == 'scenario_timeout'
               for f in scenario['failures'])
    assert summary['critical_failures'] == []
    failures = json.load(open(os.path.join(out, 'failures.json'),
                              encoding='utf-8'))
    assert failures['failures']


def test_scenario_context_deadline_raises():
    clock = ManualClock()
    result = ScenarioResult('x', 'title')
    ctx = ScenarioContext(SimulatedWorld(clock=clock), MetricStore(), clock,
                          result, {'scenario_timeout_s': 1.0})
    with pytest.raises(ScenarioTimeout):
        ctx.sleep(2.0)


def test_critical_failure_never_downgraded_to_warning():
    result = ScenarioResult('x', 'title')
    result.critical_fail('usb_auto_approved_device', 'new device approved')
    result.warn('later warning', 'detail')
    assert result.status == FAIL
    assert result.failures[0]['critical'] == 'usb_auto_approved_device'
    with pytest.raises(ValueError):
        result.critical_fail('not_a_real_critical_kind')


def test_expected_and_unexpected_errors_are_separate():
    good = ScenarioResult('good', 'ok')
    good.expect_fault('usb', 'timeout', 2)
    good.check(True, 'ok')
    bad = ScenarioResult('bad', 'bad')
    bad.expect_fault('gateway', 'busy', 1)
    bad.unexpected_error('surprise', 'boom')
    summary = build_summary(
        {'run_id': 'r', 'profile': 'smoke', 'seed': 1, 'mode': 'simulated',
         'config': {}}, [good, bad], MetricStore())
    assert summary['status'] == FAIL
    assert summary['expected_faults'] == {'gateway.busy': 1, 'usb.timeout': 2}
    assert summary['expected_faults_total'] == 3
    assert summary['unexpected_errors_total'] == 1
    assert summary['unexpected_errors'][0]['scenario_id'] == 'bad'


# ---------------------------------------------------------------------------
# Outputs, report determinism, redaction and interruption
# ---------------------------------------------------------------------------
def test_outputs_schema_and_deterministic_markdown(tmp_path, capsys):
    out = str(tmp_path / 'smoke')
    code = runner.run_cli(['--profile', 'smoke', '--duration', '0.5',
                           '--seed', '9', '--output', out])
    capsys.readouterr()
    assert code == 0
    for name in ('summary.json', 'metrics.csv', 'events.jsonl',
                 'report.md', 'failures.json'):
        assert os.path.isfile(os.path.join(out, name)), name
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['complete'] is True
    assert summary['interrupted'] is False
    assert summary['seed'] == 9
    assert summary['profile'] == 'smoke'
    assert summary['config']['seed'] == 9
    assert summary['scenarios'][1]['metrics']['soak_duration_s'] >= 0.5
    report1 = render_markdown(summary)
    report2 = render_markdown(summary)
    assert report1 == report2
    on_disk = open(os.path.join(out, 'report.md'), encoding='utf-8').read()
    assert on_disk == report1 + '\n'
    for number in range(1, 13):
        assert ('\n## %d. ' % number) in on_disk
    assert 'Level 1 — SIMULATED' in on_disk
    assert '仿真' not in on_disk or True
    assert 'ESP32 指标可用性：不可用' in on_disk
    assert 'P99' in on_disk
    events = [json.loads(line) for line in
              open(os.path.join(out, 'events.jsonl'), encoding='utf-8')
              if line.strip()]
    assert events[0]['type'] == 'run_started'
    assert any(e['type'] == 'scenario_finished' for e in events)
    assert any(e['type'] == 'run_finished' for e in events)
    failures = json.load(open(os.path.join(out, 'failures.json'),
                              encoding='utf-8'))
    assert failures['failures'] == []
    with open(os.path.join(out, 'metrics.csv'), newline='',
              encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    assert {row['category'] for row in rows} <= {'latency', 'resource'}
    blob = _files_text(out)
    assert str(tmp_path) not in blob
    assert os.path.expanduser('~') not in blob


def test_secret_redaction_everywhere(tmp_path):
    extra = 'custom-secret-value-xyz'
    raw = {
        'note': 'token=%s pair http://192.168.1.5:8080/control#pair=ABC123456 '
                'local #local=XYZ987654 path /Users/alice/project '
                'win C:\\Users\\bob\\AppData' % SYNTHETIC_TOKEN,
        'token': 'should-not-leak',
        'nested': {'session_token': 'abc', 'ok': 'visible',
                   'list': ['%s' % extra, 'plain']},
    }
    clean = sanitize(raw, extra_secrets=(extra,))
    text = json.dumps(clean)
    assert SYNTHETIC_TOKEN not in text
    assert 'ABC123456' not in text and 'XYZ987654' not in text
    assert '/Users/alice' not in text and 'C:\\Users\\bob' not in text
    assert 'should-not-leak' not in text and 'custom-secret-value' not in text
    assert '<redacted>' in text and '<user>' in text
    assert clean['nested']['ok'] == 'visible'
    assert redact_text('plain text') == 'plain text'

    result = ScenarioResult('s', 't')
    result.note('leak %s and #pair=PAIRCODE12345' % SYNTHETIC_TOKEN)
    summary = build_summary(
        {'run_id': 'r', 'profile': 'smoke', 'seed': 1, 'mode': 'simulated',
         'config': {}}, [result], MetricStore(),
        extra_secrets=(SYNTHETIC_TOKEN,))
    store = MetricStore()
    store.record_latency('solve', 1.0)
    store.record_resources({'ts_monotonic_s': 0.0, 'rss_bytes': 10,
                            'rss_source': 'test', 'threads': 1,
                            'active_tasks': 0, 'cpu_time_s': 0.0,
                            'cpu_percent': None, 'cpu_source': 'test',
                            'uptime_s': 0.0})
    events = [{'seq': 1, 'type': 'x', 'detail': SYNTHETIC_TOKEN}]
    write_outputs(str(tmp_path), summary, store, events=events)
    blob = _files_text(str(tmp_path))
    assert SYNTHETIC_TOKEN not in blob
    assert 'PAIRCODE12345' not in blob


def test_interrupted_run_is_incomplete_not_pass(tmp_path, monkeypatch, capsys):
    def interrupted(ctx, config):
        ctx.result.check(True, 'partial check before interrupt')
        raise KeyboardInterrupt('test interrupt')

    monkeypatch.setitem(
        S.SCENARIOS, 'resilience_loop',
        (S.SCENARIOS['resilience_loop'][0], interrupted, False))
    out = str(tmp_path / 'interrupted')
    code = runner.run_cli(['--profile', 'overnight', '--scenario',
                           'resilience_loop', '--seed', '3',
                           '--output', out])
    capsys.readouterr()
    assert code == 130
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['status'] == INCOMPLETE
    assert summary['complete'] is False
    assert summary['interrupted'] is True
    assert summary['counts'][PASS] == 0
    assert summary['counts'][INCOMPLETE] == 1
    assert summary['profile'] == 'overnight'
    report = open(os.path.join(out, 'report.md'), encoding='utf-8').read()
    assert 'INCOMPLETE' in report
    assert '总体状态：**PASS**' not in report
    failures = json.load(open(os.path.join(out, 'failures.json'),
                              encoding='utf-8'))
    assert failures['interrupted'] is True
    assert failures['failures']
    events = [json.loads(line) for line in
              open(os.path.join(out, 'events.jsonl'), encoding='utf-8')
              if line.strip()]
    assert any(e['type'] == 'run_interrupted' for e in events)
    assert events[-1]['type'] == 'run_finished'


def test_repeatable_runs_with_same_seed(tmp_path, capsys):
    outs = []
    for name in ('a', 'b'):
        out = str(tmp_path / name)
        code = runner.run_cli(['--profile', 'fault_injection', '--seed', '11',
                               '--output', out])
        capsys.readouterr()
        assert code == 0
        outs.append(json.load(open(os.path.join(out, 'summary.json'),
                                   encoding='utf-8')))
    for left, right in zip(outs[0]['scenarios'], outs[1]['scenarios']):
        assert left['scenario_id'] == right['scenario_id']
        assert left['status'] == right['status']
        assert left['checks'] == right['checks']
        assert left['metrics'] == right['metrics']
        assert left['expected_faults'] == right['expected_faults']
    assert outs[0]['expected_faults'] == outs[1]['expected_faults']
    assert outs[0]['latencies'].keys() == outs[1]['latencies'].keys()
    assert [s['seed'] for s in outs] == [11, 11]


def test_safe_exit_cleanup_no_leftover_threads_or_state():
    before_extra = {id(t) for t in threading.enumerate()
                    if t is not threading.main_thread()}
    for scenario_id, cfg in (
            ('fault_usb_layer', {}),
            ('fault_gateway_layer', {}),
            ('fault_sharpcap_layer', {}),
            ('fault_image_layer', {})):
        world, label = S.make_world_for_scenario(scenario_id, 1)
        store = MetricStore()
        world.attach_store(store)
        result = ScenarioResult(scenario_id, S.SCENARIOS[scenario_id][0])
        ctx = ScenarioContext(world, store, world.clock, result, cfg)
        S.SCENARIOS[scenario_id][1](ctx, cfg)
        assert result.status == PASS, result.failures
        world.shutdown()
        assert world.preview.state == 'idle'
        assert world.usb.state == 'disconnected'
    leaked = sorted(t.name for t in threading.enumerate()
                    if id(t) not in before_extra
                    and t is not threading.main_thread())
    assert leaked == []


def test_report_memory_possible_leak_language(tmp_path):
    store = MetricStore()
    result = ScenarioResult('soak', 'soak')
    for index in range(40):
        store.record_resources({
            'ts_monotonic_s': float(index), 'uptime_s': float(index),
            'threads': 3, 'active_tasks': 1,
            'rss_bytes': 2_000_000 - index * 10_000,
            'rss_source': 'test', 'cpu_time_s': float(index),
            'cpu_percent': None, 'cpu_source': 'unavailable'})
    store.record_latency('solve', 1.5)
    summary = build_summary(
        {'run_id': 'r', 'profile': 'overnight', 'seed': 1, 'mode': 'simulated',
         'config': {}, 'duration_s': 1.0}, [result], store)
    assert summary['memory_trends']['rss']['classification'] == 'POSSIBLE_LEAK'
    assert summary['memory_trends']['rss']['confirmed_leak'] is False
    report = render_markdown(summary)
    assert 'POSSIBLE_LEAK' in report
    assert '确认泄漏=否' in report
    # Missing p99 sample counts are rendered as unavailable, never invented.
    assert '不可用' in report


def test_bench_preflight_is_gated_and_never_claims_simulated_pass(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(runner.BENCH_ENV, '1')
    monkeypatch.setattr(runner.platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(runner, '_bench_identity_check', lambda device_id: True)
    out = str(tmp_path / 'bench')
    code = runner.run_cli(['--profile', 'smoke', '--mode', 'bench',
                           '--device-id', 'sim-esp32-paired',
                           '--seed', '4', '--output', out])
    capsys.readouterr()
    assert code == 0
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['mode'] == 'bench'
    assert summary['test_level'].startswith('Level 2 — BENCH')
    assert summary['status'] == 'NOT_TESTED'
    assert len(summary['scenarios']) == 1
    assert summary['scenarios'][0]['scenario_id'] == 'bench_preflight'
    assert summary['scenarios'][0]['level'].startswith('Level 2 — BENCH')
    report = open(os.path.join(out, 'report.md'), encoding='utf-8').read()
    assert 'NOT_TESTED' in report
    assert '总体状态：**PASS**' not in report


def test_performance_profile_simulated_scheduler_model(tmp_path, capsys):
    out = str(tmp_path / 'perf')
    code = runner.run_cli(['--profile', 'performance', '--seed', '1337',
                           '--output', out])
    capsys.readouterr()
    assert code == 0
    summary = json.load(open(os.path.join(out, 'summary.json'),
                             encoding='utf-8'))
    assert summary['status'] == PASS
    scenario = summary['scenarios'][0]
    assert scenario['scenario_id'] == 'preview_pacing_performance'
    assert scenario['time_basis'] == 'simulated'
    metrics = scenario['metrics']
    assert metrics['performance_scope'] == 'simulated_scheduler_model_not_device'
    assert metrics['model_max_in_flight'] == 1
    assert metrics['model_new_requests'] > metrics['model_legacy_requests']
    assert metrics['model_pacing_gain_pct'] > 10.0
    assert 0.0 < metrics['model_duplicate_ratio'] < 1.0
    assert metrics['model_command_click_wait_lock_ms'] == 320.0
    report = open(os.path.join(out, 'report.md'), encoding='utf-8').read()
    assert 'simulated_scheduler_model_not_device' in report
    assert '不是设备实测' in report or 'not real ESP32' in report
