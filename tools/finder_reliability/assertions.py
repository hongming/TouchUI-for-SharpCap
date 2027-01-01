"""Scenario outcomes, checks, critical safety assertions and timeouts."""
from __future__ import annotations

import time

PASS = 'PASS'
FAIL = 'FAIL'
WARNING = 'WARNING'
SKIPPED = 'SKIPPED'
NOT_TESTED = 'NOT_TESTED'
INCOMPLETE = 'INCOMPLETE'
STATUSES = (PASS, FAIL, WARNING, SKIPPED, NOT_TESTED, INCOMPLETE)

# Key failures that must never be downgraded to a warning.
CRITICAL_FAILURES = (
    'crash', 'unexpected_firmware_reset', 'deadlock', 'credential_leak',
    'stale_solution_position_valid', 'camera_identity_mismatch',
    'unauthorized_camera_write', 'automatic_mount_motion',
    'failure_reported_as_success', 'usb_auto_approved_device',
    'safety_constraint_violation',
)


class ScenarioTimeout(Exception):
    """Raised when a scenario exceeds its configured wall/clock deadline."""


class ScenarioResult(object):
    def __init__(self, scenario_id, title, level='Level 1 — SIMULATED'):
        self.scenario_id = scenario_id
        self.title = title
        self.level = level
        self.time_basis = 'wall_clock'
        self.status = PASS
        self.duration_s = 0.0
        self.simulated_duration_s = None
        self.checks = []
        self.failures = []
        self.warnings = []
        self.notes = []
        self.metrics = {}
        self.expected_faults = {}
        self.unexpected_errors = []
        self.recovery_events = []
        self.sub_results = []

    def check(self, condition, name, detail=None):
        record = {'name': str(name), 'ok': bool(condition), 'detail': detail}
        self.checks.append(record)
        if not condition:
            self.fail(name, detail)
        return bool(condition)

    def fail(self, name, detail=None, critical=None):
        record = {'name': str(name), 'detail': detail, 'critical': critical}
        self.failures.append(record)
        self.status = FAIL
        return False

    def warn(self, name, detail=None):
        self.warnings.append({'name': str(name), 'detail': detail})
        if self.status == PASS:
            self.status = WARNING
        return True

    def skip(self, name, detail=None):
        self.warnings.append({'name': str(name), 'detail': detail})
        if self.status == PASS:
            self.status = SKIPPED
        return True

    def expect_fault(self, layer, kind, count=1):
        key = '%s.%s' % (layer, kind)
        self.expected_faults[key] = int(self.expected_faults.get(key, 0)) + int(count)
        return key

    def unexpected_error(self, name, detail=None):
        self.unexpected_errors.append({'name': str(name), 'detail': detail})
        self.fail(name, detail)

    def recovered(self, layer, kind, detail=None):
        self.recovery_events.append({'layer': layer, 'kind': kind, 'detail': detail})

    def note(self, text):
        self.notes.append(str(text))

    def critical_fail(self, kind, detail=None):
        if kind not in CRITICAL_FAILURES:
            raise ValueError('unknown critical failure kind: %s' % kind)
        return self.fail(kind, detail, critical=kind)

    def to_dict(self):
        return {
            'scenario_id': self.scenario_id,
            'title': self.title,
            'level': self.level,
            'time_basis': self.time_basis,
            'status': self.status,
            'duration_s': round(self.duration_s, 4),
            'simulated_duration_s': (None if self.simulated_duration_s is None
                                     else round(self.simulated_duration_s, 4)),
            'checks': list(self.checks),
            'failures': list(self.failures),
            'warnings': list(self.warnings),
            'notes': list(self.notes),
            'metrics': dict(self.metrics),
            'expected_faults': dict(self.expected_faults),
            'unexpected_errors': list(self.unexpected_errors),
            'recovery_events': list(self.recovery_events),
            'sub_results': list(self.sub_results),
        }


class ScenarioContext(object):
    """Deadline + metric helpers shared by scenarios and the runner."""

    def __init__(self, world, store, clock, result, config=None):
        self.world = world
        self.store = store
        self.clock = clock
        self.result = result
        self.config = config or {}
        self.started = clock.now()
        self.deadline = None
        timeout = self.config.get('scenario_timeout_s')
        if timeout is not None:
            self.deadline = self.started + float(timeout)

    def elapsed(self):
        return self.clock.now() - self.started

    def check_deadline(self):
        if self.deadline is not None and self.clock.now() > self.deadline:
            raise ScenarioTimeout('scenario exceeded %.3fs deadline' %
                                  float(self.config.get('scenario_timeout_s')))
        return True

    def sleep(self, seconds):
        self.check_deadline()
        seconds = max(0.0, float(seconds))
        if seconds <= 0:
            return
        remaining = seconds
        # Keep deadline checks responsive while sleeping in long profiles.
        while remaining > 0:
            self.check_deadline()
            step = min(remaining, 0.25)
            self.clock.sleep(step)
            remaining -= step

    def measure(self, operation, fn, *args, **kwargs):
        self.check_deadline()
        started = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self.store.record_latency(operation, elapsed_ms)

    def sample_resources(self, active_tasks=0, extra=None):
        sample = self.world.sampler.sample(active_tasks=active_tasks, extra=extra)
        self.store.record_resources(sample)
        return sample
