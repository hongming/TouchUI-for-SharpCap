# Release Review (licensing, provenance and field validation)

Date: 2026-12-17. This is an engineering review record, not legal advice. Release status: **public preview (`public-preview`, GitHub pre-release)**.

## Licensing and provenance decisions confirmed by the project owner

On 2026-12-16 the project owner confirmed the following recommendations item by item:

1. **Star common-name table** `bridge/catalog_data/star_names.tsv.gz` (16 entries): keep the manually curated factual name/alias mapping; per-entry sources and rationale are recorded in `bridge/catalog_data/star_names_sources.md`; do not copy IAU-CSN database contents.
2. **Bright Star Catalog data** `bridge/catalog_data/stars.tsv.gz`: publish on the basis of the upstream `aduboisforge/Bright-Star-Catalog-JSON` README Public Domain declaration; retain the upstream declaration, Yale/Harvard BSC5 provenance, and modification notes.
3. **OpenNGC / Messier derived data**: retain the CC BY-SA 4.0 license, Mattia Verga attribution, `LICENSE-OpenNGC.txt`, modification notes and upstream acknowledgement; use the current simplified license statement and adjust if the rights holder or a contributor raises a concrete objection.
4. **Whole-package license compatibility**: use a split-license approach — project source code MIT; OpenNGC/Messier derived data CC BY-SA 4.0; Bright Star Catalog data retains its upstream Public Domain declaration; do not describe the whole package as pure MIT. Full notices ship with the ZIP and installer.
5. **Bundled CPython/Tcl/Tk runtime**: keep the trimmed CPython 3.13.5 + Tcl/Tk runtime; PSF/Tcl/Tk license files ship with the installer and are described in `THIRD_PARTY_NOTICES.md`.
6. **Metadata links**: installer publisher/support/update links point to the actual project repository (`https://github.com/hongming/TouchUI-for-SharpCap`, `/issues`, `/releases`); updated 2026-12-17. Do not fabricate unrelated links.

## Product package structure (confirmed at the same time)

- Single product package, single codebase, single credential/data directory (`%LOCALAPPDATA%\PocketHC\token` / `POCKETHC_TOKEN`).
- The default entry starts only Control (`bridge.gateway_control` + `scripts/sharpcap_start.py`).
- Observing ships in the package but is disabled by default, requires manual entry, and is clearly marked in UI and docs as experimental, unsupported and without a stability guarantee.
- Compatibility identifiers remain stable: install directory `%LOCALAPPDATA%\Programs\PocketHC`, data directory `%LOCALAPPDATA%\PocketHC`, installer AppId, `assets/pockethc.ico`, internal module/build-marker prefixes, and so on.

## Field-validation update (2026-12-17)

- **iOptron HAE 29C EC in AA mode with Sky Simulator (earlier run):** current end-to-end checks passed on the real mount with a **Sky Simulator** simulated camera; this remains the simulator integration baseline.
- **Real-hardware field test (passed):** the project owner tested an **iOptron HAE 29C EC in AA mode** with a **ZWO ASI585MC** camera on a **Surface Go 3**. Mount connection, camera controls, GoTo, Tracking, plate solving, annotation, offline catalog/object list and native capture all succeeded, and the operator recorded field acceptance as passed for this equipment combination. Explicit Solve + Sync, broader optics/fields, other mount models/modes/firmware, long runs and physical phone Safari remain open below.
- **Physical iPhone Safari (2026-12-17):** LAN/QR pairing and `/control` on a physical iPhone Safari browser were exercised with the real mount. Testing found and fixed two issues: the Windows bundled launcher could not identify its own Gateway PID without `psutil` (read-only `netstat` fallback added, commit `cba5c30`), and direction controls were inverted with RA/Dec and compass labels. Direction buttons are now arrow-only with neutral labels, and the measured iOptron ASCOM V10.02 AltAz per-axis override uses axis 0 `-1.0`, axis 1 `+1.0` (commit `9bf27a3`). The operator confirmed all four directions and labels correct.
- **Windows installer:** per-user installer `0.1.0-preview-20261217` was built on Windows with Inno Setup and clean-installed on the Surface Go 3 (`%LOCALAPPDATA%\Programs\PocketHC`); bundled-runtime tests ran 122 OK, the launcher self-test passed without token leakage, and legacy directories and old shortcuts were removed. The preview installer is unsigned.

## Known limitations for the public preview (`public-preview`)

The release is published as a GitHub pre-release with these documented limitations; do not claim stable or universal hardware support:

1. **Real sky (remaining scope)**: explicit Solve + Sync on real sky and broader optics/fields. Real-sky plate solving, annotation, catalog GoTo and Tracking passed in the 2026-12-17 field test; keep automated coverage for the rest.
2. **Broader real-mount coverage**: the iOptron HAE 29C EC in AA mode has passed current checks with both a Sky Simulator camera and a real ZWO ASI585MC camera, including the measured iOptron ASCOM V10.02 AltAz per-axis jog signs; other iOptron models, connection modes and firmware versions, other ASCOM drivers and long-session/disconnect/stop-lease edge cases are still open. Keep the 30° altitude gate, explicit Tracking and stop obligations guarded on every mount.
3. **Real camera long-duration runs and exception paths**: repeated sessions/long runs, session expiry/exhaustion, reconnect/switch, Binning re-identification, temporary preview file limits and cleanup, SharpCap stability.
4. **Physical iPhone Safari remaining edge cases**: background/lock-screen/offline stop, LAN-off confirmation, session invalidation and preview recovery; QR/LAN pairing and on-page direction controls passed on 2026-12-17. Use an approved temporary tunnel and do not open the firewall by default.
5. **Windows installer and signing**: preview installer is unsigned (SmartScreen/unknown-publisher warning) and is the first public preview, so an in-place upgrade from an older public release has not yet been recorded; clean/replacement installation on the Surface Go 3 and release-artifact checks are verified before publication.

Observing is an experimental, unsupported module; its feature completeness is not a release blocker for the official package, but default Control isolation, the manual entry point and the experimental warning must pass package tests.
