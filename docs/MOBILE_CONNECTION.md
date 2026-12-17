# Mobile Connection

TouchUI is designed to work on a phone or tablet on the same Wi-Fi / local network as the Windows computer running SharpCap. This page explains the opt-in LAN mode, the one-time QR pairing flow, the security model and how to close access again.

## Default: this computer only

By default the Control Gateway binds to `127.0.0.1` (loopback). Only browsers on the same Windows computer can connect. The 6-digit connection code is accepted only from loopback clients with a local origin; it is not valid for devices on the network.

Nothing in TouchUI opens a LAN port, changes firewall rules, creates services or enables autostart automatically. You must explicitly opt in.

## Before you start

- The Windows computer and the phone must be on the same Wi-Fi or local subnet. Guest networks, client isolation and some VPNs block device-to-device traffic.
- You must be able to allow the local control service through Windows Firewall on **Private networks**. The launcher does not change firewall rules for you.
- Make sure the Windows network profile is **Private**, not **Public**, and do not forward or expose port `8080` to the internet.

## Enable LAN access in the launcher

1. Open **TouchUI for SharpCap** on the Windows computer. Click **Start** if SharpCap and the local service are not running yet.
2. On the home screen choose **Phone or tablet**.
3. On the **Allow mobile access?** page, read the warning and choose **Allow and show QR code**. Turning LAN access on may restart the local control service, so confirm the mount has stopped moving first. Choosing **Cancel** leaves LAN access off.
4. If Windows Firewall prompts you, allow access for **Private networks** only. If it does not prompt you, add a Private-network inbound rule for the Python/TouchUI application on TCP port `8080` manually. Never allow the port on Public networks.

What happens next depends on the local service:

- **Not running:** the launcher starts it with `--host 0.0.0.0 --allow-lan` and then shows the QR page.
- **Started by this launcher:** the launcher stops only that owned process and restarts it with the LAN binding, then shows the QR page.
- **Started externally:** the launcher never stops it. It explains that the external service must be restarted manually with LAN access enabled.

You can also toggle LAN access from **Settings → LAN access**. Turning it on or off asks for confirmation and applies the same owned-process rules. The default remains **This PC only** until you explicitly allow LAN access.

## Pair a phone with the QR code

1. Open the phone camera or QR scanner and scan the QR code shown by the launcher.
2. Open the link. The page reads the one-time code from the URL `#` fragment, removes the fragment from the address bar immediately, and exchanges the code with `/api/pair/redeem`.
3. Pairing completes automatically and the console opens. You do not need to type an IP address, port or long-term credential.
4. The launcher switches to **Device paired** only after the Gateway reports that this pairing code was actually redeemed. Showing the QR code, waiting for the timer, opening the page without redeeming, or log text never counts as paired.
5. From **Device paired** choose **Done** to return home (and use **This PC** for local control) or **Pair another device** to issue a fresh code. The temporary session is held in phone page memory; reloading or closing the phone page ends it, so request a fresh QR code and scan again.

### Expiry and refresh

- A pairing code is valid for **10 minutes** (`PAIRING_CODE_TTL = 600` seconds) and can be redeemed **only once**. The QR page shows a live `mm:ss` countdown.
- A redeemed session lasts up to **2 hours** (`PAIRING_SESSION_TTL = 7200` seconds) and is stored in Gateway memory only.
- Restarting the local service, turning LAN access off, letting the code expire, or replacing the page invalidates the pairing. Choose **Refresh QR code** on the QR page to generate a new one-time code through the real pairing endpoint. Late results from an older request never update the new QR page.
- When the countdown reaches zero the launcher shows an expired page with **Refresh QR code** and **Done** actions; the old QR code is no longer displayed.
- **Can't connect?** opens help with firewall, same-network and Private-profile checks.

## How the pairing is protected

- The pairing code is requested by the launcher over loopback with the full local credential (`POST /api/pair/create`). It is never logged or displayed as text. The create response also includes an opaque, non-secret pairing `flow_id`.
- To confirm pairing, the launcher polls `GET /api/pair/status?flow_id=<flow_id>` only over loopback with a same-origin request, the full long-term credential and LAN access enabled. The status endpoint returns only `pending`, `redeemed` or `unknown` plus the remaining time; it never returns the pairing code, temporary session token or long-term credential. Flow records are bounded and expire; a temporary session, short code, wrong credential, cross-origin caller or non-loopback client is rejected, and restarting the Gateway makes old flow IDs `unknown`.
- The QR code contains the connection address plus only the temporary pairing code in the URL fragment: `http://<lan-ip>:<port>/control#pair=<code>`.
- The long-term credential is never placed in the QR code, the URL, logs, browser storage or screenshots.
- Redeeming requires same-origin JSON to `/api/pair/redeem`; the code is single-use and short-lived. A temporary session cannot create further pairing codes or query pairing status.
- Only a loopback client using the full long-term credential can create pairing codes. A phone on the LAN cannot mint codes.
- The 6-digit connection code remains loopback-only. The full long-term credential is still accepted for normal manual login if someone deliberately enters it on another device; avoid doing that over an untrusted network.
- Temporary sessions are not written to disk. Restarting the service or disabling LAN access invalidates all pending codes and sessions.

See [SECURITY.md](SECURITY.md) for the complete local-first security model.

## Turn LAN access off

1. Open **Settings → LAN access** and turn it off, or leave LAN access disabled from the start. Confirm the dialog when asked.
2. If the launcher started the service, it restarts it on `127.0.0.1` only. External services must be restarted manually by the operator.
3. Return to the home screen and confirm it shows **This PC only**; any paired phone state is cleared when LAN access turns off.

You can also inspect `/health` on the local computer: `lan_enabled` is `false` when LAN pairing is off and `true` when it is explicitly enabled.

## Source-run note

If you start the Gateway manually from source instead of using the launcher, there is no QR dialog. The manual command is:

```powershell
python -u -m bridge.gateway_control --host 0.0.0.0 --port 8080 --allow-lan
```

Pairing creation still requires a loopback request authenticated with the full local credential; using the launcher is recommended so that you do not need to handle credentials or URLs by hand.

## Phone connection troubleshooting

- **Phone cannot open the page:** confirm both devices are on the same subnet (not a guest network), Windows network profile is Private, and the firewall rule allows the app on Private networks on TCP port `8080`. Check the computer's LAN IP address on the active adapter; VPN or virtual adapters can show a different address.
- **Pairing expired:** click **Refresh QR code** on the launcher's QR or expired page and scan again. Codes are single-use and expire after 10 minutes.
- **Page reloaded / reopened:** the temporary session is held only in memory; scan a refreshed QR code.
- **Launcher does not switch to "Device paired":** confirm the phone opened the scanned link, finished redeeming it and shows the console. Merely scanning or opening the page without redemption does not confirm pairing. If the phone page shows an error, refresh the QR code and scan again.
- **Scan opens a blank page or times out:** do not scan with an app that uses a remote preview service; open the link directly in the phone browser.
- **LAN switch could not be applied:** an externally started service was detected, or the service did not report the requested state. The launcher will not stop an external service; close it manually and start it again with LAN access allowed through the launcher, or check the error page for retry and diagnostics.

Only share the QR code with trusted devices on your own network, and turn LAN access off when you are done.
