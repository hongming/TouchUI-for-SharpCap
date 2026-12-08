"""Shared token loading for CPython and SharpCap's embedded runtime."""
import os


def token_path():
    root = os.environ.get('LOCALAPPDATA')
    if not root:
        raise ValueError('Set SHARPCAP_BRIDGE_TOKEN on non-Windows systems')
    return os.path.join(root, 'SharpCapBridge', 'token')


def load_token():
    token = os.environ.get('SHARPCAP_BRIDGE_TOKEN')
    if not token:
        with open(token_path(), 'r') as stream:
            token = stream.read().strip()
    if len(token) < 16:
        raise ValueError('Bridge token must contain at least 16 characters')
    return token
