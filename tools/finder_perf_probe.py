#!/usr/bin/env python3
"""Read-only host-side performance probe for the Finder live preview.

Measures Gateway/SharpCap/JPEG timings for preview configurations without
changing camera controls, mount state or any persisted setting.  Intended for
loopback Gateways (default http://127.0.0.1:8080) with the long-term token
read from POCKETHC_TOKEN, --token-file or %LOCALAPPDATA%\\PocketHC\\token.

The token is only sent in the Authorization header / JSON body and is never
printed.  Host clocks are used only to measure host durations; this tool does
not subtract device clock readings or claim end-to-end latency.
"""
import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request

DEFAULT_CONFIGS = {
    'A': (960, 72),
    'B': (720, 72),
    'C': (720, 65),
    'D': (720, 55),
    'E': (960, 60),
}


def load_token(path=None):
    token = os.environ.get('POCKETHC_TOKEN')
    if token:
        return token.strip()
    if path is None:
        root = os.environ.get('LOCALAPPDATA')
        if not root:
            raise ValueError('Set POCKETHC_TOKEN or --token-file')
        path = os.path.join(root, 'PocketHC', 'token')
    with open(path, 'r', encoding='utf-8') as stream:
        return stream.read().strip()


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    index = int(round((len(ordered) - 1) * fraction))
    return ordered[max(0, min(len(ordered) - 1, index))]


def average(values):
    return round(sum(values) / len(values), 2) if values else None


class GatewayClient(object):
    def __init__(self, base, token, timeout=30.0):
        self.base = base.rstrip('/')
        self.token = token
        self.timeout = timeout

    def command(self, command, params=None):
        body = json.dumps({'token': self.token, 'command': command,
                           'params': params or {}}).encode('utf-8')
        request = urllib.request.Request(
            self.base + '/api/command', data=body,
            headers={'Authorization': 'Bearer ' + self.token,
                     'Content-Type': 'application/json'},
            method='POST')
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode('utf-8'))
        elapsed_ms = (time.monotonic() - started) * 1000.0
        return payload, elapsed_ms

    def frame(self, session_id):
        request = urllib.request.Request(
            self.base + '/api/live/frame',
            headers={'Authorization': 'Bearer ' + self.token,
                     'X-Preview-Session': session_id},
            method='GET')
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            data = response.read()
            headers = dict((key.lower(), value) for key, value in response.headers.items())
        elapsed_ms = (time.monotonic() - started) * 1000.0
        return data, headers, elapsed_ms


def summarize_config(name, edge, quality, duration, samples, save_dir=None,
                     stop_active=False):
    client = GatewayClient(samples['base'], samples['token'])
    if stop_active:
        status, _ms = client.command('live_preview.status')
        existing = (status.get('result') or {}) if status.get('ok') else {}
        if existing.get('state') == 'active' and existing.get('session_id'):
            client.command('live_preview.stop', {'session_id': existing['session_id']})
    start_params = {
        'max_frames': 600, 'max_seconds': min(120, max(5, int(duration) + 10)),
        'max_edge': edge, 'jpeg_quality': quality,
    }
    started, start_ms = client.command('live_preview.start', start_params)
    if not started.get('ok'):
        raise RuntimeError('start failed: %s' % (started.get('error') or {}).get('code'))
    result = started.get('result') or {}
    session_id = result.get('session_id')
    if not session_id or result.get('state') != 'active':
        raise RuntimeError('preview session not active: %s' % result.get('state'))
    requests = []
    new_frames = 0
    reused_frames = 0
    state_counts = {}
    jpeg_sizes = []
    exposure_values = []
    frame_age_values = []
    acquire_ms = []
    ui_acquire_ms = []
    encode_ms = []
    total_ms = []
    last_identity = None
    new_identities = []
    started_mono = time.monotonic()
    sample_info = None
    error_code = None
    while time.monotonic() - started_mono < duration:
        loop_started = time.monotonic()
        try:
            response, request_ms = client.command('live_preview.frame', {'session_id': session_id})
        except Exception as error:
            error_code = type(error).__name__
            break
        if not response.get('ok'):
            error_code = (response.get('error') or {}).get('code', 'command_failed')
            break
        frame = response.get('result') or {}
        requests.append(request_ms)
        state = frame.get('state') or 'unknown'
        state_counts[state] = state_counts.get(state, 0) + 1
        if isinstance(frame.get('jpeg_bytes'), int):
            jpeg_sizes.append(frame['jpeg_bytes'])
        if frame.get('exposure_ms') is not None:
            try:
                exposure_values.append(float(frame['exposure_ms']))
            except (TypeError, ValueError):
                pass
        if frame.get('frame_age_ms') is not None:
            try:
                frame_age_values.append(float(frame['frame_age_ms']))
            except (TypeError, ValueError):
                pass
        for key, target in (('acquire_ms', acquire_ms),
                            ('ui_acquire_ms', ui_acquire_ms),
                            ('total_ms', total_ms)):
            value = frame.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                target.append(float(value))
        if not frame.get('reused'):
            value = frame.get('encode_ms')
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                encode_ms.append(float(value))
        identity = frame.get('frame_end_utc') or None
        if identity is not None and identity != last_identity:
            new_frames += 1
            if identity not in new_identities:
                new_identities.append(identity)
            if save_dir and sample_info is None:
                try:
                    data, headers, fetch_ms = client.frame(session_id)
                    path = os.path.join(save_dir, 'finder_%s_%dx_q%d.jpg' % (name, edge, quality))
                    with open(path, 'wb') as stream:
                        stream.write(data)
                    sample_info = {
                        'path': path, 'bytes': len(data),
                        'content_type': headers.get('content-type', ''),
                        'state': headers.get('x-live-state', ''),
                        'fetch_ms': round(fetch_ms, 2),
                        'frame_age_ms': headers.get('x-frame-age-ms'),
                        'exposure_ms': headers.get('x-exposure-ms'),
                    }
                except Exception as error:
                    sample_info = {'error': type(error).__name__}
            last_identity = identity
        else:
            if frame.get('reused') or identity is not None:
                reused_frames += 1
        remaining = max(0.0, 0.2 - (time.monotonic() - loop_started))
        if remaining > 0:
            time.sleep(remaining)
    try:
        client.command('live_preview.stop', {'session_id': session_id})
    except Exception:
        pass
    elapsed = max(0.001, time.monotonic() - started_mono)
    return {
        'config': name,
        'max_edge': edge,
        'jpeg_quality': quality,
        'camera': result.get('camera'),
        'is_test_camera': result.get('is_test_camera'),
        'output_size': (frame.get('output_size') if requests else None),
        'camera_frame_size': (frame.get('camera_frame_size') if requests else None),
        'duration_s': round(elapsed, 2),
        'requests': len(requests),
        'new_frames': new_frames,
        'reused_frames': reused_frames,
        'new_fps': round(new_frames / elapsed, 3),
        'request_fps': round(len(requests) / elapsed, 3),
        'state_counts': state_counts,
        'error': error_code,
        'jpeg_bytes': {
            'avg': average(jpeg_sizes), 'min': min(jpeg_sizes) if jpeg_sizes else None,
            'max': max(jpeg_sizes) if jpeg_sizes else None,
            'last': jpeg_sizes[-1] if jpeg_sizes else None,
        },
        'exposure_ms': {
            'avg': average(exposure_values),
            'min': min(exposure_values) if exposure_values else None,
            'max': max(exposure_values) if exposure_values else None,
        },
        'frame_age_ms': {
            'avg': average(frame_age_values),
            'min': min(frame_age_values) if frame_age_values else None,
            'max': max(frame_age_values) if frame_age_values else None,
        },
        'request_ms': {
            'avg': average(requests),
            'p95': round(percentile(requests, 0.95), 2) if requests else None,
            'max': round(max(requests), 2) if requests else None,
            'start_ms': round(start_ms, 2),
        },
        'acquire_ms': {'avg': average(acquire_ms),
                       'max': round(max(acquire_ms), 2) if acquire_ms else None},
        'ui_acquire_ms': {'avg': average(ui_acquire_ms),
                          'max': round(max(ui_acquire_ms), 2) if ui_acquire_ms else None},
        'encode_ms': {'avg': average(encode_ms),
                      'max': round(max(encode_ms), 2) if encode_ms else None,
                      'samples': len(encode_ms)},
        'total_ms': {'avg': average(total_ms),
                     'max': round(max(total_ms), 2) if total_ms else None},
        'sample': sample_info,
    }


def parse_configs(spec):
    if not spec:
        return dict(DEFAULT_CONFIGS)
    chosen = {}
    for item in spec.split(','):
        name = item.strip().upper()
        if name not in DEFAULT_CONFIGS:
            raise ValueError('unknown config %r' % item)
        chosen[name] = DEFAULT_CONFIGS[name]
    return chosen


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://127.0.0.1:8080')
    parser.add_argument('--token-file')
    parser.add_argument('--configs', default='A,B,C,D,E')
    parser.add_argument('--duration', type=float, default=15.0)
    parser.add_argument('--save-dir')
    parser.add_argument('--stop-active', action='store_true')
    parser.add_argument('--camera', action='store_true',
                        help='Only print read-only camera status (no preview)')
    parser.add_argument('--json-out')
    args = parser.parse_args(argv)
    token = load_token(args.token_file)
    client = GatewayClient(args.base, token)
    if args.camera:
        payload, elapsed = client.command('camera.get')
        result = payload.get('result') or {}
        print(json.dumps({'ok': payload.get('ok'), 'elapsed_ms': round(elapsed, 2),
                          'connected': result.get('connected'),
                          'camera': result.get('camera'),
                          'is_test_camera': result.get('is_test_camera'),
                          'controls': result.get('controls')}, indent=2))
        return 0
    if args.duration <= 0:
        raise ValueError('duration must be positive')
    if args.save_dir:
        os.makedirs(args.save_dir, exist_ok=True)
    samples = {'base': args.base, 'token': token}
    reports = []
    for name, (edge, quality) in parse_configs(args.configs).items():
        reports.append(summarize_config(
            name, edge, quality, args.duration, samples,
            save_dir=args.save_dir, stop_active=args.stop_active))
    summary = {'probe': 'finder-host-preview', 'configs': reports}
    text = json.dumps(summary, indent=2)
    if args.json_out:
        with open(args.json_out, 'w', encoding='utf-8') as stream:
            stream.write(text + '\n')
    print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
