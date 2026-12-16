"""Shared token loading for CPython and SharpCap's embedded runtime."""
import os

from bridge.edition import DATA_DIR_NAME, PRODUCT_NAME, SHORT_CODE_SALT, TOKEN_ENV_VAR


def token_path():
    root = os.environ.get('LOCALAPPDATA')
    if not root:
        raise ValueError('Set %s on non-Windows systems' % TOKEN_ENV_VAR)
    return os.path.join(root, DATA_DIR_NAME, 'token')


def load_token():
    token = os.environ.get(TOKEN_ENV_VAR)
    if not token:
        with open(token_path(), 'r') as stream:
            token = stream.read().strip()
    if len(token) < 16:
        raise ValueError('%s token must contain at least 16 characters' % PRODUCT_NAME)
    return token


def short_code(token):
    """A stable 6-digit login code derived from the long Bridge token.

    The long token remains the root secret on disk.  This code is only an
    additional login credential for the local pages; it never replaces or
    shortens the stored token.
    """
    import hashlib
    digest = hashlib.sha256((SHORT_CODE_SALT + str(token)).encode('utf-8')).hexdigest()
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


UI_LANGUAGE_DEFAULT = 'zh-CN'
UI_LANGUAGE_CODES = ('zh-CN', 'zh-TW', 'en')
UI_LANGUAGE_NAMES = {
    'zh-CN': '简体中文',
    'zh-TW': '繁體中文',
    'en': 'English',
}


def canonical_ui_language(value):
    """Return a supported locale code, or None for an unknown value."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower().replace('_', '-')
    if normalized in ('zh-cn', 'zh-hans', 'zh-hans-cn') or normalized.startswith('zh-hans'):
        return 'zh-CN'
    if normalized in ('zh-tw', 'zh-hant', 'zh-hant-tw') or normalized.startswith('zh-hant'):
        return 'zh-TW'
    if normalized == 'en' or normalized.startswith('en-'):
        return 'en'
    return None


def normalize_ui_language(value):
    return canonical_ui_language(value) or UI_LANGUAGE_DEFAULT


def settings_path():
    root = os.environ.get('LOCALAPPDATA')
    if not root:
        return None
    return os.path.join(root, DATA_DIR_NAME, 'settings.json')


def _read_settings(path):
    try:
        import json
        with open(path, 'r', encoding='utf-8') as stream:
            data = json.load(stream)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_ui_language():
    """Read the shared UI preference; missing/invalid settings default to zh-CN."""
    path = settings_path()
    if not path:
        return UI_LANGUAGE_DEFAULT
    data = _read_settings(path)
    return normalize_ui_language(data.get('ui_language'))


def save_ui_language(language):
    """Persist the shared UI preference atomically, preserving other settings."""
    canonical = canonical_ui_language(language)
    if canonical is None:
        raise ValueError('Unsupported UI language')
    path = settings_path()
    if not path:
        raise ValueError('LOCALAPPDATA is unavailable for UI settings')
    import json
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = _read_settings(path)
    data['ui_language'] = canonical
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    os.replace(temporary, path)
    return canonical
