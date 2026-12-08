"""Helpers for native exports; SharpCap can append a display-stretch suffix."""
import os
from bridge.core import BridgeError


def find_exported_png(directory):
    candidates = [os.path.join(directory, name) for name in os.listdir(directory)
                  if name.lower().endswith('.png') and os.path.isfile(os.path.join(directory, name))]
    if len(candidates) != 1:
        raise BridgeError('preview_failed', 'Expected one native PNG export, found %s' % len(candidates))
    return candidates[0]
