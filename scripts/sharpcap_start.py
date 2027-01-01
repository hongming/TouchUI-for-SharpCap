# Run inside SharpCap with Scripting > Run Script; never from external CPython.
# Control-only public edition: assembles the shared Control adapter and the
# Control command allowlist.  No Observing/preview modules are imported.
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

previous_server = globals().get('_sharpcap_bridge_server')
if previous_server is not None:
    previous_solves = getattr(previous_server.router.adapter, 'solves', None)
    if previous_solves is not None and previous_solves.has_active_snapshot():
        raise RuntimeError('Cancel or finish the solve before restarting TouchUI for SharpCap')
    previous_assist = getattr(previous_server.router.adapter, 'solve_assist', None)
    if previous_assist is not None and previous_assist.active():
        raise RuntimeError('Wait for Solve Assist to finish before restarting TouchUI for SharpCap')

# Validate imports and configuration before stopping the existing listener.
import bridge.config
import bridge.control_api
import bridge.core
import bridge.controls
import bridge.control_preview
import bridge.finder_stop
import bridge.solar
import bridge.solve
import bridge.sharpcap_control
import bridge.sharpcap_features
import bridge.eyepiece_fov
import bridge.optics_profiles
import bridge.target_lock
import bridge.solve_assist
for module in (bridge.config, bridge.control_api, bridge.core, bridge.controls, bridge.control_preview,
               bridge.finder_stop, bridge.solar, bridge.solve, bridge.eyepiece_fov, bridge.optics_profiles,
               bridge.target_lock, bridge.solve_assist, bridge.sharpcap_features,
               bridge.sharpcap_control):
    importlib.reload(module)

artifact_directory = os.path.join(PROJECT_ROOT, 'artifacts')
if not os.path.isdir(artifact_directory):
    os.makedirs(artifact_directory)
adapter = bridge.sharpcap_control.SharpCapControlAdapter(SharpCap, artifact_directory)
router = bridge.core.Router(bridge.config.load_token(), adapter,
                            allowed_commands=bridge.control_api.CONTROL_ALLOWED_COMMANDS)
print('TouchUI for SharpCap Control-only adapter build: %s' % bridge.sharpcap_control.ADAPTER_BUILD)
if '_sharpcap_bridge_server' in globals():
    _sharpcap_bridge_server.stop()
_sharpcap_bridge_server = bridge.core.Server(router).start()
print('TouchUI for SharpCap Control-only: 127.0.0.1:8765; call _sharpcap_bridge_server.stop() to stop')
print('Control adapter ready; optional read-only live preview, camera, mount, catalog, native annotation and SaveAsViewed are available')
