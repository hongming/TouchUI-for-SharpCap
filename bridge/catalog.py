"""Static, license-attributed local observing catalog.

Three separate catalogs are loaded lazily from tracked gzip-compressed TSV
files in bridge/catalog_data:

  * Messier: 110 objects, cross-referenced from OpenNGC with a documented
    M102 = NGC 5866 choice.
  * Deep-sky: OpenNGC entries (excluding Messier and duplicate/nonexistent
    entries).
  * Stars: the complete Hipparcos catalogue (118,218 entries), with positions
    propagated from ICRS J1991.25 to J2000 using catalogue proper motions.

The data is static and local: queries never use the network or private
SharpCap APIs.  Coordinates are suitable for target lookup and GoTo, not
precision astrometry.
"""
import gzip
import math
import os
import re
import threading

from bridge.core import BridgeError

CATALOG_NAME = 'ScopeSidecar static catalog v1'
CATALOG_LICENSE = ('Messier and deep-sky data: OpenNGC (CC BY-SA 4.0). '
                   'Star data: ESA Hipparcos catalogue via HEASARC. '
                   'Star proper names: IAU WGSN.')
MAX_LIMIT = 100
KINDS = ('messier', 'deep-sky', 'star')
SOURCES = {'messier': 'Messier / OpenNGC',
           'deep-sky': 'OpenNGC',
           'star': 'Hipparcos'}

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'catalog_data')
_LOCK = threading.Lock()
_ENTRIES = None
_COUNTS = None


def _read_tsv(filename):
    path = os.path.join(DATA_DIR, filename)
    with gzip.open(path, 'rb') as stream:
        first = True
        for raw_line in stream:
            if first:
                first = False
                continue
            line = raw_line.decode('utf-8').rstrip('\r\n')
            if not line:
                continue
            yield line.split('\t')


_SEARCH_NOISE = re.compile(r'[^\w\x1f]|_', re.UNICODE)


def _search_key(text):
    return _SEARCH_NOISE.sub('', text.lower())


def _add(entries, counts, identifier, name, type_name, kind, ra_deg, dec_deg,
         mag, aliases):
    aliases = tuple(aliases)
    # Retain field boundaries with a non-alphanumeric sentinel so a query
    # cannot match across fields or inside a longer numeric designation.
    haystack = _search_key('\x1f'.join([identifier, name, type_name] + list(aliases)))
    entries.append((identifier, name, type_name, kind, ra_deg, dec_deg,
                    mag, aliases, haystack))
    counts[kind] += 1


def _load_all():
    entries = []
    counts = {'messier': 0, 'deep-sky': 0, 'star': 0}
    for filename, kind in (('messier.tsv.gz', 'messier'),
                           ('openngc.tsv.gz', 'deep-sky')):
        for row in _read_tsv(filename):
            if len(row) != 7:
                raise ValueError('Malformed catalog row in %s' % filename)
            identifier, ra_text, dec_text, mag_text, type_name, name, alias_text = row
            mag = float(mag_text) if mag_text else None
            aliases = alias_text.split('|') if alias_text else ()
            _add(entries, counts, identifier, name, type_name, kind,
                 float(ra_text), float(dec_text), mag, aliases)

    named_stars = {}
    for row in _read_tsv('star_names.tsv.gz'):
        if len(row) != 4:
            raise ValueError('Malformed star-name row')
        hip = int(row[0])
        named_stars[hip] = (row[1], row[2],
                            tuple(row[3].split('|')) if row[3] else ())
    for row in _read_tsv('hipparcos.tsv.gz'):
        if len(row) != 4:
            raise ValueError('Malformed Hipparcos row')
        hip = int(row[0])
        mag = float(row[3]) if row[3] else None
        named = named_stars.get(hip)
        if named is None:
            identifier = 'HIP%d' % hip
            name = 'HIP %d' % hip
            aliases = ()
        else:
            identifier, name, aliases = named
            hip_aliases = ['HIP %d' % hip, 'HIP%d' % hip]
            aliases = tuple(list(aliases) + [item for item in hip_aliases
                                             if item not in aliases])
        _add(entries, counts, identifier, name, 'Star', 'star',
             float(row[1]), float(row[2]), mag, aliases)
    return entries, counts


def _ensure_loaded():
    global _ENTRIES, _COUNTS
    if _ENTRIES is not None:
        return
    with _LOCK:
        if _ENTRIES is None:
            entries, counts = _load_all()
            _ENTRIES = entries
            _COUNTS = counts


def catalog_counts():
    """Return entry counts per catalog kind after loading the local data."""
    _ensure_loaded()
    return dict(_COUNTS)


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BridgeError('invalid_params', '%s must be a number' % name)
    value = float(value)
    if not math.isfinite(value):
        raise BridgeError('invalid_params', '%s must be finite' % name)
    return value


def angular_separation_deg(ra1, dec1, ra2, dec2):
    """Great-circle separation in degrees, stable for tiny separations."""
    ra1, dec1, ra2, dec2 = map(math.radians, (ra1, dec1, ra2, dec2))
    dra = ra2 - ra1
    # Vincenty-style formula avoids acos round-off near zero separation.
    a = (math.cos(dec2) * math.sin(dra)) ** 2 + (
        math.cos(dec1) * math.sin(dec2) - math.sin(dec1) * math.cos(dec2) * math.cos(dra)) ** 2
    b = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(dra)
    return math.degrees(math.atan2(math.sqrt(a), b))


def _search_rank(entry, text_key, numeric_pattern):
    haystack = entry[8]
    if text_key not in haystack:
        return None
    if numeric_pattern is not None:
        return 0 if numeric_pattern.search(haystack) else None
    if haystack.startswith(text_key):
        return 0 if haystack.startswith(text_key + '\x1f') else 1
    field_prefix = '\x1f' + text_key
    if field_prefix in haystack:
        return 0 if (field_prefix + '\x1f') in haystack else 1
    return 2


def query(params):
    allowed = {'ra_deg', 'dec_deg', 'radius_deg', 'limit', 'q', 'kinds'}
    if not isinstance(params, dict) or set(params) - allowed:
        raise BridgeError('invalid_params', 'Unsupported catalog parameters')
    has_center = any(name in params for name in ('ra_deg', 'dec_deg', 'radius_deg'))
    if has_center and not all(name in params for name in ('ra_deg', 'dec_deg', 'radius_deg')):
        raise BridgeError('invalid_params', 'ra_deg, dec_deg and radius_deg are required together')
    ra = dec = radius = None
    if has_center:
        ra = _finite(params.get('ra_deg'), 'ra_deg')
        dec = _finite(params.get('dec_deg'), 'dec_deg')
        radius = _finite(params.get('radius_deg'), 'radius_deg')
        if not 0.0 <= ra < 360.0 or not -90.0 <= dec <= 90.0:
            raise BridgeError('out_of_range', 'Catalog center is outside RA/Dec range')
        if not 0.01 <= radius <= 10.0:
            raise BridgeError('out_of_range', 'radius_deg must be 0.01..10')
    elif not str(params.get('q', '')).strip():
        raise BridgeError('invalid_params', 'Search text or a field center is required')
    limit = params.get('limit', 40)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise BridgeError('invalid_params', 'limit must be an integer 1..%d' % MAX_LIMIT)
    text = str(params.get('q', '')).strip().lower()
    text_key = _search_key(text)
    kinds = params.get('kinds')
    if kinds is not None:
        if (not isinstance(kinds, list) or not kinds or
                any(kind not in KINDS for kind in kinds)):
            raise BridgeError('invalid_params',
                              'kinds must contain messier, deep-sky and/or star')
        kinds = set(kinds)
    _ensure_loaded()
    found = []
    numeric_pattern = None
    if text_key and text_key.isdigit():
        numeric_pattern = re.compile(r'(?<![0-9])' + text_key + r'(?![0-9])')
    if not text or text_key:
        for entry in _ENTRIES:
            if kinds is not None and entry[3] not in kinds:
                continue
            if text_key:
                rank = _search_rank(entry, text_key, numeric_pattern)
                if rank is None:
                    continue
            else:
                rank = 0
            separation = None
            if has_center:
                # Bounding-box prefilter before the trigonometric separation.
                if abs(entry[5] - dec) > radius:
                    continue
                separation = angular_separation_deg(ra, dec, entry[4], entry[5])
                if separation > radius:
                    continue
            found.append((entry, separation, rank))
    if has_center:
        found.sort(key=lambda item: (
            999.0 if item[0][6] is None else item[0][6],
            item[1]))
    elif text_key:
        found.sort(key=lambda item: (
            item[2],
            999.0 if item[0][6] is None else item[0][6],
            item[0][1]))
    else:
        found.sort(key=lambda item: (
            999.0 if item[0][6] is None else item[0][6],
            item[0][1]))
    targets = []
    for entry, separation, _rank in found[:limit]:
        identifier, name, type_name, kind, obj_ra, obj_dec, mag, aliases, _fields = entry
        target = {
            'id': identifier,
            'name': name,
            'type': type_name,
            'kind': kind,
            'ra_deg': obj_ra,
            'dec_deg': obj_dec,
            'ra_hours': obj_ra / 15.0,
            'epoch': 'J2000',
            'source': SOURCES[kind],
            'aliases': list(aliases),
        }
        if mag is not None:
            target['mag'] = mag
        if separation is not None:
            target['separation_deg'] = separation
        targets.append(target)
    return {'catalog': CATALOG_NAME, 'license': CATALOG_LICENSE,
            'count': len(targets), 'total_in_radius': len(found),
            'targets': targets}
