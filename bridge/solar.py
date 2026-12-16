"""Read-only SharpCap Solar System catalog adapter.

Uses only SharpCap's public scripting interfaces: ``application.Catalog`` is a
list of ``ICatalogEntry`` objects, and dynamic entries expose their current
J2000 position through ``ICatalogEntry.Position``.  No SharpCap private API,
UI scraping or mount command is used here.
"""
import math
import re
import time

from bridge.core import BridgeError

MAX_LIMIT = 100
SOLAR_KIND = 'solar-system'
SOLAR_SOURCE = 'SharpCap Solar System'
SOLAR_BODY_ORDER = {
    'Sun': 0, 'Mercury': 1, 'Venus': 2, 'Moon': 3, 'Mars': 4,
    'Jupiter': 5, 'Saturn': 6, 'Uranus': 7, 'Neptune': 8, 'Pluto': 9,
}


def _utc_now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _text(value):
    if value is None:
        return ''
    try:
        return str(value).strip()
    except Exception:
        return ''


def _number(value):
    try:
        if value is None or isinstance(value, bool):
            return None
        result = float(value)
    except Exception:
        return None
    return result if math.isfinite(result) else None


def _is_solar_entry(entry):
    """Recognise SharpCap's dynamic Solar System catalog entries.

    Public catalog properties are preferred.  The runtime class-name fallback
    covers SharpCap builds whose ``CatalogName``/``Type`` do not include the
    word "Solar"; it still only reads the object's public .NET type.
    """
    catalog_name = _text(getattr(entry, 'CatalogName', None)).lower()
    type_text = _text(getattr(entry, 'Type', None)).lower()
    if 'solar' in catalog_name or 'solar' in type_text:
        return True
    try:
        kind = _text(entry.GetType().Name).lower()
    except Exception:
        kind = ''
    return ('dynamiccatalogentry' in kind or
            'moonilluminatedcatalogentry' in kind)


def _runtime_type_name(entry):
    try:
        return _text(entry.GetType().Name)
    except Exception:
        return ''


def _alternative_names(entry):
    names = []
    value = getattr(entry, 'AlternativeNames', None)
    if value is None:
        return names
    if isinstance(value, str):
        text = value.strip()
        items = [text] if text else []
    else:
        try:
            items = list(value)
        except Exception:
            text = _text(value)
            return [text] if text else []
        # IronPython can expose a .NET string as a character sequence.
        if items and all(isinstance(item, str) and len(item) == 1 for item in items):
            text = ''.join(items).strip()
            items = [text] if text else []
    for item in items:
        text = _text(item)
        if text and text not in names:
            names.append(text)
    return names


def _entry_target(entry, now_utc):
    name = _text(getattr(entry, 'Name', None))
    if not name:
        return None
    position = getattr(entry, 'Position', None)
    if position is None:
        raise ValueError('Solar System entry has no position: %s' % name)
    ra_hours = _number(getattr(position, 'RightAscension', None))
    dec_deg = _number(getattr(position, 'Declination', None))
    if ra_hours is None or dec_deg is None:
        raise ValueError('Solar System position is unavailable: %s' % name)
    if not -90.0 <= dec_deg <= 90.0:
        raise ValueError('Solar System declination is out of range: %s' % name)
    ra_deg = (ra_hours % 24.0) * 15.0
    aliases = _alternative_names(entry)
    kind_name = _runtime_type_name(entry)
    # SharpCap also exposes a separate Moon entry for the centre of the
    # illuminated area.  Give it a stable distinct ID instead of colliding
    # with the disc-centre Moon target.
    if ('moonilluminated' in kind_name.lower() or
            any('illuminated' in item.lower() for item in aliases)):
        detail = next((item for item in aliases if 'illuminated' in item.lower()),
                      'Center of illuminated area')
        name = '%s (%s)' % (name, detail)
    # SharpCap's Sun entry uses AlternativeNames as a safety warning rather
    # than an alias; keep aliases clean but retain searchable name/id.
    aliases = [item for item in aliases
               if not item.upper().startswith('WARNING') and item != name]
    type_text = _text(getattr(entry, 'Type', None)) or 'Solar System'
    mag = _number(getattr(entry, 'Magnitude', None))
    target = {
        'id': name,
        'name': name,
        'type': type_text,
        'kind': SOLAR_KIND,
        'ra_deg': round(ra_deg, 6),
        'dec_deg': round(dec_deg, 6),
        'ra_hours': round(ra_deg / 15.0, 8),
        'epoch': 'J2000',
        'source': SOLAR_SOURCE,
        'dynamic': True,
        'position_time_utc': now_utc,
        'aliases': aliases,
    }
    if mag is not None:
        target['mag'] = mag
    return target


def _search_key(text):
    return re.sub(r'[^\w]', '', text.lower())


def _solar_order_key(target):
    name = target.get('name') or target.get('id') or ''
    rank = SOLAR_BODY_ORDER.get(name)
    if rank is not None:
        return (rank, 0, name.lower())
    for body, body_rank in SOLAR_BODY_ORDER.items():
        if name.startswith(body + ' ('):
            return (body_rank, 1, name.lower())
    return (99, 0, name.lower())


def _validate_params(params):
    if not isinstance(params, dict):
        raise BridgeError('invalid_params', 'params must be an object')
    allowed = {'q', 'id', 'limit', 'kinds'}
    if set(params) - allowed:
        raise BridgeError('invalid_params', 'Unsupported solar catalog parameters')
    if 'kinds' in params and params.get('kinds') != [SOLAR_KIND]:
        raise BridgeError('invalid_params', 'Solar catalog kinds must be ["solar-system"]')
    limit = params.get('limit', 40)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise BridgeError('invalid_params', 'limit must be an integer 1..%d' % MAX_LIMIT)
    if 'id' in params:
        identifier = params.get('id')
        if not isinstance(identifier, str) or not identifier.strip():
            raise BridgeError('invalid_params', 'id must be a non-empty string')
        if 'q' in params:
            raise BridgeError('invalid_params', 'Specify either id or q, not both')
        return {'id': identifier.strip(), 'limit': limit}
    text = str(params.get('q', '')).strip()
    if not text:
        # Direct list selection: an explicit solar-system kind may list all
        # current dynamic entries without search text.
        if params.get('kinds') == [SOLAR_KIND]:
            return {'q': '', 'limit': limit}
        raise BridgeError('invalid_params', 'Search text is required')
    return {'q': text, 'limit': limit}


def query_solar(application, params):
    """Return current SharpCap Solar System targets, read-only.

    ``id`` resolves one current target (used to refresh dynamic coordinates
    immediately before GoTo).  ``q`` filters the live dynamic entries.
    """
    query = _validate_params(params)
    try:
        catalog = getattr(application, 'Catalog', None)
    except Exception as error:
        raise BridgeError('catalog_unavailable', 'SharpCap catalog is unavailable: %s' % error)
    if catalog is None:
        raise BridgeError('unsupported', 'SharpCap Catalog API is unavailable')
    try:
        entries = list(catalog)
    except Exception as error:
        raise BridgeError('catalog_unavailable', 'Cannot read SharpCap catalog: %s' % error)
    now_utc = _utc_now()
    matches = []
    skipped = 0
    text_key = _search_key(query.get('q', '')) if 'q' in query else None
    seen_ids = set()
    for entry in entries:
        try:
            if not _is_solar_entry(entry):
                continue
            target = _entry_target(entry, now_utc)
        except Exception:
            skipped += 1
            continue
        if target is None:
            continue
        if 'id' in query and target['id'] != query['id']:
            continue
        if text_key is not None:
            haystack = _search_key(' '.join(
                [target['id'], target['name'], target['type']] +
                target.get('aliases', [])))
            if text_key not in haystack:
                continue
        if target['id'] in seen_ids:
            skipped += 1
            continue
        seen_ids.add(target['id'])
        matches.append(target)
    if query.get('q') == '':
        matches.sort(key=_solar_order_key)
    else:
        matches.sort(key=lambda item: (
            999.0 if item.get('mag') is None else item['mag'],
            item['name'].lower()))
    targets = matches[:query['limit']]
    result = {
        'catalog': 'SharpCap solar system',
        'license': 'SharpCap public Catalog API (read at runtime)',
        'dynamic': True,
        'position_time_utc': now_utc,
        'count': len(targets),
        'targets': targets,
    }
    if skipped:
        result['skipped'] = skipped
    return result
