# Quick Start

This guide takes you from a clean Windows computer to a working TouchUI for SharpCap console. TouchUI is a companion to SharpCap: SharpCap keeps control of the camera and image capture, while TouchUI provides a touch-friendly browser console and a Windows launcher.

> **Public preview.** Check [tested equipment and limitations](COMPATIBILITY.md) before connecting devices.

## Requirements

- Windows 10 or 11, 64-bit
- SharpCap 4.1, 64-bit, with scripting enabled and a **SharpCap Pro** license. SharpCap's official documentation lists Python Scripting as a SharpCap Pro feature, and TouchUI loads its adapter as a SharpCap Python script. Some SharpCap native features may also require Pro; TouchUI does not bypass SharpCap licensing.
- A modern browser: Edge, Chrome or Safari
- For the source package only: Python 3.11 or newer with `tkinter` (the Windows installer bundles its own runtime)

## Option A — Windows installer (preview, recommended)

1. Download `TouchUI-for-SharpCap-Setup-0.1.0-preview-20261223.exe` from [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases) and, if you want to verify it, compare its SHA-256 with the checksum published on the release page. The preview installer is not code-signed, so Windows may show an unknown-publisher or SmartScreen warning.
2. Run the installer. It is per-user, defaults to `%LOCALAPPDATA%\Programs\PocketHC`, needs no administrator rights, installs its own Python runtime, and creates the credential file under `%LOCALAPPDATA%\PocketHC` without displaying it.
3. Launch **TouchUI for SharpCap** from the Start menu or the desktop shortcut. The launcher opens as a tall narrow strip (default 360×720 logical pixels, minimum 340×600, not maximized) so it stays out of SharpCap's way; the Settings page fits all rows without scrolling at the default size in all three languages, including at 150% Windows display scaling, and longer diagnostics, help and logs pages scroll inside it. You can still resize the window.
4. Click **Start** in the launcher. It starts SharpCap with the fixed control script if SharpCap is not already running, waits for the local bridge, starts the local control service, and then shows two large choices: **This PC** and **Phone or tablet**.
5. Choose **This PC** to open `http://127.0.0.1:8080/control` in your browser. The launcher requests a one-time loopback login code and opens the console already signed in, so no connection code is needed. If automatic sign-in expires or you open the page manually, the login screen accepts the **6-digit connection code** shown in the launcher's local login page.
6. Use the console to adjust exposure and gain, control the mount, query the offline catalogs, optionally open the read-only live preview, or save an image to your computer. The header **Save view** button saves the current stretched SharpCap view; the **Real capture & recording** card takes raw PNG/FITS frames (**Raw capture**) or records SharpCap-native AVI/SER video with a 1–3600 second maximum duration. Clicking **Raw capture** or **Start recording** automatically switches SharpCap's **Save format** to the needed PNG/FITS or AVI/SER format.

### Native dark console (Windows, core controls)

After opening the launcher's local login page (or the page shown after the browser opens), click **Open native console (dark)** (Simplified Chinese: **打开原生控制台（深色）**, Traditional Chinese: **開啟原生控制台（深色）**). A separate Tkinter desktop window opens with a fully dark surface and a dark Windows title bar; it uses the bundled runtime and the same loopback Control Gateway (`127.0.0.1:8080`) and local credential in memory only. It opens at the launcher's portrait size (360×720 logical pixels), can be dragged down to the launcher minimum (340×600), and automatically reflows into a compact single-column layout below 620 logical pixels (3-column exposure presets, full-width camera/mount/catalog rows and wrapped text). The in-window title text is omitted to save space; the compact header keeps the theme selector beside a **Stop mount** button that fills the remaining width, while header status chips stay in one compact row using only a label and ✓/× (UI, Camera, Mount; no device names). The header **Save view**/**Raw capture** buttons are compact. The **Camera** card provides equal-width quick preset buttons for both exposure and gain (range-filtered to the camera, active or pending value highlighted, tap to apply); gain presets include 0 when the camera minimum is 0. Card titles and notes are kept short (**Capture**, **Focuser**, **Catalog**), with card order Camera → Mount → Solve → Catalog → Capture → Focuser; the catalog kind filter is a native segmented button bar (five buttons in one row when wide, 3+2 grid when compact), and the **Focuser** card uses larger Move, ± Step and Stop touch targets while leaving its note row empty unless there is a warning, unconfirmed state or error.

Finger touch and mouse drag pan the scrollable console from cards, labels and ordinary buttons. Once vertical movement passes the touch threshold, the drag scrolls the page, suppresses the button command and restores the button's pressed state; a simple tap still activates the button. Sliders, entries, option menus and scrollbars keep their native gestures. The native console has no manual direction-pad/jog controls; use the browser `/control` console for manual mount movement. Dragging inside the catalog list scrolls the list, or pans the page when its rows fit without scrolling; tapping a row selects it, while GoTo is sent only from the explicit **GoTo target** button (the old double-click shortcut was removed so a quick touch drag cannot open a GoTo confirmation). The mouse wheel continues to scroll from any child widget.

The native core MVP provides camera selection and switching (with confirmation), log exposure and gain sliders with presets, explicit **Capture format** controls (Binning, bit depth / colour space and save format with Apply; changing Binning warns with SharpCap's new capture area), real capture and recording, mount identity/status, explicit confirmed Tracking, the header **Stop mount** button with evidence-based Stop confirmation (manual direction-pad/jog/rate movement is intentionally not exposed; the browser `/control` console retains it), GoTo with the same Tracking/30° altitude/site guards and dynamic-target refresh, **Solve**, **Solve & sync** (asks for confirmation, requires Tracking and calibrates the mount with the solved RA/Dec/epoch; it never changes Tracking), **Deep-sky annotation** (when off, refreshes the solve first and then asks SharpCap to start nearby annotation; click again to close), offline catalog search, **Save view** and **Raw capture**. The **Real capture & recording** card shows the raw-still state and allows **Cancel** while a still is capturing; it also sets the recording maximum duration (1–3600 s), starts/stops SharpCap-native AVI/SER recording, and shows frame count, remaining/overdue time, last filename and failures. Save view/Raw capture switch to PNG/FITS when needed; Start recording switches to AVI/SER when needed (a still-only format selection is changed to SER/AVI automatically). A recording started in SharpCap itself is shown as active and stoppable; a delayed start or unconfirmed stop stays explicitly unconfirmed and is never reported as stopped. The **Electric focuser** card reads SharpCap's selected focuser (position, temperature, travel range), sends explicit absolute **Move**, **± Step** and **Stop** commands, shows pending/unconfirmed moves, and warns after 5 seconds if SharpCap is slow to respond (if a driver blocks SharpCap's dispatcher, Stop must wait for it to return). It never selects, connects or disconnects a focuser, refuses unavailable/disconnected/relative-only/unbounded/unreadable focusers, and refuses moves during capture, recording, solving, annotation or mount motion. In the catalog card, choosing Messier, deep-sky, Bright Star or Solar System loads the direct list immediately (no extra Search click; the button becomes **Refresh list**), shows altitude instead of RA/Dec, pages large lists with **Show more**, and ignores slower responses from an older request. Closing the launcher does not close the native window; closing the native window sends a safety stop only if a GoTo is active or the mount is slewing. It does not claim a stop unless the backend confirms matching identity and state.

Live preview, Live Stacking, temperature/cooling, display stretch/zoom and SharpCap native shortcuts are intentionally **not** in the native console yet; use the browser `/control` console for those. The native window is Windows-local only; phones keep using the browser console. The native title bar uses Windows DWM dark mode (`DWMWA_USE_IMMERSIVE_DARK_MODE`), with dark caption color on Windows 11 builds that support it; the exact caption shade otherwise follows the Windows theme.

![Local connection screen](../assets/readme/control-login.png)

To update, run a newer installer over the existing per-user installation; your settings and connection credential under `%LOCALAPPDATA%\PocketHC` are preserved. When you uninstall, `%LOCALAPPDATA%\PocketHC` is intentionally kept; remove it manually only if you want to erase the credential and settings.

If you need to type the full connection credential manually, expand **Advanced connection options** on the login page. The launcher's **This PC** button signs in automatically; the 6-digit connection code remains available for manual local login.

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

4. Click **This PC** in the launcher to open and automatically sign in to `http://127.0.0.1:8080/control`. If you opened that URL manually, enter the 6-digit connection code shown in the launcher's local login page and click **Connect SharpCap**.

From source, the local service stays on loopback (`127.0.0.1`) unless you use the launcher and explicitly enable LAN access. The launcher only stops the local service it started itself; it never stops SharpCap, the camera or the mount, and never changes Windows Firewall settings.

## What happens when SharpCap is already running

If SharpCap is already running without `scripts\sharpcap_start.py` loaded, the launcher will not inject a script or force-close SharpCap. Either:

- In SharpCap choose **Scripting → Run Script** and select `scripts\sharpcap_start.py`, then use the launcher to start or reuse the local control service; or
- Close SharpCap normally and click **Start** again.

SharpCap does not automatically select a camera or connect a mount/focuser. Choose and connect your mount and focuser in SharpCap as usual (select the camera in SharpCap or TouchUI); TouchUI does not list, switch, connect or disconnect mounts, and never selects or connects/disconnects focusers.

## First look around the console

The console uses a touch-first **single-column** card flow on phones, tablets and touch-screen PCs (cards are centered, up to 760px wide), with the sticky Capture/Stop actions aligned to the same column. Cards are ordered by the observing workflow: camera status & selection, mount, exposure & gain, targets, live preview, live stacking, real capture & recording, SharpCap solve/annotation, then folded advanced cards and diagnostics, with the folded electric-focuser card in the footer. **Real capture & recording** and **SharpCap** start folded with live summaries. Click **Jump** in the sticky header to open a local quick-navigation strip (camera, mount, exposure, targets, preview, focuser) that scrolls the page and opens folded target cards without sending any device command. While a still, recording, live preview or active Live Stacking session is running, the compact active-task bar under the sticky header prioritizes stop-critical tasks (recording, raw still, focuser motion) and merges stack/preview into one expandable summary line; the unconfirmed-stop notice always stays visible.

- **Camera:** the first card shows camera connection state and **Camera selection**. The separate **Exposure & gain** card follows the mount card: adjust Exposure and Gain with sliders or exact input, or tap the range-filtered presets (10 ms–10 s for Exposure, 0–600 for Gain on typical cameras; presets outside the advertised range or controls the camera does not expose are not shown). Use Binning / supported format controls in their folded cards. Writes are verified by readback where supported. If the camera exposes temperature and cooling controls, the **Temperature & cooling** card can read sensor temperature and explicitly set the target temperature or cooler switch; uncooled cameras remain read-only and never receive cooling commands.
- **Mount:** select and connect the mount in SharpCap (it loads with the camera configuration). TouchUI shows the selected mount's state and only offers the directional pad (hold to move, release to stop), the dedicated stop buttons, Tracking, and GoTo/Sync for already-connected ASCOM or ASCOM Alpaca mounts that expose the required capabilities. GoTo checks the 30° altitude gate when site data is available. When SharpCap has no opened camera, the top of the mount card shows a notice that mount controls are unavailable until the camera is connected in SharpCap. TouchUI never lists, switches, connects or disconnects mounts, never changes Tracking automatically, and refuses non-ASCOM/native or unsupported mounts.
- **Crosshair:** use the **Crosshair** button in the corner of the Mount card to toggle SharpCap's native `Alternative Crosshair` overlay on or off. The button reads the current SharpCap reticule state and sends no camera, mount movement or Tracking commands.
- **SharpCap shortcuts:** the **SharpCap native shortcuts** card toggles SharpCap's own night mode and keep-awake setting and restores native live view when SharpCap has left preview/live mode. Each action reads back state and never changes Tracking or sends mount movement commands.
- **Electric focuser and quick focus:** expand the folded **Quick focus** area inside the live-preview card for ±10 / ±100 step buttons next to the image, or use the full folded **Electric focuser** footer card. Both control only the focuser already selected and connected in SharpCap (TouchUI offers no focuser select/connect/disconnect control): every tap computes an absolute target from the latest readback position, is refused out of range or while a move is unconfirmed, and reports position/moving state from readback. Stop is enabled only when the driver exposes a stop method and is confirmed only from readback. Focusers without proven absolute position support stay read-only, and neither panel changes Tracking, mount motion, capture or temperature compensation. SharpCap API calls share its UI dispatcher: if a driver's `Move` blocks that thread, a later stop waits until the driver returns; the page shows a delayed-response warning and never claims an unconfirmed stop.
- **Live stacking:** start Live Stacking in SharpCap first; TouchUI cannot start or stop it. Expand the folded **Live stacking** card after the target and live-preview cards to see stacked/total frames and alignment drift, pause/resume or reset the current stack (reset asks for confirmation), request SharpCap auto stretch or auto white balance, or save the 16-bit stack / current displayed view using SharpCap's default filename and folder. A save is shown as confirmed only when SharpCap reports a new non-empty file, and these controls never change Tracking, mount movement or camera controls.
- **Targets:** choose a catalog kind or search by name. Offline catalogs include Messier, OpenNGC deep-sky objects, Bright Star Catalog stars and SharpCap solar-system objects. Direct lists and search results expand eight items at a time with **Show more** instead of a nested scroller inside the long touch page. Targets below 30° or unavailable without site data are disabled. Expand **SharpCap target name** in the target card to write a name into SharpCap and read it back; **Use selected target** sanitizes reserved filename characters.
- **Live preview:** optional and off by default. Open the card, click **Start preview**, and stop it manually or let it stop when the tab is hidden, the page is closed, or the network drops. Preview is read-only, low-rate and bounded; it does not save frames. In Night settings you can enable an optional deep-red preview filter that changes browser display only, never saved files or SharpCap's original image.
- **Save view vs. raw capture:** click **Save view** (with display stretch) in the console header to call SharpCap's native **SaveAsViewed** path; the photo is saved in the folder SharpCap is configured to use, and AVI/SER is switched to PNG/FITS first. Expand the folded **Real capture & recording** card for **Raw capture** (raw PNG/FITS frames) and bounded AVI/SER **Start recording**; these also switch to the needed format automatically, and explicit manual changes remain available in **Bit depth & save format**. If a recording start is not confirmed within the brief readback window it stays visibly **Start unconfirmed** and busy until readback or stop; a recording started directly in SharpCap is detected as an active recording and can be stopped. Stop confirmation checks that the same camera is still selected.
- **Night and touch:** controls use finger-friendly large touch sizes by default; stop controls keep a 56px floor even in Compact mode, and key status pills carry both text and a symbol (✓ moving ●, waiting ◷; warning ⚠; failure ×) so state does not rely on colour alone. Disabled actions that have a next step show a visible reason (for example, missing PNG/FITS format, a recording duration outside 1–3600 s, a moving mount, or GoTo without Tracking). Click **Night** in the top-right corner for red night vision, a separate **Deep-red night** preset, overall brightness (45%–100%), high-contrast buttons, the optional display-only live-preview red filter, optional **Compact mode** and optional **Wide multi-column (demo)**. The demo three-column layout is off by default, only available on wide screens (≥1024px), and falls back to single column on narrower screens. Confirmation prompts (reset stack, Tracking, Solve + Sync) use a theme-aware in-page dialog with Cancel focused first, Escape/backdrop cancel and a large Confirm button. These preferences are stored only in the browser.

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
- Use the stop buttons in the console to stop mount motion: the header **Stop mount** button covers mount jog/GoTo, while active-task buttons stop recording, raw capture, focuser motion or preview. Stop feedback distinguishes **requesting stop**, **waiting for device confirmation**, **stop confirmed** and **stop unconfirmed**. An unconfirmed stop stays visible until readback evidence confirms it; check the mount physically before issuing another move.

## Next steps

- [MOBILE_CONNECTION.md](MOBILE_CONNECTION.md) — pair a phone over the local network
- [COMPATIBILITY.md](COMPATIBILITY.md) — supported systems and tested equipment
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — common problems and safe fixes
- [SECURITY.md](SECURITY.md) — local-first security model
- [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md) — optional experimental Observing module
