# Architecture

TouchUI for SharpCap is a single product package with one codebase, one credential/data directory and a **Control-first** runtime. Experimental Observing code ships in the same tree but is disabled by default and never imported or exposed by the Control entry point.

```text
┌──────────────────────────── Windows computer ────────────────────────────┐
│                                                                          │
│  SharpCap 4.1 (64-bit)                         TouchUI launcher (Tk)     │
│  ┌──────────────────────────┐                  ┌──────────────────────┐  │
│  │ scripts/sharpcap_start.py│                  │ windows_launcher.py  │  │
│  │  + Control script        │                  │ state-driven UI      │  │
│  │  + bridge/sharpcap_*     │                  │ dual entry / QR Tk   │  │
│  └────────────┬─────────────┘                  └─────────┬────────────┘  │
│               │ loopback TCP 127.0.0.1:8765             │ starts/reuses  │
│               │ newline JSON protocol                    │ owned process  │
│  ┌────────────▼─────────────┐                  ┌─────────▼────────────┐  │
│  │ Control Gateway          │◄─────────────────┤ HTTP server          │  │
│  │ bridge.gateway_control   │  /health, /api/* │ ThreadingHTTPServer  │  │
│  │ Gateway core + allowlist │                  └─────────┬────────────┘  │
│  │ live preview extension   │                            │ 127.0.0.1:8080 │
│  │ pairing manager          │                            │ (or 0.0.0.0    │
│  └──────────────────────────┘                            │  only opt-in)  │
│                                                          │                │
│  ┌──────────────────────────┐                  ┌─────────▼────────────┐  │
│  │ Browser /control page    │◄─────────────────┤ Phone on same LAN    │  │
│  │ inline HTML/CSS/JS       │  same-origin     │ via one-time QR code │  │
│  └──────────────────────────┘  HTTP JSON       └──────────────────────┘  │
│                                                                          │
│  Local storage: %LOCALAPPDATA%\PocketHC\token, settings; browser prefs   │
└──────────────────────────────────────────────────────────────────────────┘
```

## Components

### Launcher

- `scripts/windows_launcher.py` — Tkinter controller and `LauncherBackend` model. Probes SharpCap, Bridge and Gateway status, presents a state-driven flow (**IDLE → STARTING → READY** with **This PC** and **Phone or tablet** entries plus error/guidance pages), starts/reuses/stops only its own verified Gateway child, starts SharpCap through `/runscript`, handles explicit LAN opt-in with verified restarts, and polls the loopback pairing-status endpoint so "Device paired" is shown only after redemption. Worker calls run off the Tk main thread with generation/flow guards so stale results never replace newer UI state.
- `scripts/launcher_ui.py` — Tkinter page renderer (`LauncherUI`): header with a persistent globe language button and three-option native-name menu (`简体中文 / 繁體中文 / English`), scrollable pages, custom dark scrollbar, Local/Phone permission/QR/expired/paired/help pages, missing-bridge guidance, error, Settings, diagnostics, logs, advanced, LAN confirmation and live QR countdown. QR cells are drawn in memory on a Canvas; the pairing URL is never written to disk or displayed as text. The language menu is outside Settings and remains reachable on every page, including busy and error states. Language switching preserves page, busy state, snapshot, QR and countdown without service restart or reissue.
- `scripts/launcher_theme.py` — prototype palette, typography, DPI awareness and logical-to-pixel scaling.
- `scripts/launcher_widgets.py` — custom Canvas widgets: `TouchButton` (primary/secondary/row/tile/link/icon/danger with keyboard focus and disabled state), `StarryArt`, `Spinner`, rounded shapes and icons/logo.
- `scripts/launcher_i18n.py` — Simplified Chinese source strings plus English and Traditional Chinese tables (key and placeholder parity checked by tests). `bridge/config.py` stores the shared `ui_language` preference and defaults missing/invalid values to English for both launcher and Control Gateway; language switching updates visible strings immediately without restarting the service or reissuing a QR code.
- `tools/launcher_visual_review.py` — development-only synthetic screenshot matrix for three languages and DPI scales; not shipped in the product package.
- `scripts/windows_prepare.py` — creates/initializes the local credential file without displaying it.
- `scripts/windows_launcher.cmd`, `windows_one_click.cmd`, `windows_launcher_debug.cmd` — wrappers that prefer the bundled runtime Python.
- `scripts/start_gateway.ps1` — starts `bridge.gateway_control` for the source preview; default loopback binding.
- `scripts/start_observing_gateway.ps1` and `scripts/sharpcap_observing_start.py` — manual-only experimental entry points.

### SharpCap-side adapter

SharpCap runs the adapter inside its IronPython scripting host; Python packages installed on the system are not used there.

- `scripts/sharpcap_start.py` — loads the Control adapter (`bridge.sharpcap_control`) and starts the local bridge TCP server.
- `bridge/sharpcap_control.py` — SharpCap-facing adapter for Control commands; `ADAPTER_BUILD` marker.
- `bridge/core.py` — local TCP JSON router/server and command dispatch.
- `bridge/control_api.py` — Control command allowlist (`CONTROL_ALLOWED_COMMANDS`) and adapter command set.
- Supporting modules: `bridge/controls.py`, `bridge/mount.py`, `bridge/catalog.py`, `bridge/solar.py`, `bridge/mode.py`, `bridge/diagnostics.py`, `bridge/frame_identity.py`, `bridge/solve.py` helpers and others. Mount safety checks (30° altitude gate, explicit Tracking, connected ASCOM/ASCOM Alpaca interface checks, identity checks) live in this side and are covered by tests.

### Control Gateway

- `bridge/gateway_control.py` — CLI entry point (`python -u -m bridge.gateway_control`). Defaults: `--host 127.0.0.1 --port 8080 --bridge-port 8765`. Any non-loopback host requires `--allow-lan`; pairing is enabled only when `--allow-lan` is combined with a non-loopback bind.
- `bridge/gateway_core.py` — shared HTTP handler factory. Serves `/health` and `/control`, accepts `/api/command`, `/api/ui-language`, live preview routes from the Control extension, and pairing endpoints; performs credential checks, Origin checks and response formatting.
- `bridge/control_preview.py` — optional read-only live preview extension (`/api/live/*`, `/api/live/frame`) with bounded sessions and single-frame JPEG polling.
- `bridge/pairing.py` — in-memory `PairingManager`: one-time pairing codes (10-minute TTL, bounded count), temporary sessions (2-hour TTL, memory-only), and bounded opaque non-secret pairing flow records (`flow_id`, 10-minute TTL) that report only `pending` / `redeemed` / `unknown` for launcher confirmation.
- `bridge/qr_code.py` — pure-Python byte-mode QR encoder (supported versions 1–10, ECC M) used by the launcher for the pairing QR dialog; no runtime dependency.

### Browser console

- `bridge/control_panel.html` — single self-contained page served from disk on each request. It contains inline CSS and JavaScript:
  - Login by 6-digit connection code, optional collapsible **Advanced connection options** for the full credential, and QR `#pair=` redemption.
  - Command calls via same-origin JSON `POST /api/command`; dashboard polling; optional live preview; dialogs/notices for stop confirmation.
  - Night modes and touch sizing: dark / red night vision / light themes, brightness, high-contrast buttons, touch-first large controls by default and optional compact mode for dense mouse operation. Only display preferences are persisted in browser `localStorage`.
  - Touch/browser polish: long-press context menus, selection and image dragging are suppressed outside editable fields and diagnostic text; themed wider scrollbars are styled for WebKit/Chromium with a Firefox fallback (iOS Safari overlay scrollbars remain system-controlled). `overscroll-behavior: contain` reduces accidental pull-to-refresh/bounce, and a `theme-color` meta tag follows the dark/light/red night theme from first paint.
  - Mount card corner **十字准线 / Crosshair** state button: an explicit toggle that reads `sharpcap.reticule.status` and sends only `sharpcap.reticule.set` with `{enabled: true}` (SharpCap's public `Alternative Crosshair` reticule) or `{enabled: false}` (SharpCap's built-in `No Reticule`). The button reflects `aria-pressed` from SharpCap's reported selection/visibility, never changes on page load, and never sends camera or mount movement/Tracking commands.
  - Embedded logo/favicon data URIs and `CONTROL_I18N` tables for English and Traditional Chinese (Simplified Chinese is the source markup language).
- `bridge/observing_panel.html`, `bridge/live_annotation.html` — Observing-only pages; not linked from or served by the default Control Gateway.

### Static catalogs and data

- `bridge/catalog_data/` — bundled offline data: Messier subset, OpenNGC deep-sky, Bright Star Catalog stars, common star names, provenance and licenses.
- `tools/build_static_catalog.py` — rebuilds compressed catalog tables from their recorded sources.

### Packaging and tooling

- `packaging/package-files.txt` — explicit allowlist of files copied into the clean product package.
- `tools/build_package.py` — validates sources, writes the staged package, `release-manifest.json`, `release-scan.json`, its ZIP archive, and runs the forbidden-content scan.
- `tools/build_windows_installer.py` + `packaging/windows/TouchUI-for-SharpCap.iss` — stages the clean package plus the trimmed CPython/Tcl-Tk runtime and compiles the per-user Windows installer with Inno Setup 7 on Windows.
- `tests/` — internal tests, package-contract tests shipped to users, i18n tests and build tests.
- `tools/control_behavior_test.py` — headless-Chrome CDP behavior scenarios against a fake local server.

## Request and data flow

1. **Local login:** browser sends the 6-digit code or full credential to `POST /api/command`. Loopback clients with a local Origin may use the derived 6-digit code; non-loopback clients need the full credential or a valid pairing session.
2. **Commands:** Gateway core validates JSON and credential, applies the Control allowlist, and forwards to the SharpCap-side bridge TCP server (`exchange_fn`) for device work. Catalog-only queries may be answered locally by the Gateway.
3. **Live preview:** the extension validates authorization and preview session header, asks the bridge for one bounded frame at a time and returns JPEG bytes with metadata headers. No preview frame is saved by the Control page.
4. **Capture:** the browser invokes `camera.save_viewed`; the SharpCap adapter calls SharpCap's `DisplayStretch.SaveAsViewed()` so the file uses SharpCap's own save settings.
5. **Pairing:** after explicit user approval in the launcher, LAN access is enabled (restarting only a launcher-owned Gateway if needed). The launcher (loopback + full credential) calls `POST /api/pair/create`; Gateway returns a one-time code and a non-secret `flow_id`. The launcher builds `http://<lan-ip>:<port>/control#pair=<code>`, renders it as an in-memory QR and starts a monotonic countdown. Phone loads `/control`, JS removes the fragment, then `POST /api/pair/redeem` exchanges it for a temporary session token held in memory. The launcher polls `GET /api/pair/status?flow_id=<flow_id>` (loopback, same-origin, full credential, LAN enabled) and shows "Device paired" only on `redeemed`; expiry, restart, LAN-off or a new generation discards the old QR and flow.
6. **Phone page session:** subsequent `/api/command` calls use the temporary session token while LAN pairing is enabled; the session expires in memory or on Gateway restart.

## Identity, build markers and storage

- `bridge/edition.py` is the source of truth for product identity: product name `TouchUI for SharpCap`, edition `control`, `OBSERVING = False`, data directory name `PocketHC`, credential env var `POCKETHC_TOKEN`, default Gateway module/source and Observing experimental flags.
- Build markers live in the Gateway/adapter sources (`GATEWAY_BUILD`, `ADAPTER_BUILD`) and are asserted in `tests/test_package_build.py` and embedded subprocess tests.
- Credential file: `%LOCALAPPDATA%\PocketHC\token` (or `POCKETHC_TOKEN`); user settings and launcher/event logs also live under `%LOCALAPPDATA%\PocketHC` / the package `artifacts` directory.
- Compatibility identifiers (`PocketHC` install/data directories, installer AppId, `assets/pockethc.ico`/`.svg`) deliberately remain stable for existing installs.

## Control / Observing isolation

The default Control entry point must not register Observing routes (`/observing`, `/api/preview*`, annotation routes), Observing commands, or import Observing modules in a clean process. The Control Gateway only registers the Control command allowlist and the minimal live preview extension. Observing is entered only by manually running its dedicated SharpCap and Gateway scripts on a separate port (default 8081); its launcher capability is `internal` with `observing: true`, so the default launcher considers it a mismatch and never adopts or stops it. See [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md).

## Related documents

- [SECURITY.md](SECURITY.md) — threat model, credentials, LAN pairing.
- [DEVELOPMENT.md](DEVELOPMENT.md) — tests, packaging and contribution workflow.
- [LIVE_PREVIEW_EVALUATION.md](LIVE_PREVIEW_EVALUATION.md) — Phase 1 live preview design evaluation and measurements.
- [RELEASE_REVIEW.md](RELEASE_REVIEW.md) — licensing/provenance review, public-preview status and field-validation limitations.
