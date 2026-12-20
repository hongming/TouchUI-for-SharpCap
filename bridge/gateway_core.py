"""Shared HTTP gateway core for the Control surface.

Handles authentication, the no-image /control page, local catalog queries,
generic command forwarding with an explicit allowlist, UI language preference
and health reporting.  Observing routes, preview frames and image endpoints
are supplied only by an explicit extension object; the public Control entry
passes no extension.
"""
import json
import math
import socket
import hmac
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from bridge.core import MAX_REQUEST, BridgeError
from bridge.config import (canonical_ui_language, load_ui_language,
                           save_ui_language, token_matches)
from bridge.catalog import KINDS as STATIC_CATALOG_KINDS
from bridge.catalog import query as catalog_query
from bridge.mount import GOTO_MIN_ALTITUDE_DEG, MAX_VISIBILITY_TARGETS


class GatewayHTTPServer(ThreadingHTTPServer):
    # The browser opens several parallel command requests for one snapshot
    # refresh (camera, mount, display, capture status...).  The stdlib
    # ThreadingHTTPServer default listen backlog of 5 can drop connections
    # from one browser origin when the burst reaches its connection limit.
    request_queue_size = 64
    daemon_threads = True

# Camera control writes can be slow on proxied cameras: a binning change may
# restart the driver preview, and restoring the full capture area can take
# another driver round-trip.  Measured on the linked Sky Simulator: 17 s for
# Binning 2 and 29.5 s for Binning 1 (including the capture-area reset), so the
# old 20 s ceiling cut off a successful switch.
CONTROL_COMMANDS = {'camera.set', 'camera.format.set', 'camera.output_format.set',
                    'camera.capture.still', 'camera.capture.cancel',
                    'camera.recording.start', 'camera.recording.stop',
                    'camera.select', 'camera.thermal.set', 'display.set', 'display.stretch',
                    'focuser.move', 'livestack.action', 'livestack.save',
                    'camera.mode.start', 'camera.mode.confirm',
                    'mount.jog.start', 'scope.live_view.restore'}
CONTROL_TIMEOUT = 45.0
COMMAND_TIMEOUT = 20.0


def command_timeout(command):
    if isinstance(command, str) and command in CONTROL_COMMANDS:
        return CONTROL_TIMEOUT
    return COMMAND_TIMEOUT


def exchange(host, port, request, timeout=5.0):
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.sendall((json.dumps(request, allow_nan=False) + '\n').encode())
        with connection.makefile('rb') as stream:
            data = stream.readline(1024 * 1024 + 1)
        if len(data) > 1024 * 1024 or not data.endswith(b'\n'):
            raise ValueError('Invalid backend response')
        return json.loads(data)


def _catalog_visibility(result, token, bridge_port, exchange_impl, timeout):
    """Attach read-only mount-limited altitude predictions to catalog targets.

    The adapter computes each altitude with SharpCap's J2000->mount-epoch
    conversion and the same site/sidereal time as GoTo preflight.  Large
    direct lists are sent to mount.status in bounded batches so each bridge
    request and response stays below transport limits.  If that context is
    unavailable every target is explicitly marked unselectable.
    """
    targets = result.get('targets')
    if not isinstance(targets, list):
        targets = []
    threshold = float(GOTO_MIN_ALTITUDE_DEG)

    def mark_unavailable(error):
        for target in targets:
            if isinstance(target, dict):
                target['altitude_deg'] = None
                target['minimum_altitude_deg'] = threshold
                target['above_min_altitude'] = False
        result['visibility'] = {
            'available': False, 'minimum_altitude_deg': threshold,
            'error': error}
        return result

    for target in targets:
        if isinstance(target, dict):
            target['altitude_deg'] = None
            target['minimum_altitude_deg'] = threshold
            target['above_min_altitude'] = False
    requested = []
    index_map = []
    for index, target in enumerate(targets):
        if not isinstance(target, dict):
            continue
        ra = target.get('ra_deg')
        dec = target.get('dec_deg')
        if (isinstance(ra, bool) or isinstance(dec, bool) or
                not isinstance(ra, (int, float)) or not isinstance(dec, (int, float))):
            continue
        ra, dec = float(ra), float(dec)
        if not math.isfinite(ra) or not math.isfinite(dec):
            continue
        if not 0.0 <= ra < 360.0 or not -90.0 <= dec <= 90.0:
            continue
        target_id = target.get('id') if isinstance(target.get('id'), str) else None
        requested.append({'id': target_id, 'ra_hours': ra / 15.0, 'dec_deg': dec})
        index_map.append(index)
    if not requested:
        return mark_unavailable({'code': 'visibility_unavailable',
                                 'message': 'No valid target coordinates for altitude prediction'})
    visibility_meta = None
    collected = []
    batch_size = max(1, int(MAX_VISIBILITY_TARGETS))
    for start in range(0, len(requested), batch_size):
        batch = requested[start:start + batch_size]
        try:
            response = exchange_impl(
                '127.0.0.1', bridge_port,
                {'id': 'catalog-visibility-%d-%d' % (time.time_ns(), start),
                 'token': token, 'command': 'mount.status',
                 'params': {'visibility_targets': batch}},
                timeout=timeout)
        except (OSError, ValueError):
            return mark_unavailable({'code': 'bridge_unavailable',
                                     'message': 'Mount visibility context is unavailable'})
        if not isinstance(response, dict) or not response.get('ok'):
            error = response.get('error') if isinstance(response, dict) else None
            return mark_unavailable(error or {'code': 'visibility_unavailable',
                                              'message': 'Mount visibility request failed'})
        mount_result = response.get('result') or {}
        visibility = mount_result.get('visibility') if isinstance(mount_result, dict) else None
        if not isinstance(visibility, dict):
            return mark_unavailable({'code': 'visibility_unavailable',
                                     'message': 'Mount visibility data is unavailable'})
        if not visibility.get('available'):
            return mark_unavailable(visibility.get('error') or {
                'code': 'site_unavailable',
                'message': 'Mount site or sidereal time is unavailable'})
        if visibility_meta is None:
            threshold = visibility.get('minimum_altitude_deg', threshold)
            visibility_meta = {
                'available': True,
                'minimum_altitude_deg': threshold,
                'latitude_deg': visibility.get('latitude_deg'),
                'longitude_deg': visibility.get('longitude_deg'),
                'sidereal_time_hours': visibility.get('sidereal_time_hours'),
                'site_source': visibility.get('site_source'),
                'sidereal_time_source': visibility.get('sidereal_time_source'),
            }
        items = visibility.get('targets') or []
        if not isinstance(items, list) or len(items) != len(batch):
            return mark_unavailable({'code': 'visibility_unavailable',
                                     'message': 'Mount visibility response was incomplete'})
        collected.extend(items)
    for position, index in enumerate(index_map):
        item = collected[position] if position < len(collected) and isinstance(collected[position], dict) else None
        target = targets[index]
        altitude = item.get('altitude_deg') if item else None
        if (isinstance(altitude, (int, float)) and not isinstance(altitude, bool) and
                math.isfinite(float(altitude))):
            target['altitude_deg'] = float(altitude)
            target['minimum_altitude_deg'] = item.get('minimum_altitude_deg', threshold)
            target['above_min_altitude'] = bool(item.get('above_min_altitude'))
        else:
            target['altitude_deg'] = None
            target['minimum_altitude_deg'] = threshold
            target['above_min_altitude'] = False
    result['visibility'] = visibility_meta
    return result


class GatewayEventLog:
    """Small JSON-lines stage log; never receives tokens or image data."""

    def __init__(self, directory, max_bytes=512 * 1024, build='unknown'):
        self.path = Path(directory) / 'gateway-events.log'
        self.max_bytes = max_bytes
        self.build = build
        self.lock = threading.Lock()

    def log(self, event, **fields):
        record = {'ts_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                  'build': self.build, 'event': event}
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


def handler_for(token, bridge_port, artifact_directory=None, events=None, *,
                build='unknown', features=(), edition=None, capabilities=None,
                allowed_commands=None, exchange_fn=None, extension=None,
                default_directory=None, allow_lan=False, pairing_manager=None,
                local_login_manager=None):
    if events is None:
        directory = artifact_directory or default_directory or (
            Path(__file__).resolve().parents[1] / 'artifacts')
        events = GatewayEventLog(directory, build=build)
    exchange_impl = exchange if exchange_fn is None else exchange_fn
    feature_list = list(features)
    capability_map = None if capabilities is None else dict(capabilities)
    allowed = None if allowed_commands is None else frozenset(allowed_commands)
    lan_enabled = bool(allow_lan)

    class Handler(BaseHTTPRequestHandler):
        # Small replies must not wait for Nagle.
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

        def client_is_loopback(self):
            host = (self.client_address or ('',))[0]
            return (host in ('127.0.0.1', '::1') or
                    host.startswith('::ffff:127.'))

        def client_allows_short_code(self):
            return self.client_is_loopback()

        def same_origin_ok(self):
            origin = self.headers.get('Origin') if getattr(self, 'headers', None) else None
            if not origin:
                return True
            try:
                origin_parts = urlsplit(origin)
                host = self.headers.get('Host') or ''
                return bool(host) and origin_parts.netloc.lower() == host.lower()
            except ValueError:
                return False

        def full_token_authorized(self):
            header = self.headers.get('Authorization', '')
            if not header.startswith('Bearer '):
                return False
            candidate = header[7:]
            try:
                return hmac.compare_digest(candidate.encode('utf-8'),
                                           token.encode('utf-8'))
            except Exception:
                return False

        def short_code_origin_ok(self):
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
            try:
                if hmac.compare_digest(candidate.encode('utf-8'), token.encode('utf-8')):
                    return True
            except Exception:
                return False
            if (lan_enabled and pairing_manager is not None and
                    pairing_manager.session_valid(candidate)):
                return True
            if (local_login_manager is not None and self.client_is_loopback() and
                    local_login_manager.session_valid(candidate)):
                return True
            return (self.client_allows_short_code() and self.short_code_origin_ok()
                    and token_matches(candidate, token))

        def handle_pair_create(self):
            if not lan_enabled or pairing_manager is None:
                return self.reply(403, {'ok': False, 'code': 'lan_disabled',
                                        'error': 'LAN pairing is not enabled'})
            if not self.client_is_loopback():
                return self.reply(403, {'ok': False, 'code': 'loopback_required',
                                        'error': 'Pairing codes can only be created locally'})
            if not self.same_origin_ok():
                return self.reply(403, {'ok': False, 'code': 'cross_origin',
                                        'error': 'Cross-origin pairing creation refused'})
            if not self.full_token_authorized():
                return self.reply(401, {'ok': False, 'error': 'Unauthorized'})
            issued = pairing_manager.issue()
            events.log('pairing_code_issued', expires_in=issued['expires_in'])
            return self.reply(200, {'ok': True, 'pairing_token': issued['pairing_token'],
                                    'expires_in': issued['expires_in'],
                                    'flow_id': issued.get('flow_id')})

        def handle_pair_status(self):
            # Only the local launcher with the full long-term credential may
            # read pairing flow state; temporary LAN sessions and the 6-digit
            # local code are deliberately rejected.  The query carries only
            # an opaque non-secret flow id, never the pairing code.
            if not self.client_is_loopback():
                return self.reply(403, {'ok': False, 'code': 'loopback_required',
                                        'error': 'Pairing status is local only'})
            if not self.same_origin_ok():
                return self.reply(403, {'ok': False, 'code': 'cross_origin',
                                        'error': 'Cross-origin pairing status refused'})
            if not self.full_token_authorized():
                return self.reply(401, {'ok': False, 'error': 'Unauthorized'})
            if pairing_manager is None or not lan_enabled:
                return self.reply(403, {'ok': False, 'code': 'lan_disabled',
                                        'error': 'LAN pairing is not enabled'})
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query, keep_blank_values=True)
            flow_values = query.get('flow_id') or []
            if len(flow_values) != 1:
                return self.reply(400, {'ok': False, 'code': 'invalid_flow_id',
                                        'error': 'flow_id is required'})
            status = pairing_manager.flow_status(flow_values[0])
            if status.get('state') == 'unknown':
                return self.reply(404, {'ok': False, 'code': 'pairing_unknown',
                                        'state': 'unknown'})
            events.log('pairing_status_checked', state=status.get('state'))
            return self.reply(200, {'ok': True, 'state': status.get('state'),
                                    'flow_id': status.get('flow_id'),
                                    'expires_in': status.get('expires_in')})

        def handle_local_login_create(self):
            if local_login_manager is None:
                return self.reply(403, {'ok': False, 'code': 'local_login_disabled',
                                        'error': 'Local automatic login is not available'})
            if not self.client_is_loopback():
                return self.reply(403, {'ok': False, 'code': 'loopback_required',
                                        'error': 'Local login codes can only be created locally'})
            if not self.same_origin_ok():
                return self.reply(403, {'ok': False, 'code': 'cross_origin',
                                        'error': 'Cross-origin local login creation refused'})
            if not self.full_token_authorized():
                return self.reply(401, {'ok': False, 'error': 'Unauthorized'})
            issued = local_login_manager.issue()
            events.log('local_login_code_issued', expires_in=issued['expires_in'])
            return self.reply(200, {'ok': True, 'login_token': issued['pairing_token'],
                                    'expires_in': issued['expires_in']})

        def handle_local_login_redeem(self):
            if local_login_manager is None:
                return self.reply(403, {'ok': False, 'code': 'local_login_disabled',
                                        'error': 'Local automatic login is not available'})
            if not self.client_is_loopback():
                return self.reply(403, {'ok': False, 'code': 'loopback_required',
                                        'error': 'Local login is loopback-only'})
            if not self.same_origin_ok():
                return self.reply(403, {'ok': False, 'code': 'cross_origin',
                                        'error': 'Cross-origin local login refused'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096:
                    return self.reply(413, {'ok': False, 'error': 'Invalid request size'})
                request = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(request, dict):
                    raise ValueError('Request must be an object')
            except (ValueError, UnicodeError):
                return self.reply(400, {'ok': False, 'error': 'Invalid JSON'})
            redeemed = local_login_manager.redeem(request.get('login_token'))
            if redeemed is None:
                events.log('local_login_failed')
                return self.reply(401, {'ok': False, 'error': {
                    'code': 'local_login_invalid',
                    'message': 'Local login code is invalid or expired'}})
            events.log('local_login_redeemed', expires_in=redeemed['expires_in'])
            return self.reply(200, {'ok': True,
                                    'session_token': redeemed['session_token'],
                                    'expires_in': redeemed['expires_in']})

        def handle_pair_redeem(self):
            if not lan_enabled or pairing_manager is None:
                return self.reply(403, {'ok': False, 'code': 'lan_disabled',
                                        'error': 'LAN pairing is not enabled'})
            if not self.same_origin_ok():
                return self.reply(403, {'ok': False, 'code': 'cross_origin',
                                        'error': 'Cross-origin pairing refused'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096:
                    return self.reply(413, {'ok': False, 'error': 'Invalid request size'})
                request = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(request, dict):
                    raise ValueError('Request must be an object')
            except (ValueError, UnicodeError):
                return self.reply(400, {'ok': False, 'error': 'Invalid JSON'})
            redeemed = pairing_manager.redeem(request.get('pairing_token'))
            if redeemed is None:
                events.log('pairing_failed')
                return self.reply(401, {'ok': False,
                                        'error': {'code': 'pairing_invalid',
                                                  'message': 'Pairing code is invalid or expired'}})
            events.log('pairing_redeemed', expires_in=redeemed['expires_in'])
            return self.reply(200, {'ok': True, 'session_token': redeemed['session_token'],
                                    'expires_in': redeemed['expires_in']})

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
            language = load_ui_language()
            marker = b'<html lang="zh-CN" data-ui-language="zh-CN">'
            if marker in data:
                tag = ('<html lang="%s" data-ui-language="%s">' % (language, language))
                data = data.replace(marker, tag.encode('ascii'), 1)
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def serve_control_page(self):
            return self.serve_page('control_panel.html', 'Control panel is not installed')

        def do_GET(self):
            if self.path.startswith('/api/pair/status'):
                return self.handle_pair_status()
            if self.path == '/health':
                body = {'gateway': 'up', 'build': build, 'features': feature_list}
                if edition is not None:
                    body['edition'] = edition
                if capability_map is not None:
                    body['capabilities'] = capability_map
                body['lan_enabled'] = lan_enabled
                return self.reply(200, body)
            if self.path in ('/control', '/control/'):
                return self.serve_control_page()
            if extension is not None and extension.handle_get(self, self.path):
                return
            if self.path == '/api/ui-language':
                return self.reply(200, {'language': load_ui_language()})
            return self.reply(404, {'error': 'Not found'})

        def ui_language_origin_ok(self):
            return self.same_origin_ok()

        def handle_ui_language(self):
            if not self.ui_language_origin_ok():
                return self.reply(403, {'error': 'Cross-origin preference write refused'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096:
                    return self.reply(413, {'error': 'Invalid request size'})
                request = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(request, dict):
                    raise ValueError('Request must be an object')
            except (ValueError, UnicodeError):
                return self.reply(400, {'error': 'Invalid JSON'})
            language = canonical_ui_language(request.get('language'))
            if language is None:
                return self.reply(400, {'error': 'Unsupported UI language',
                                        'code': 'invalid_language'})
            try:
                save_ui_language(language)
            except (OSError, ValueError):
                return self.reply(500, {'error': 'Could not save UI language'})
            events.log('ui_language', language=language)
            return self.reply(200, {'ok': True, 'language': language})

        def do_POST(self):
            self.connection.settimeout(15)
            if self.path == '/api/local/create':
                return self.handle_local_login_create()
            if self.path == '/api/local/redeem':
                return self.handle_local_login_redeem()
            if self.path == '/api/pair/create':
                return self.handle_pair_create()
            if self.path == '/api/pair/redeem':
                return self.handle_pair_redeem()
            if extension is not None and extension.handle_post(self, self.path):
                return
            if self.path == '/api/ui-language':
                return self.handle_ui_language()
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
            request_id = request.get('id')
            command = request.get('command')
            if not isinstance(command, str):
                return self.reply(200, {'id': request_id, 'ok': False,
                                        'error': {'code': 'invalid_request',
                                                  'message': 'command must be a string'}})
            if allowed is not None and command not in allowed:
                return self.reply(200, {'id': request_id, 'ok': False,
                                        'error': {'code': 'unknown_command',
                                                  'message': 'Command is not allowed'}})
            if command == 'catalog.query':
                # Static catalog data stay local to the Gateway; Solar System
                # targets are read from SharpCap's public Catalog API on demand.
                try:
                    params = request.get('params', {})
                    if not isinstance(params, dict):
                        raise BridgeError('invalid_params', 'params must be an object')
                    kinds = params.get('kinds')
                    if kinds is not None:
                        if not isinstance(kinds, list) or not kinds:
                            raise BridgeError('invalid_params',
                                              'kinds must contain catalog kinds')
                        unknown = [kind for kind in kinds
                                   if kind not in STATIC_CATALOG_KINDS and
                                   kind != 'solar-system']
                        if unknown:
                            raise BridgeError('invalid_params',
                                              'kinds must contain messier, deep-sky, '
                                              'star and/or solar-system')
                    with_altitude = params.get('with_altitude', False)
                    if not isinstance(with_altitude, bool):
                        raise BridgeError('invalid_params', 'with_altitude must be a boolean')
                    base_params = {key: value for key, value in params.items()
                                   if key != 'with_altitude'}
                    has_center = any(name in params for name in
                                     ('ra_deg', 'dec_deg', 'radius_deg'))
                    explicit_solar = isinstance(kinds, list) and 'solar-system' in kinds
                    implicit_solar = (kinds is None and not has_center and
                                      bool(str(base_params.get('q', '')).strip()))
                    solar_wanted = explicit_solar or implicit_solar
                    if not solar_wanted:
                        result = catalog_query(base_params)
                        if with_altitude:
                            _catalog_visibility(result, token, bridge_port, exchange_impl,
                                                command_timeout(command))
                        response = {'id': request_id, 'ok': True, 'result': result}
                    else:
                        static_wanted = (kinds is None or
                                         any(kind in STATIC_CATALOG_KINDS for kind in kinds))
                        solar_params = {key: value for key, value in params.items()
                                        if key in ('q', 'id', 'limit')}
                        solar_params['kinds'] = ['solar-system']
                        if not static_wanted:
                            forward = {'id': request_id, 'token': token,
                                       'command': 'catalog.query',
                                       'params': solar_params}
                            response = exchange_impl('127.0.0.1', bridge_port, forward,
                                                     timeout=command_timeout(command))
                            if (with_altitude and isinstance(response, dict) and
                                    response.get('ok') and
                                    isinstance(response.get('result'), dict)):
                                _catalog_visibility(response['result'], token, bridge_port,
                                                    exchange_impl,
                                                    command_timeout(command))
                        else:
                            if kinds is None:
                                static_params = base_params
                            else:
                                static_params = {key: value for key, value in params.items()
                                                 if key != 'with_altitude'}
                                static_params['kinds'] = [
                                    kind for kind in kinds if kind in STATIC_CATALOG_KINDS]
                            result = catalog_query(static_params)
                            solar_response = None
                            try:
                                forward = {'id': request_id, 'token': token,
                                           'command': 'catalog.query',
                                           'params': solar_params}
                                solar_response = exchange_impl(
                                    '127.0.0.1', bridge_port, forward,
                                    timeout=command_timeout(command))
                            except (OSError, ValueError):
                                solar_response = None
                            merged = list(result.get('targets', []))
                            if solar_response and solar_response.get('ok'):
                                solar_result = solar_response.get('result') or {}
                                merged.extend(solar_result.get('targets', []))
                                result['dynamic_position_time_utc'] = solar_result.get(
                                    'position_time_utc')
                            elif solar_response is not None:
                                result['dynamic_error'] = solar_response.get('error') or {
                                    'code': 'backend_error',
                                    'message': 'Solar System catalog query failed'}
                            else:
                                result['dynamic_error'] = {
                                    'code': 'bridge_unavailable',
                                    'message': 'Solar System catalog query unavailable'}
                            limit = params.get('limit', 40)
                            if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
                                merged = merged[:limit]
                            result['targets'] = merged
                            result['count'] = len(merged)
                            if with_altitude:
                                _catalog_visibility(result, token, bridge_port, exchange_impl,
                                                    command_timeout(command))
                            response = {'id': request_id, 'ok': True, 'result': result}
                except BridgeError as error:
                    response = {'id': request_id, 'ok': False,
                                'error': {'code': error.code, 'message': str(error)}}
                except (OSError, ValueError):
                    return self.reply(502, {'error': 'Bridge unavailable or invalid response'})
                except Exception:
                    response = {'id': request_id, 'ok': False,
                                'error': {'code': 'backend_error',
                                          'message': 'Backend operation failed; inspect local console'}}
                return self.reply(200, response)
            try:
                forward = dict(request)
                forward['token'] = token
                response = exchange_impl('127.0.0.1', bridge_port, forward,
                                         timeout=command_timeout(command))
            except (OSError, ValueError):
                return self.reply(502, {'error': 'Bridge unavailable or invalid response'})
            if extension is not None:
                extension.after_command(self, request, response)
            return self.reply(200, response)

    return Handler
