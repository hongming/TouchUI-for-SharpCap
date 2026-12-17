# AGENTS.md — Guidance for AI Coding Agents

This file is for AI coding assistants and automated contributors working on **TouchUI for SharpCap**. Read it together with [README.md](README.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SECURITY.md](docs/SECURITY.md) and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) before making changes.

## Project Overview

- **Product:** TouchUI for SharpCap — an independent, unofficial, local-first touch companion for SharpCap.
- **Tagline:** Same SharpCap. A more touch-friendly experience.
- **Default scope:** A Windows launcher plus a no-image `/control` browser console for camera settings, mount controls, offline astronomical catalogs, optional bounded read-only live preview, native SharpCap capture, night/touch display modes and optional same-LAN phone pairing.
- **SharpCap's role:** SharpCap remains responsible for camera selection, live view, display stretching and image capture. TouchUI never replaces SharpCap's imaging pipeline.
- **Observing:** Included in the same package as an **experimental, unfinished, unsupported, disabled-by-default, manual-only** module. It must never be started by the default launcher or exposed by the default Control entry point.
- **Release status:** Public preview / pre-release (`public-preview`). Local tests and Windows checks pass. A **2026-12-17 real-hardware field test** passed with an **iOptron HAE 29C EC mount in AA mode**, a **ZWO ASI585MC camera** and a **Surface Go 3**: mount and camera connection, GoTo, Tracking, plate solving, annotation, offline catalog and capture; physical **iPhone Safari** LAN pairing and arrow direction controls were also confirmed after fixing launcher Gateway ownership detection and measured iOptron per-axis jog signs. The per-user Windows installer was built, clean-installed and verified on that host; the preview installer is unsigned. Still open/documented as preview limitations: explicit Solve + Sync on real sky and broader optics/fields, other mount models/modes/firmware and disconnect edge cases, long-run real camera, some physical iPhone Safari edge cases (background/lock-screen/offline stop and preview recovery), and installer code signing/first-public-release upgrade validation. Do not claim these are completed without fresh evidence.
- **Primary docs:** READMEs are English (`README.md`), Simplified Chinese (`README.zh-CN.md`) and Traditional Chinese (`README.zh-TW.md`). Public technical docs live in `docs/`; other local engineering records are ignored by Git.

## Repository Map

| Path | Responsibility |
|---|---|
| `bridge/edition.py` | Product/edition constants (`PRODUCT_NAME`, `EDITION='control'`, `OBSERVING=False`, compatibility data dir/credential env, Observing experimental flags) |
| `bridge/gateway_control.py` | Control-only HTTP Gateway entry and CLI (`--host`, `--port`, `--bridge-port`, `--allow-lan`); default loopback `127.0.0.1:8080`; build marker |
| `bridge/gateway_core.py` | Shared HTTP handler factory: `/health`, `/control`, `/api/command`, `/api/ui-language`, auth/Origin checks, LAN opt-in and pairing endpoints |
| `bridge/control_preview.py` | Optional bounded read-only live preview extension (`/api/live/*`, `/api/live/frame`) |
| `bridge/pairing.py` | In-memory one-time pairing codes and temporary sessions |
| `bridge/qr_code.py` | Pure-Python QR matrix encoder used by the launcher pairing dialog |
| `bridge/control_panel.html` | Self-contained `/control` page: login, QR redemption, commands/polling, preview, capture, catalogs, night/touch modes, i18n tables |
| `bridge/observing_panel.html`, `bridge/live_annotation.html` | Observing-only pages; must stay unreachable from the default Control Gateway |
| `bridge/sharpcap_control.py` | Control adapter loaded inside SharpCap's IronPython; allowlist/command handlers |
| `bridge/gateway.py`, `bridge/sharpcap.py`, `bridge/observing.py`, `bridge/stream.py`, `bridge/annotation.py`, `bridge/preview.py`, `bridge/mode.py`, `bridge/recenter.py`, `bridge/discovery.py`, `bridge/diagnostics.py` | Observing-side gateway/adapter/support modules; included but disabled by default |
| `bridge/core.py`, `bridge/controls.py`, `bridge/mount.py`, `bridge/catalog.py`, `bridge/solar.py`, `bridge/frame_identity.py`, `bridge/solve.py` | Bridge TCP server/router, shared controls, mount safety helpers, catalogs, solving helpers |
| `bridge/control_api.py` | Control command allowlist (`CONTROL_ALLOWED_COMMANDS`) and adapter command set |
| `bridge/config.py` | Token loading/path, short-code derivation, shared UI language setting |
| `bridge/catalog_data/` | Offline Messier/OpenNGC/Bright Star Catalog/star-name data, provenance and licenses |
| `scripts/windows_launcher.py` | Tkinter Windows launcher controller/backend, runtime state model, owned Gateway lifecycle, explicit LAN opt-in, QR flow/status polling, three-language UI state |
| `scripts/launcher_ui.py`, `scripts/launcher_widgets.py`, `scripts/launcher_theme.py` | V2 launcher pages (IDLE/STARTING/READY/LOCAL/PHONE_*/MISSING_BRIDGE/ERROR/SETTINGS/diagnostics/logs/advanced), custom Canvas widgets, palette/DPI/theme |
| `scripts/launcher_i18n.py` | Launcher Simplified Chinese source strings plus English and Traditional Chinese tables (key/placeholder parity) |
| `scripts/windows_prepare.py`, `scripts/windows_launcher*.cmd`, `scripts/windows_one_click.cmd`, `scripts/start_gateway.ps1` | Credential init, Windows wrappers, source-preview Control service launcher |
| `scripts/sharpcap_start.py`, `scripts/sharpcap_observing_start.py`, `scripts/start_observing_gateway.ps1` | SharpCap Control adapter startup and manual-only experimental Observing entry scripts |
| `tests/` | Internal tests plus package-shipped contract tests; `tests/test_control_package.py` is shipped to users |
| `tools/` | Package builder, installer staging, static catalog builder, headless-Chrome behavior tests, screenshot tooling and development-only `launcher_visual_review.py` (synthetic data, not packaged) |
| `packaging/package-files.txt`, `packaging/windows/TouchUI-for-SharpCap.iss`, `tools/build_windows_installer.py` | Explicit package manifest and per-user Windows installer staging/build |
| `docs/` | Public technical documentation (public list is un-ignored in `.gitignore`) |
| `assets/` | Logo (`.svg`/`.ico`) and README screenshots under `assets/readme/` |
| `.github/` | Issue templates and CI test workflow |

## Runtime Environments

Do not mix these environments up:

1. **SharpCap scripting host (IronPython / .NET):**
   - Runs `scripts/sharpcap_start.py` / `scripts/sharpcap_observing_start.py` inside SharpCap 4.1 via **Scripting → Run Script**.
   - Has no pip/PyPI access and must not depend on packages installed in system Python.
   - Uses SharpCap/.NET public APIs and the bundled bridge modules under `bridge/`.
   - Loaded code changes require reloading the script in SharpCap (or restarting SharpCap).
   - Default script loads the Control adapter only; the Observing adapter script is manual/experimental.
2. **Independent CPython environment (Windows launcher, Control Gateway, tests, tools):**
   - Python 3.11+ with standard-library `tkinter` for the launcher; bundled installer runtime is a trimmed CPython 3.13 + Tcl/Tk.
   - `psutil` is optional and only improves read-only process details in the launcher.
   - Gateway, pairing/QR, browser page, tests and packaging tools are standard-library-first. Avoid new runtime dependencies unless unavoidable and explicitly reviewed.
   - Tests and CI use Python 3.11–3.13; no real SharpCap or hardware is required for the standard test suite.
3. **Browser environment:**
   - Single self-contained `/control` HTML page with inline CSS/JS; no build step, external requests, frameworks or CDN dependencies.
   - Login credential stays in JavaScript memory; only display preferences use `localStorage`.
   - Headless Chrome via CDP is used by `tools/control_behavior_test.py` against a fake server.

## Architecture

```text
Browser /control  ──same-origin JSON HTTP──►  bridge.gateway_control (8080, loopback by default)
                                                  │
                                                  │ loopback TCP JSON protocol (8765)
                                                  ▼
                                         SharpCap adapter (IronPython) ──► SharpCap APIs / camera / mount
Launcher (Tk) ──starts/reuses/stops only owned verified Gateway──► local Gateway
            └──creates one-time pairing code over loopback (full credential)──► QR dialog
```

- HTTP routes: `/health`, `/control`, `/api/command` (Control allowlist), `/api/ui-language`, `/api/live/*` (preview extension), `/api/pair/create` (loopback + full credential + LAN enabled, returns one-time code plus non-secret `flow_id`), `/api/pair/status` (loopback + same-origin + full credential + LAN enabled; returns only `pending`/`redeemed`/`unknown` + expiry, never secrets), `/api/pair/redeem` (one-time code exchange).
- Launcher pairing confirmation is evidence-based only: show paired only when `/api/pair/status` reports `redeemed`, never from QR display, elapsed time, browser visit or log text. Preserve generation/flow guards so stale async results cannot replace newer UI state; language changes must not restart the service or reissue a QR code.
- Launcher UI/flow work stays standard-library Tkinter (`scripts/`), never adds runtime dependencies, and keeps the prototype `prototypes/TouchUI.html` as reference only; do not package the prototype, task specs or development-only visual tooling.
- Default binding is `127.0.0.1:8080`. LAN mode is opt-in via launcher toggle, passing `--host 0.0.0.0 --allow-lan`; pairing endpoints are only active when LAN mode is enabled.
- QR flow: launcher requests pairing code → URL `http://<lan-ip>:<port>/control#pair=<one-time-code>` → page strips fragment immediately with `history.replaceState` → POST `/api/pair/redeem` → temporary in-memory session used by browser memory only.
- Full details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Development Workflow

- Work from the repository root. Never put real credentials, pairing codes or session URLs into commands, logs, screenshots or reports.
- Source preview on Windows:
  - Initialize credential once: `python scripts\windows_prepare.py` (never display or copy its contents into output).
  - Run launcher: `python scripts\windows_launcher.py`; or manually start the local service:
    `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_gateway.ps1 -Port 8080`.
  - Manual SharpCap script loading: **Scripting → Run Script →** `scripts\sharpcap_start.py`.
- Safe simulated devices for development/tests (no hardware needed):
  - `bridge/mock.py` (`MockAdapter`) with `bridge.core.Router`/`Server` and `bridge.gateway_control.handler_for` as used in `tests/test_control_package.py`.
  - `tools/control_behavior_test.py` exposes `FakeBackend`, `FakeServer`, `Browser`, `PageHarness` and serves the real `bridge/control_panel.html` to headless Chrome, blocking all external requests.
  - Launcher self-tests: `python scripts\windows_launcher.py --self-test --port 18091` and `--ui-smoke --port 18092` use spare ports/fake checks; never point them at a production service. On development hosts without a configured token, set a fresh synthetic `POCKETHC_TOKEN` for that command only.
  - Launcher visual review (development-only, synthetic data): `python tools/launcher_visual_review.py --out artifacts/launcher-v2-review --languages zh-CN,zh-TW,en --scales 1.0,1.25,1.5`.
  - For manual integration on Windows, use SharpCap Test Camera and ASCOM OmniSim simulator; only real hardware sessions when explicitly authorized.
- Do not use real devices, real sky, or real mounts to "fix" a failing automated test.

## Testing

Default test discovery is limited to `tests/` by `pytest.ini`.

```powershell
# Standard internal suite (pytest, scoped to tests/)
python -m pytest -q

# Standard library runner from an unpacked package/install directory
python -m unittest discover -s tests -t tests -q

# Targeted examples
python -m pytest -q tests/test_control_package.py
python -m pytest -q tests/test_control_package.py -k pairing
python -m pytest -q tests/test_i18n.py tests/test_control_page.py
python -m pytest -q tests/test_windows_launcher.py
python -m pytest -q tests/test_package_build.py

# Headless-Chrome behavior scenarios (optional selector, e.g. 1H)
python tools/control_behavior_test.py
python tools/control_behavior_test.py 1H
```

Clean-package verification after building (copy first so `dist/` stays clean):

```powershell
python tools/build_package.py --out dist/TouchUI-for-SharpCap
# Copy dist\TouchUI-for-SharpCap to a fresh temp directory, then in that copy:
python -m unittest discover -s tests -t tests -q
```

When reporting results, state the exact commands and pass/fail/skip counts. Distinguish automated/simulated results from Windows real-device or physical-phone verification; never present simulation as real-hardware acceptance.

## Hardware Safety

These are non-negotiable invariants for any change:

1. **Support all connected ASCOM/ASCOM Alpaca mounts by default.** Do not add vendor-driver allowlists for ASCOM/ASCOM Alpaca mounts: connected ASCOM/ASCOM Alpaca mounts are supported by default (project-owner decision, 2026-12-16). Keep exact-match overrides only for measured driver quirks (for example simulator jog sign/rate conventions), and retain connection, ASCOM-interface, capability, identity, 30° altitude, lease/stop and explicit-Tracking guards. Non-ASCOM/native mount types remain unsupported unless explicitly validated; any new device class or relaxed guard still requires explicit justification, tests and a clearly marked real-hardware verification status (or "not yet verified on hardware").
2. **Never change Tracking automatically.** Tracking changes only through an explicit, user-initiated `mount.tracking.set` request under backend capability/idle checks; GoTo, Sync, Stop, jog, startup or page load must never toggle Tracking.
3. **No automatic GoTo, Sync, Unpark or movement.** Only explicit user actions may send them. GoTo keeps the 30° altitude gate when site/star-time data is available and blocks targets when site data is unavailable. Preserve identity checks and safe refusal on mismatch/disconnect.
4. **Hold-to-move / release-to-stop and lease safety.** Keep pointer ownership, heartbeat leases, stop on release/cancel/blur/hidden page/slip-out, and the enlarged touch-first slip-out tolerance (with a stricter compact-mode boundary) without removing stop triggers. Emergency stop must not be queued behind jog refreshes.
5. **Stop confirmation is evidence-based.** Never claim stopped without confirmed identity/state; preserve pending/unconfirmed stop notices, reconnect stop obligations and `stop_pending` semantics. Disconnect/lost lease must not silently drop stop responsibility.
6. **Owned-process rule.** The launcher stops only the verified Gateway child it started (PID/process identity). Never use broad `taskkill`, kill-by-port or stop SharpCap/external services automatically. Never inject scripts into an already-running SharpCap; if SharpCap is running without the bridge, guide the user to **Scripting → Run Script** or restart normally.
7. **Observability/consistency:** Do not weaken existing tests that cover these rules; add simulator tests for behavior changes.

## Security

- **Loopback by default.** Never default to `0.0.0.0` or silently enable LAN. LAN access requires explicit operator action in the launcher (`--allow-lan` + non-loopback host). The launcher never modifies firewall rules, creates services or enables autostart.
- **Credentials:** long-term credential lives at `%LOCALAPPDATA%\PocketHC\token` (or `POCKETHC_TOKEN`). Never print it, pass it on command lines, put it in URLs, logs, screenshots, browser storage, test fixtures derived from real files, or persisted reports.
- **6-digit code:** loopback-only and local-origin-only. Do not accept or validate it from LAN clients.
- **QR pairing:** QR code contains only the one-time `#pair=` code (10-minute TTL, single use), never the long-term credential. Strip the fragment from the address bar before redemption. Temporary session lasts in Gateway memory (about 2 hours), is not persisted, and is invalidated by restart/expiry/LAN-off. Only loopback + full credential may create pairing codes; temporary sessions cannot mint more codes.
- **Browser storage:** `state.token` stays in memory. Only display preferences (theme/brightness/contrast/compact) may use `localStorage`. Do not use `sessionStorage` or cookies for credentials. Any line touching `localStorage` must not store secret material.
- **Logs/events:** Log event names/metadata only (e.g. expiry), never pairing codes, session tokens or long-term credentials. Error responses must not echo request secrets.
- **Network:** Plain HTTP; no TLS. Must not be exposed to the public internet. Same-origin checks apply to state-changing browser endpoints. `/health` may expose build/edition/features/`lan_enabled`, not credentials.
- **No cloud/telemetry:** Keep the product local-only; do not add external requests, accounts or uploads.
- Full model: [docs/SECURITY.md](docs/SECURITY.md); vulnerability reporting: [SECURITY.md](SECURITY.md).

## Packaging

- Source package is built from the explicit file manifest [packaging/package-files.txt](packaging/package-files.txt) (`source => target`). Add every new shipped runtime/doc/asset/test file there; no directories/wildcards. Do not package ignored internal docs/artifacts/secrets.
- Build: `python tools/build_package.py --out dist/TouchUI-for-SharpCap` (fresh/empty output path; stale non-empty paths get a staging sibling). It validates sources, writes `release-manifest.json`, `release-scan.json`, ZIP, and scans for forbidden local paths/addresses/content. Allowed screenshots are validated PNGs under `assets/readme/`.
- Build markers live in `bridge/gateway_control.py` (`GATEWAY_BUILD`), `bridge/sharpcap_control.py`, `bridge/gateway.py` and `bridge/observing.py` (`ADAPTER_BUILD`). When bumping markers, update `tests/test_package_build.py` and any embedded assertions.
- Windows installer: `python tools\build_windows_installer.py --version <version> --out-dir <out> [--runtime-dir <python>]` on Windows with Inno Setup 7 (`ISCC.exe`). Staging copies the clean package plus trimmed Python/Tcl-Tk runtime; per-user (`PrivilegesRequired=lowest`), default `%LOCALAPPDATA%\Programs\PocketHC`, no admin/service/autostart/firewall changes; user data under `%LOCALAPPDATA%\PocketHC` survives uninstall. Do not claim an installer was built/validated unless it actually was on Windows.
- Keep compatibility identifiers (`PocketHC` directories, `POCKETHC_TOKEN`, installer AppId, `assets/pockethc.ico`/`.svg`) stable.

## Known Limitations

- **Real sky/optics:** real-sky plate solving, annotation, catalog GoTo and Tracking passed on 2026-12-17 with the iOptron HAE 29C EC (AA mode), ZWO ASI585MC and Surface Go 3. Explicit Solve + Sync and broader optical setups/fields are still not field-validated.
- **Real mounts:** the **iOptron HAE 29C EC in AA mode** has passed current checks with both a Sky Simulator camera and a real ZWO ASI585MC camera; its iOptron ASCOM V10.02 AltAz per-axis jog signs are measured (`axis 0 = -1.0`, `axis 1 = +1.0`). Other iOptron models, connection modes and firmware versions, other ASCOM drivers, and long-session/disconnect/stop-lease edge cases still need supervised real-hardware verification. Connected ASCOM/ASCOM Alpaca mounts remain accepted by default (no vendor allowlist), with all connection, capability, identity, 30° altitude, lease/stop and explicit-Tracking guards preserved.
- **Real camera long runs:** repeated sessions, exhaustion/expiry, reconnect/switch, Binning re-identification, temp preview cleanup and SharpCap stability over long runs are not fully accepted.
- **Physical iPhone Safari:** LAN/QR pairing and on-page direction controls were confirmed on 2026-12-17; background/lock-screen/offline stop, LAN-off confirmation, session invalidation and preview recovery are not yet fully re-verified; automated browser tests do not replace a physical iPhone.
- **Final installer:** the per-user Windows preview installer (`0.1.0-preview-20261217`) was built and clean-installed on the Surface Go 3, with bundled-runtime tests 122 OK and launcher self-test passing; it is unsigned (SmartScreen warning). First-public-release in-place upgrade validation, real ASI585MC preview re-check and release-host artifact validation remain pending; the current distributed candidate binary may lag behind source.
- **TODO — Camera Controls panel show/hide:** no public SharpCap scripting/API method has been found for showing or hiding SharpCap's built-in Camera Controls dock panel; TouchUI must not depend on SharpCap's internal AvalonDock UI state. If SharpCap officially provides a supported API or shortcut in a future version, add a `/control` Mount control for it and update tests/docs.
- **Observing:** experimental, unsupported, manual-only; no stability/performance/compatibility guarantee; never include it in default startup/launcher flows.
- **Control preview:** low-rate (~3–4 fps), bounded, read-only single-frame JPEG polling; not a full streaming solution.
- **No TLS / internet hardening:** LAN mode is for trusted private networks; do not expose the service publicly.
- **Test discovery:** `pytest.ini` limits default pytest collection to `tests/` so ignored `artifacts/` deployment scripts are not collected. Use the documented commands (`python -m pytest -q`, `python -m unittest discover -s tests -t tests -q` in a clean package).

## Contribution Rules

1. **Keep changes scoped.** Preserve unrelated work in the working tree; do not commit, push, tag or deploy unless explicitly asked.
2. **Read before editing:** `README.md`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/DEVELOPMENT.md`, [CONTRIBUTING.md](CONTRIBUTING.md) and this file.
3. **Update tests with behavior.** Device/protocol changes need simulator tests; UI/logic changes need static or behavior tests; package changes need clean-package test updates. Never weaken safety assertions to make a test pass.
4. **Check all three languages when touching UI:** update Simplified Chinese source markup/keys and both `'en'` and `'zh-TW'` tables in `CONTROL_I18N`; keep `scripts/launcher_i18n.py` EN/TW key parity. `tests/test_i18n.py` enforces the basics.
5. **Docs follow code:** update `docs/` (and user-facing READMEs when appropriate) plus `CHANGELOG.md` for notable changes. Keep the README lean; put technical detail in `docs/`.
6. **Packaging follows files:** add new shipped files to `packaging/package-files.txt` and required lists; update build-marker expectations if markers change. Public docs are un-ignored individually in `.gitignore`; keep internal records ignored.
7. **Security and hardware rules override convenience.** Do not default to LAN, expose credentials, relax Tracking/movement guards or add Observing to the default launch path to make a demo easier.
8. **Report exact verification:** run `python -m pytest -q` and, for UI changes, `python tools/control_behavior_test.py`; for package changes build and run clean-package tests. State what was verified by simulation vs real hardware, and list what remains unverified.
9. **Issue templates and CI:** use the templates under `.github/ISSUE_TEMPLATE/`; CI runs `.github/workflows/tests.yml` with `pytest` scoped to `tests/`, browser behavior tests and package checks.
