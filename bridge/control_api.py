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
    'camera.format.set',
    'camera.save_viewed',
    'catalog.query',
    'display.get',
    'display.set',
    'display.stretch',
    'live_preview.frame',
    'live_preview.start',
    'live_preview.status',
    'live_preview.stop',
    'mount.goto',
    'mount.jog.heartbeat',
    'mount.jog.rates',
    'mount.jog.start',
    'mount.jog.status',
    'mount.jog.stop',
    'mount.status',
    'mount.stop',
    'mount.sync',
    'mount.tracking.set',
    'sharpcap.annotation.start',
    'sharpcap.annotation.status',
    'sharpcap.annotation.stop',
    'sharpcap.reticule.set',
    'sharpcap.reticule.status',
)

CONTROL_ALLOWED_COMMANDS = frozenset(
    CONTROL_BUILTIN_COMMANDS + CONTROL_ADAPTER_COMMANDS)
