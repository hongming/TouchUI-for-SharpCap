"""Public Control-only HTTP Gateway entry.

Assembles the shared gateway core with the Control command allowlist and the
minimal read-only live preview extension.  No Observing page, annotation
page/endpoint, internal preview.* command, MJPEG route or shared frame
producer is registered or imported.
"""
import argparse
from pathlib import Path

from bridge.config import load_token
from bridge.control_api import CONTROL_ALLOWED_COMMANDS
from bridge.control_preview import ControlLivePreviewHTTPExtension
from bridge.edition import PRODUCT_NAME, TOKEN_ENV_VAR
from bridge.pairing import LOCAL_LOGIN_CODE_TTL, PairingManager
from bridge.gateway_core import GatewayEventLog, GatewayHTTPServer, exchange
from bridge.gateway_core import handler_for as core_handler_for

GATEWAY_BUILD = 'touchui-control-20261220g'
GATEWAY_EDITION = 'control'
GATEWAY_CAPABILITIES = {'control': True, 'observing': False}
GATEWAY_FEATURES = ['control-panel', 'static-catalog', 'solar-system-catalog', 'catalog-altitude', 'catalog-numbered-lists',
                    'short-login-code', 'i18n-ui', 'control-only', 'mount-jog-lease', 'live-preview',
                    'lan-pairing', 'pairing-status', 'local-auto-login',
                    'live-stacking']


def _public_exchange(host, port, request, timeout=None):
    if timeout is None:
        return exchange(host, port, request)
    return exchange(host, port, request, timeout=timeout)


def handler_for(token, bridge_port, artifact_directory=None, events=None, allow_lan=False):
    if events is None:
        directory = artifact_directory or (Path(__file__).resolve().parents[1] / 'artifacts')
        events = GatewayEventLog(directory, build=GATEWAY_BUILD)
    extension = ControlLivePreviewHTTPExtension(
        token, bridge_port, artifact_directory=artifact_directory, events=events,
        exchange_fn=_public_exchange)
    return core_handler_for(
        token, bridge_port, artifact_directory=artifact_directory, events=events,
        build=GATEWAY_BUILD, features=GATEWAY_FEATURES, edition=GATEWAY_EDITION,
        capabilities=GATEWAY_CAPABILITIES, allowed_commands=CONTROL_ALLOWED_COMMANDS,
        exchange_fn=_public_exchange, extension=extension, allow_lan=allow_lan,
        pairing_manager=PairingManager() if allow_lan else None,
        local_login_manager=PairingManager(pairing_ttl=LOCAL_LOGIN_CODE_TTL))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--bridge-port', type=int, default=8765)
    parser.add_argument('--allow-lan', action='store_true')
    args = parser.parse_args()
    loopback = args.host in ('127.0.0.1', 'localhost', '::1')
    if not loopback and not args.allow_lan:
        parser.error('Non-loopback binding requires --allow-lan')
    pair_lan = bool(args.allow_lan and not loopback)
    try:
        token = load_token()
    except (OSError, ValueError):
        parser.error('Set %s or run scripts/windows_prepare.py' % TOKEN_ENV_VAR)
    artifact_directory = Path(__file__).resolve().parents[1] / 'artifacts'
    events = GatewayEventLog(artifact_directory, build=GATEWAY_BUILD)
    server = GatewayHTTPServer(
        (args.host, args.port),
        handler_for(token, args.bridge_port, artifact_directory, events=events,
                    allow_lan=pair_lan))
    events.log('gateway_start', host=args.host, port=args.port, edition=GATEWAY_EDITION,
               lan_pairing=pair_lan)
    print('%s Control-only Gateway listening on %s:%s' % ((PRODUCT_NAME,) + server.server_address))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
