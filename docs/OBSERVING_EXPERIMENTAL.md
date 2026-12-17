# Observing (experimental advanced module)

> **Warning: Experimental · unfinished · unsupported · no stability guarantee · manual exploration only.**
> Observing lives in the same product package and codebase as the default Control entry point, but it is disabled by default, is not started by the launcher, and is not exposed on the default Gateway (`/observing` is not registered there). Do not treat it as a supported feature.

## Default boundaries

- The installer, One-click start and launcher load only `scripts\sharpcap_start.py` (the Control adapter).
- The default launcher starts only `bridge.gateway_control` (the Control-only Gateway, default port 8080).
- The default Gateway does not register Observing routes such as `/observing`, `/annotation`, `/api/preview*`, or internal Observing commands.
- The Observing page and internal annotation page show an experimental warning at the top; neither the UI nor these docs promise stability or future compatibility.
- Observing uses the same credential file and data directory: `%LOCALAPPDATA%\PocketHC\token` (or `POCKETHC_TOKEN`).

## Manual entry steps (Windows package)

1. Stop or close the default Control Gateway started by the launcher (default port 8080), or use port 8081 below to avoid a conflict.
2. In SharpCap choose **Scripting → Run Script** and select `scripts\sharpcap_observing_start.py` from the install directory (**not** the default `scripts\sharpcap_start.py`). This replaces SharpCap's in-process adapter with the experimental Observing adapter.
3. Open a terminal in the install directory and start the experimental Observing Gateway (defaults to `127.0.0.1:8081` only):

   ```bat
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_observing_gateway.ps1 -Port 8081
   ```

   For a manually extracted source package without a bundled runtime, use `python -m bridge.gateway --host 127.0.0.1 --port 8081 --bridge-port 8765`.
4. Open `http://127.0.0.1:8081/observing` in a browser and sign in with the same 6-digit code or full credential used for Control.

![Experimental workspace warning](../assets/readme/observing-experimental.png)

## Notes

- The experimental Observing Gateway reports edition `internal` / capabilities `observing: true` on `/health`. The default launcher treats this as a capability mismatch and will not automatically reuse or stop it.
- The Observing adapter includes preview, annotation, still capture, mode switching and other commands that the Control adapter does not have. To return to the default Control mode, close and reopen SharpCap so the default launcher loads `scripts\sharpcap_start.py` again.
- Any LAN exposure still requires explicit operator approval (`-AllowLan`) and manual firewall configuration; the default is loopback only.
- No stability, performance, compatibility or long-term maintenance commitment is provided. The overall package is an early public preview (`public-preview`, GitHub pre-release) with documented remaining validation scope: broader real-mount coverage, long-running camera, explicit Solve + Sync and broader optics, physical iPhone Safari edge cases and installer code signing/upgrade; the 2026-12-17 real-hardware field test passed core mount/camera controls, GoTo, Tracking, solving, annotation, catalog and capture on an iOptron HAE 29C EC in AA mode with a ZWO ASI585MC camera on a Surface Go 3. See [RELEASE_REVIEW.md](RELEASE_REVIEW.md).

<p align="center">
  <img src="../assets/readme/observing-experimental.png" width="460" alt="Observing experimental module login and warning">
</p>
