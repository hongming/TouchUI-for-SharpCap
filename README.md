> [!NOTE]
> **Experimental branch — ESP32 Finder**
>
> This branch contains experimental ESP32 touchscreen support.
> For the existing TouchUI for SharpCap release, please use the main branch.

<p align="center">
  <img src="assets/pockethc.svg" width="76" height="76" alt="TouchUI for SharpCap logo">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

Leave the laptop on the table. Adjust exposure, point your telescope and capture the view from your phone or tablet. SharpCap keeps running on your Windows PC.

TouchUI uses SharpCap’s built-in [IronPython scripting interface](docs/ARCHITECTURE.md) to turn taps in your browser into SharpCap commands.

**⬇ [Download Windows preview](https://github.com/hongming/TouchUI-for-SharpCap/releases)** · [Quick start](docs/QUICK_START.md) · [Check compatibility](docs/COMPATIBILITY.md)

Unsigned preview installer. Windows may show a SmartScreen warning.

English · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

**[▶ Watch the demo on YouTube · Control SharpCap from your phone or tablet](https://www.youtube.com/watch?v=455gsVhDP5k)**

<p align="center">
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-pc-plate-solve.png" width="560" alt="Real-hardware field test: SharpCap plate solving and annotation with the TouchUI camera panel"></a>
  &nbsp;&nbsp;&nbsp;
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-mobile-liveview.png" width="220" alt="Real-hardware field test: TouchUI night-mode live preview and mount controls in iPhone Safari"></a>
</p>

*2026-12-17 · Under the stars with SharpCap plate solving on Surface Go 3 and night mode in iPhone Safari · ZWO ASI585MC · iOptron HAE 29C EC (AA)*

## What's new in 0.1.0-preview-20261223

- **Native console refinement:** the Windows native console now uses shorter labels, a compact single-row ✓/× status header, quick exposure and gain presets, larger focuser controls and a segmented catalog filter, with cards ordered Camera → Mount → Solve & annotation → Catalog → Capture → Focuser; the launcher Settings page now fits without scrolling at 150% Windows scaling.

## Current feature progress

**Working today on the Control experience (desktop/phone `/control` and the Windows native console):**

- **Control console:** camera exposure, gain, binning, colour space and output format; optional bounded read-only live preview; display stretch, zoom and night modes; `Save view` displayed-image save; raw PNG/FITS still capture and bounded AVI/SER recording; camera temperature and cooler controls when the camera exposes them; SharpCap target name, night mode, keep-awake and native live-view shortcuts; an already-running Live Stacking session (pause/resume/reset/auto stretch/auto white balance/save — never starts or stops stacking); selected ASCOM/ASCOM Alpaca mount Tracking, GoTo, Sync, Stop and hold-to-move jog; selected ASCOM electric focuser absolute move/step/stop; offline Messier/OpenNGC/bright-star catalogs and SharpCap Solve / Deep Sky Annotation.
- **Windows launcher and native console:** touch-friendly launcher with local/phone pairing, optional standalone (headless) startup flags (all default off; Level 1 post-sign-in only), and the dark native Tk console for camera, mount, Solve/annotation, catalog, capture and focuser.
- **Optional ESP32-P4 USB touch finder:** the firmware and host USB relay are in the repository, with offline catalogs, touch-first 4" display UI, night themes, camera selection, Solve/Solve Assist, target lock, preview performance work and simulated reliability/soak tooling. It is still **under active development and not a default off-the-shelf workflow**; the default product remains the Windows launcher + browser `/control` + optional native console.

*The following engineering work is still under validation and is not a released public feature.*

- **Phase 15 Stop & Sync (Finder):** simulation-level implementation of a narrow, simulator-only `finder.stop` STOP path and explicit main-axis Solve & Sync (`finder.sync.prepare/confirm/cancel/status`), including a protected one-time `SyncTo` write, WCS/calibration/freshness binding, STOP-vs-Sync races and firmware `SIM ONLY` UI. Default firmware, relay, adapter and Gateway write surfaces remain **closed**; production real-device enablement is **not enabled** and still requires separate design/approval (production switch, production priority channel, real pairing/session binding, rollback).
- **Validation status:** Phase 15 passed its L1 simulated/offline acceptance; an isolated Windows 10 test host (SharpCap 4.1.14211 + Test Camera 1 + ASCOM OmniSim, synthetic binding) completed host-side L2 tests for default-closed behavior, STOP via the simulated channel, STOP during solve, real Test Camera blind solve, Sync rejection paths with Tracking off, and a successful main-axis Solve & Sync with one native simulated-driver `SyncTo` call (replay consumed; solve invalidated). A separate ESP32-P4 board was flashed with **SIM-only** firmware; its live USB product link paired/authenticated and handled ordinary requests with the real Windows serial transport. Physical board touch presses of the SIM STOP / Solve & Sync UI, real-sky/real camera-and-mount alignment accuracy, and production enablement remain **not verified**. See [current validation status](docs/DEVELOPMENT.md) for the latest test summary; internal L2 evidence and engineering records are not packaged.

## ESP32 Finder (experimental branch)

This branch adds **ESP32 Finder**, a small touchscreen companion designed for visual astronomy: a 4-inch USB touchscreen that sits next to the telescope and shows a live view from the computer running SharpCap. The ESP32 **never connects to the camera directly**: SharpCap, the TouchUI Bridge and the USB relay keep running on a Windows PC and on the `main` branch product. There is no release firmware image yet; build the firmware from source.

**Implemented and verified offline (host simulation, browser and firmware build checks only — no real board or sky):**

- **Live Preview** of SharpCap's bounded read-only preview frames; touch zoom/pan, double-tap zoom and immersive view
- **Exposure / Gain** presets with readback; **Camera Selection** from SharpCap's own camera list (only after an explicit on-screen confirmation)
- **Plate Solving** (`Solve`) and **Object Identification** / sky annotation overlay from offline catalogs; Solve Assist (bounded temporary exposure)
- **Electronic** finder **Alignment**: the settings page records which point of the finder camera's field is the main telescope's optical axis
- **Target Lock** and **Angular Reticles** (crosshair, Telrad-style 0.5° / 2° / 4°, precision 0.25° / 0.5° / 1° rings drawn from a trusted plate-solve scale)
- **Night / Deep Night** display themes with a red monochrome preview, brightness and screen-off options
- **USB connection** through a loopback relay with a one-time pairing code and per-device secret

**Verified on real hardware in earlier builds (historical, not current source):**

- Core touchscreen and preview functions were exercised on an earlier build of the ESP32-P4 board; an earlier SIM-only image paired and authenticated over the real Windows USB serial transport.

**Not verified on hardware for the current version:**

- The current source revision has offline regression tests and firmware build verification only; final board flashing, physical touch, real SharpCap/camera/mount sessions, real sky and long runs are still pending.
- STOP and main-axis Solve & Sync exist only as simulator-only code that is **disabled in the default configuration** and are **not available for real mounts**.

**Planned (not implemented):** production mount-control enablement, final hardware validation and broader hardware compatibility testing.

See [docs/ESP32_FINDER.md](docs/ESP32_FINDER.md) for hardware, firmware build steps, pairing, limitations and feedback guidance. The firmware source (including its engineering notes and third-party notices) lives in the `firmware/` directory of this branch and is not part of the Windows product package.

## At the telescope

- **Frame the shot.** Browse offline Messier, NGC, IC and bright star catalogs. Expand **SharpCap target name** in the target card to write a chosen name into SharpCap, use GoTo on the connected ASCOM or Alpaca mount selected in SharpCap (select and connect the mount in SharpCap; TouchUI does not list, switch, connect or disconnect mounts), then hold an arrow to fine-tune and release to stop.
- **Adjust the view.** Drag the exposure and gain sliders, switch between cameras detected by SharpCap, choose a supported bit depth and PNG, FITS, AVI or SER output, and zoom SharpCap's view. On cameras that expose temperature and cooling controls, read the sensor temperature and explicitly set the target temperature or cooler switch; uncooled cameras stay read-only and never receive cooling commands. Expand the folded SharpCap shortcuts card to toggle SharpCap's own night mode and keep-awake setting or restore native live view. After starting Live Stacking in SharpCap, expand the folded **Live stacking** card to watch stacked/total frames and alignment drift, pause/resume, reset with confirmation, request auto stretch or auto white balance, and save the 16-bit stack or displayed view; TouchUI only controls an active SharpCap stack and never starts or stops stacking. Switch to red or deep-red night mode and dim the screen, optionally apply a display-only red filter to the live preview, or explicitly opt into the wide-screen multi-column demo in Night settings. Use the header **Jump** menu to move around the long page without sending device commands. For visual focusing, a folded **Quick focus** area inside the live-preview card and the folded **Electric focuser** footer control SharpCap's selected ASCOM focuser with explicit absolute moves, step buttons and stop readback; focusers without proven absolute movement stay read-only.
- **Capture the moment.** Check framing with the optional low-rate preview. The header **Save view** button saves the stretched view you see on screen; if SharpCap is set to a video format, the page switches to PNG/FITS automatically. For real raw PNG/FITS still frames (**Raw capture**) or bounded AVI/SER video recording, expand the folded **Real capture & recording** card; SharpCap writes the files on your PC. While a still, recording, preview or live stack is running, the top bar shows a priority active-task bar: recording, capture and focuser motion stay expanded, while stack and preview merge into one expandable summary line.

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="Desktop console">
  <img src="assets/readme/control-mobile.png" width="23%" alt="Phone console">
</p>

*Desktop and phone layouts with simulated equipment.*

## Try it locally

Windows 10/11 and SharpCap 4.1 (both 64-bit) with scripting enabled. **SharpCap Pro is required** — SharpCap lists Python Scripting as a Pro feature, and TouchUI runs as a SharpCap Python script. Some SharpCap features are also Pro-only. No cloud account or phone app required.

1. [Download Windows preview](https://github.com/hongming/TouchUI-for-SharpCap/releases). Run the setup .exe and open TouchUI. Python is bundled.
2. With SharpCap closed, click **Start**. If it is already open, follow the launcher prompts.
3. Choose **This PC** to open the console in your browser; the local launcher signs it in automatically without a connection code. For **Phone or tablet**, enable LAN access only on a trusted private network and scan the QR code.

Try SharpCap’s Test Camera first. Move the exposure slider and watch SharpCap update.

[Quick start](docs/QUICK_START.md) · [Phone pairing](docs/MOBILE_CONNECTION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [All guides](docs/README.md)

## About this project

An amateur astronomer built TouchUI to spend less time reaching for a mouse and more time looking at the sky. Development involved extensive use of AI coding tools. Hardware reports and independent code reviews are welcome.

[Report an issue](https://github.com/hongming/TouchUI-for-SharpCap/issues) · [Developer quick start](docs/developer/first-change.md) · [Contribute](CONTRIBUTING.md) · [Report a vulnerability](SECURITY.md)

<details>
<summary>Observing · disabled by default</summary>

> **Experimental · unfinished · unsupported · no stability guarantee · manual exploration only.**

[Observing](docs/OBSERVING_EXPERIMENTAL.md)

</details>

## License and acknowledgements

- Project source code is released under the **MIT License**; see [LICENSE](LICENSE).
- OpenNGC/Messier derived data is **CC BY-SA 4.0** (Mattia Verga); Bright Star Catalog derived data retains its upstream Public Domain declaration. Full provenance and bundled runtime licenses are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Many thanks to Robin Glover for creating SharpCap and making its scripting capabilities available to the community.
- TouchUI for SharpCap is an independent community project and is **not affiliated with or endorsed by SharpCap or its developer**.
