# Security

TouchUI for SharpCap is a local-first companion for SharpCap. This page describes the security model, credential handling, optional LAN pairing and the limits of the preview build.

## Reporting a vulnerability

Please report security issues privately to the project maintainer rather than posting credentials, pairing links or exploitable details in a public issue. Do not include tokens, QR codes or session URLs in reports; redact logs before sharing.

## Design goals

- **Loopback by default.** The Control Gateway binds to `127.0.0.1` unless the operator explicitly enables LAN access.
- **No cloud dependency.** No cloud account, remote service, telemetry or image upload is required.
- **SharpCap stays in charge.** TouchUI does not automate mount motion or change Tracking on its own.
- **Least privilege.** No Windows services, scheduled tasks, autostart entries or automatic firewall changes are created.
- **Owned-process control.** The launcher stops only the local service process it started and verified; it never stops SharpCap, a camera or a mount. Ownership checks use the child process handle plus PID/start-time/cmdline verification; read-only listener lookup uses optional `psutil` with an `lsof` fallback on macOS/Linux. The launcher never adopts, kills by port or stops an externally started service.

## Network exposure

- Default binding is `127.0.0.1:8080` (source preview can choose another port).
- LAN access requires both a launcher toggle (**Allow devices on the same LAN**) and starting the Control Gateway with `0.0.0.0 --allow-lan`. Enabling the toggle restarts only a launcher-owned service; an external service must be restarted by its operator.
- The launcher does not modify Windows Firewall. If you enable LAN access, allow the app only on **Private networks** for TCP port `8080` and never expose the port to the public internet.
- The local HTTP server does not provide TLS. Use it only on loopback or a trusted private network.

## Credentials

- **Long-term credential:** stored at `%LOCALAPPDATA%\PocketHC\token` (or `POCKETHC_TOKEN`). It is never printed by TouchUI and must not be placed in URLs, logs, screenshots, issues or browser storage.
- **6-digit connection code:** derived from the long-term credential with a fixed salt (`pockethc-pin:`), intended for convenient local login. It is accepted only from loopback clients with a local origin. For non-loopback clients the gateway does not accept the 6-digit code.
- **Advanced connection option:** the login page lets an operator enter the full long-term credential manually. This is intended for deliberate advanced use; entering it on an untrusted device or network is not recommended.
- **Browser storage:** the credential/session stays in page JavaScript memory (`state.token`) and is not written to `localStorage`, `sessionStorage` or cookies. Only display preferences (theme and night-mode settings) are stored in `localStorage`.

## Local automatic sign-in
- When the launcher opens **This PC**, it requests a one-time local login code from the Gateway over loopback with the full long-term credential (`POST /api/local/create`, loopback + same-origin + full credential required) and opens `http://127.0.0.1:<port>/control#local=<one-time-code>`.
- The local login code is high-entropy, valid for 5 minutes, single-use and kept only in Gateway memory; it is never the long-term credential and is never logged. The long-term credential never enters any URL.
- The login page reads the `#local=` fragment, removes it from the address bar immediately, and redeems it via a same-origin JSON `POST /api/local/redeem` (loopback client and same-origin required). Redeeming creates a temporary random session credential (up to 2 hours, Gateway memory only) that is accepted only from loopback clients; Gateway restart invalidates it. Local sessions cannot create further local login codes or LAN pairing codes.
- This local auto-login mechanism is independent of LAN pairing; LAN pairing endpoints remain disabled unless LAN access is enabled. If automatic sign-in is unavailable or expired, the manual 6-digit code or advanced full credential login remains available on loopback.

## QR pairing for phones

- The launcher requests a pairing code from the Gateway over loopback, authenticated with the full long-term credential (`POST /api/pair/create`). Non-loopback clients cannot create pairing codes. The response also carries an opaque, non-secret `flow_id` used only to confirm redemption.
- The launcher confirms pairing through `GET /api/pair/status?flow_id=<flow_id>`, which requires a loopback client, same-origin request, the full long-term credential and LAN access enabled. It returns only `pending`, `redeemed` or `unknown` plus remaining flow lifetime; it never returns the pairing code, temporary session, long-term credential or URL. Flow records are bounded and expire, and Gateway restart invalidates them. A temporary session, short code, wrong credential or cross-origin caller is rejected. The launcher shows "Device paired" only on a `redeemed` response, never because a QR code was displayed, a timer elapsed, a browser opened or a log line appeared.
- A pairing code has high entropy, is valid for 10 minutes, is one-time, and is kept only in Gateway memory. It is never logged.
- The QR code contains `http://<lan-ip>:<port>/control#pair=<one-time-code>`. The long-term credential is never part of the QR code or URL.
- The login page reads the `#pair=` fragment, removes it from the address bar immediately, and redeems it via a same-origin JSON `POST /api/pair/redeem`.
- Redeeming creates a random temporary session credential valid for up to 2 hours, held in Gateway memory only. Sessions are invalidated by Gateway restart or (depending on configuration) when LAN pairing is disabled. Temporary sessions cannot create further pairing codes.
- A reloaded or reopened phone page needs a new QR code; the temporary session is not persisted in browser storage.
- Only share the QR code with trusted devices on your own network and turn LAN access off when finished.

## API and browser boundaries

- `/control` serves the self-contained control page; all command actions go through JSON `POST /api/command` with a whitelist of Control commands.
- Observing commands, preview-session internals and annotation routes are not registered on the Control Gateway; excluded routes return 404.
- The optional live preview endpoint `/api/live/frame` requires authentication and a preview session header; frames are bounded and never saved by the Control page.
- `/api/local/create` requires a loopback client, same-origin request and the full long-term credential; `/api/local/redeem` requires a loopback client, same-origin request and a valid one-time code. Local sessions are accepted only from loopback clients. `/api/pair/redeem` requires a valid one-time code and same-origin request. `/api/pair/create` and `/api/pair/status` require a loopback client, same-origin request and the full long-term credential; status is available only while LAN access is enabled.
- Health information (`/health`) exposes build, edition, capabilities, feature flags and `lan_enabled`; it does not expose credentials.
- Static catalogs and documentation are bundled; no external network requests are required by the control page.

## Device safety

- GoTo and Sync require explicit operator action; GoTo checks the 30° altitude gate when site and star-time data are available and blocks targets when site data is unavailable.
- TouchUI never changes Tracking, GoTo, Sync, Unpark or starts movement automatically.
- Connected ASCOM and ASCOM Alpaca mounts are supported by default without vendor allowlists; non-ASCOM/native mounts, disconnected devices and unsupported capabilities are refused. Stop controls remain available in the sticky console header and mount card.
- Stop feedback distinguishes confirmed stops from pending or unconfirmed states. Do not assume motion stopped until confirmed; check the mount physically when a stop is unconfirmed.
- SharpCap is never force-closed or injected with a script while running; the launcher only uses SharpCap's documented `/runscript` startup option when launching it.
- Credentials and user data under `%LOCALAPPDATA%\PocketHC` survive uninstall; the installer is per-user and does not request administrator rights.

## USB touch display relay

- The optional ESP32-P4 display connects over USB CDC-ACM only; no WiFi, Bluetooth, OTA or cloud path is used by the finder. The ESP32 never receives the long-term Gateway token; it holds a per-device secret created only after an explicit operator pairing confirmation.
- Pairing uses a short-lived one-time code shown by the device and confirmed in the launcher; unpaired devices are never auto-approved. Requests are HMAC-authenticated, restricted to an explicit allowlist and carry sequence/late-response protections. Device secrets are stored in `usb_devices.json` under the user data directory and are never written to logs or CLI output.
- The launcher owns the relay lifecycle. Paired-device auto-restore requires the persisted `usb_relay_enabled` opt-in; explicit disable stops the relay and releases its serial port while preserving paired records. VID/PID matching is only a candidate discovery hint, never authentication; candidates must complete a bounded TouchUI protocol handshake and unrelated ports are released.
- Only one relay/session owns a serial port at a time. The launcher never force-preempts a busy port, never terminates external serial owners, SharpCap or external services, and does not add LAN listeners, firewall changes, Windows services or autostart.
- Revocation immediately removes PC-side authorization, blocks subsequent protected requests and sends the existing device `revoked` event when possible; PC-side revocation does not depend on event delivery. Closing the pairing window does not stop an authorized relay and does not approve unfinished pairings. Launcher exit stops only its own relay and does not cancel a host Solve Assist restore transaction.
- The paired/authenticated ESP32 may, only through explicit user action, call SharpCap's existing camera list/selection via the device allowlist entries `camera.list` and `camera.select`; no other device permission is added, and the relay adds no mount/focuser connect/disconnect, Tracking, GoTo, Sync, jog or movement permission. Unauthenticated devices are rejected before Gateway forwarding. SharpCap's adapter returns the original list index, exact device name and an opaque non-sensitive `device_id` digest (never raw driver paths or credentials), re-validates list/identity at selection time, and retains all existing busy/safety refusals. The ESP32 never auto-selects a camera (boot/reconnect/new-camera/disconnect/last-used preference never open or switch). Preview sessions carry an optional client `owner`; stopping another owner's session is refused (`not_owner`, HTTP 429), and the finder never stops a foreign preview/capture session. Camera-selection timeouts never auto-resend and are reconciled only with bounded read-only `camera.get` calls plus explicit manual Retry/Cancel.

## Experimental Observing module

Observing ships in the same package but is disabled by default, is not started by the default launcher, and is explicitly unsupported. Its manual entry scripts and experimental APIs are outside the default Control security boundary. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).

## Known limitations of the preview build

- Physical iPhone Safari pairing and direction controls passed in the field. Background, lock-screen, offline stop and preview recovery checks remain open. See [compatibility](COMPATIBILITY.md).
- The local server is plain HTTP; there is no account system or multi-user isolation beyond the credential and pairing model.
- Real still capture and recording write only to SharpCap's configured `CaptureFolder` using bridge-generated `TouchUI_*` filenames; they never upload files or accept a caller-supplied filesystem path. Field validation of real camera/writer behavior remains pending.
- Live Stacking saves accept only `mode` (`stack` or `viewed`) and an optional 8/16 `bit_depth` for the stack; no caller-supplied filename or path is accepted, so SharpCap writes to its own default naming/location. The controls use only SharpCap's public Live Stacking interface, never UI automation, and never start or stop stacking.
- Do not expose the service to the public internet or run it on untrusted networks.
