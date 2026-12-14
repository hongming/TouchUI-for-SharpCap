# ScopeSidecar

**Less time finding. More time observing.**

ScopeSidecar is an independent, lightweight, touch-friendly observing interface designed for use with SharpCap, with a particular focus on visual astronomy.

## Why ScopeSidecar?

SharpCap is an excellent astronomical imaging application. However, its desktop interface is primarily designed for mouse and keyboard interaction, which can be less convenient when observing outdoors with a touchscreen, tablet, or smartphone.

As a visual observer, I often use an astronomical camera not to capture beautiful images, but to answer a few simple questions:

- Where is my telescope pointing?
- What am I looking at?
- Is the target within my eyepiece's field of view?

ScopeSidecar started as a personal experiment to make this process simpler, faster, and more intuitive.

## Two pages, one local service

ScopeSidecar serves two complementary pages from the same local Gateway:

- **`/control` — Control page (default).** A no-image control surface with large buttons and sliders. It is designed for touchscreens and for operating SharpCap from a phone or tablet without transferring camera images. It shows camera and mount status, controls exposure, gain, Binning, display stretch and manual mount movement, and can trigger SharpCap's plate solving, Deep Sky Annotation and catalog GoTo. The page transfers no images.
- **`/observing` — Observing page.** The full live-view workspace with low-latency preview, zoom and pan, plate solving, live object labels, high-resolution stills, mount controls, catalog search and SharpCap feature buttons.

Both pages share the same Light/Dark theme, centered status header, responsive landscape/mobile layout, 6-digit page short code login, explicit Tracking control and Stop safety.

## Key Features

### Startup and access
- **One-step Windows start**: double-click `scripts\windows_one_click.cmd` (or click **一键启动** in the launcher). It finds SharpCap, starts it with SharpCap's `/runscript` argument to load `scripts\sharpcap_start.py`, waits for the Bridge, starts or reuses the Gateway and opens `/control`.
- Lightweight Windows launcher with process/Bridge/Gateway status, Gateway start/stop for launcher-owned processes, page buttons, logs and a hidden-by-default **6-digit page short code** with Show and Copy controls.
- Browser-based access from computers, tablets and smartphones. Default configuration is loopback-only (`127.0.0.1`); local operation does not require internet access.

### Control page (`/control`)
- Large touch controls for exposure, gain, Binning and display stretch (black point / midtone / white point with auto and reset).
- Fixed bottom-left **拍摄一张** button triggers SharpCap's native **Save image exactly as shown** action (public `DisplayStretch.SaveAsViewed()` API, display stretch included). SharpCap chooses its own capture folder, date/time subfolder and filename (for example `Capture_00001_WithDisplayStretch.png`); the bridge does not create or rename files. It does not change camera or mount settings and is disabled while the camera is closed, capturing, or the mount is moving.
- Exposure/gain sliders write on release; numeric fields write on Enter or when they lose focus.
- Mount press-and-hold jog pad with speed selection, release-to-stop, 5 s lease, 750 ms heartbeat, and stop on blur, page hide or network loss. Independent Stop button.
- Explicit, confirmed **Tracking** button (open/close). GoTo, Sync, Stop and jog never change Tracking on their own.
- **Solve**, **Deep Sky Annotation** (open/close SharpCap's native annotation window), **Solve + Sync** and catalog **GoTo** selected target.
- Static local catalog search (110 Messier, OpenNGC deep-sky and 118,218 Hipparcos stars), Light/Dark theme, no image transfer.

### Observing page (`/observing`)
- Full-field, low-latency Live View with smooth/high-resolution viewing modes and full-resolution stills.
- Honest source status (live / waiting / stalled / identity unavailable) instead of presenting a stale frame as current.
- Safe camera reconnects: a lost camera ends the preview session and never resumes automatically.
- Plate solving, object identification, calibrated live labels, and the same SharpCap feature buttons (solve, Deep Sky Annotation toggle, solve + sync, GoTo).
- Mount jog pad, catalog and explicit Tracking button; switching Tracking invalidates old calibration labels so they are not shown against a stale pointing state.
- Four panels/tabs on desktop and mobile: Image, Mount, Target, SharpCap features.

### Static catalog

The local catalog is maintained by the project and queried by the Gateway
locally, without using the network or private SharpCap APIs. It contains three
separate catalogs: 110 Messier objects, 13,262 OpenNGC deep-sky objects, and
118,218 Hipparcos stars (positions propagated from J1991.25 to J2000). Messier,
deep-sky and star filters are available in both pages. Data sources, licenses
(OpenNGC CC BY-SA 4.0; ESA Hipparcos via HEASARC) and rebuild steps are in
[bridge/catalog_data/README.md](bridge/catalog_data/README.md).

### Safety and authentication
- A random per-user token is the root secret. The launcher also displays a stable 6-digit short code derived from it with SHA-256. Either the short code or the full token can be entered in the login box.
- The short code is accepted only from loopback clients and only when a browser `Origin` is loopback (or absent). A Gateway exposed directly to a LAN with `--allow-lan` still requires the full token from non-loopback clients.
- Credentials stay in page memory; they are not written to the URL, browser storage or logs. Only the Light/Dark theme preference is stored locally.
- Mount commands are allowlisted to explicitly verified simulator drivers. GoTo and Sync require an allowlisted mount with `Tracking=true`. When Tracking is enabled, GoTo runs immediately without a dialog; when Tracking is off, the GoTo button only prompts to enable Tracking first without sending a mount command. Sync and Tracking changes keep their confirmation dialogs. The pages never change Tracking automatically; only the explicit Tracking button does, with confirmation, capability and idle checks, and readback verification.
- The launcher never stops SharpCap. It stops only the Gateway child process it created itself.

## Project Status

ScopeSidecar is currently an experimental MVP.

It has been validated with:
- a ZWO ASI585MC camera through SharpCap, a linked Sky Simulator mount, and a physical iPhone in Safari for Live View, exposure/gain/stretch control, 2x2 and full-resolution modes, high-resolution stills, manual mount movement with stop and lease safety, plate solving, and live object labels;
- a Test Camera and the ASCOM OmniSim mount for the no-image `/control` page, observing-page UI sync, solve + sync, catalog GoTo, Deep Sky Annotation open/close, explicit Tracking control, short-code login on a real Chromium page, and one-step Windows cold start;
- a physical iPhone for the `/control` page layout and touch controls. The observing page was checked in a mobile WebKit viewport this round, not retested on the physical iPhone.

Validation under real observing conditions is still in progress. Real star fields and real telescope mounts (such as iOptron) have not yet been accepted. Mount movement remains allowlisted to the specifically verified simulator.

The project prioritizes simplicity, responsiveness, and practical observing needs over feature completeness. Development history is recorded in [CHANGELOG.md](CHANGELOG.md).

## Getting Started

ScopeSidecar has two local parts:

1. **Bridge adapter** — `scripts/sharpcap_start.py`, loaded inside SharpCap's scripting environment. It exposes a fixed, authenticated command set over loopback TCP.
2. **Gateway** — `bridge/gateway.py`, a local HTTP server that serves the `/control` and `/observing` pages and talks to the Bridge.

### Requirements

- Windows with SharpCap 4.1 (64-bit) and scripting enabled.
- CPython 3.11+ for the Gateway and Windows launcher.
- A modern browser on the same machine. The default configuration is loopback-only (`127.0.0.1`).

The included Windows scripts currently expect the repository at `C:\SharpCap-Bridge`. If you place it elsewhere, update `PROJECT_ROOT` in `scripts/sharpcap_start.py` and `$root` in `scripts/start_gateway.ps1`.

### 1. Create the local token

```bat
python scripts\windows_prepare.py
```

This creates a per-user token at `%LOCALAPPDATA%\SharpCapBridge\token` and does not print it. Never commit or share this file.

### 2. Recommended: one-step start on Windows

Double-click:

```bat
C:\SharpCap-Bridge\scripts\windows_one_click.cmd
```

It starts SharpCap with `/runscript C:\SharpCap-Bridge\scripts\sharpcap_start.py`, waits for the Bridge on `127.0.0.1:8765`, starts or reuses the Gateway on `127.0.0.1:8080`, and opens the control page. The launcher window remains available for status, short code and logs.

If SharpCap is already running without the Bridge script, the launcher will not inject a script into it or start a second instance. Run **Scripting -> Run Script** manually, or close SharpCap and retry. The launcher never stops SharpCap. SharpCap opens without automatically selecting a camera or connecting a mount; select those in SharpCap as usual.

### Or start manually

In SharpCap, open **Scripting -> Run Script** and run:

```text
C:\SharpCap-Bridge\scripts\sharpcap_start.py
```

The adapter listens on `127.0.0.1:8765` by default. Then start the Gateway with the launcher:

```bat
C:\SharpCap-Bridge\scripts\windows_launcher.cmd
```

or directly:

```bat
python -m bridge.gateway --host 127.0.0.1 --port 8080 --preview-fps 12
```

### 3. Open a page

- **Control page (default)** — `http://127.0.0.1:8080/control`
- **Observing page** — `http://127.0.0.1:8080/observing`

Enter the 6-digit short code shown in the launcher (hidden behind **Show**, with **Copy short code**) or paste the full token. The credential stays in page memory and is sent with each request; it is not written to the URL or browser storage.

The page short code is derived from the token with SHA-256. It is accepted only from loopback clients and does not carry a non-loopback browser `Origin`; the Gateway substitutes the full token before forwarding to SharpCap.

### Tests

```bat
python -m pytest -q
```

or, without pytest:

```bat
python -m unittest discover -s tests -t tests -q
```

At this snapshot: 257 tests pass on macOS. Windows tests are run after each deployment to the test host.

### Safety and current limitations

- This is experimental software. Test mount movement with no equipment at risk first, and keep the mount's own stop control available.
- Mount movement is currently allowlisted to explicitly verified simulator drivers. Connecting a real mount requires a deliberate allowlist change and validation; do not assume support for an arbitrary ASCOM driver.
- GoTo and Sync require an allowlisted mount with `Tracking=true`; they never change Tracking themselves. Tracking is changed only by the explicit, confirmed Tracking button.
- The Gateway binds to loopback by default. Do not expose it to the internet. LAN access is an explicit, separate configuration and should only be used on a trusted network.
- Real-camera, real-mount, and real-sky validation is still in progress. GoTo cancellation was not demonstrated on OmniSim because its slew completed before Stop arrived.

## Acknowledgements

Special thanks to Robin Glover, the creator of SharpCap, for developing such an excellent astronomical imaging application and providing scripting capabilities that make projects like this possible.

ScopeSidecar is an independent, unofficial project that works alongside SharpCap through its scripting capabilities. It is not affiliated with, endorsed by, or officially supported by SharpCap or its developer.

Clear skies!
