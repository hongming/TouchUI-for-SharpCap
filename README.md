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

## Key Features

- Full-field, low-latency Live View
- Touch-friendly controls for exposure, gain, and display stretch
- Smooth preview and high-resolution viewing modes
- Manual telescope movement with press-and-hold controls
- Plate solving and celestial object identification
- Live celestial object annotations
- Honest source status (live / waiting / stalled) instead of presenting a stale frame as current
- Safe camera reconnects: a lost camera ends the preview session and never resumes automatically
- Browser-based access from computers, tablets, and smartphones
- Local operation without requiring an internet connection

## Project Status

ScopeSidecar is currently an experimental MVP.

It has been validated with a ZWO ASI585MC camera through SharpCap, a linked Sky Simulator mount, and a physical iPhone in Safari: Live View, exposure/gain/stretch control, 2×2 and full-resolution modes, high-resolution stills, manual mount movement with stop and lease safety, plate solving, and live object labels.

Validation under real observing conditions is still in progress. Real star fields and real telescope mounts have not yet been accepted, and mount movement remains allowlisted to the specifically verified simulator.

The project prioritizes simplicity, responsiveness, and practical observing needs over feature completeness. Development history is recorded in [CHANGELOG.md](CHANGELOG.md).

## Getting Started

ScopeSidecar has two local parts:

1. **Bridge adapter** — `scripts/sharpcap_start.py`, loaded inside SharpCap's scripting environment. It exposes a fixed, authenticated command set over loopback TCP.
2. **Gateway** — `bridge/gateway.py`, a local HTTP server that serves the `/observing` page and talks to the Bridge.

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

### 2. Load the Bridge inside SharpCap

In SharpCap, open **Scripting → Run Script** and run:

```text
C:\SharpCap-Bridge\scripts\sharpcap_start.py
```

The adapter listens on `127.0.0.1:8765` by default.

### 3. Start the Gateway

Either use the Windows launcher:

```bat
C:\SharpCap-Bridge\scripts\windows_launcher.cmd
```

or run it directly:

```bat
python -m bridge.gateway --host 127.0.0.1 --port 8080 --preview-fps 12
```

### 4. Open the observing page

Open `http://127.0.0.1:8080/observing` and paste the token once when prompted. It stays in page memory and is sent as an `Authorization: Bearer` header; it is not written to the URL or browser storage.

### Tests

```bat
python -m pytest -q
```

or, without pytest:

```bat
python -m unittest discover -s tests -q
```

### Safety and current limitations

- This is experimental software. Test mount movement with no equipment at risk first, and keep the mount's own stop control available.
- Mount movement is currently allowlisted to the explicitly verified Sky Simulator. Connecting a real mount requires a deliberate allowlist change and validation; do not assume support for an arbitrary ASCOM driver.
- The Gateway binds to loopback by default. Do not expose it to the internet. LAN access is an explicit, separate configuration and should only be used on a trusted network.
- Real-camera, real-mount, and real-sky validation is still in progress.

## Acknowledgements

Special thanks to Robin Glover, the creator of SharpCap, for developing such an excellent astronomical imaging application and providing scripting capabilities that make projects like this possible.

ScopeSidecar is an independent, unofficial project that works alongside SharpCap through its scripting capabilities. It is not affiliated with, endorsed by, or officially supported by SharpCap or its developer.

Clear skies!
