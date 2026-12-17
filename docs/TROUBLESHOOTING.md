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

- The 6-digit connection code only works from the same computer (loopback client) and a local page origin. It is intentionally not accepted from a phone on the LAN.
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

- Tracking must be explicitly enabled first; TouchUI will not enable Tracking for you.
- Targets below 30° altitude, or any target when site location/star time is unavailable, are disabled.
- Solve + Sync must succeed before a catalog GoTo if the console asks for pointing verification.

### The stop notice says stop is unconfirmed

Read the notice and check the mount physically before issuing another move. The console keeps retrying stop confirmation where safe and reports pending/unconfirmed states instead of claiming success. Disconnecting or losing the network while moving may leave a stop obligation; reconnect and stop again, or use the mount's own controller.

### Crosshair button is disabled or does nothing

- The button needs SharpCap 4.1 with its public `Reticules` collection and both `Alternative Crosshair` and `No Reticule` modes available.
- If you updated TouchUI while SharpCap or the local service was already running, restart the Gateway and reload `scripts\sharpcap_start.py` in SharpCap so the new commands are in both command allowlists.
- The button only changes SharpCap's overlay. It never moves the mount or changes Tracking; if the overlay disappears, check SharpCap's own reticule display.

### Manual movement is disabled

Manual direction-pad movement requires a connected ASCOM or ASCOM Alpaca mount whose driver supports the requested capability (for example `MoveAxis` for jog). Non-ASCOM/native mount types, disconnected mounts and unsupported capabilities are refused rather than sending unverified movement commands.

## Preview and capture

- **Preview does not start:** open the Live preview card and click **Start preview**; it is off by default. Check that SharpCap has an open camera and that the local bridge is reachable.
- **Preview stopped by itself:** hidden tabs, page unload, network loss, frame/session limits and stalled sources stop the session. Reopen the card and start again.
- **Capture did not create a visible file:** capture calls SharpCap's native `SaveAsViewed`; check SharpCap's own save folder/date subfolder settings and SharpCap's notification area.

## Display, language and night modes

- Night and layout settings (theme, brightness, contrast buttons, compact mode) are stored in the current browser only. Clearing site data resets them; controls return to the default touch-first sizes.
- Interface language can be changed from the login page or the console's language control; the preference is shared with the launcher on the same computer.
- If a page looks stuck after a theme change, reload the page; no camera or mount state is changed by display settings.

## Observing (experimental)

If you deliberately started the experimental Observing Gateway manually and the launcher shows a capability mismatch, that is expected: the Observing service reports an internal/experimental edition and the launcher will not reuse or stop it. Stop it yourself and reload the default Control script in SharpCap. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).

## Launcher pages and recovery actions

- **Could not connect to SharpCap:** retry **Start**; if a timeout persists, check that SharpCap opened and loaded `scripts\sharpcap_start.py`, then use **Connection details** or **Logs**.
- **Local service not running:** use **Start local control service** (or **Settings → Advanced**); an externally started service on the same port is never stopped automatically.
- **Phone pairing screen:** **Refresh QR code** requests a new one-time code through the local service and replaces the displayed QR code. **Can't connect?** lists firewall and network checks. **Done** returns to the home screen.
- **Language switch:** click the globe language button in the launcher's top bar on any page and choose **简体中文 / 繁體中文 / English**. It applies immediately to visible text, keeps the current page, busy state and QR countdown, and never restarts the service or reissues the QR code. New installs default to English; the launcher and Control page share the saved choice.
