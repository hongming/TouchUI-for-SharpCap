# Troubleshooting

This page lists common problems and safe recovery steps. TouchUI never force-closes SharpCap and never stops a process it did not start; follow the same rule when recovering manually.

## Before asking for help

- Do not share your long-term credential, the 6-digit connection code, a pairing QR code or a session URL. Logs and screenshots should contain no secrets.
- Note the launcher state, the build marker shown under **Settings → Connection details**, and the last relevant lines from the launcher log directory (`artifacts\launcher` under the TouchUI folder) or the local service event log.
- Describe whether the problem happens with the local browser, a paired phone, or the experimental Observing module.

## Launcher and startup

### "SharpCap was not found"

- Confirm SharpCap 4.1 64-bit is installed.
- If SharpCap is installed in a non-standard location, start SharpCap manually, load the script with **Scripting → Run Script →** `scripts\sharpcap_start.py`, then reconnect the launcher (or use **Settings → Advanced → Start local control service**) and choose **This PC**.

### "SharpCap is running but the bridge is not loaded"

SharpCap is already open without the control script. The launcher shows a dedicated guidance page and will not inject a script into a running SharpCap or start a second copy. Either run **Scripting → Run Script →** `scripts\sharpcap_start.py` inside SharpCap and reconnect, or close SharpCap normally and click **Start** again.

### Port 8080 is occupied by another program

- The launcher refuses to start and will not kill the other program.
- Close the conflicting program, or choose another port when starting the source preview manually (`--port` / `-Port`).
- Do not kill processes by port. Only stop a process after verifying what it is.

### The launcher reports a build or capability mismatch

A local service from another build or the experimental Observing edition is running. The launcher will not reuse or stop it automatically. Stop that service yourself using its own window or verified process ID, then start the Control service from the launcher.

### The credential is unavailable

- Run `python scripts\windows_prepare.py` (source preview) or reinstall with the Windows installer to initialize `%LOCALAPPDATA%\PocketHC\token`.
- The token file is never printed by TouchUI. Do not paste its contents into screenshots, issues or chat.

### Logs

- Launcher logs and local service event logs are stored under `artifacts/` (launcher logs under `artifacts/launcher/` in the TouchUI folder).
- Open **Settings → Logs** and click **Open log folder**. The launcher log view never shows credentials, pairing codes or session tokens.

## Login and pairing

### The 6-digit code is rejected

- The 6-digit connection code only works from the same computer (loopback client) and a local page origin. It is intentionally not accepted from a phone on the LAN. The launcher's **This PC** button normally signs in automatically with a one-time local code; if you opened the page manually or automatic sign-in expired, enter the 6-digit code shown in the launcher.
- Use **Settings → Local connection code** (or the **Local login** page) to show or copy the current code. If the code is still rejected, use **Advanced connection options** on the login page to enter the full connection credential from `%LOCALAPPDATA%\PocketHC\token`.
- After repeated failures the login page returns to the connection screen; re-enter the code.

### "QR pairing expired" or the QR code does not work twice

- Pairing codes are one-time and valid for 10 minutes. Click **Refresh QR code** on the launcher's QR page and scan the new code. The timer shows the remaining time.
- Reloading or closing the phone page clears the temporary session. Scan a refreshed code to pair again.
- Make sure LAN access is still enabled (the launcher shows **Local network: enabled** or **Settings → LAN access** is on) and the local service is running with LAN access. The phone must be paired with the current code; a phone merely opening the page does not count as paired.

### The phone cannot open the paired page

- Confirm phone and computer are on the same Wi-Fi/LAN and not on a guest network with client isolation.
- Set the Windows network profile to **Private** and allow the Python/TouchUI app on Private networks in Windows Firewall for TCP port `8080`. The launcher never changes firewall rules.
- Check that the computer's active adapter has the LAN address shown in the pairing link; disable VPN/virtual adapters temporarily if they change the chosen address.
- Do not forward the port from the internet or enable it on Public networks.

### How do I turn LAN access off?

Open **Settings → LAN access** and turn it off. Confirm the dialog; owned services restart on `127.0.0.1`; external services must be restarted manually. Returning to the home screen should show the LAN-off state.

## Camera and mount

### Camera or mount status shows a read failure

- Check that a camera and mount are selected and connected in SharpCap.
- Refresh the launcher status and the console; confirm the local bridge is online.
- The console intentionally continues working with partial status: a camera read failure does not fake a confirmed value, and the last confirmed value is kept separate from failed writes.

### GoTo is blocked

- Tracking must be explicitly enabled first; TouchUI will not enable Tracking for you. The disabled GoTo button shows the current reason underneath.
- Targets below 30° altitude, or any target when site location/star time is unavailable, are disabled.
- Pressing Stop after a GoTo was started cancels any pending retry or dynamic-coordinate refresh; a stopped GoTo is not resent.
- Solve + Sync must succeed before a catalog GoTo if the console asks for pointing verification.

### The stop notice says stop is unconfirmed

Stop feedback moves through four distinct states: **requesting stop**, **waiting for device confirmation**, **stop confirmed**, and **stop unconfirmed**. Only the confirmed state is evidence-based; an unconfirmed notice persists until valid readback confirms the stop. Read the notice and check the mount physically before issuing another move. Disconnecting or losing the network while moving may leave a stop obligation; reconnect and stop again, or use the mount's own controller. The header **Stop mount** button covers mount motion/GoTo; use the active-task buttons for recording, raw capture, focuser motion or preview.

### Crosshair button is disabled or does nothing

- The button needs SharpCap 4.1 with its public `Reticules` collection and both `Alternative Crosshair` and `No Reticule` modes available.
- If you updated TouchUI while SharpCap or the local service was already running, restart the Gateway and reload `scripts\sharpcap_start.py` in SharpCap so the new commands are in both command allowlists.
- The button only changes SharpCap's overlay. It never moves the mount or changes Tracking; if the overlay disappears, check SharpCap's own reticule display.

### Manual movement is disabled

Manual direction-pad movement requires a connected ASCOM or ASCOM Alpaca mount whose driver supports the requested capability (for example `MoveAxis` for jog). Non-ASCOM/native mount types, disconnected mounts and unsupported capabilities are refused rather than sending unverified movement commands.

### Temperature or cooling controls are disabled or refuse writes

- TouchUI enables a thermal write only when SharpCap exposes that exact camera control and reports it available, connected, writable, not in automatic mode and within the device range. A write refusal is intentional and no fallback control is written.
- **Save format / bit depth / Binning write refused with automatic mode:** SharpCap can save `OutputFormat` (and similar discrete controls) as `(Auto)`. An explicit manual selection in TouchUI turns automatic mode off for that control first; if SharpCap still reports automatic mode or the driver refuses the change, the write is refused with a message and no fallback value is forced. Exposure, Gain and cooling keep their strict automatic-mode refusal.
- Many uncooled cameras expose only a read-only sensor temperature, or no thermal controls at all. They remain read-only and TouchUI never sends cooling commands; it does not force cooling on unsupported cameras. If a cooled camera's driver exposes no writable cooler switch or target temperature, operate those in SharpCap directly.
- Temperature/cooling writes are refused while capture/recording, solving or identification is active. If a write reports unconfirmed, trust the readback and check SharpCap's own cooling panel; a driver may update asynchronously or ignore the requested value.

### Electric focuser footer is disabled or refuses to move

- Select and connect the focuser in SharpCap first. TouchUI acts only on `SharpCap.Focusers.SelectedFocuser` and never selects or connects a focuser itself.
- Movement requires a connected absolute focuser with readable position, travel range (`MaxStep`) and motion state (`IsMoving`). Relative-only focusers, missing focusers, disconnected focusers and drivers without these readbacks stay disabled with a note explaining why.
- Moves are refused during capture/recording, solve/identify, Deep Sky Annotation, active mount jog/task or another busy operation. The read-only live preview may remain open while focusing.
- Stop is enabled only when SharpCap or the underlying ASCOM focuser exposes `Halt`, `Stop`, `StopMove`, `Abort` (or `AscomFocuser.Halt`/`Stop`/`Abort`). If stop readback is not confirmed, the page keeps a persistent warning instead of claiming success; arrival/stop confirmation is tied to the same focuser identity. SharpCap's `IsMoving` can briefly report false during overshoot/backlash; the page keeps a pending target for up to 30 seconds before marking it unconfirmed.
- The live-preview **Quick focus** area (±10 / ±100 steps) uses the same absolute move/stop commands, computes each target from the latest readback, and disables step buttons when out of range or while a move is unconfirmed. It never selects, connects or disconnects the focuser.
- If a driver's `Move` blocks SharpCap's UI thread, a Stop click cannot preempt it and waits until the driver returns. After 5 seconds the page shows a delayed-response warning; wait for SharpCap to recover, or use the focuser's own controller if available. Do not assume the stop was delivered while the warning is shown.
- If the driver refuses moves while temperature compensation is active, turn that off in SharpCap or the driver.
- After updating TouchUI, restart the Gateway and reload `scripts\sharpcap_start.py` in SharpCap so the new focuser commands are in both allowlists.

### SharpCap target name or shortcut does nothing

- **SharpCap target name** rejects empty values, values over 128 characters and control/path-reserved characters; **Use selected target** replaces reserved filename characters from catalog names with spaces. If a write is unconfirmed, the page shows SharpCap's readback instead of claiming success.
- Native night mode and keep-awake require the corresponding SharpCap application properties. Live-view restore is disabled when SharpCap is already previewing in live mode; it is refused while capture/recording, live preview, solving/identification, Deep Sky Annotation or mount motion is active, or while the camera is closed. Reload `scripts\sharpcap_start.py` in SharpCap after updating TouchUI so the new commands are in both allowlists.

## Preview and capture

- **Preview does not start:** open the Live preview card and click **Start preview**; it is off by default. Check that SharpCap has an open camera and that the local bridge is reachable.
- **Preview stopped by itself:** hidden tabs, page unload, network loss, frame/session limits and stalled sources stop the session. Reopen the card and start again.
- **Save view did not create a visible file:** the header **Save view** button (with display stretch) calls SharpCap's native `SaveAsViewed`; check SharpCap's own save folder/date subfolder settings and SharpCap's notification area. If SharpCap is set to AVI/SER, the page automatically switches it to PNG or FITS before saving; Save view is disabled while real capture or recording is active. **Raw capture** in the Real capture & recording card is the separate raw PNG/FITS path, and **Save displayed look** is the Live Stacking viewed-image save.
- **Real capture or recording is disabled:** raw stills require PNG/FITS output and recording requires AVI/SER output, but clicking **Save view**, **Raw capture** or **Start recording** automatically switches SharpCap to a compatible advertised format (PNG/FITS or SER/AVI) when one is available. If the camera advertises no compatible format, select **Save format** manually. The page also shows the disabled reason under the buttons. Real capture is refused while live preview, solving, annotation, mount motion, another capture or a non-idle admission is active.
- **Real still capture failed or shows `capture_file_missing` / `capture_file_empty`:** check SharpCap's configured `CaptureFolder`, write permissions and available disk space. TouchUI does not invent a successful save unless SharpCap completes the capture and the generated file exists with non-zero size.
- **Recording will not start or stop is unconfirmed:** recording uses SharpCap's native time-limited capture writer and only accepts 1–3600 seconds. If the start readback does not confirm within about 2 seconds it stays **Start unconfirmed** and busy (until readback, stop or a 30-second timeout) — stop it before assuming recording is running. A recording started directly in SharpCap is shown as an active external recording and can be stopped. If **Stopping** remains with a waiting-for-confirmation message, check SharpCap's capture state before assuming the file is finished; AVI/SER writer, codec and driver support come from SharpCap. Stop confirmation checks that the same camera identity is still selected; switching cameras (including to a same-name camera) never confirms the old recording stopped.

## Display, language and night modes

- Night and layout settings (theme including the deep-red night preset, brightness, contrast buttons, compact mode, preview red filter) are stored in the current browser only; no credential is stored there. Clearing site data resets them; controls return to the default touch-first sizes. The preview red filter is display-only and never changes saved images or SharpCap's original frame.
- Status pills include a symbol as well as colour (✓ normal, ● moving, ◷ waiting, ⚠ warning, × failure, — unavailable). If an action is disabled with a resolvable next step, a reason is shown beneath it (for example, choose PNG/FITS for Raw capture, AVI/SER or a valid duration for recording, stop the mount before capturing, or enable Tracking for GoTo).
- Header **Jump** opens local page-navigation links only; it never sends a device command. Confirmation prompts (reset stack, Tracking, Solve + Sync) use the in-page dialog: Cancel is focused first, Escape/backdrop cancels and Confirm is required to proceed.
- Interface language can be changed from the login page or the console's language control; the preference is shared with the launcher on the same computer.
- The browser **Night** button changes this page's theme/brightness only; SharpCap's own night mode is the separate **SharpCap native shortcuts** card and does not change the browser theme. If a page looks stuck after a theme change, reload the page; no camera or mount state is changed by display settings.

## Observing (experimental)

If you deliberately started the experimental Observing Gateway manually and the launcher shows a capability mismatch, that is expected: the Observing service reports an internal/experimental edition and the launcher will not reuse or stop it. Stop it yourself and reload the default Control script in SharpCap. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).

## Launcher pages and recovery actions

- **Could not connect to SharpCap:** retry **Start**; if a timeout persists, check that SharpCap opened and loaded `scripts\sharpcap_start.py`, then use **Connection details** or **Logs**.
- **Local service not running:** use **Start local control service** (or **Settings → Advanced**); an externally started service on the same port is never stopped automatically.
- **Phone pairing screen:** **Refresh QR code** requests a new one-time code through the local service and replaces the displayed QR code. **Can't connect?** lists firewall and network checks. **Done** returns to the home screen.
- **Language switch:** click the globe language button in the launcher's top bar on any page and choose **简体中文 / 繁體中文 / English**. It applies immediately to visible text, keeps the current page, busy state and QR countdown, and never restarts the service or reissues the QR code. New installs default to English; the launcher and Control page share the saved choice.
