"""Phase 15 host-side isolated simulation environment (test/development only).

This module is deliberately not imported by the launcher, gateway_control,
usb_session or the production SharpCap adapter entry point.  It builds an
ephemeral loopback Gateway + bridge Router around an explicitly simulation-
enabled adapter and exposes only the narrow STOP command by default.  The
production allowlists and default relay remain closed.
"""
import tempfile
import threading

from bridge.core import Router, Server
from bridge import finder_sync
from bridge.finder_stop import FINDER_STOP_COMMAND, FinderStopSimulationChannel
from bridge.gateway_core import GatewayEventLog, GatewayHTTPServer, handler_for


class FinderStopSimulationEnvironment(object):
    def __init__(self, token, adapter, binding, allowed_commands=None):
        if not token or len(token) < 16:
            raise ValueError('simulation token must be at least 16 characters')
        checker = getattr(adapter, 'finder_stop_simulation_binding', None)
        if checker is None or checker() != binding:
            raise ValueError('adapter is not bound to this simulation environment')
        commands = frozenset((FINDER_STOP_COMMAND,)) if allowed_commands is None \
            else frozenset(allowed_commands) | frozenset((FINDER_STOP_COMMAND,))
        self._commands = commands
        self._sync_enabled = finder_sync.FINDER_SYNC_COMMANDS <= set(commands)
        self._temp = tempfile.TemporaryDirectory()
        self.bridge = Server(Router(token, adapter, allowed_commands=commands),
                             host='127.0.0.1', port=0).start()
        events = GatewayEventLog(self._temp.name, build='phase15b-finder-stop-sim')
        handler = handler_for(
            token, self.bridge.port, artifact_directory=self._temp.name,
            events=events, build='phase15b-finder-stop-sim',
            features=(('finder-stop-sim-only', 'finder-sync-sim-only')
                      if self._sync_enabled else ('finder-stop-sim-only',)),
            capabilities=({'finder_stop_sim': True, 'finder_sync_sim': True}
                          if self._sync_enabled else {'finder_stop_sim': True}),
            allowed_commands=commands)
        self.http = GatewayHTTPServer(('127.0.0.1', 0), handler)
        self.port = self.http.server_address[1]
        self._thread = threading.Thread(
            target=self.http.serve_forever, name='phase15b-sim-gateway', daemon=True)
        self._thread.start()
        self.channel = FinderStopSimulationChannel(
            token, '127.0.0.1', self.port, binding,
            enable_sync=self._sync_enabled)
        # Phase 15R2: the adapter accepts Finder writes only from the
        # explicitly bound simulation channel (same device/session/request
        # key).  Production adapters never have this attribute.
        adapter._finder_sim_channel_ref = self.channel

    @property
    def allowed_commands(self):
        return self._commands

    def close(self):
        try:
            self.http.shutdown()
        finally:
            self.http.server_close()
            self._thread.join(timeout=2.0)
            self.bridge.stop()
            self._temp.cleanup()
