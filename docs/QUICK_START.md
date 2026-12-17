# Quick Start

This guide takes you from a clean Windows computer to a working TouchUI for SharpCap console. TouchUI is a companion to SharpCap: SharpCap keeps control of the camera and image capture, while TouchUI provides a touch-friendly browser console and a Windows launcher.

> **Preview release.** Download the per-user Windows installer and source package from [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases). This is an early public preview (pre-release): automated checks and a **2026-12-17 real-hardware field test** pass with an **iOptron HAE 29C EC mount in AA mode**, **ZWO ASI585MC camera** and **Surface Go 3**; physical **iPhone Safari** LAN pairing and direction controls are also confirmed. Broader mount coverage, long camera runs, explicit Solve + Sync and broader optics, some iPhone Safari edge cases and code signing remain outside the verified scope. The preview installer is unsigned. See [RELEASE_REVIEW.md](RELEASE_REVIEW.md).

## Requirements

- Windows 10 or 11, 64-bit
- SharpCap 4.1, 64-bit, with scripting enabled
- A modern browser: Edge, Chrome or Safari
- For the source package only: Python 3.11 or newer with `tkinter` (the Windows installer bundles its own runtime)

## Option A — Windows installer (preview, recommended)

1. Download `TouchUI-for-SharpCap-Setup-0.1.0-preview-20261217.exe` from [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases) and, if you want to verify it, compare its SHA-256 with the checksum published on the release page. The preview installer is not code-signed, so Windows may show an unknown-publisher or SmartScreen warning.
2. Run the installer. It is per-user, defaults to `%LOCALAPPDATA%\Programs\PocketHC`, needs no administrator rights, installs its own Python runtime, and creates the credential file under `%LOCALAPPDATA%\PocketHC` without displaying it.
3. Launch **TouchUI for SharpCap** from the Start menu or the desktop shortcut.
4. Click **Start** in the launcher. It starts SharpCap with the fixed control script if SharpCap is not already running, waits for the local bridge, starts the local control service, and then shows two large choices: **This PC** and **Phone or tablet**.
5. Choose **This PC** to open `http://127.0.0.1:8080/control` in your browser. The local login screen shows the **6-digit connection code** masked as `••••••`; click **Show code** or **Copy connection code** if needed, enter it in the console and click **Connect SharpCap**.
6. Use the console to adjust exposure and gain, control the mount, query the offline catalogs, optionally open the read-only live preview, or capture the current SharpCap view to your computer.

To update, run a newer installer over the existing per-user installation; your settings and connection credential under `%LOCALAPPDATA%\PocketHC` are preserved. When you uninstall, `%LOCALAPPDATA%\PocketHC` is intentionally kept; remove it manually only if you want to erase the credential and settings.

If you need to type the full connection credential manually, expand **Advanced connection options** on the login page. Everyday use only needs the 6-digit connection code.

## Option B — Run from source

The source package does not include a bundled Python runtime.

1. Extract the source package and, in the extracted folder, run once:

   ```powershell
   python scripts\windows_prepare.py
   ```

2. Load the SharpCap control script. In SharpCap choose **Scripting → Run Script** and select `scripts\sharpcap_start.py`. The launcher's **Start** button can also do this automatically.
3. Start the launcher:

   ```powershell
   python scripts\windows_launcher.py
   ```

   Then click **Start** and choose **This PC** or **Phone or tablet** when ready. Alternatively, start only the local service from a terminal:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_gateway.ps1 -Port 8080
   ```

4. Open `http://127.0.0.1:8080/control`, enter the 6-digit connection code shown in the launcher's local login page, and click **Connect SharpCap**.

From source, the local service stays on loopback (`127.0.0.1`) unless you use the launcher and explicitly enable LAN access. The launcher only stops the local service it started itself; it never stops SharpCap, the camera or the mount, and never changes Windows Firewall settings.

## What happens when SharpCap is already running

If SharpCap is already running without `scripts\sharpcap_start.py` loaded, the launcher will not inject a script or force-close SharpCap. Either:

- In SharpCap choose **Scripting → Run Script** and select `scripts\sharpcap_start.py`, then use the launcher to start or reuse the local control service; or
- Close SharpCap normally and click **Start** again.

SharpCap does not automatically select a camera or connect a mount. Choose your camera and mount in SharpCap as usual.

## First look around the console

- **Camera:** adjust Exposure and Gain, Binning and supported format controls. Writes are verified by readback where supported.
- **Mount:** use the directional pad (hold to move, release to stop), the dedicated stop buttons, Tracking, and GoTo/Sync for connected ASCOM or ASCOM Alpaca mounts that expose the required capabilities. GoTo checks the 30° altitude gate when site data is available. TouchUI never changes Tracking automatically, and non-ASCOM/native or unsupported mounts are refused.
- **Crosshair:** use the **Crosshair** button in the corner of the Mount card to toggle SharpCap's native `Alternative Crosshair` overlay on or off. The button reads the current SharpCap reticule state and sends no camera, mount movement or Tracking commands.
- **Targets:** choose a catalog kind or search by name. Offline catalogs include Messier, OpenNGC deep-sky objects, Bright Star Catalog stars and SharpCap solar-system objects. Targets below 30° or unavailable without site data are disabled.
- **Live preview:** optional and off by default. Open the card, click **Start preview**, and stop it manually or let it stop when the tab is hidden, the page is closed, or the network drops. Preview is read-only, low-rate and bounded; it does not save frames.
- **Capture:** click **Capture** in the console header to call SharpCap's native **SaveAsViewed** path. The photo is saved on your computer in the folder SharpCap is configured to use.
- **Night and touch:** controls use finger-friendly large touch sizes by default. Click **Night** in the top-right corner for red night vision, overall brightness (45%–100%), high-contrast buttons and optional **Compact mode** (denser controls for mouse and high-density desktop use). These preferences are stored only in the browser.

## Connecting a phone

Local-browser connections on the same computer are the default. To use a phone on the same Wi-Fi or LAN, choose **Phone or tablet** in the launcher, explicitly allow local-network access when asked, and scan the one-time QR code. The launcher shows "Device paired" only after the phone reports a successful redemption to the local service. See [MOBILE_CONNECTION.md](MOBILE_CONNECTION.md) for every step, firewall guidance and how to turn it off again.

## Language and launcher settings

The launcher and Control page default to **English** when no language has been saved yet. A globe language button is always visible in the launcher's top bar on every page. Click it and choose **简体中文**, **繁體中文** or **English**; the change applies immediately, keeps the current page, busy state and QR countdown, and never restarts the local service or reissues a QR code. The choice is shared with the Control page on the same computer.

Click the gear button in the top-right corner to open **Settings**:

- **LAN access:** enable or disable phone access. Turning it off asks for confirmation and restarts only a launcher-owned service on loopback.
- **Local connection code:** show, hide or copy the 6-digit code for this computer.
- **Connection details, Troubleshooting and Logs:** diagnose SharpCap, bridge and Gateway state, and open the launcher log folder.
- **Advanced:** refresh status, start or stop a launcher-owned service, and open the script folder or the experimental Observing entry only when needed.

## Closing and stopping

- Closing the launcher stops only the local control service that the launcher started. It does not stop SharpCap, the camera or the mount.
- An externally started local service is never stopped or reused if its build or edition does not match; the launcher explains the conflict instead.
- Use the stop buttons in the console to stop mount motion. Read the stop confirmation notice if the mount does not confirm a stop.

## Next steps

- [MOBILE_CONNECTION.md](MOBILE_CONNECTION.md) — pair a phone over the local network
- [COMPATIBILITY.md](COMPATIBILITY.md) — supported systems and tested equipment
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — common problems and safe fixes
- [SECURITY.md](SECURITY.md) — local-first security model
- [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md) — optional experimental Observing module
