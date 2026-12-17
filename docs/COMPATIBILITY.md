# Compatibility

This page describes supported platforms, features and the equipment that has actually been exercised so far. TouchUI is an early public preview (GitHub pre-release); field validation continues in the documented scope. See [RELEASE_REVIEW.md](RELEASE_REVIEW.md) for the current release status.

## Supported platforms

| Item | Requirement |
|---|---|
| Operating system | Windows 10 or 11, 64-bit |
| SharpCap | SharpCap 4.1, 64-bit, with scripting enabled |
| Browser | Modern Edge, Chrome or Safari; desktop console and phone portrait layout |
| Installer runtime | Bundled trimmed Python runtime in the per-user Windows preview installer; the current preview installer is unsigned (Windows SmartScreen warning) |
| Source preview | Python 3.11+ with `tkinter`; optional `psutil` only improves read-only process details in the launcher |
| Network | Loopback `127.0.0.1` by default; optional same-LAN phone pairing requires explicit opt-in and manual firewall permission |

## Feature compatibility

| Area | Status |
|---|---|
| Camera controls | Exposure, Gain, Binning and supported format controls; writes use readback where supported |
| Mount control | Hold-to-move directional pad, stop buttons, Tracking, GoTo and Sync for connected ASCOM / ASCOM Alpaca mounts; connection, capability and safety checks still apply |
| Crosshair overlay | Mount-card corner toggle for SharpCap's native `Alternative Crosshair` / `No Reticule` reticules; reads state from SharpCap and never sends camera, mount movement or Tracking commands |
| GoTo altitude gate | Targets below 30° are blocked when site/star-time data is available; targets are disabled when site data is unavailable |
| Offline catalogs | Messier, OpenNGC deep-sky objects, Bright Star Catalog stars and SharpCap solar-system objects |
| Live preview (Control) | Optional, read-only, bounded single-frame JPEG polling at roughly 3–4 fps; off by default; stops when hidden, closed or offline |
| Capture | SharpCap native `SaveAsViewed` path; saves to the folder SharpCap is configured to use |
| Phone connection | Opt-in LAN mode with one-time QR pairing; temporary memory-only session; no long-term credential in the QR code |
| Night and touch modes | Touch-first large controls by default, optional compact mode, red night vision, brightness 45%–100%, high-contrast buttons; preferences stored in browser only |
| Interface languages | English, Simplified Chinese, Traditional Chinese |

## Tested so far

The following have been exercised in development, automated checks and field testing:

- SharpCap **Test Camera** and desktop saves/preview runs during development.
- **ZWO ASI585MC** desktop checks, including capture and desktop preview sessions in earlier validation rounds.
- An **ASCOM OmniSim simulated mount** for control, jog, stop, Tracking and GoTo/Sync flows.
- An **iOptron HAE 29C EC** real mount in **AA mode** with a **Sky Simulator** simulated camera — earlier end-to-end checks passed (2026-12-17).
- **Real-hardware field test (2026-12-17):** an **iOptron HAE 29C EC** real mount in **AA mode**, a **ZWO ASI585MC** camera and a **Surface Go 3**. Mount connection, camera controls, GoTo, Tracking, plate solving, annotation, offline catalog and native capture passed; the operator recorded field acceptance as passed for this equipment combination.
- **Physical iPhone Safari (2026-12-17):** LAN/QR pairing and the `/control` page on a physical iPhone Safari browser, including arrow direction controls after the iOptron per-axis jog correction; arrow-only labels (no RA/Dec or compass headings).
- Per-user Windows preview installer `0.1.0-preview-20261217`: clean-installed and verified on the Surface Go 3, including bundled-runtime tests and launcher self-test.
- Automated browser behavior tests using headless Chromium against a fake local server; desktop and phone portrait layouts.
- Clean-package tests on a copy of the built source package.

## Not yet field-validated

The public preview is released with the following limitations documented; do not assume every setup is covered:

- Real sky/optics remaining scope: explicit Solve + Sync on real sky and broader optics/fields. Real-sky plate solving, annotation, catalog GoTo and Tracking passed in the 2026-12-17 field test.
- Broader real-mount coverage: the **iOptron HAE 29C EC in AA mode** has passed current checks with both a Sky Simulator camera and a real ZWO ASI585MC, and its iOptron ASCOM V10.02 per-axis jog signs are verified in AA/AltAz mode. Other iOptron models, connection modes and firmware versions, other ASCOM drivers, and long-session/disconnect/stop-lease edge cases still need supervised validation.
- Real camera long-duration runs and exception paths: repeated sessions, session expiry/exhaustion, reconnect/switch, Binning re-identification, temporary preview cleanup and SharpCap stability.
- Physical **iPhone Safari** remaining edge cases: background/lock-screen/offline stop, LAN-off confirmation, session invalidation and preview recovery; different Windows DPI values and physical touch hardware. QR/LAN pairing and on-page direction controls passed on 2026-12-17.
- Final Windows installer: the preview installer is unsigned, and in-place upgrade from an older public release plus final release-artifact checks remain to be recorded after publication (first public preview). Clean per-user installation was verified on the Surface Go 3 on 2026-12-17.

## Known limits

- The Control console is not a full replacement for SharpCap's camera selection, capture settings or advanced imaging features; configure those in SharpCap.
- Connected ASCOM and ASCOM Alpaca mounts are supported by default without a vendor allowlist. Non-ASCOM/native mount types remain unsupported. The iOptron HAE 29C EC in AA mode with a ZWO ASI585MC has passed current field checks (including arrow direction mapping via the iOptron ASCOM V10.02 override); other vendors, models, connection modes and disconnect/stop edge cases still need real-hardware verification.
- The Control page does not save preview frames; capture saves the current SharpCap view through SharpCap's own settings.
- The Observing workspace is experimental, disabled by default and unsupported. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).
- There is no built-in TLS for the local HTTP server; use TouchUI only on loopback or a trusted private network.
- TODO: SharpCap does not currently expose a public scripting API for showing or hiding its built-in Camera Controls panel. TouchUI does not use SharpCap's internal AvalonDock UI state; if SharpCap later provides a supported API or shortcut, add a `/control` Mount control for it.
- The `/control` Mount **Crosshair / 十字准线** toggle uses SharpCap's public `Reticules` API (`Alternative Crosshair` / `No Reticule`). It requires SharpCap 4.1 with the reticule modes available; if they are absent the button stays disabled. Verified with the SharpCap scripting runtime and simulated browser/backend tests, not yet field-validated with real optical alignment hardware.
