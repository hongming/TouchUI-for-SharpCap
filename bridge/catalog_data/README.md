# Static local catalog data

These files are distributed with the source tree so catalog searches work offline.
They are read by `bridge/catalog.py`; the Gateway serves `catalog.query`
locally, outside the SharpCap adapter process.

## Files

| File | Contents |
| --- | --- |
| `messier.tsv.gz` | 110 Messier objects (`messier` kind) |
| `openngc.tsv.gz` | 13,262 non-Messier OpenNGC objects (`deep-sky` kind) |
| `stars.tsv.gz` | 9,096 Bright Star Catalog HR stars (`star` kind) |
| `star_names.tsv.gz` | 16 manually curated proper-name and alias mappings for common named stars |
| `LICENSE-OpenNGC.txt` | CC BY-SA 4.0 license text for OpenNGC-derived data |

TSV columns:

- Messier/OpenNGC: `id`, `ra_deg`, `dec_deg`, `mag`, `type`, `name`, `aliases`
  (aliases are `|`-separated; `mag` may be empty).
- Bright Star Catalog: `hr`, `ra_deg`, `dec_deg`, `mag` (J2000).
- Star names: `hr`, `id`, `name`, `aliases`.

Coordinates are for target lookup and GoTo, not precision astrometry.

## Sources, attribution and license status

> 当前采用的许可声明：本项目代码采用 MIT 许可证。本项目使用的 OpenNGC 数据采用 CC BY-SA 4.0 许可证，版权归 Mattia Verga 所有。

### Messier and deep-sky (OpenNGC)

- **Source**: [OpenNGC](https://github.com/mattiaverga/OpenNGC)
  (`database_files/NGC.csv` and `database_files/addendum.csv`).
  Credits: Mattia Verga, https://github.com/mattiaverga/OpenNGC.
  DOI: `10.21938/y.1ejWUD_MQ6b_eDFoVbbw`.
- **License**: OpenNGC is released under **CC BY-SA 4.0**. The upstream
  license text is in `LICENSE-OpenNGC.txt`. The derived files
  `messier.tsv.gz` and `openngc.tsv.gz` are distributed under CC BY-SA 4.0.
- **Changes**: duplicate/nonexistent entries and rows without coordinates were
  removed; Messier rows were separated into a 110-object catalog (OpenNGC's
  contested M102 entry is represented by NGC 5866 as a documented common
  identification); display identifiers, type names and aliases were
  normalised; only the columns needed for lookup were kept.
- **Upstream acknowledgements**: OpenNGC's README credits the
  NASA/IPAC Extragalactic Database (NED), HyperLEDA, SIMBAD (CDS, Strasbourg),
  HEASARC tables (`messier`, `mwsc`, `lbn`, `plnebulae`, `lmcextobj`,
  `smcclustrs`), Harold Corwin's NGC/IC Positions and Notes, and notes that
  some common names come from internet sources such as Wikipedia. Keep these
  acknowledgements with redistributed derived data.

### Bright Star Catalog stars

- **Source**: [aduboisforge/Bright-Star-Catalog-JSON](https://github.com/aduboisforge/Bright-Star-Catalog-JSON)
  (`BSC.json`), a JSON conversion of the Yale Bright Star Catalog v5, based on
  the Harvard TDC BSC5 catalog page. The JSON contains 9,096 stars (down to
  about magnitude 6.5) after the upstream cleanup removed 14 cluster entries.
  Positions and declinations are J2000 values supplied as sexagesimal strings.
- **License statement**: the upstream README states: “This is released into
  the Public Domain, use this JSON file however you wish free of charge.”
  The repository does not contain a separate `LICENSE` file; keep the upstream
  README statement and Yale/Harvard provenance with redistributed derived
  data. This engineering record is not a legal opinion.
- **Changes**: `tools/build_static_catalog.py` selects HR number, J2000 RA/Dec
  and magnitude; converts RA/Dec to decimal degrees; validates 9,096 unique HR
  entries and finite magnitudes; and keeps only the four columns needed for
  lookup. The upstream `Title HD` field is a spectral-type field and is not
  included as an HD identifier. The JSON has no HIP cross-identifications.
- **Release note**: this replaces the former Hipparcos file, which is no
  longer included in the source tree or package. The Bright Star
  Catalog JSON is a naked-eye catalog rather than a full faint-star catalog.

### Star proper names

- **Source**: `star_names.tsv.gz` is a 16-row table maintained manually in
  `tools/build_static_catalog.py` (`NAMED_STARS`), keyed by HR number. It
  preserves proper names and aliases used by ScopeSidecar, including IAU
  WGSN-style names, common names and Bayer designations. It is not a copy of
  the full IAU Catalog of Star Names (IAU-CSN).
- **License status**: per-entry provenance and basis are recorded in
  `star_names_sources.md`. This short table is a hand-curated factual mapping
  and is not a copy of the IAU-CSN database. The project owner reviewed and
  confirmed this handling on 2026-12-16 (see `THIRD_PARTY_NOTICES.md` at the
  package root and `docs/RELEASE_REVIEW.md`).

### License scope

- TouchUI for SharpCap project source code is licensed under the **MIT License**
  (see `LICENSE` at the package/repository root).
- OpenNGC-derived data are CC BY-SA 4.0. The Bright Star Catalog JSON carries
  the upstream Public Domain statement described above. These data licenses
  are separate from, and not overridden by, the MIT code license.

## Rebuilding

The source files are not downloaded automatically. With local copies of the
upstream files:

```bash
python3 tools/build_static_catalog.py \
  --openngc /path/to/OpenNGC-NGC.csv /path/to/OpenNGC-addendum.csv \
  --bsc-json /path/to/BSC.json \
  --out bridge/catalog_data
```

The builder requires only Python's standard library and verifies the expected
counts (110 Messier, 13,262 OpenNGC deep-sky, 9,096 Bright Star entries).
