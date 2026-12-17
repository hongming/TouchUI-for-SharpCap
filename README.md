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

## At the telescope

- **Frame the shot.** Browse offline Messier, NGC, IC and bright star catalogs. Use GoTo on a connected ASCOM or Alpaca mount, then hold an arrow to fine-tune and release to stop.
- **Adjust the view.** Drag the exposure and gain sliders. Switch to red night mode and dim the screen.
- **Capture the moment.** Check framing with the optional low-rate preview. SharpCap saves the image on your PC.

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="Desktop console">
  <img src="assets/readme/control-mobile.png" width="23%" alt="Phone console">
</p>

*Desktop and phone layouts with simulated equipment.*

## Try it locally

Windows 10/11 and SharpCap 4.1 (both 64-bit) with scripting enabled. No cloud account or phone app required.

1. [Download Windows preview](https://github.com/hongming/TouchUI-for-SharpCap/releases). Run the setup .exe and open TouchUI. Python is bundled.
2. With SharpCap closed, click **Start**. If it is already open, follow the launcher prompts.
3. Choose **This PC** and enter the six-digit code in your browser. For **Phone or tablet**, enable LAN access only on a trusted private network and scan the QR code.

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
