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


def short_code(token):
    """A stable 6-digit login code derived from the long Bridge token.

    The long token remains the root secret on disk.  This code is only an
    additional login credential for the local pages; it never replaces or
    shortens the stored token.
    """
    import hashlib
    digest = hashlib.sha256(('sharpcap-bridge-pin:' + str(token)).encode('utf-8')).hexdigest()
    return '%06d' % (int(digest[:12], 16) % 1000000)


def token_matches(candidate, token):
    """Accept the full token or its derived 6-digit short code."""
    if not isinstance(candidate, str) or not isinstance(token, str):
        return False
    import hmac
    if hmac.compare_digest(candidate.encode('utf-8'), token.encode('utf-8')):
        return True
    return (len(candidate) == 6 and candidate.isdigit() and
            hmac.compare_digest(candidate.encode('utf-8'),
                                short_code(token).encode('utf-8')))
