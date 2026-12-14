# Run inside SharpCap with Scripting > Run Script; never from external CPython.
import importlib
import os
import sys

PROJECT_ROOT = r'C:\SharpCap-Bridge'
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

previous_server = globals().get('_sharpcap_bridge_server')
if previous_server is not None:
    previous_solves = getattr(previous_server.router.adapter, 'solves', None)
    if previous_solves is not None and previous_solves.has_active_snapshot():
        raise RuntimeError('Cancel or finish the solve before restarting Bridge')

# Validate imports and configuration before stopping the existing listener.
import bridge.config
import bridge.core
import bridge.controls
import bridge.frame_identity
import bridge.preview
import bridge.solve
import bridge.sharpcap_features
import bridge.sharpcap
for module in (bridge.config, bridge.core, bridge.controls, bridge.frame_identity,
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
print('Bridge adapter build: %s' % bridge.sharpcap.ADAPTER_BUILD)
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
print('SharpCap Bridge experimental: 127.0.0.1:8765; call _sharpcap_bridge_server.stop() to stop')
print('Protocol 0.2 ready: solve.start / solve.status / solve.cancel (Test Camera, no selected mount)')
print('Preview capture suspended; camera control and status remain available')
