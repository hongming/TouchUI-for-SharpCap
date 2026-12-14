#!/usr/bin/env python3
"""Build the tracked static catalog data files from public source data.

Sources:
  - OpenNGC NGC.csv + addendum.csv (CC BY-SA 4.0), J2000 coordinates.
  - HEASARC Hipparcos TDAT dump (ESA Hipparcos catalogue), ICRS J1991.25
    coordinates propagated to J2000 with the catalogue proper motions.

The generated files live in bridge/catalog_data/ and are committed so the
bridge/Gateway runtime never downloads data or needs network access.
"""
import argparse
import csv
import gzip
import io
import math
import os
import re

J2000_MINUS_HIPPARCOS_EPOCH_YEARS = 8.75
MAS_PER_DEGREE = 3600000.0

TYPE_NAMES = {
    '*': 'Star',
    '**': 'Double star',
    '*Ass': 'Stellar association',
    'OCl': 'Open cluster',
    'GCl': 'Globular cluster',
    'Cl+N': 'Cluster + nebula',
    'G': 'Galaxy',
    'GPair': 'Galaxy pair',
    'GTrpl': 'Galaxy triplet',
    'GGroup': 'Galaxy group',
    'PN': 'Planetary nebula',
    'HII': 'HII region',
    'DrkN': 'Dark nebula',
    'EmN': 'Emission nebula',
    'Neb': 'Nebula',
    'RfN': 'Reflection nebula',
    'SNR': 'Supernova remnant',
    'Nova': 'Nova',
    'Other': 'Other',
}

# Proper names already used by the local observing pages.  Positions and
# magnitudes come from Hipparcos; HIP numbers are stable cross-references.
NAMED_STARS = {
    26221: ('Theta1OriC', 'Theta1 Ori C / Trapezium', ['Trapezium', 'Theta1 Orionis C']),
    32349: ('Sirius', 'Sirius', ['Alpha CMa']),
    30438: ('Canopus', 'Canopus', ['Alpha Car']),
    69673: ('Arcturus', 'Arcturus', ['Alpha Boo']),
    91262: ('Vega', 'Vega', ['Alpha Lyr']),
    24608: ('Capella', 'Capella', ['Alpha Aur']),
    24436: ('Rigel', 'Rigel', ['Beta Ori']),
    37279: ('Procyon', 'Procyon', ['Alpha CMi']),
    27989: ('Betelgeuse', 'Betelgeuse', ['Alpha Ori']),
    97649: ('Altair', 'Altair', ['Alpha Aql']),
    102098: ('Deneb', 'Deneb', ['Alpha Cyg']),
    11767: ('Polaris', 'Polaris', ['Alpha UMi']),
    21421: ('Aldebaran', 'Aldebaran', ['Alpha Tau']),
    80763: ('Antares', 'Antares', ['Alpha Sco']),
    65474: ('Spica', 'Spica', ['Alpha Vir']),
    113368: ('Fomalhaut', 'Fomalhaut', ['Alpha PsA']),
}

ID_RE = re.compile(r'^([A-Za-z]+)0*(\d+)(.*)$')
SPACED_ID_RE = re.compile(r'^([A-Za-z]+)(\d+)(.*)$')


def clean(value):
    return ' '.join((value or '').split())


def split_list(value):
    return [clean(part) for part in (value or '').split(',') if clean(part)]


def canonical_id(name):
    name = clean(name)
    match = ID_RE.match(name)
    if not match:
        return name
    return match.group(1) + str(int(match.group(2))) + clean(match.group(3))


def display_id(identifier):
    match = SPACED_ID_RE.match(identifier)
    if not match:
        return identifier
    return match.group(1) + ' ' + match.group(2) + (' ' + match.group(3) if match.group(3) else '')


def parse_ra(text):
    parts = clean(text).split(':')
    if len(parts) != 3:
        raise ValueError('Invalid RA: %r' % text)
    return (float(parts[0]) + float(parts[1]) / 60.0 +
            float(parts[2]) / 3600.0) * 15.0


def parse_dec(text):
    text = clean(text)
    sign = -1.0 if text.startswith('-') else 1.0
    parts = text.lstrip('+-').split(':')
    if len(parts) != 3:
        raise ValueError('Invalid Dec: %r' % text)
    return sign * (float(parts[0]) + float(parts[1]) / 60.0 +
                   float(parts[2]) / 3600.0)


def format_mag(value):
    return '' if value is None else ('%g' % round(float(value), 4))


def pick_mag(row):
    for key in ('V-Mag', 'B-Mag'):
        text = clean(row.get(key, ''))
        if text:
            return float(text)
    return None


def unique(values):
    seen = set()
    result = []
    for value in values:
        text = clean(value)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def read_openngc(paths):
    rows = []
    for path in paths:
        with io.open(path, 'r', encoding='utf-8', newline='') as stream:
            for row in csv.DictReader(stream, delimiter=';'):
                rows.append(row)
    return rows


def build_openngc(rows):
    messier_rows = {}
    deepsky_rows = []
    ngc5866 = None
    for row in rows:
        if row['Type'] in ('Dup', 'NonEx'):
            continue
        if not clean(row.get('RA')) or not clean(row.get('Dec')):
            continue
        raw_name = clean(row['Name'])
        if raw_name == 'NGC5866':
            ngc5866 = row
            continue
        if clean(row.get('M')):
            number = int(row['M'])
            if number in messier_rows:
                raise ValueError('Duplicate Messier number M%d' % number)
            messier_rows[number] = row
        else:
            deepsky_rows.append(row)
    if len(messier_rows) != 109 or set(messier_rows) != set(range(1, 111)) - {102}:
        raise ValueError('Unexpected OpenNGC Messier cross-references: %s' %
                         (set(range(1, 111)) - set(messier_rows)))
    if ngc5866 is None:
        raise ValueError('OpenNGC NGC5866 row is missing for the M102 entry')

    # Messier is kept as a distinct 110-entry catalog.  M102 is debated;
    # NGC 5866 is used as a common, documented identification here.
    messier = []
    for number in range(1, 111):
        row = ngc5866 if number == 102 else messier_rows[number]
        identifier = 'M%d' % number
        common = split_list(row.get('Common names'))
        if number == 102:
            name = 'M102 / NGC 5866'
            alias_values = ['NGC5866', 'NGC 5866'] + common
        else:
            name = identifier + (' / ' + common[0] if common else '')
            raw_name = clean(row['Name'])
            cid = canonical_id(raw_name)
            alias_values = [cid, display_id(cid), raw_name] + common
        alias_values += split_list(row.get('Identifiers'))
        aliases = [value for value in unique(alias_values)
                   if value not in (identifier, name)]
        messier.append((
            identifier, parse_ra(row['RA']), parse_dec(row['Dec']),
            pick_mag(row), TYPE_NAMES.get(row['Type'], row['Type']),
            name, aliases))

    deepsky = []
    seen_ids = set()
    for row in deepsky_rows:
        raw_name = clean(row['Name'])
        identifier = canonical_id(raw_name)
        if identifier in seen_ids:
            raise ValueError('Duplicate OpenNGC identifier: %s' % identifier)
        seen_ids.add(identifier)
        common = split_list(row.get('Common names'))
        name = display_id(identifier) + (' / ' + common[0] if common else '')
        alias_values = [raw_name] + common + split_list(row.get('Identifiers'))
        aliases = [value for value in unique(alias_values)
                   if value not in (identifier, name)]
        deepsky.append((
            identifier, parse_ra(row['RA']), parse_dec(row['Dec']),
            pick_mag(row), TYPE_NAMES.get(row['Type'], row['Type']),
            name, aliases))
    deepsky.sort(key=lambda item: item[0])
    return messier, deepsky


def build_hipparcos(path):
    stars = []
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as stream:
        for line in stream:
            if line.strip() == '<DATA>':
                break
        for line in stream:
            if line.strip() == '<END>':
                break
            parts = line.rstrip('\r\n').split('|')
            if len(parts) < 16:
                continue
            hip_text = parts[5].strip()
            if not hip_text:
                continue
            hip = int(hip_text)
            ra = float(parts[1])
            dec = float(parts[2])
            if parts[10].strip() and abs(float(parts[10]) - ra) > 1e-5:
                raise ValueError('Hipparcos RA mismatch for HIP %d' % hip)
            if parts[11].strip() and abs(float(parts[11]) - dec) > 1e-5:
                raise ValueError('Hipparcos Dec mismatch for HIP %d' % hip)
            pm_ra = float(parts[14]) if parts[14].strip() else 0.0
            pm_dec = float(parts[15]) if parts[15].strip() else 0.0
            mag = float(parts[7]) if parts[7].strip() else None
            dt = J2000_MINUS_HIPPARCOS_EPOCH_YEARS
            ra_j2000 = ra + (pm_ra * dt / MAS_PER_DEGREE) / math.cos(math.radians(dec))
            dec_j2000 = dec + pm_dec * dt / MAS_PER_DEGREE
            ra_j2000 %= 360.0
            stars.append((hip, ra_j2000, dec_j2000, mag))
    stars.sort(key=lambda item: item[0])
    if len(stars) != 118218 or len({item[0] for item in stars}) != len(stars):
        raise ValueError('Unexpected Hipparcos row count: %d' % len(stars))
    return stars


def write_gzip_tsv(path, header, rows):
    raw = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=9,
                       mtime=0) as stream:
        text = io.TextIOWrapper(stream, encoding='utf-8', newline='')
        text.write('\t'.join(header) + '\n')
        for row in rows:
            text.write('\t'.join(row) + '\n')
        text.detach()
    with open(path, 'wb') as stream:
        stream.write(raw.getvalue())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--openngc', nargs='+', required=True,
                        help='OpenNGC NGC.csv and addendum.csv paths')
    parser.add_argument('--hipparcos', required=True,
                        help='HEASARC heasarc_hipparcos.tdat.gz path')
    parser.add_argument('--out', required=True,
                        help='Output directory (normally bridge/catalog_data)')
    args = parser.parse_args()

    rows = read_openngc(args.openngc)
    messier, deepsky = build_openngc(rows)
    stars = build_hipparcos(args.hipparcos)
    os.makedirs(args.out, exist_ok=True)

    def object_row(item):
        identifier, ra, dec, mag, type_name, name, aliases = item
        return [identifier, '%.6f' % ra, '%.6f' % dec, format_mag(mag),
                type_name, name, '|'.join(aliases)]

    write_gzip_tsv(os.path.join(args.out, 'messier.tsv.gz'),
                   ['id', 'ra_deg', 'dec_deg', 'mag', 'type', 'name', 'aliases'],
                   [object_row(item) for item in messier])
    write_gzip_tsv(os.path.join(args.out, 'openngc.tsv.gz'),
                   ['id', 'ra_deg', 'dec_deg', 'mag', 'type', 'name', 'aliases'],
                   [object_row(item) for item in deepsky])
    write_gzip_tsv(os.path.join(args.out, 'hipparcos.tsv.gz'),
                   ['hip', 'ra_deg', 'dec_deg', 'mag'],
                   [[str(hip), '%.6f' % ra, '%.6f' % dec, format_mag(mag)]
                    for hip, ra, dec, mag in stars])
    name_rows = []
    for hip in sorted(NAMED_STARS):
        identifier, name, aliases = NAMED_STARS[hip]
        name_rows.append([str(hip), identifier, name, '|'.join(aliases)])
    write_gzip_tsv(os.path.join(args.out, 'star_names.tsv.gz'),
                   ['hip', 'id', 'name', 'aliases'], name_rows)
    print('Built %d Messier, %d OpenNGC deep-sky, %d Hipparcos entries' %
          (len(messier), len(deepsky), len(stars)))


if __name__ == '__main__':
    main()
