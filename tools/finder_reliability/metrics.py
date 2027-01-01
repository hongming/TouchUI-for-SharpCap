"""Deterministic metrics, latency summaries and memory-trend analysis.

All latency values passed in here must be measured with a monotonic clock
by the caller.  Percentiles are nearest-rank and P99 is only reported when
the sample count makes it meaningful (>= 100 samples); otherwise it is
``None`` rather than a misleading number.
"""
from __future__ import annotations

import csv
import math
import os
import statistics
import sys
import threading
import time
from collections import defaultdict

P99_MIN_SAMPLES = 100

try:  # optional; the tool works with the standard library alone
    import psutil as _psutil  # type: ignore
except Exception:  # pragma: no cover - depends on the host environment
    _psutil = None


def percentile(values, fraction):
    """Return the nearest-rank percentile or ``None`` for an empty list."""
    clean = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not clean:
        return None
    fraction = min(1.0, max(0.0, float(fraction)))
    rank = int(math.ceil(fraction * len(clean)))
    index = min(len(clean) - 1, max(0, rank - 1))
    return round(clean[index], 4)


def summarize_latency(samples):
    """Summarize monotonic latency samples in milliseconds."""
    clean = [float(v) for v in samples if v is not None and math.isfinite(float(v))]
    if not clean:
        return {
            'sample_count': 0, 'min_ms': None, 'median_ms': None,
            'p50_ms': None, 'p95_ms': None, 'p99_ms': None, 'max_ms': None,
        }
    return {
        'sample_count': len(clean),
        'min_ms': round(min(clean), 4),
        'median_ms': round(statistics.median(clean), 4),
        'p50_ms': percentile(clean, 0.50),
        'p95_ms': percentile(clean, 0.95),
        'p99_ms': (percentile(clean, 0.99)
                   if len(clean) >= P99_MIN_SAMPLES else None),
        'max_ms': round(max(clean), 4),
    }


def process_rss_bytes():
    """Return (bytes, source) if a real RSS reading is available.

    Never synthesizes a value: hosts without psutil and without a usable
    stdlib reading return ``(None, 'unavailable')``.
    """
    if _psutil is not None:
        try:
            return int(_psutil.Process(os.getpid()).memory_info().rss), 'psutil'
        except Exception:
            pass
    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        rss = int(getattr(usage, 'ru_maxrss', 0) or 0)
        if rss <= 0:
            return None, 'unavailable'
        # macOS reports bytes; Linux reports KiB.
        if sys.platform == 'darwin':
            return rss, 'resource.ru_maxrss_max'
        return rss * 1024, 'resource.ru_maxrss_max'
    except Exception:
        return None, 'unavailable'


class ResourceSampler(object):
    """Sample PC-side resources without inventing unavailable values."""

    def __init__(self, clock=None, rss_reader=None):
        self.clock = clock or time.monotonic
        self.rss_reader = rss_reader or process_rss_bytes
        self.started = self.clock()

    def sample(self, active_tasks=0, extra=None):
        rss, source = self.rss_reader()
        data = {
            'ts_monotonic_s': round(self.clock() - self.started, 4),
            'uptime_s': round(self.clock() - self.started, 4),
            'threads': threading.active_count(),
            'active_tasks': int(active_tasks),
            'rss_bytes': rss,
            'rss_source': source,
            'cpu_time_s': round(time.process_time(), 4),
            'cpu_percent': None,
            'cpu_source': 'unavailable',
        }
        if _psutil is not None:
            try:
                proc = _psutil.Process(os.getpid())
                data['cpu_percent'] = round(float(proc.cpu_percent(interval=None)), 3)
                data['cpu_source'] = 'psutil'
            except Exception:
                pass
        if extra:
            data.update(extra)
        return data


def analyze_memory_trend(samples, value_key='rss_bytes', warmup_fraction=0.2,
                         window_count=4, min_samples_per_window=2,
                         decline_tolerance=0.002):
    """Windowed memory trend: flags POSSIBLE_LEAK, never a confirmed leak.

    The warmup prefix is skipped, the remainder is split into contiguous
    windows, and window medians are compared.  A single drop between start
    and end is not enough evidence.
    """
    values = [float(s[value_key]) for s in samples
              if isinstance(s, dict) and s.get(value_key) is not None]
    result = {
        'metric': value_key,
        'classification': 'INSUFFICIENT_DATA',
        'confirmed_leak': False,
        'note': ('POSSIBLE_LEAK is a heuristic trend marker, not a confirmed '
                 'memory leak'),
        'sample_count': len(values),
        'warmup_samples_skipped': 0,
        'windows': [],
    }
    if len(values) < window_count * min_samples_per_window:
        result['reason'] = 'not_enough_samples'
        return result
    warmup = int(len(values) * max(0.0, min(0.5, float(warmup_fraction))))
    kept = values[warmup:]
    result['warmup_samples_skipped'] = warmup
    if len(kept) < window_count * min_samples_per_window:
        result['reason'] = 'not_enough_post_warmup_samples'
        return result
    size = len(kept) / float(window_count)
    windows = []
    for index in range(window_count):
        start = int(round(index * size))
        end = int(round((index + 1) * size))
        chunk = kept[start:end]
        if not chunk:
            result['reason'] = 'empty_window'
            return result
        windows.append({
            'index': index,
            'count': len(chunk),
            'start_sample': warmup + start,
            'end_sample': warmup + end - 1,
            'min': round(min(chunk), 4),
            'median': round(statistics.median(chunk), 4),
            'max': round(max(chunk), 4),
        })
    result['windows'] = windows
    medians = [w['median'] for w in windows]
    tolerance = max(0.0, float(decline_tolerance)) * max(1.0, abs(medians[0]))
    strictly_down = all(
        later < earlier - tolerance
        for earlier, later in zip(medians, medians[1:]))
    non_increasing = all(later <= earlier for earlier, later in zip(medians, medians[1:]))
    non_decreasing = all(later >= earlier for earlier, later in zip(medians, medians[1:]))
    if strictly_down and medians[-1] < medians[0]:
        result['classification'] = 'POSSIBLE_LEAK'
        result['reason'] = 'sustained_decline_across_windows'
    elif non_decreasing and medians[-1] > medians[0]:
        result['classification'] = 'GROWING'
        result['reason'] = 'sustained_growth_across_windows'
    elif non_increasing and medians[-1] < medians[0]:
        result['classification'] = 'POSSIBLE_LEAK'
        result['reason'] = 'sustained_decline_across_windows'
    else:
        result['classification'] = 'STABLE'
        result['reason'] = 'no_sustained_decline'
    return result


class MetricStore(object):
    """Collects counters, latency samples and resource samples for one run."""

    def __init__(self):
        self.counters = defaultdict(int)
        self.latencies = defaultdict(list)
        self.resources = []
        self.notes = {}

    def increment(self, key, amount=1):
        self.counters[str(key)] += int(amount)
        return self.counters[str(key)]

    def record_latency(self, operation, elapsed_ms):
        if elapsed_ms is None:
            return
        value = float(elapsed_ms)
        if math.isfinite(value) and value >= 0:
            self.latencies[str(operation)].append(value)

    def record_resources(self, sample):
        if isinstance(sample, dict):
            self.resources.append(dict(sample))

    def latency_summaries(self):
        return {
            name: summarize_latency(samples)
            for name, samples in sorted(self.latencies.items())
        }

    def counter_dict(self):
        return {key: self.counters[key] for key in sorted(self.counters)}


def latency_csv_rows(store):
    """Long-format latency rows for metrics.csv."""
    rows = []
    for name, summary in sorted(store.latency_summaries().items()):
        for stat in ('sample_count', 'min_ms', 'median_ms', 'p50_ms', 'p95_ms',
                     'p99_ms', 'max_ms'):
            value = summary.get(stat)
            if value is None:
                continue
            rows.append({
                'time_s': 0.0, 'category': 'latency', 'metric': '%s.%s' % (name, stat),
                'value': value, 'unit': ('count' if stat == 'sample_count' else 'ms'),
                'source': 'pc_monotonic',
            })
    return rows


def resource_csv_rows(samples):
    rows = []
    for sample in samples:
        ts = sample.get('ts_monotonic_s')
        if ts is None:
            ts = sample.get('uptime_s', 0.0)
        for key in ('rss_bytes', 'threads', 'active_tasks', 'cpu_time_s',
                    'cpu_percent', 'uptime_s'):
            value = sample.get(key)
            if value is None:
                continue
            unit = {
                'rss_bytes': 'bytes', 'threads': 'count',
                'active_tasks': 'count', 'cpu_time_s': 's',
                'cpu_percent': '%', 'uptime_s': 's',
            }[key]
            source = sample.get('rss_source') if key == 'rss_bytes' else (
                sample.get('cpu_source') if key == 'cpu_percent' else 'pc_stdlib')
            rows.append({
                'time_s': ts, 'category': 'resource', 'metric': key,
                'value': value, 'unit': unit, 'source': source or 'unavailable',
            })
    return rows


def write_metrics_csv(path, store):
    fieldnames = ['time_s', 'category', 'metric', 'value', 'unit', 'source']
    rows = resource_csv_rows(store.resources) + latency_csv_rows(store)
    rows.sort(key=lambda r: (str(r['category']), float(r['time_s']),
                             str(r['metric'])))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
