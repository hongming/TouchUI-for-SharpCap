"""Small, license-attributed local observing catalog.

The catalog is intentionally tiny: common deep-sky objects and bright named
stars only.  It is not a complete sky atlas and does not replace a solver or a
full star database.  Coordinates are J2000 and are suitable for on-screen
labeling in this prototype, not for precision astrometry.
"""
import math

from bridge.core import BridgeError

CATALOG_NAME = 'SharpCap Bridge mini catalog v1'
CATALOG_LICENSE = ('Deep-sky subset: OpenNGC (CC BY-SA 4.0). '
                   'Bright-star names/positions: IAU WGSN and Hipparcos-2 (ESA).')
MAX_LIMIT = 100

# Keep this list explicit so the local catalog source and license are clear.
CATALOG = [
    # Orion / M42 field
    {'id': 'M42', 'name': 'M42 / Orion Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 83.82208, 'dec_deg': -5.39111, 'mag': 4.0, 'aliases': ['NGC 1976']},
    {'id': 'M43', 'name': 'M43 / De Mairan Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 83.87920, 'dec_deg': -5.26750, 'mag': 9.0, 'aliases': ['NGC 1982']},
    {'id': 'NGC1977', 'name': 'NGC 1977 / Running Man Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 83.81670, 'dec_deg': -4.82080, 'mag': 7.0, 'aliases': []},
    {'id': 'NGC1981', 'name': 'NGC 1981', 'type': 'Open cluster', 'kind': 'deep-sky',
     'ra_deg': 83.78750, 'dec_deg': -4.41670, 'mag': 4.2, 'aliases': []},
    {'id': 'Theta1OriC', 'name': 'Theta1 Ori C / Trapezium', 'type': 'Star', 'kind': 'star',
     'ra_deg': 83.81860, 'dec_deg': -5.38970, 'mag': 5.1, 'aliases': ['Trapezium']},
    # Northern showpieces
    {'id': 'M31', 'name': 'M31 / Andromeda Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 10.68470, 'dec_deg': 41.26920, 'mag': 3.4, 'aliases': ['NGC 224']},
    {'id': 'M32', 'name': 'M32', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 10.67420, 'dec_deg': 40.86520, 'mag': 8.1, 'aliases': ['NGC 221']},
    {'id': 'M110', 'name': 'M110', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 10.09170, 'dec_deg': 41.68530, 'mag': 8.5, 'aliases': ['NGC 205']},
    {'id': 'M33', 'name': 'M33 / Triangulum Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 23.46200, 'dec_deg': 30.66000, 'mag': 5.7, 'aliases': ['NGC 598']},
    {'id': 'M45', 'name': 'M45 / Pleiades', 'type': 'Open cluster', 'kind': 'deep-sky',
     'ra_deg': 56.75000, 'dec_deg': 24.11670, 'mag': 1.6, 'aliases': ['Seven Sisters']},
    {'id': 'M44', 'name': 'M44 / Beehive Cluster', 'type': 'Open cluster', 'kind': 'deep-sky',
     'ra_deg': 130.10000, 'dec_deg': 19.67000, 'mag': 3.7, 'aliases': ['NGC 2632']},
    {'id': 'M81', 'name': 'M81 / Bode Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 148.88829, 'dec_deg': 69.06531, 'mag': 6.9, 'aliases': ['NGC 3031']},
    {'id': 'M82', 'name': 'M82 / Cigar Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 148.96971, 'dec_deg': 69.67939, 'mag': 8.4, 'aliases': ['NGC 3034']},
    {'id': 'NGC3077', 'name': 'NGC 3077', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 150.82946, 'dec_deg': 68.73392, 'mag': 9.9, 'aliases': []},
    {'id': 'M51', 'name': 'M51 / Whirlpool Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 202.46960, 'dec_deg': 47.19520, 'mag': 8.4, 'aliases': ['NGC 5194']},
    {'id': 'M101', 'name': 'M101 / Pinwheel Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 210.80200, 'dec_deg': 54.34900, 'mag': 7.9, 'aliases': ['NGC 5457']},
    {'id': 'M13', 'name': 'M13 / Hercules Cluster', 'type': 'Globular cluster', 'kind': 'deep-sky',
     'ra_deg': 250.42300, 'dec_deg': 36.46100, 'mag': 5.8, 'aliases': ['NGC 6205']},
    {'id': 'M57', 'name': 'M57 / Ring Nebula', 'type': 'Planetary nebula', 'kind': 'deep-sky',
     'ra_deg': 283.39600, 'dec_deg': 33.02900, 'mag': 8.8, 'aliases': ['NGC 6720']},
    {'id': 'M27', 'name': 'M27 / Dumbbell Nebula', 'type': 'Planetary nebula', 'kind': 'deep-sky',
     'ra_deg': 299.90200, 'dec_deg': 22.72100, 'mag': 7.5, 'aliases': ['NGC 6853']},
    {'id': 'M8', 'name': 'M8 / Lagoon Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 270.90000, 'dec_deg': -24.38600, 'mag': 6.0, 'aliases': ['NGC 6523']},
    {'id': 'M20', 'name': 'M20 / Trifid Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 270.67500, 'dec_deg': -23.03000, 'mag': 6.3, 'aliases': ['NGC 6514']},
    {'id': 'M104', 'name': 'M104 / Sombrero Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 189.99760, 'dec_deg': -11.62300, 'mag': 8.0, 'aliases': ['NGC 4594']},
    {'id': 'M64', 'name': 'M64 / Black Eye Galaxy', 'type': 'Galaxy', 'kind': 'deep-sky',
     'ra_deg': 194.18200, 'dec_deg': 21.68300, 'mag': 8.5, 'aliases': ['NGC 4826']},
    {'id': 'NGC7000', 'name': 'NGC 7000 / North America Nebula', 'type': 'Nebula', 'kind': 'deep-sky',
     'ra_deg': 313.75000, 'dec_deg': 44.30000, 'mag': 4.0, 'aliases': []},
    {'id': 'NGC869', 'name': 'NGC 869 / Double Cluster', 'type': 'Open cluster', 'kind': 'deep-sky',
     'ra_deg': 34.75000, 'dec_deg': 57.13300, 'mag': 4.3, 'aliases': []},
    {'id': 'NGC884', 'name': 'NGC 884 / Double Cluster', 'type': 'Open cluster', 'kind': 'deep-sky',
     'ra_deg': 34.66700, 'dec_deg': 57.13300, 'mag': 4.4, 'aliases': []},
    # Bright named stars (not a complete bright-star catalog)
    {'id': 'Sirius', 'name': 'Sirius', 'type': 'Star', 'kind': 'star',
     'ra_deg': 101.28700, 'dec_deg': -16.71600, 'mag': -1.46, 'aliases': ['Alpha CMa']},
    {'id': 'Canopus', 'name': 'Canopus', 'type': 'Star', 'kind': 'star',
     'ra_deg': 95.98800, 'dec_deg': -52.69600, 'mag': -0.74, 'aliases': ['Alpha Car']},
    {'id': 'Arcturus', 'name': 'Arcturus', 'type': 'Star', 'kind': 'star',
     'ra_deg': 213.91500, 'dec_deg': 19.18200, 'mag': -0.05, 'aliases': ['Alpha Boo']},
    {'id': 'Vega', 'name': 'Vega', 'type': 'Star', 'kind': 'star',
     'ra_deg': 279.23470, 'dec_deg': 38.78370, 'mag': 0.03, 'aliases': ['Alpha Lyr']},
    {'id': 'Capella', 'name': 'Capella', 'type': 'Star', 'kind': 'star',
     'ra_deg': 79.17230, 'dec_deg': 45.99800, 'mag': 0.08, 'aliases': ['Alpha Aur']},
    {'id': 'Rigel', 'name': 'Rigel', 'type': 'Star', 'kind': 'star',
     'ra_deg': 78.63450, 'dec_deg': -8.20160, 'mag': 0.13, 'aliases': ['Beta Ori']},
    {'id': 'Procyon', 'name': 'Procyon', 'type': 'Star', 'kind': 'star',
     'ra_deg': 114.82550, 'dec_deg': 5.22500, 'mag': 0.34, 'aliases': ['Alpha CMi']},
    {'id': 'Betelgeuse', 'name': 'Betelgeuse', 'type': 'Star', 'kind': 'star',
     'ra_deg': 88.79290, 'dec_deg': 7.40700, 'mag': 0.42, 'aliases': ['Alpha Ori']},
    {'id': 'Altair', 'name': 'Altair', 'type': 'Star', 'kind': 'star',
     'ra_deg': 297.69580, 'dec_deg': 8.86830, 'mag': 0.76, 'aliases': ['Alpha Aql']},
    {'id': 'Deneb', 'name': 'Deneb', 'type': 'Star', 'kind': 'star',
     'ra_deg': 310.35800, 'dec_deg': 45.28030, 'mag': 1.25, 'aliases': ['Alpha Cyg']},
    {'id': 'Polaris', 'name': 'Polaris', 'type': 'Star', 'kind': 'star',
     'ra_deg': 37.95460, 'dec_deg': 89.26410, 'mag': 1.98, 'aliases': ['Alpha UMi']},
    {'id': 'Aldebaran', 'name': 'Aldebaran', 'type': 'Star', 'kind': 'star',
     'ra_deg': 68.98020, 'dec_deg': 16.50930, 'mag': 0.87, 'aliases': ['Alpha Tau']},
    {'id': 'Antares', 'name': 'Antares', 'type': 'Star', 'kind': 'star',
     'ra_deg': 247.35190, 'dec_deg': -26.43200, 'mag': 1.06, 'aliases': ['Alpha Sco']},
    {'id': 'Spica', 'name': 'Spica', 'type': 'Star', 'kind': 'star',
     'ra_deg': 201.29830, 'dec_deg': -11.16130, 'mag': 1.04, 'aliases': ['Alpha Vir']},
    {'id': 'Fomalhaut', 'name': 'Fomalhaut', 'type': 'Star', 'kind': 'star',
     'ra_deg': 344.41270, 'dec_deg': -29.62220, 'mag': 1.16, 'aliases': ['Alpha PsA']},
]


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
    kinds = params.get('kinds')
    if kinds is not None:
        if (not isinstance(kinds, list) or not kinds or
                any(kind not in ('deep-sky', 'star') for kind in kinds)):
            raise BridgeError('invalid_params', 'kinds must contain deep-sky and/or star')
        kinds = set(kinds)
    found = []
    for obj in CATALOG:
        if kinds is not None and obj['kind'] not in kinds:
            continue
        if text:
            haystack = ' '.join([obj['id'], obj['name'], obj['type']] + obj.get('aliases', [])).lower()
            if text not in haystack:
                continue
        separation = None
        if has_center:
            separation = angular_separation_deg(ra, dec, obj['ra_deg'], obj['dec_deg'])
            if separation > radius:
                continue
        entry = dict(obj)
        entry['ra_hours'] = obj['ra_deg'] / 15.0
        entry['epoch'] = 'J2000'
        entry['source'] = 'local mini catalog'
        if separation is not None:
            entry['separation_deg'] = separation
        found.append(entry)
    if has_center:
        found.sort(key=lambda item: (item.get('mag', 99.0), item['separation_deg']))
    else:
        found.sort(key=lambda item: (item.get('mag', 99.0), item['name']))
    return {'catalog': CATALOG_NAME, 'license': CATALOG_LICENSE,
            'count': min(len(found), limit), 'total_in_radius': len(found),
            'targets': found[:limit]}
