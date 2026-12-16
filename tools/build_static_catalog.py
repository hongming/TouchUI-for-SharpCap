#!/usr/bin/env python3
"""Build the tracked static catalog data files from public source data.

Sources:
  - OpenNGC NGC.csv + addendum.csv (CC BY-SA 4.0), J2000 coordinates.
  - BSC.json from aduboisforge/Bright-Star-Catalog-JSON, a JSON conversion of
    the Yale Bright Star Catalog v5 (J2000 HR stars, public domain per the
    upstream README).

The generated files live in bridge/catalog_data/ and are committed so the
bridge/Gateway runtime never downloads data or needs network access.
"""
import argparse
import csv
import gzip
import io
import json
import math
import os
import re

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

# Manually curated proper names already used by the local observing pages.
# Positions and magnitudes come from Bright Star Catalog HR entries. This is a
# small project-maintained table (IAU WGSN-style names, common names and Bayer
# designations), not a copy of the full IAU-CSN; see
# bridge/catalog_data/README.md for provenance and release-review notes.
NAMED_STARS = {
    424: ('Polaris', 'Polaris', ['Alpha UMi']),
    1457: ('Aldebaran', 'Aldebaran', ['Alpha Tau']),
    1708: ('Capella', 'Capella', ['Alpha Aur']),
    1713: ('Rigel', 'Rigel', ['Beta Ori']),
    1895: ('Theta1OriC', 'Theta1 Ori C / Trapezium', ['Trapezium', 'Theta1 Orionis C']),
    2061: ('Betelgeuse', 'Betelgeuse', ['Alpha Ori']),
    2326: ('Canopus', 'Canopus', ['Alpha Car']),
    2491: ('Sirius', 'Sirius', ['Alpha CMa']),
    2943: ('Procyon', 'Procyon', ['Alpha CMi']),
    5056: ('Spica', 'Spica', ['Alpha Vir']),
    5340: ('Arcturus', 'Arcturus', ['Alpha Boo']),
    6134: ('Antares', 'Antares', ['Alpha Sco']),
    7001: ('Vega', 'Vega', ['Alpha Lyr']),
    7557: ('Altair', 'Altair', ['Alpha Aql']),
    7924: ('Deneb', 'Deneb', ['Alpha Cyg']),
    8728: ('Fomalhaut', 'Fomalhaut', ['Alpha PsA']),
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


def build_bsc(path):
    with open(path, 'r', encoding='utf-8') as stream:
        rows = json.load(stream)
    if not isinstance(rows, list):
        raise ValueError('Bright Star Catalog JSON must contain a list')
    stars = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Bright Star Catalog JSON entry must be an object')
        hr = row.get('harvard_ref_#')
        if isinstance(hr, bool) or not isinstance(hr, int) or hr <= 0:
            raise ValueError('Invalid HR number: %r' % (hr,))
        if hr in seen:
            raise ValueError('Duplicate HR number: %d' % hr)
        seen.add(hr)
        epoch = row.get('Epoch')
        if isinstance(epoch, bool) or epoch != 2000:
            raise ValueError('Unexpected Bright Star Catalog epoch for HR %d: %r' % (hr, epoch))
        ra = parse_ra(row.get('RA'))
        dec = parse_dec(row.get('DEC'))
        if not 0.0 <= ra < 360.0 or not -90.0 <= dec <= 90.0:
            raise ValueError('Bright Star Catalog coordinates out of range for HR %d' % hr)
        mag = float(row.get('MAG'))
        if not math.isfinite(mag):
            raise ValueError('Invalid magnitude for HR %d' % hr)
        stars.append((hr, ra, dec, mag))
    stars.sort(key=lambda item: item[0])
    if len(stars) != 9096 or len(seen) != len(stars):
        raise ValueError('Unexpected Bright Star Catalog row count: %d' % len(stars))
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
    parser.add_argument('--bsc-json', required=True,
                        help='Bright-Star-Catalog-JSON BSC.json path')
    parser.add_argument('--out', required=True,
                        help='Output directory (normally bridge/catalog_data)')
    args = parser.parse_args()

    rows = read_openngc(args.openngc)
    messier, deepsky = build_openngc(rows)
    stars = build_bsc(args.bsc_json)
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
    write_gzip_tsv(os.path.join(args.out, 'stars.tsv.gz'),
                   ['hr', 'ra_deg', 'dec_deg', 'mag'],
                   [[str(hr), '%.6f' % ra, '%.6f' % dec, format_mag(mag)]
                    for hr, ra, dec, mag in stars])
    name_rows = []
    for hr in sorted(NAMED_STARS):
        identifier, name, aliases = NAMED_STARS[hr]
        name_rows.append([str(hr), identifier, name, '|'.join(aliases)])
    write_gzip_tsv(os.path.join(args.out, 'star_names.tsv.gz'),
                   ['hr', 'id', 'name', 'aliases'], name_rows)
    print('Built %d Messier, %d OpenNGC deep-sky, %d Bright Star entries' %
          (len(messier), len(deepsky), len(stars)))


if __name__ == '__main__':
    main()
