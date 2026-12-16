"""EXPERIMENTAL Observing HTTP Gateway entry: shared Control core + Observing routes.

This module ships in the unified package as an experimental, unsupported,
manual-only advanced entry.  The default launcher and installed entry always
run bridge.gateway_control; Observing is never started automatically and
offers no stability guarantee.
"""
import argparse
import base64
import json
import time
import uuid
from pathlib import Path
from http.server import ThreadingHTTPServer

from bridge.annotation import normalise_targets
from bridge.core import MAX_REQUEST, BridgeError
from bridge.config import load_token
from bridge.gateway_core import (COMMAND_TIMEOUT, CONTROL_COMMANDS, CONTROL_TIMEOUT,
                                 GatewayEventLog, command_timeout, exchange,
                                 handler_for as core_handler_for)
from bridge.stream import LatestFrames, bridge_capture, frame_age_ms
from bridge.control_preview import ControlLivePreviewHTTPExtension

# Report a build marker from the running process: disk hashes alone do not
# prove which handler code an already-started Gateway loaded.
GATEWAY_BUILD = 'internal-observing-20261216e'
GATEWAY_EDITION = 'internal'
GATEWAY_CAPABILITIES = {'control': True, 'observing': True}
GATEWAY_FEATURES = ['observing-extension', 'shared-producer', 'nonblocking-admission',
                    'unique-preview-path', 'stale-frame-invalidation',
                    'same-frame-annotation-frame', 'annotation-browser-page',
                    'observing-panel', 'preview-session',
                    'calibrated-stable-geometry-overlay', 'mount-jog-lease',
                    'static-catalog', 'solar-system-catalog', 'catalog-altitude', 'catalog-numbered-lists',
                    'session-ownership',
                    'targeted-idle-stop',
                    'configurable-preview-schema', 'preview-stage-timings',
                    'explicit-viewing-modes', 'full-resolution-still',
                    'linked-sky-simulator', 'full-frame-binning-area',
                    'source-presentation-identity', 'publish-gating',
                    'cache-metrics', 'source-state', 'heartbeat-semantics',
                    'publish-latency', 'control-panel', 'short-login-code',
                    'i18n-ui', 'live-preview']


class AnnotationHTTPError(Exception):
    def __init__(self, status, code, message):
        Exception.__init__(self, message)
        self.status = status
        self.code = code


def _gateway_exchange(host, port, request, timeout=None):
    # Resolve the module attribute at call time so tests can replace
    # bridge.gateway.exchange without patching a captured reference.
    if timeout is None:
        return exchange(host, port, request)
    return exchange(host, port, request, timeout=timeout)


STILL_MAX_BYTES = 12 * 1024 * 1024
STILL_TIMEOUT = 45.0
FIRST_FRAME_TIMEOUT = 20.0
FIRST_FRAME_POLL = 1.0


def _read_jpeg(path, artifact_directory, max_bytes=2 * 1024 * 1024):
    root = Path(artifact_directory).resolve()
    try:
        candidate = Path(path).resolve()
        candidate.relative_to(root)
    except (TypeError, ValueError):
        raise AnnotationHTTPError(502, 'invalid_preview_path',
                                  'Bridge returned a preview path outside the artifact root')
    try:
        with candidate.open('rb') as stream:
            jpeg = stream.read(max_bytes + 1)
    except OSError as error:
        raise AnnotationHTTPError(502, 'preview_read_failed', str(error))
    if len(jpeg) > max_bytes or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
        raise AnnotationHTTPError(502, 'invalid_preview', 'Preview is not a complete JPEG')
    return jpeg


def capture_annotation_frame(token, bridge_port, targets, artifact_directory,
                             exchange_fn=None):
    """Read one JPEG and bind it to one frame identity."""
    exchange_fn = exchange if exchange_fn is None else exchange_fn
    normalised = normalise_targets(targets)
    request_id = str(uuid.uuid4())
    snapshot_response = exchange_fn(
        '127.0.0.1', bridge_port,
        {'id': request_id, 'token': token, 'command': 'preview.snapshot', 'params': {}})
    if not snapshot_response.get('ok'):
        error = snapshot_response.get('error') or {}
        raise AnnotationHTTPError(503, error.get('code', 'preview_failed'),
                                  error.get('message', 'Preview capture failed'))
    snapshot = snapshot_response.get('result') or {}
    frame_id = snapshot.get('frame_id')
    if not isinstance(frame_id, str) or not frame_id:
        raise AnnotationHTTPError(502, 'frame_binding_missing',
                                  'Preview did not return a frame_id')
    jpeg = _read_jpeg(snapshot.get('path'), artifact_directory)
    if snapshot.get('jpeg_bytes') is not None and int(snapshot['jpeg_bytes']) != len(jpeg):
        raise AnnotationHTTPError(502, 'preview_size_mismatch',
                                  'Preview JPEG length does not match metadata')

    overlay_response = exchange_fn(
        '127.0.0.1', bridge_port,
        {'id': str(uuid.uuid4()), 'token': token, 'command': 'annotation.overlay',
         'params': {'targets': normalised, 'frame_id': frame_id}})
    if not overlay_response.get('ok'):
        error = overlay_response.get('error') or {}
        overlay = {'stale': True, 'reason': 'overlay_error', 'targets': [],
                   'target_count': len(normalised),
                   'error': {'code': error.get('code', 'backend_error'),
                             'message': error.get('message', 'Annotation overlay failed')}}
    else:
        overlay = overlay_response.get('result') or {}
        if overlay.get('frame_id') != frame_id:
            overlay = dict(overlay)
            overlay.update({'stale': True, 'reason': 'frame_changed', 'targets': []})

    output_size = snapshot.get('output_size') or snapshot.get('camera_frame_size')
    return {
        'ok': True,
        'frame_id': frame_id,
        'overlay_frame_id': overlay.get('frame_id'),
        'image_base64': base64.b64encode(jpeg).decode('ascii'),
        'image_bytes': len(jpeg),
        'image_size': output_size,
        'snapshot': {
            'camera': snapshot.get('camera'),
            'frame_index': snapshot.get('frame_index'),
            'frame_end_utc': snapshot.get('frame_end_utc'),
            'camera_frame_size': snapshot.get('camera_frame_size'),
            'output_size': snapshot.get('output_size'),
            'reused': snapshot.get('reused'),
        },
        'annotation': overlay,
    }


class ObservingExtension(object):
    """Explicit Observing-only HTTP extension for the internal entry."""

    def __init__(self, token, bridge_port, frames, artifact_directory, events,
                 exchange_fn=_gateway_exchange):
        self.token = token
        self.bridge_port = bridge_port
        self.frames = frames
        self.artifact_directory = artifact_directory
        self.events = events
        self.exchange_fn = exchange_fn
        self.control_preview = ControlLivePreviewHTTPExtension(
            token, bridge_port, artifact_directory, events, exchange_fn)

    def handle_get(self, handler, path):
        if path.split('?', 1)[0] == '/api/live/frame':
            return self.control_preview.handle_get(handler, path)
        if path in ('/annotation', '/annotation/'):
            handler.serve_page('live_annotation.html', 'Annotation page is not installed')
            return True
        if path in ('/observing', '/observing/'):
            handler.serve_page('observing_panel.html', 'Observing panel is not installed')
            return True
        if path not in ('/api/preview.jpg', '/api/preview.mjpeg', '/api/preview/status'):
            return False
        if not handler.authorized():
            handler.reply(401, {'error': 'Unauthorized'})
            return True
        if self.frames is None:
            handler.reply(503, {'error': 'Preview is not configured'})
            return True
        frames = self.frames
        events = self.events
        if path == '/api/preview/status':
            body = frames.status()
            body['gateway_build'] = GATEWAY_BUILD
            handler.reply(200, body)
            return True
        handler.connection.settimeout(3)
        try:
            with frames.subscribe():
                started = time.monotonic()
                waited_ms = 0
                events.log('viewer_attach', path=path,
                           viewers=frames.status().get('viewers'))
                item = frames.wait(timeout=5)
                if path == '/api/preview.mjpeg':
                    while item is None and not frames.closed:
                        elapsed = time.monotonic() - started
                        if elapsed >= FIRST_FRAME_TIMEOUT:
                            break
                        item = frames.wait(timeout=min(FIRST_FRAME_POLL,
                                                       FIRST_FRAME_TIMEOUT - elapsed))
                if item is None:
                    waited_ms = int(round((time.monotonic() - started) * 1000))
                    producer_error = frames.failure()
                    events.log('first_frame_timeout', path=path,
                               waited_ms=waited_ms,
                               viewers=frames.status().get('viewers'),
                               producer_error=producer_error)
                    handler.reply(503, {
                        'error': 'No preview frame available',
                        'code': 'first_frame_timeout',
                        'waited_ms': waited_ms,
                        'producer_error': producer_error})
                    return True
                sequence, (jpeg, metadata, published) = item
                waited_ms = int(round((time.monotonic() - started) * 1000))
                events.log('first_frame', path=path, waited_ms=waited_ms,
                           sequence=sequence,
                           session=metadata.get('preview_session_id'))
                if path == '/api/preview.jpg':
                    handler.send_response(200)
                    handler.send_header('Content-Type', 'image/jpeg')
                    handler.send_header('Cache-Control', 'no-store')
                    handler.send_header('Content-Length', str(len(jpeg)))
                    handler.end_headers()
                    handler.wfile.write(jpeg)
                    return True
                handler.send_response(200)
                handler.send_header('Content-Type', 'application/octet-stream')
                handler.send_header('Cache-Control', 'no-store')
                handler.end_headers()
                heartbeat = False
                while not frames.closed:
                    if frames.failure() is not None:
                        events.log('stream_closed', reason='producer_error',
                                   error=frames.failure())
                        return True
                    status = frames.status()
                    age = frame_age_ms(metadata.get('frame_end_utc'))
                    age_header = b'' if age is None else (
                        b'X-Frame-Age: ' + str(int(age)).encode() + b'\r\n')
                    source_state = status.get('source_state')
                    if source_state is not None:
                        age_header += (b'X-Source-State: ' + str(source_state).encode() +
                                       b'\r\n')
                    source_age = status.get('source_age_ms')
                    if source_age is not None:
                        age_header += (b'X-Source-Age: ' + str(int(source_age)).encode() +
                                       b'\r\n')
                    source_quality = status.get('source_quality')
                    if source_quality is not None:
                        age_header += (b'X-Source-Quality: ' +
                                       str(source_quality).encode() + b'\r\n')
                    stale_after = status.get('source_stale_after_ms')
                    if stale_after is not None:
                        age_header += (b'X-Stale-After: ' + str(int(stale_after)).encode() +
                                       b'\r\n')
                    expected_interval = status.get('source_expected_interval_ms')
                    if expected_interval is not None:
                        age_header += (b'X-Expected-Interval: ' +
                                       str(int(expected_interval)).encode() + b'\r\n')
                    exposure = status.get('source_exposure_ms')
                    if exposure is not None:
                        age_header += (b'X-Exposure-Ms: ' +
                                       str(int(exposure)).encode() + b'\r\n')
                    exposure_known = status.get('source_exposure_known')
                    if exposure_known is not None:
                        age_header += (b'X-Exposure-Known: ' +
                                       (b'1' if exposure_known else b'0') + b'\r\n')
                    publish_delay = status.get('last_publish_delay_ms')
                    if publish_delay is not None:
                        age_header += (b'X-Publish-Delay: ' + str(int(publish_delay)).encode() +
                                       b'\r\n')
                    camera_size = metadata.get('camera_frame_size') or []
                    output_size = metadata.get('output_size') or []
                    camera_header = b''
                    if len(camera_size) == 2:
                        camera_header += (b'X-Camera-Width: ' + str(int(camera_size[0])).encode() +
                                          b'\r\nX-Camera-Height: ' + str(int(camera_size[1])).encode() + b'\r\n')
                    if len(output_size) == 2:
                        camera_header += (b'X-Preview-Width: ' + str(int(output_size[0])).encode() +
                                          b'\r\nX-Preview-Height: ' + str(int(output_size[1])).encode() + b'\r\n')
                    binning = metadata.get('binning')
                    if binning is not None:
                        camera_header += (b'X-Camera-Binning: ' + str(binning).encode() + b'\r\n')
                    sequence_header = (b'X-Sequence: ' + str(sequence).encode() +
                                       b'\r\nX-Publish-Sequence: ' +
                                       str(sequence).encode() + b'\r\n')
                    source_sequence = metadata.get('source_sequence')
                    if source_sequence is not None:
                        sequence_header += (b'X-Source-Sequence: ' +
                                            str(source_sequence).encode() + b'\r\n')
                    presentation_sequence = metadata.get('presentation_sequence')
                    if presentation_sequence is not None:
                        sequence_header += (b'X-Presentation-Sequence: ' +
                                            str(presentation_sequence).encode() + b'\r\n')
                    if heartbeat:
                        flags = (b'X-New-Frame: 0\r\nX-Presentation-Changed: 0\r\n'
                                 b'X-Reused: 1\r\nX-Heartbeat: 1\r\n')
                    else:
                        flags = (b'X-New-Frame: ' +
                                 (b'1' if metadata.get('new_source') else b'0') +
                                 b'\r\nX-Presentation-Changed: ' +
                                 (b'1' if metadata.get('presentation_changed') else b'0') +
                                 b'\r\nX-Reused: ' +
                                 (b'1' if metadata.get('reused') else b'0') +
                                 b'\r\nX-Heartbeat: 0\r\n')
                    sequence_header += flags
                    handler.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                                        str(len(jpeg)).encode() + b'\r\n' + sequence_header +
                                        age_header + camera_header + b'\r\n' + jpeg + b'\r\n')
                    handler.wfile.flush()
                    heartbeat = True
                    item = frames.wait(after=sequence, timeout=2)
                    if item is not None:
                        heartbeat = False
                        sequence, (jpeg, metadata, published) = item
        except RuntimeError:
            handler.reply(429, {'error': 'Preview viewer limit reached'})
        except (OSError, TimeoutError):
            return True
        return True

    def handle_post(self, handler, path):
        if path == '/api/preview/still':
            self.handle_still(handler)
            return True
        if path == '/api/annotation/frame':
            self.handle_annotation_frame(handler)
            return True
        return False

    def handle_annotation_frame(self, handler):
        if not handler.authorized():
            return handler.reply(401, {'error': 'Unauthorized'})
        try:
            length = int(handler.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_REQUEST:
                return handler.reply(413, {'error': 'Invalid request size'})
            request = json.loads(handler.rfile.read(length))
            if not isinstance(request, dict) or not isinstance(request.get('targets', []), list):
                return handler.reply(400, {'error': 'targets must be a list'})
        except (ValueError, UnicodeError):
            return handler.reply(400, {'error': 'Invalid JSON'})
        try:
            result = capture_annotation_frame(self.token, self.bridge_port,
                                               request.get('targets', []),
                                               self.artifact_directory,
                                               exchange_fn=self.exchange_fn)
        except BridgeError as error:
            return handler.reply(400, {'error': str(error), 'code': error.code})
        except AnnotationHTTPError as error:
            return handler.reply(error.status, {'error': str(error), 'code': error.code})
        except Exception:
            return handler.reply(502, {'error': 'Annotation capture failed'})
        return handler.reply(200, result)

    def handle_still(self, handler):
        try:
            length = int(handler.headers.get('Content-Length', '0'))
            if length < 0 or length > MAX_REQUEST:
                return handler.reply(413, {'error': 'Invalid request size'})
            raw = handler.rfile.read(length) if length else b''
        except (ValueError, UnicodeError):
            return handler.reply(400, {'error': 'Invalid request'})
        if not handler.authorized():
            return handler.reply(401, {'error': 'Unauthorized'})
        try:
            if raw:
                request = json.loads(raw)
                if not isinstance(request, dict) or request:
                    return handler.reply(400, {'error': 'Still takes an empty JSON object'})
        except (ValueError, UnicodeError):
            return handler.reply(400, {'error': 'Invalid JSON'})
        if self.frames is None:
            return handler.reply(503, {'error': 'Preview is not configured'})
        try:
            self.exchange_fn('127.0.0.1', self.bridge_port,
                             {'id': str(uuid.uuid4()), 'token': self.token,
                              'command': 'preview.session.stop', 'params': {}})
        except (OSError, ValueError):
            pass
        response = None
        for attempt in range(12):
            try:
                response = self.exchange_fn(
                    '127.0.0.1', self.bridge_port,
                    {'id': str(uuid.uuid4()), 'token': self.token,
                     'command': 'preview.still', 'params': {}},
                    timeout=STILL_TIMEOUT)
            except (OSError, ValueError):
                return handler.reply(502, {'error': 'Bridge unavailable or invalid response'})
            if response.get('ok'):
                break
            code = (response.get('error') or {}).get('code')
            if code in ('busy', 'preview_session_active') and attempt < 11:
                time.sleep(0.30)
                continue
            status = 409 if code == 'preview_session_active' else 503
            return handler.reply(status, response.get('error') or {'error': 'Still capture failed'})
        if not response or not response.get('ok'):
            return handler.reply(503, {'error': 'Still capture failed'})
        snapshot = response.get('result') or {}
        try:
            jpeg = _read_jpeg(snapshot.get('path'), self.artifact_directory,
                              max_bytes=STILL_MAX_BYTES)
        except AnnotationHTTPError as error:
            return handler.reply(error.status, {'error': str(error)})
        if snapshot.get('jpeg_bytes') is not None and int(snapshot['jpeg_bytes']) != len(jpeg):
            return handler.reply(502, {'error': 'Still JPEG length does not match metadata'})
        meta = {key: snapshot.get(key) for key in (
            'camera', 'frame_index', 'frame_end_utc', 'frame_age_ms', 'exposure_ms',
            'binning', 'width', 'height', 'camera_frame_size', 'saved_image_size',
            'output_size', 'jpeg_bytes', 'full_resolution', 'captured_utc',
            'frame_id', 'frame_binding', 'max_edge', 'jpeg_quality')}
        meta['still'] = True
        header = base64.b64encode(json.dumps(meta, separators=(',', ':'),
                                             ensure_ascii=False).encode('utf-8')).decode('ascii')
        handler.send_response(200)
        handler.send_header('Content-Type', 'image/jpeg')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('Content-Length', str(len(jpeg)))
        handler.send_header('X-Still-Meta', header)
        handler.end_headers()
        handler.wfile.write(jpeg)

    def after_command(self, handler, request, response):
        self.control_preview.after_command(handler, request, response)
        frames = self.frames
        events = self.events
        if request.get('command') == 'preview.session.stop':
            result = response.get('result') or {}
            events.log('session_stop',
                       session=result.get('session_id') or
                       (request.get('params') or {}).get('session_id'),
                       state=result.get('state'))
        if request.get('command') == 'camera.mode.start':
            result = response.get('result') or {}
            events.log('mode_start', request=result.get('request_id'),
                       mode=result.get('mode'), state=result.get('state'),
                       target=result.get('target_binning'),
                       error=(response.get('error') or {}).get('code'))
        if request.get('command') == 'camera.mode.confirm':
            result = response.get('result') or {}
            events.log('mode_confirm', request=result.get('request_id'),
                       state=result.get('state'), error=result.get('error'),
                       confirmed=result.get('confirmed'))
        if request.get('command') == 'preview.session.start' and response.get('ok'):
            result = response.get('result') or {}
            if result.get('state') == 'active':
                events.log('session_start',
                           session=result.get('session_id'),
                           client=(request.get('params') or {}).get('client_id'),
                           trigger=result.get('trigger') or
                           (request.get('params') or {}).get('trigger'),
                           user_agent=(handler.headers.get('User-Agent') or '')[:160],
                           referer=(handler.headers.get('Referer') or '')[:160],
                           owner=result.get('owner'),
                           shared=result.get('shared'),
                           max_frames=result.get('max_frames'),
                           max_seconds=result.get('max_seconds'))
            if result.get('state') == 'active' and result.get('owner') is True:
                session_id = result.get('session_id')

                def stop_unattached(session_id=session_id):
                    if frames is None or frames.status()['viewers'] > 0:
                        return
                    events.log('unattached_stop', session=session_id,
                               viewers=frames.status().get('viewers'))
                    try:
                        self.exchange_fn('127.0.0.1', self.bridge_port,
                                         {'id': str(uuid.uuid4()), 'token': self.token,
                                          'command': 'preview.session.stop',
                                          'params': {'session_id': session_id}})
                    except (OSError, ValueError):
                        pass
                import threading
                threading.Timer(5.0, stop_unattached).start()


def handler_for(token, bridge_port, frames=None, artifact_directory=None, events=None):
    if events is None:
        directory = artifact_directory or (Path(__file__).resolve().parents[1] / 'artifacts')
        events = GatewayEventLog(directory, build=GATEWAY_BUILD)
    extension = ObservingExtension(token, bridge_port, frames, artifact_directory, events,
                                   _gateway_exchange)
    return core_handler_for(token, bridge_port, artifact_directory=artifact_directory,
                            events=events, build=GATEWAY_BUILD,
                            features=GATEWAY_FEATURES, edition=GATEWAY_EDITION,
                            capabilities=GATEWAY_CAPABILITIES, allowed_commands=None,
                            exchange_fn=_gateway_exchange, extension=extension)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--bridge-port', type=int, default=8765)
    parser.add_argument('--allow-lan', action='store_true')
    parser.add_argument('--preview-fps', type=float, default=12.0)
    args = parser.parse_args()
    if args.host != '127.0.0.1' and not args.allow_lan:
        parser.error('Non-loopback binding requires --allow-lan')
    if not 1 <= args.preview_fps <= 30:
        parser.error('--preview-fps must be 1..30')
    try:
        token = load_token()
    except (OSError, ValueError):
        parser.error('Set POCKETHC_TOKEN or run scripts/windows_prepare.py')
    artifact_directory = Path(__file__).resolve().parents[1] / 'artifacts'
    events = GatewayEventLog(artifact_directory, build=GATEWAY_BUILD)

    def stop_preview_session_on_idle():
        def stop_if_still_idle():
            if frames.status()['viewers'] > 0:
                return
            session_id = frames.last_session_id()
            if session_id is None:
                return
            events.log('idle_stop', session=session_id,
                       viewers=frames.status().get('viewers'))
            try:
                _gateway_exchange('127.0.0.1', args.bridge_port,
                                  {'id': str(uuid.uuid4()), 'token': token,
                                   'command': 'preview.session.stop',
                                   'params': {'session_id': session_id}})
            except (OSError, ValueError):
                pass
        import threading
        threading.Timer(1.0, stop_if_still_idle).start()

    frames = LatestFrames(bridge_capture(token, args.bridge_port, artifact_directory,
                                         _gateway_exchange),
                          fps=args.preview_fps, on_idle=stop_preview_session_on_idle)
    server = ThreadingHTTPServer((args.host, args.port),
                                 handler_for(token, args.bridge_port, frames,
                                             artifact_directory, events=events))
    events.log('gateway_start', host=args.host, port=args.port, fps=args.preview_fps,
               preview_timeout=FIRST_FRAME_TIMEOUT)
    print('Gateway listening on %s:%s' % server.server_address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        frames.stop()
        server.server_close()
