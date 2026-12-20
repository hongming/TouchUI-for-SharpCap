"""Explicit command allowlist for the Control-only edition.

This module contains names and sets only.  The public runtime builds its
Router and Gateway allowlists from these constants; Observing commands are not
registered by the Control adapter or accepted by the Control Gateway.
"""

CONTROL_BUILTIN_COMMANDS = (
    'ping',
    'camera.get',
    'camera.set',
    'bridge.reload_adapter',
    'api.describe',
)

CONTROL_ADAPTER_COMMANDS = (
    'annotation.identify.start',
    'annotation.identify.status',
    'camera.capture.cancel',
    'camera.capture.status',
    'camera.capture.still',
    'camera.format.set',
    'camera.list',
    'camera.output_format.set',
    'camera.recording.start',
    'camera.recording.stop',
    'camera.save_viewed',
    'camera.select',
    'camera.thermal.set',
    'camera.thermal.status',
    'catalog.query',
    'display.get',
    'focuser.move',
    'focuser.status',
    'focuser.stop',
    'display.set',
    'display.stretch',
    'display.zoom.set',
    'live_preview.frame',
    'live_preview.start',
    'live_preview.status',
    'live_preview.stop',
    'livestack.action',
    'livestack.save',
    'livestack.status',
    'mount.goto',
    'mount.jog.heartbeat',
    'mount.jog.rates',
    'mount.jog.start',
    'mount.jog.status',
    'mount.jog.stop',
    'mount.list',
    'mount.status',
    'mount.stop',
    'mount.sync',
    'mount.tracking.set',
    'scope.keep_awake.set',
    'scope.live_view.restore',
    'scope.night_mode.set',
    'scope.status',
    'scope.target_name.set',
    'sharpcap.annotation.start',
    'sharpcap.annotation.status',
    'sharpcap.annotation.stop',
    'sharpcap.reticule.set',
    'sharpcap.reticule.status',
)

CONTROL_ALLOWED_COMMANDS = frozenset(
    CONTROL_BUILTIN_COMMANDS + CONTROL_ADAPTER_COMMANDS)
