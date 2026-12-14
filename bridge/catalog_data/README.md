# Static local catalog data

These files are tracked with the source code so catalog searches work offline.
They are read by `bridge/catalog.py`; the Gateway serves `catalog.query`
locally, outside the SharpCap adapter process.

## Files

| File | Contents |
| --- | --- |
| `messier.tsv.gz` | 110 Messier objects (`messier` kind) |
| `openngc.tsv.gz` | 13,262 non-Messier OpenNGC objects (`deep-sky` kind) |
| `hipparcos.tsv.gz` | 118,218 Hipparcos stars (`star` kind) |
| `star_names.tsv.gz` | proper-name and alias mapping for common named stars |
| `LICENSE-OpenNGC.txt` | CC BY-SA 4.0 license text for OpenNGC-derived data |

TSV columns:

- Messier/OpenNGC: `id`, `ra_deg`, `dec_deg`, `mag`, `type`, `name`, `aliases`
  (aliases are `|`-separated; `mag` may be empty).
- Hipparcos: `hip`, `ra_deg`, `dec_deg`, `mag` (ICRS J2000 after proper-motion
  propagation; `mag` may be empty).
- Star names: `hip`, `id`, `name`, `aliases`.

Coordinates are for target lookup and GoTo, not precision astrometry.

## Sources and attribution

- **Messier and deep-sky**: [OpenNGC](https://github.com/mattiaverga/OpenNGC)
  (`database_files/NGC.csv` and `database_files/addendum.csv`), data by Mattia
  Verga, licensed CC BY-SA 4.0. `LICENSE-OpenNGC.txt` is the upstream license.
  The tracked derived files are therefore distributed under CC BY-SA 4.0.
  Changes: duplicate/nonexistent entries and rows without coordinates were
  removed; Messier rows were separated into a 110-object catalog (OpenNGC's
  contested M102 entry is represented by NGC 5866 as a documented common
  identification); display identifiers, type names and aliases were
  normalised; only the columns needed for lookup were kept.
- **Stars**: ESA Hipparcos catalogue (`ESA 1997, The Hipparcos and Tycho
  Catalogues, ESA SP-1200`), obtained from the HEASARC
  `heasarc_hipparcos.tdat.gz` dump
  (`https://heasarc.gsfc.nasa.gov/W3Browse/star-catalog/hipparcos.html`).
  Positions are the catalogue ICRS J1991.25 values propagated by +8.75 years
  to J2000 with `pm_ra` and `pm_dec`; Johnson V magnitudes were kept.
- **Star proper names**: the small named-star table preserves the proper
  names and aliases used by ScopeSidecar (IAU WGSN names and common star
  names).

## Rebuilding

The source files are not downloaded automatically. With local copies of the
upstream files:

```bash
python3 tools/build_static_catalog.py \
  --openngc /path/to/OpenNGC-NGC.csv /path/to/OpenNGC-addendum.csv \
  --hipparcos /path/to/heasarc_hipparcos.tdat.gz \
  --out bridge/catalog_data
```

The builder requires only Python's standard library and verifies the expected
counts (110 Messier, 13,262 OpenNGC deep-sky, 118,218 Hipparcos entries).
