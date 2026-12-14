"""Development HTTP gateway; run on the Windows host for real hardware."""
import argparse
import base64
import json
import os
import socket
import hmac
import threading
import time
import uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from bridge.annotation import normalise_targets
from bridge.core import MAX_REQUEST, BridgeError
from bridge.config import load_token, token_matches
from bridge.catalog import query as catalog_query
from bridge.stream import LatestFrames, bridge_capture, frame_age_ms

# Report a build marker from the running process: disk hashes alone do not
# prove which handler code an already-started Gateway loaded.
GATEWAY_BUILD = 'control-panel-20261214c'
GATEWAY_FEATURES = ['shared-producer', 'nonblocking-admission', 'unique-preview-path',
                    'stale-frame-invalidation', 'same-frame-annotation-frame',
                    'annotation-browser-page', 'observing-panel', 'preview-session',
                    'calibrated-stable-geometry-overlay', 'mount-jog-lease',
                    'static-catalog', 'session-ownership', 'targeted-idle-stop',
                    'configurable-preview-schema', 'preview-stage-timings',
                    'explicit-viewing-modes', 'full-resolution-still', 'linked-sky-simulator',
                    'full-frame-binning-area', 'source-presentation-identity',
                    'publish-gating', 'cache-metrics', 'source-state',
                    'heartbeat-semantics', 'publish-latency', 'control-panel',
                    'short-login-code']


class AnnotationHTTPError(Exception):
    def __init__(self, status, code, message):
        Exception.__init__(self, message)
        self.status = status
        self.code = code


def exchange(host, port, request, timeout=5.0):
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.sendall((json.dumps(request, allow_nan=False) + '\n').encode())
        with connection.makefile('rb') as stream:
            data = stream.readline(1024 * 1024 + 1)
        if len(data) > 1024 * 1024 or not data.endswith(b'\n'):
            raise ValueError('Invalid backend response')
        return json.loads(data)


# Camera control writes can be slow on proxied cameras: a binning change may
# restart the driver preview, and restoring the full capture area can take
# another driver round-trip.  Measured on the linked Sky Simulator: 17 s for
# Binning 2 and 29.5 s for Binning 1 (including the capture-area reset), so the
# old 20 s ceiling cut off a successful switch.
CONTROL_COMMANDS = {'camera.set', 'camera.format.set', 'display.set', 'display.stretch',
                    'camera.mode.start', 'camera.mode.confirm', 'mount.jog.start'}
CONTROL_TIMEOUT = 45.0
COMMAND_TIMEOUT = 20.0


def command_timeout(command):
    if isinstance(command, str) and command in CONTROL_COMMANDS:
        return CONTROL_TIMEOUT
    return COMMAND_TIMEOUT


STILL_MAX_BYTES = 12 * 1024 * 1024
# A full-resolution still exports one displayed frame and encodes it; at
# 3840x2160 on the linked Sky Simulator this measured 5.5 s, which exceeded the
# 5 s default exchange timeout and surfaced as a 502 in the page.
STILL_TIMEOUT = 45.0

# First-frame startup budget for a new MJPEG viewer.  A single 5 s wait used
# to return 503 while SharpCap was still reconfiguring after a binning change
# or adapter reload; the page then stopped the session and showed no image.
# The wait is bounded and reports the producer's last error, not an infinite
# retry.
FIRST_FRAME_TIMEOUT = 20.0
FIRST_FRAME_POLL = 1.0


class GatewayEventLog:
    """Small JSON-lines stage log for session/stream correlation.

    Never receives tokens, request bodies or image data.  The file is capped
    and rotated once so a field session cannot grow it without bound.
    """

    def __init__(self, directory, max_bytes=512 * 1024):
        self.path = Path(directory) / 'gateway-events.log'
        self.max_bytes = max_bytes
        self.lock = threading.Lock()

    def log(self, event, **fields):
        record = {'ts_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                  'build': GATEWAY_BUILD, 'event': event}
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, (str, int, float, bool)):
                record[key] = value
            else:
                record[key] = str(value)
        line = json.dumps(record, ensure_ascii=True, separators=(',', ':'))
        with self.lock:
            try:
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    self.path.replace(self.path.with_suffix('.log.1'))
                with self.path.open('a', encoding='utf-8') as stream:
                    stream.write(line + '\n')
            except OSError:
                pass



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
    """Read one JPEG and bind it to one frame identity.

    The JPEG is produced first from one displayed frame.  The provider overlay
    is then requested with that exact frame_id.  A moved frame or a different
    calibration is reported as stale and never receives label pixels, so the
    browser cannot annotate a JPEG with another frame's mapping.
    """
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
        # The adapter already re-reads and validates the frame; this second
        # identity check keeps the HTTP transaction safe even if a caller
        # reaches a different adapter implementation.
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


def handler_for(token, bridge_port, frames=None, artifact_directory=None, events=None):
    if events is None:
        directory = artifact_directory or (Path(__file__).resolve().parents[1] / 'artifacts')
        events = GatewayEventLog(directory)

    class Handler(BaseHTTPRequestHandler):
        # Small MJPEG parts and JSON replies must not wait for Nagle.
        disable_nagle_algorithm = True

        def log_message(self, format, *args):
            pass

        def reply(self, status, body):
            data = json.dumps(body, allow_nan=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def client_allows_short_code(self):
            # The derived 6-digit code is for the local pages.  A Gateway
            # explicitly exposed with --allow-lan still requires the full
            # token from a direct non-loopback client.
            host = (self.client_address or ('',))[0]
            return host in ('127.0.0.1', '::1') or host.startswith('::ffff:127.')

        def short_code_origin_ok(self):
            # A cross-site page can POST to loopback without CORS preflight.
            # The full token resists that; a 6-digit code needs an Origin
            # check so a remote web page cannot brute-force the local server.
            headers = getattr(self, 'headers', None)
            origin = headers.get('Origin') if headers is not None else None
            if not origin:
                return True
            try:
                host = urlsplit(origin).hostname
            except ValueError:
                return False
            return host in ('127.0.0.1', 'localhost', '::1')

        def credential_ok(self, candidate):
            if not isinstance(candidate, str):
                return False
            if hmac.compare_digest(candidate.encode('utf-8'), token.encode('utf-8')):
                return True
            return (self.client_allows_short_code() and self.short_code_origin_ok()
                    and token_matches(candidate, token))

        def authorized(self):
            header = self.headers.get('Authorization', '')
            if not header.startswith('Bearer '):
                return False
            return self.credential_ok(header[7:])

        def serve_page(self, filename, error):
            path = Path(__file__).resolve().with_name(filename)
            try:
                data = path.read_bytes()
            except OSError:
                return self.reply(404, {'error': error})
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def serve_annotation_page(self):
            return self.serve_page('live_annotation.html', 'Annotation page is not installed')

        def serve_observing_page(self):
            return self.serve_page('observing_panel.html', 'Observing panel is not installed')

        def serve_control_page(self):
            return self.serve_page('control_panel.html', 'Control panel is not installed')

        def do_GET(self):
            if self.path == '/health':
                return self.reply(200, {'gateway': 'up', 'build': GATEWAY_BUILD,
                                        'features': GATEWAY_FEATURES})
            if self.path in ('/annotation', '/annotation/'):
                return self.serve_annotation_page()
            if self.path in ('/observing', '/observing/'):
                return self.serve_observing_page()
            if self.path in ('/control', '/control/'):
                return self.serve_control_page()
            if self.path not in ('/api/preview.jpg', '/api/preview.mjpeg', '/api/preview/status'):
                return self.reply(404, {'error': 'Not found'})
            if not self.authorized():
                return self.reply(401, {'error': 'Unauthorized'})
            if frames is None:
                return self.reply(503, {'error': 'Preview is not configured'})
            if self.path == '/api/preview/status':
                body = frames.status()
                body['gateway_build'] = GATEWAY_BUILD
                return self.reply(200, body)
            self.connection.settimeout(3)
            try:
                with frames.subscribe():
                    started = time.monotonic()
                    waited_ms = 0
                    events.log('viewer_attach', path=self.path,
                               viewers=frames.status().get('viewers'))
                    item = frames.wait(timeout=5)
                    if self.path == '/api/preview.mjpeg':
                        # Give SharpCap a bounded window to deliver the first
                        # frame after a session start, reload or geometry
                        # change.  Keep polling so a transient producer error
                        # does not immediately close a healthy stream.
                        while item is None and not frames.closed:
                            elapsed = time.monotonic() - started
                            if elapsed >= FIRST_FRAME_TIMEOUT:
                                break
                            item = frames.wait(timeout=min(FIRST_FRAME_POLL,
                                                           FIRST_FRAME_TIMEOUT - elapsed))
                    if item is None:
                        waited_ms = int(round((time.monotonic() - started) * 1000))
                        producer_error = frames.failure()
                        events.log('first_frame_timeout', path=self.path,
                                   waited_ms=waited_ms,
                                   viewers=frames.status().get('viewers'),
                                   producer_error=producer_error)
                        return self.reply(503, {
                            'error': 'No preview frame available',
                            'code': 'first_frame_timeout',
                            'waited_ms': waited_ms,
                            'producer_error': producer_error})
                    sequence, (jpeg, metadata, published) = item
                    waited_ms = int(round((time.monotonic() - started) * 1000))
                    events.log('first_frame', path=self.path, waited_ms=waited_ms,
                               sequence=sequence,
                               session=metadata.get('preview_session_id'))
                    if self.path == '/api/preview.jpg':
                        self.send_response(200)
                        self.send_header('Content-Type', 'image/jpeg')
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('Content-Length', str(len(jpeg)))
                        self.end_headers()
                        self.wfile.write(jpeg)
                        return
                    self.send_response(200)
                    # WebKit (Safari and iOS Chrome) cancels fetch() bodies
                    # labelled multipart/x-mixed-replace, even though the page
                    # parses the --frame boundaries itself.  A generic binary
                    # type streams correctly in Chromium and WebKit.
                    self.send_header('Content-Type', 'application/octet-stream')
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    heartbeat = False
                    while not frames.closed:
                        # A failed capture invalidates the cached frame.  Close
                        # the stream instead of replaying a stale image as if
                        # it were live (heartbeats are only for a valid frame).
                        if frames.failure() is not None:
                            events.log('stream_closed', reason='producer_error',
                                       error=frames.failure())
                            return
                        # Repeat the latest image as a heartbeat for static or
                        # long exposures.  A heartbeat is not a new frame and
                        # must not replay the last part's X-New-Frame=1 or
                        # X-Presentation-Changed=1 flags.  The current image
                        # age/state are recomputed for every part.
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
                        # X-Sequence is the publish/transport sequence: it
                        # advances for a new source frame OR a presentation
                        # refresh.  X-Source-Sequence advances only for a new
                        # acquisition; the browser must use that for camera
                        # FPS.  Heartbeats repeat all of these headers.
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
                            # Same image, same sequences: this part only proves
                            # the stream is alive.  It is deliberately marked
                            # so a client cannot count it as a new frame.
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
                        self.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                                         str(len(jpeg)).encode() + b'\r\n' + sequence_header +
                                         age_header + camera_header + b'\r\n' + jpeg + b'\r\n')
                        self.wfile.flush()
                        heartbeat = True
                        item = frames.wait(after=sequence, timeout=2)
                        if item is not None:
                            heartbeat = False
                            sequence, (jpeg, metadata, published) = item
            except RuntimeError:
                self.reply(429, {'error': 'Preview viewer limit reached'})
            except (OSError, TimeoutError):
                return

        def handle_annotation_frame(self):
            if not self.authorized():
                return self.reply(401, {'error': 'Unauthorized'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_REQUEST:
                    return self.reply(413, {'error': 'Invalid request size'})
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict) or not isinstance(request.get('targets', []), list):
                    return self.reply(400, {'error': 'targets must be a list'})
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'Invalid JSON'})
            try:
                result = capture_annotation_frame(token, bridge_port, request.get('targets', []),
                                                   artifact_directory)
            except BridgeError as error:
                return self.reply(400, {'error': str(error), 'code': error.code})
            except AnnotationHTTPError as error:
                return self.reply(error.status, {'error': str(error), 'code': error.code})
            except Exception:
                return self.reply(502, {'error': 'Annotation capture failed'})
            return self.reply(200, result)

        def handle_still(self):
            # Drain the small request body before replying.  Closing a Windows
            # socket with unread request bytes turns the 401/413 response into
            # a TCP reset for the client.
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length < 0 or length > MAX_REQUEST:
                    return self.reply(413, {'error': 'Invalid request size'})
                raw = self.rfile.read(length) if length else b''
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'Invalid request'})
            if not self.authorized():
                return self.reply(401, {'error': 'Unauthorized'})
            try:
                if raw:
                    request = json.loads(raw)
                    if not isinstance(request, dict) or request:
                        return self.reply(400, {'error': 'Still takes an empty JSON object'})
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'Invalid JSON'})
            if frames is None:
                return self.reply(503, {'error': 'Preview is not configured'})
            # A still is a deliberate pause of the live producer.  The page
            # stops its finite session first; repeating that stop here keeps
            # the backend safe even if a viewer connection is still winding
            # down.  The adapter refuses an active session, and export_lock
            # serializes any in-flight frame, so no second producer is added.
            try:
                exchange('127.0.0.1', bridge_port,
                         {'id': str(uuid.uuid4()), 'token': token,
                          'command': 'preview.session.stop', 'params': {}})
            except (OSError, ValueError):
                pass
            response = None
            for attempt in range(12):
                try:
                    response = exchange('127.0.0.1', bridge_port,
                                        {'id': str(uuid.uuid4()), 'token': token,
                                         'command': 'preview.still', 'params': {}},
                                        timeout=STILL_TIMEOUT)
                except (OSError, ValueError):
                    return self.reply(502, {'error': 'Bridge unavailable or invalid response'})
                if response.get('ok'):
                    break
                code = (response.get('error') or {}).get('code')
                if code in ('busy', 'preview_session_active') and attempt < 11:
                    time.sleep(0.30)
                    continue
                status = 409 if code == 'preview_session_active' else 503
                return self.reply(status, response.get('error') or {'error': 'Still capture failed'})
            if not response or not response.get('ok'):
                return self.reply(503, {'error': 'Still capture failed'})
            snapshot = response.get('result') or {}
            try:
                jpeg = _read_jpeg(snapshot.get('path'), artifact_directory,
                                  max_bytes=STILL_MAX_BYTES)
            except AnnotationHTTPError as error:
                return self.reply(error.status, {'error': str(error)})
            if snapshot.get('jpeg_bytes') is not None and int(snapshot['jpeg_bytes']) != len(jpeg):
                return self.reply(502, {'error': 'Still JPEG length does not match metadata'})
            meta = {key: snapshot.get(key) for key in (
                'camera', 'frame_index', 'frame_end_utc', 'frame_age_ms', 'exposure_ms',
                'binning', 'width', 'height', 'camera_frame_size', 'saved_image_size',
                'output_size', 'jpeg_bytes', 'full_resolution', 'captured_utc',
                'frame_id', 'frame_binding', 'max_edge', 'jpeg_quality')}
            meta['still'] = True
            header = base64.b64encode(json.dumps(meta, separators=(',', ':'),
                                                 ensure_ascii=False).encode('utf-8')).decode('ascii')
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(jpeg)))
            self.send_header('X-Still-Meta', header)
            self.end_headers()
            self.wfile.write(jpeg)

        def do_POST(self):
            self.connection.settimeout(15)
            if self.path == '/api/preview/still':
                return self.handle_still()
            if self.path == '/api/annotation/frame':
                return self.handle_annotation_frame()
            if self.path != '/api/command':
                return self.reply(404, {'error': 'Not found'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_REQUEST:
                    return self.reply(413, {'error': 'Invalid request size'})
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict) or not self.credential_ok(request.get('token')):
                    return self.reply(401, {'error': 'Unauthorized'})
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'Invalid JSON'})
            if request.get('command') == 'catalog.query':
                # The static catalog is local to the Gateway.  Serving it
                # here keeps Hipparcos/OpenNGC loading and search out of the
                # SharpCap adapter process.
                request_id = request.get('id')
                try:
                    params = request.get('params', {})
                    if not isinstance(params, dict):
                        raise BridgeError('invalid_params', 'params must be an object')
                    result = catalog_query(params)
                    response = {'id': request_id, 'ok': True, 'result': result}
                except BridgeError as error:
                    response = {'id': request_id, 'ok': False,
                                'error': {'code': error.code, 'message': str(error)}}
                except Exception:
                    response = {'id': request_id, 'ok': False,
                                'error': {'code': 'backend_error',
                                          'message': 'Backend operation failed; inspect local console'}}
                return self.reply(200, response)
            try:
                # A 4K preview frame can occupy the SharpCap dispatch queue
                # briefly; control commands get a longer budget than snapshots.
                forward = dict(request)
                # The browser may have authenticated with the derived short
                # code; the adapter only accepts the full token.
                forward['token'] = token
                response = exchange('127.0.0.1', bridge_port, forward,
                                    timeout=command_timeout(request.get('command')))
            except (OSError, ValueError):
                return self.reply(502, {'error': 'Bridge unavailable or invalid response'})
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
                               user_agent=(self.headers.get('User-Agent') or '')[:160],
                               referer=(self.headers.get('Referer') or '')[:160],
                               owner=result.get('owner'),
                               shared=result.get('shared'),
                               max_frames=result.get('max_frames'),
                               max_seconds=result.get('max_seconds'))
                if result.get('state') == 'active' and result.get('owner') is True:
                    session_id = result.get('session_id')
                    # A page can request a session and then fail before its
                    # MJPEG fetch attaches.  Stop that never-attached session
                    # after a short grace; the id check prevents stopping a
                    # newer session.
                    def stop_unattached(session_id=session_id):
                        if frames is None or frames.status()['viewers'] > 0:
                            return
                        events.log('unattached_stop', session=session_id,
                                   viewers=frames.status().get('viewers'))
                        try:
                            exchange('127.0.0.1', bridge_port,
                                     {'id': str(uuid.uuid4()), 'token': token,
                                      'command': 'preview.session.stop',
                                      'params': {'session_id': session_id}})
                        except (OSError, ValueError):
                            pass
                    threading.Timer(5.0, stop_unattached).start()
            self.reply(200, response)
    return Handler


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
        parser.error('Set SHARPCAP_BRIDGE_TOKEN or run scripts/windows_prepare.py')
    artifact_directory = Path(__file__).resolve().parents[1] / 'artifacts'
    events = GatewayEventLog(artifact_directory)

    def stop_preview_session_on_idle():
        # A reload can abort the old stream and start a new session almost
        # immediately.  Re-check after a short grace period so the old
        # viewer's departure cannot stop the new page's session.
        def stop_if_still_idle():
            if frames.status()['viewers'] > 0:
                return
            session_id = frames.last_session_id()
            if session_id is None:
                # No frame was ever published; leave the finite session to
                # expire rather than stopping an unrelated newer session.
                return
            events.log('idle_stop', session=session_id,
                       viewers=frames.status().get('viewers'))
            try:
                exchange('127.0.0.1', args.bridge_port,
                         {'id': str(uuid.uuid4()), 'token': token,
                          'command': 'preview.session.stop',
                          'params': {'session_id': session_id}})
            except (OSError, ValueError):
                pass
        threading.Timer(1.0, stop_if_still_idle).start()

    frames = LatestFrames(bridge_capture(token, args.bridge_port, artifact_directory, exchange),
                          fps=args.preview_fps, on_idle=stop_preview_session_on_idle)
    server = ThreadingHTTPServer((args.host, args.port),
                                 handler_for(token, args.bridge_port, frames, artifact_directory,
                                             events=events))
    events.log('gateway_start', host=args.host, port=args.port, fps=args.preview_fps,
               preview_timeout=FIRST_FRAME_TIMEOUT)
    print('Gateway listening on %s:%s' % server.server_address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        frames.stop()
        server.server_close()
