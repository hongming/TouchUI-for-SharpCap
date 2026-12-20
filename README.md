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

## What's new in 0.1.0-preview-20261220

- **Real capture & recording:** take raw PNG/FITS stills and bounded AVI/SER recordings, with a clear split between **Save view** and **Raw capture**, automatic format switching and stop confirmation bound to the selected camera.
- **More controls, safely gated:** electric focuser and Quick focus (±10/±100), camera temperature and cooling, Live Stacking pause/resume/reset/save for a stack already running in SharpCap, plus SharpCap target-name, native night-mode, keep-awake and live-view shortcuts.
- **Touch-first console refinements:** single-column layout by default (optional wide-screen demo), folded cards with live summaries, a priority active-task bar, header **Jump** navigation, deep-red night mode, a display-only preview red filter, in-page confirmations, visible disabled reasons and a cleaner narrow-screen header.
- **Reliability and safety:** capture, GoTo, Jog and focuser admission are serialized and checked, pending GoTos are invalidated on Stop, and camera/focuser stop and arrival require matching identity and readback. SharpCap still owns the devices; TouchUI never changes Tracking automatically.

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
