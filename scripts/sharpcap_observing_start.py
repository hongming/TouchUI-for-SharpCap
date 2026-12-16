# EXPERIMENTAL / UNSUPPORTED / NO STABILITY GUARANTEE.
# Manual entry only: run inside SharpCap with Scripting > Run Script.
# This loads the full Observing adapter. The default installed entry uses
# scripts/sharpcap_start.py (Control-only adapter) instead.
# Never run from external CPython.
import importlib
import os
import sys


def _find_project_root():
    script_file = globals().get('__file__')
    if script_file:
        try:
            candidate = os.path.dirname(os.path.dirname(os.path.abspath(script_file)))
            if os.path.isdir(os.path.join(candidate, 'bridge')):
                return candidate
        except Exception:
            pass
    local = os.environ.get('LOCALAPPDATA')
    if local:
        candidate = os.path.join(local, 'Programs', 'PocketHC')
        if os.path.isdir(os.path.join(candidate, 'bridge')):
            return candidate
    return r'C:\PocketHC'


PROJECT_ROOT = _find_project_root()
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

print('TouchUI for SharpCap Observing is EXPERIMENTAL and UNSUPPORTED; no stability guarantee.')

previous_server = globals().get('_sharpcap_bridge_server')
if previous_server is not None:
    previous_solves = getattr(previous_server.router.adapter, 'solves', None)
    if previous_solves is not None and previous_solves.has_active_snapshot():
        raise RuntimeError('Cancel or finish the solve before restarting TouchUI for SharpCap')

# Validate imports and configuration before stopping the existing listener.
import bridge.config
import bridge.core
import bridge.controls
import bridge.solar
import bridge.frame_identity
import bridge.preview
import bridge.solve
import bridge.sharpcap_features
import bridge.sharpcap
for module in (bridge.config, bridge.core, bridge.controls, bridge.solar, bridge.frame_identity,
               bridge.preview, bridge.solve, bridge.sharpcap_features, bridge.sharpcap):
    importlib.reload(module)

try:
    jpeg_bytes = bridge.sharpcap.check_drawing()
    print('Preview .NET dependency check passed (JPEG encoder: %s bytes)' % jpeg_bytes)
except Exception as error:
    print('Preview unavailable; camera control can still start. .NET error: %s' % error)

artifact_directory = os.path.join(PROJECT_ROOT, 'artifacts')
if not os.path.isdir(artifact_directory):
    os.makedirs(artifact_directory)
router = bridge.core.Router(bridge.config.load_token(),
                           bridge.sharpcap.SharpCapAdapter(SharpCap, artifact_directory))
print('TouchUI for SharpCap Observing (experimental) adapter build: %s' % bridge.sharpcap.ADAPTER_BUILD)
try:
    import bridge.diagnostics
    importlib.reload(bridge.diagnostics)
    diagnostic_path = router.adapter.invoke(
        lambda: bridge.diagnostics.save_frame_lifetime(SharpCap, artifact_directory))
    print('Read-only frame lifetime metadata saved to ' + diagnostic_path)
except Exception as error:
    print('Frame lifetime metadata inspection failed: %s' % error)
if '_sharpcap_bridge_server' in globals():
    _sharpcap_bridge_server.stop()
_sharpcap_bridge_server = bridge.core.Server(router).start()
print('TouchUI for SharpCap experimental Observing: 127.0.0.1:8765; call _sharpcap_bridge_server.stop() to stop')
print('Protocol 0.2 ready: solve.start / solve.status / solve.cancel (Test Camera, no selected mount)')
print('Preview capture suspended; camera control and status remain available')
