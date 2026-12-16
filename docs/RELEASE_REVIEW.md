# Release Review (licensing, provenance and field validation)

Date: 2026-12-17. This is an engineering review record, not legal advice.

## Licensing and provenance decisions confirmed by the project owner

On 2026-12-16 the project owner confirmed the following recommendations item by item:

1. **Star common-name table** `bridge/catalog_data/star_names.tsv.gz` (16 entries): keep the manually curated factual name/alias mapping; per-entry sources and rationale are recorded in `bridge/catalog_data/star_names_sources.md`; do not copy IAU-CSN database contents.
2. **Bright Star Catalog data** `bridge/catalog_data/stars.tsv.gz`: publish on the basis of the upstream `aduboisforge/Bright-Star-Catalog-JSON` README Public Domain declaration; retain the upstream declaration, Yale/Harvard BSC5 provenance, and modification notes.
3. **OpenNGC / Messier derived data**: retain the CC BY-SA 4.0 license, Mattia Verga attribution, `LICENSE-OpenNGC.txt`, modification notes and upstream acknowledgement; use the current simplified license statement and adjust if the rights holder or a contributor raises a concrete objection.
4. **Whole-package license compatibility**: use a split-license approach — project source code MIT; OpenNGC/Messier derived data CC BY-SA 4.0; Bright Star Catalog data retains its upstream Public Domain declaration; do not describe the whole package as pure MIT. Full notices ship with the ZIP and installer.
5. **Bundled CPython/Tcl/Tk runtime**: keep the trimmed CPython 3.13.5 + Tcl/Tk runtime; PSF/Tcl/Tk license files ship with the installer and are described in `THIRD_PARTY_NOTICES.md`.
6. **Metadata links**: installer publisher links should later point to the actual project repository/home page; do not fabricate links now — update after the final repository address is set.

## Product package structure (confirmed at the same time)

- Single product package, single codebase, single credential/data directory (`%LOCALAPPDATA%\PocketHC\token` / `POCKETHC_TOKEN`).
- The default entry starts only Control (`bridge.gateway_control` + `scripts/sharpcap_start.py`).
- Observing ships in the package but is disabled by default, requires manual entry, and is clearly marked in UI and docs as experimental, unsupported and without a stability guarantee.
- Compatibility identifiers remain stable: install directory `%LOCALAPPDATA%\Programs\PocketHC`, data directory `%LOCALAPPDATA%\PocketHC`, installer AppId, `assets/pockethc.ico`, internal module/build-marker prefixes, and so on.

## Field-validation update (2026-12-17)

- **iOptron HAE 29C EC in AA mode:** current end-to-end checks passed on the real mount. The camera used for this run was **Sky Simulator** (simulated), so real-camera and real-sky coverage are still open. This partially closes the mount validation blocker; see blocker 2 below for what remains.

## Field-validation blockers (still open; status remains `internal-acceptance-only`)

1. **Real sky**: solving, deep-sky annotation, Solve + Sync, catalog GoTo and Tracking boundaries with real optics and a real star field.
2. **Broader real-mount coverage**: the iOptron HAE 29C EC in AA mode has passed current checks; other iOptron models, connection modes and firmware versions, and long-session/disconnect/stop-lease edge cases are still open. Keep the 30° altitude gate, explicit Tracking and stop obligations guarded on every mount.
3. **Real camera long-duration runs and exception paths**: repeated sessions/long runs, session expiry/exhaustion, reconnect/switch, Binning re-identification, temporary preview file limits and cleanup, SharpCap stability.
4. **Physical iPhone Safari**: Control page touch, long-press move/background/lock-screen/offline stop and preview recovery; use an approved temporary tunnel and do not open the firewall by default.
5. **Final build, deployment and upgrade validation**: sync to the final production host, clean old shortcuts, verify credential/user-data preservation and real ASI585MC preview.

Observing is an experimental, unsupported module; its feature completeness is not a release blocker for the official package, but default Control isolation, the manual entry point and the experimental warning must pass package tests.
