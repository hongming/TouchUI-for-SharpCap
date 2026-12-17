<p align="center">
  <img src="assets/pockethc.svg" width="132" height="132" alt="TouchUI for SharpCap logo">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

Control your camera, explore observing targets and capture images with large, touch-friendly controls. Keep SharpCap running on your Windows computer and use TouchUI as a convenient companion on a touchscreen, tablet or phone.

**Open source · MIT code · Local-first · No cloud account required**

English · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[What is it?](#what-is-touchui-for-sharpcap) · [What can I do?](#what-can-i-do) · [Compatibility](#will-it-work-with-my-equipment) · [Download & start](#where-can-i-download-it) · [Documentation](#documentation)

## What is TouchUI for SharpCap?

TouchUI for SharpCap is an independent, unofficial companion interface for SharpCap. SharpCap still runs on your Windows computer and handles the camera, live view and image capture. TouchUI adds a large-button browser console and a Windows launcher so you can operate comfortably from a touchscreen, tablet or phone — including in the dark with a red night-vision mode.

> **Preview release.** TouchUI for SharpCap is an early public preview (GitHub pre-release). Automated tests and Windows checks pass, including a **2026-12-17 real-hardware field test** on an **iOptron HAE 29C EC mount in AA mode**, a **ZWO ASI585MC camera** and a **Surface Go 3** (mount/camera connection, GoTo, Tracking, solving, annotation, catalog and capture), plus **physical iPhone Safari** LAN pairing and on-page direction controls. Broader mount coverage, long camera runs, explicit Solve + Sync and broader optics, some iPhone Safari edge cases and code signing remain outside the verified scope. See the [Release review](docs/RELEASE_REVIEW.md) for current status.

## What can I do?

| | |
|---|---|
| 📷 **Camera** | Adjust exposure, gain and supported camera settings |
| 🔭 **Mount** | Hold-to-move directional pad, stop button, Tracking and GoTo/Sync controls for connected ASCOM / ASCOM Alpaca mounts |
| 🎯 **Crosshair** | Toggle SharpCap's native `Alternative Crosshair` overlay from the Mount card corner; never sends camera, mount or Tracking commands |
| 🌌 **Targets** | Browse offline Messier, OpenNGC deep-sky, Bright Star Catalog and SharpCap solar-system targets, with a 30° altitude gate when site data is available |
| 🖼️ **Preview** | Optional low-rate read-only preview, off by default and stopped automatically when hidden, closed or offline |
| 💾 **Capture** | Save the current SharpCap view to your computer using SharpCap's own save path |
| 🌙 **Night & touch** | Touch-first large controls by default, red night vision, adjustable brightness, high-contrast buttons and optional compact mode |
| 📱 **Phone** | Optional one-time QR pairing for a phone on the same Wi-Fi/LAN — no long-term credential in the QR code |
| 🌐 **Languages** | English, 简体中文 and 繁體中文 |

## Screenshots

The Control console on desktop (simulated camera and mount):

![TouchUI for SharpCap desktop console](assets/readme/control-desktop.png)

<p align="center">
  <img src="assets/readme/control-mobile.png" width="280" alt="TouchUI for SharpCap mobile console">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/readme/control-login.png" width="430" alt="TouchUI for SharpCap connection code login">
</p>
<p align="center"><sub>Left: touch-first phone layout. Right: local connection code login.</sub></p>

## Will it work with my equipment?

- Windows 10 or 11, 64-bit
- SharpCap 4.1, 64-bit, with scripting enabled
- A modern browser: Edge, Chrome or Safari

**Tested so far:** automated and initial Windows checks; SharpCap Test Camera; **ZWO ASI585MC**; an ASCOM OmniSim simulated mount; an **iOptron HAE 29C EC mount in AA mode** with a **Sky Simulator** simulated camera; a **2026-12-17 real-hardware field test** on an **iOptron HAE 29C EC mount in AA mode** with a **ZWO ASI585MC camera** on a **Surface Go 3** (mount connection, camera controls, GoTo, Tracking, plate solving, annotation, offline catalog and capture); and **physical iPhone Safari** LAN pairing plus arrow direction controls. **Still being field-validated:** other iOptron models/connection modes/firmware and long-session or disconnect edge cases, long camera runs, explicit Solve + Sync and broader optics/fields, some physical iPhone Safari edge cases (background/lock-screen/offline-stop and preview recovery) and Windows installer code signing. TouchUI never changes mount Tracking, GoTo, Sync or movement on its own.

See [Compatibility](docs/COMPATIBILITY.md) for the full list and known limits.

## Where can I download it?

Download the latest preview from [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases). Run `TouchUI-for-SharpCap-Setup-0.1.0-preview-20261217.exe` for the per-user Windows installer, or download the source ZIP. Each release lists SHA-256 checksums. The preview installer is not code-signed, so Windows may show an unknown-publisher or SmartScreen warning. Complete installation, upgrade, uninstall and source-run steps are in [Quick Start](docs/QUICK_START.md).

## How do I get started?

1. Install TouchUI for SharpCap on your Windows computer (or follow the source preview steps in [Quick Start](docs/QUICK_START.md)).
2. Launch **TouchUI for SharpCap**.
3. Click **Start** in the launcher if SharpCap is not already running. When SharpCap and the local service are ready, the launcher offers two large choices: **This PC** opens the console locally, and **Phone or tablet** starts pairing.
4. Enter the **6-digit connection code** shown on the launcher's local login page and click **Connect SharpCap**.
5. Start observing: adjust exposure or gain, choose a target, open the optional preview, or click **Capture**.

- **Connecting from a phone** needs the phone and computer on the same Wi-Fi/LAN, an explicit opt-in in the launcher and a one-time QR scan. Step-by-step instructions, firewall guidance and how to turn it off are in [Mobile Connection](docs/MOBILE_CONNECTION.md).
- **Language:** the launcher and console default to English. A globe button in the launcher's top bar stays visible on every page and opens **简体中文 / 繁體中文 / English** choices; switching applies immediately without restarting the service or reissuing a QR code.
- **Launcher settings** group LAN access, the local connection code, connection details, logs, troubleshooting and advanced tools behind the gear button. The launcher follows the current state, so technical details stay out of the main flow unless needed.
- **Night and touch modes** are available from the **Night** button in the console header; details are in [Quick Start — Night and touch modes](docs/QUICK_START.md#night-and-touch-modes).
- Something not working? See [Troubleshooting](docs/TROUBLESHOOTING.md).

## Observing (experimental)

> **Experimental · unfinished · unsupported · no stability guarantee · manual exploration only.**

The optional Observing workspace ships in the same package for users who want to explore live view, deep-sky annotation and advanced observing workflows. It is disabled by default, is not started by the launcher and is outside the supported scope. Read [Observing experimental notes](docs/OBSERVING_EXPERIMENTAL.md) before trying it.

<p align="center">
  <img src="assets/readme/observing-experimental.png" width="460" alt="Observing experimental module login and warning">
</p>

## Documentation

**User guides**

- [Quick Start](docs/QUICK_START.md) — installation, first connection and using the console
- [Mobile Connection](docs/MOBILE_CONNECTION.md) — phone pairing over the local network
- [Compatibility](docs/COMPATIBILITY.md) — supported systems, tested equipment and limits
- [Troubleshooting](docs/TROUBLESHOOTING.md) — common problems and safe recovery
- [Security](docs/SECURITY.md) — local-first security model and credential handling

**Project docs**

- [Architecture](docs/ARCHITECTURE.md) — components, data flow and Control/Observing boundaries
- [Development](docs/DEVELOPMENT.md) — tests, packaging and contribution workflow
- [Contributing](CONTRIBUTING.md) — how to report issues, submit changes and report verification
- [Security policy](SECURITY.md) — private vulnerability reporting and supported preview scope
- [Observing (experimental)](docs/OBSERVING_EXPERIMENTAL.md)
- [Release Review](docs/RELEASE_REVIEW.md) — licensing, provenance and field-validation status

## License and acknowledgements

- Project source code is released under the **MIT License**; see [LICENSE](LICENSE).
- OpenNGC/Messier derived data is **CC BY-SA 4.0** (Mattia Verga); Bright Star Catalog derived data retains its upstream Public Domain declaration. Full provenance and bundled runtime licenses are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Many thanks to Robin Glover for creating SharpCap and making its scripting capabilities available to the community.
- TouchUI for SharpCap is an independent community project and is **not affiliated with or endorsed by SharpCap or its developer**.

## About this project

TouchUI was created by an amateur astronomy enthusiast to make observing with SharpCap more convenient.

The software was developed with extensive use of AI coding tools. Its design and features are driven by practical observing needs, with ongoing testing on real astronomical equipment.

Contributions, hardware reports and independent code reviews are welcome.
