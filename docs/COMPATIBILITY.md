# Compatibility

This page describes supported platforms, features and the equipment that has actually been exercised so far. TouchUI is an early preview candidate; field validation is still in progress. See [RELEASE_REVIEW.md](RELEASE_REVIEW.md) for the current release status.

## Supported platforms

| Item | Requirement |
|---|---|
| Operating system | Windows 10 or 11, 64-bit |
| SharpCap | SharpCap 4.1, 64-bit, with scripting enabled |
| Browser | Modern Edge, Chrome or Safari; desktop console and phone portrait layout |
| Installer runtime | Bundled trimmed Python runtime in the Windows installer (planned; not yet published on GitHub Releases) |
| Source preview | Python 3.11+ with `tkinter`; optional `psutil` only improves read-only process details in the launcher |
| Network | Loopback `127.0.0.1` by default; optional same-LAN phone pairing requires explicit opt-in and manual firewall permission |

## Feature compatibility

| Area | Status |
|---|---|
| Camera controls | Exposure, Gain, Binning and supported format controls; writes use readback where supported |
| Mount control | Hold-to-move directional pad, stop buttons, Tracking, GoTo and Sync for validated mounts; manual movement is restricted to an allowlist |
| GoTo altitude gate | Targets below 30° are blocked when site/star-time data is available; targets are disabled when site data is unavailable |
| Offline catalogs | Messier, OpenNGC deep-sky objects, Bright Star Catalog stars and SharpCap solar-system objects |
| Live preview (Control) | Optional, read-only, bounded single-frame JPEG polling at roughly 3–4 fps; off by default; stops when hidden, closed or offline |
| Capture | SharpCap native `SaveAsViewed` path; saves to the folder SharpCap is configured to use |
| Phone connection | Opt-in LAN mode with one-time QR pairing; temporary memory-only session; no long-term credential in the QR code |
| Night and touch modes | Red night vision, brightness 45%–100%, high-contrast large buttons, glove mode; preferences stored in browser only |
| Interface languages | English, Simplified Chinese, Traditional Chinese |

## Tested so far

The following have been exercised in development and automated checks:

- SharpCap **Test Camera** and desktop saves/preview runs during development.
- **ZWO ASI585MC** desktop checks, including capture and desktop preview sessions in earlier validation rounds.
- An **ASCOM OmniSim simulated mount** for control, jog, stop, Tracking and GoTo/Sync flows.
- Automated browser behavior tests using headless Chromium against a fake local server; desktop and phone portrait layouts.
- Clean-package tests on a copy of the built source package.

## Not yet field-validated

The following are still release blockers and should not be assumed to work on every setup:

- Real sky and real optics: solving, deep-sky annotation, Solve + Sync, catalog GoTo and Tracking boundaries.
- Real **iOptron** mounts: site/sidereal-time reading, 30° altitude gating, explicit Tracking, small GoTo/Sync moves, hold-to-move/stop/lease/disconnect protection.
- Real camera long-duration runs and exception paths: repeated sessions, session expiry/exhaustion, reconnect/switch, Binning re-identification, temporary preview cleanup and SharpCap stability.
- Physical **iPhone Safari** touch, background/lock-screen/offline stop and preview recovery; different Windows DPI values and physical touch hardware.
- Final Windows installer build and upgrade validation on the production host.

## Known limits

- The Control console is not a full replacement for SharpCap's camera selection, capture settings or advanced imaging features; configure those in SharpCap.
- Mount manual movement is limited to validated simulator drivers until real-mount validation is complete.
- The Control page does not save preview frames; capture saves the current SharpCap view through SharpCap's own settings.
- The Observing workspace is experimental, disabled by default and unsupported. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).
- There is no built-in TLS for the local HTTP server; use TouchUI only on loopback or a trusted private network.
