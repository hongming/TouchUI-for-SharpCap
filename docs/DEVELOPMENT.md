# Development

[First change and code index](developer/first-change.md) · [All guides](README.md)

This guide covers local setup, tests, packaging and the conventions used in this repository. For runtime internals see [ARCHITECTURE.md](ARCHITECTURE.md); for the security model see [SECURITY.md](SECURITY.md).

## Current validation snapshot

The default product remains the Windows launcher + browser `/control` + optional dark native console. The ESP32-P4 USB touch finder and the Phase 15 Stop & Sync work described below are **development/validation work, not enabled real-device features**.

- **Standard regression baseline (last local run after Phase 15 L2 fixes):** `python -m pytest -q` → 1299 passed, 1 skipped, 89 subtests passed; `python tools/control_behavior_test.py` → 59/59 scenarios passed; `python tools/build_package.py --out <temp>` → 133 files; clean-copy `python -m unittest discover -s tests -t tests -q` → 654 tests OK, skipped=51.
- **Phase 15 (simulation-only Stop & Sync):** L1 simulated/offline acceptance passed for phases 15A–15F. On an isolated Windows 10 test host with SharpCap 4.1.14211, Test Camera 1 and ASCOM OmniSim (synthetic token/binding, temporary data), host-side L2 verified default-closed behavior, STOP via the simulated channel, STOP during solve, real Test Camera blind solve, Sync rejection paths with Tracking off, and a successful main-axis Solve & Sync in the isolated Tracking/calibration fixture (one native `SyncTo` call to the simulated mount; replay consumed; solve invalidated).
- **ESP32-P4 board state:** a SIM-only firmware build (`CONFIG_TOUCHUI_FINDER_SIM_STOP=y`, top-right `SIM ONLY / STOP` layout) was re-flashed over the CH343 UART port on 2026-12-30 (app `1,670,064` B / `0x197bb0`, SHA-256 `b8b64a0f6d1098eb384ed32078d7c89289a46361dbbfcc5753da260fa1e9d8f1`, hash verified) and boot-verified (`GT911` + `ST7703`, TinyUSB CDC, `paired=1`, `TouchUI Finder 0.2.0-dev ready`, prefs preserved). A later physical user touch produced no captured UART touch/STOP DIAG line and no host `finder.stop`/STOP state change; this is not proof of touch failure because the final clean SIM build compiles verbose logs off and the running Windows production relay/Gateway has no simulation STOP binding (default `finder.stop` is rejected as unknown command). Physical GT911 contact-to-STOP/response verification remains **NOT_VERIFIED**; physical board touch of SIM STOP / Solve & Sync, board-initiated STOP/Sync priority frames through a real simulator-bound relay, real disconnect/reconnect, real-sky/real camera-and-mount alignment accuracy, and production enablement are **NOT_RUN / NOT VERIFIED**.
- **Phase 15R (Stop / Sync repair, L1 offline):** the offline phases of Phase 15R were completed on the development host only (no board, no serial port, no flash, no Git writes): hidden STOP hot zone; explicit authenticated simulation capability instead of a HELLO session grant; deadline semantics with the final verdict taken under the lock at commit time, STOP preemption and Sync race re-run; SIM-only fixed-capacity counters/redacted summary, a development-only simulated capture tool (never packaged) and build gates. Physical-board stages (real touches, CH343 UART, isolated Test Camera + OmniSim) and the final packaging/evidence pass are **NOT_RUN** and require operator authorization and physical touches; `SIM ONLY` STOP/Sync are not production features. Offline regression and wrap-up (15R4A-0…15R4A-6) is recorded in `internal/esp32-finder/45_PHASE15R4A_PROGRESS.md` and the erratum appended to `internal/esp32-finder/43_PHASE15R_PROGRESS.md`: raw-frame handshake round trip, honest 100+100 preemption chain, off-axis SyncTo single-write races, default-closed package/tool boundaries and a 38-sample offline replay were re-verified at L1 only. The default configuration (`CONFIG_TOUCHUI_FINDER_SIM_STOP` unset) was fixed to compile after the 15R4A changes (SIM-only challenge-seq check in `usb_link.c`; missing `obs_enter` in the SIM-only `ESP_PLATFORM` lock block of `finder_obs.c`) and carries no STOP/Sync UI, task, request or capture code; the previously flashed SIM-only board image predates these fixes (not re-flashed; build only). 15R stays **PARTIAL**: 15R5–15R7, Windows/SharpCap L2, real USB, physical touch, real camera/mount, real sky and long runs remain **NOT_RUN**; not for real devices.
- **Safety boundary:** default firmware, relay, adapter and Gateway write surfaces stay closed; no production real-device enablement flag, production priority channel, real pairing/session binding or rollback has been enabled. Internal L2 evidence and records are under `internal/esp32-finder/` and ignored `artifacts/`, not packaged.

## Requirements

- Python 3.11 or newer with Tkinter for the launcher and test suite.
- Optional `psutil` improves read-only process details in the launcher; the app works without it (POSIX hosts fall back to read-only `lsof` for listener PID checks).
- A supported local Chrome/Chromium binary for `tools/control_behavior_test.py` (headless CDP).
- Windows + Inno Setup 7 (`ISCC.exe`) only when rebuilding the installer binary. Source packaging and tests run on macOS/Linux too.
- No extra runtime dependencies are required for the Control page, Gateway or QR encoder; keep it standard-library-first.

## Repository layout

| Path | Purpose |
|---|---|
| `bridge/` | Python package: edition metadata, SharpCap adapter, Gateway, Control preview, pairing/QR, web pages, static catalogs |
| `scripts/` | Windows launcher (`windows_launcher.py`, `launcher_ui.py`, `launcher_widgets.py`, `launcher_theme.py`, `launcher_i18n.py`), prepare/start wrappers, Observing manual scripts |
| `tests/` | Internal tests plus package-shipped contract tests |
| `tools/` | Package builder, installer staging, static catalog builder, headless browser behavior suite, screenshot helpers, development-only launcher visual review (`launcher_visual_review.py`, not packaged) |
| `packaging/` | Explicit package manifest and Inno Setup script |
| `assets/` | Logo and README screenshots |
| `docs/` | Public technical documentation (see list in `.gitignore`); private records and raw photos belong in the ignored top-level `internal/` directory |
| `README.md`, `README.zh-CN.md`, `README.zh-TW.md` | User-facing READMEs |
| `AGENTS.md`, `CONTRIBUTING.md`, `SECURITY.md`, `pytest.ini` | AI/contributor guidance, vulnerability reporting policy and test discovery config |
| `.github/` | Issue forms and CI workflow |

## Run tests

From the repository root:

```powershell
python -m pytest -q
python tools/control_behavior_test.py
```

- `tests/` covers unit/integration behavior, Control/Observing isolation, i18n tables, launcher backend/UI-state behavior (including the V2 launcher flow, pairing status and stale-result guards), package contract and build metadata.
- `tests/test_windows_launcher.py` is the fast launcher model/UI-state suite; `tests/test_headless_startup.py` covers the opt-in standalone startup settings, Startup-shortcut ownership (in-memory backend, temporary directories only), workflow engine/backoff/cancel and Launcher pages without touching any real Startup folder or process.
- Standalone startup is opt-in and off by default (`settings.json` → `standalone`). Manual testing from a source checkout may use `python scripts/windows_launcher.py --standalone-startup` after enabling options in Settings; source checkouts cannot create a sign-in entry. Do not enable real Startup entries, reboot Windows or run `--uninstall-cleanup` against a real installation unless the operator explicitly authorizes it.
- For a real Tk smoke on a spare port (use a synthetic `POCKETHC_TOKEN` on development hosts, never a production token):

  ```powershell
  python scripts/windows_launcher.py --self-test --port 18091
  python scripts/windows_launcher.py --ui-smoke --port 18092
  ```

- Launcher visual regression uses synthetic credentials, pairing URLs and fake backend state only, and writes ignored screenshots under `artifacts/launcher-v2-review/`:

  ```powershell
  python tools/launcher_visual_review.py --out artifacts/launcher-v2-review --languages zh-CN,zh-TW,en --scales 1.0,1.25,1.5
  ```

  These are Tk-rendered host screenshots, not Windows-native or physical-device acceptance.
- `tools/control_behavior_test.py` serves the real `bridge/control_panel.html` from a fake local server and drives headless Chrome. It blocks external network requests, covers login, QR pairing, night/touch modes, touch guards, the SharpCap crosshair toggle, jog/stop lease logic, catalogs, camera writes and preview lifecycle.
- `pytest.ini` sets `testpaths = tests`, so plain `python -m pytest -q` and explicit `python -m pytest -q tests` both collect only the test suite; ignored `artifacts/` deployment scripts are not collected.

### ESP32 Finder host simulation (experimental branch)

- `tests/test_finder_ui_phase15*.py` compile the real firmware C modules (and, for the STOP/Sync simulation, the offline LVGL bench in `tests/fixtures/esp32_finder/bench/`) on the host. They need a C compiler (`cc`, `clang` or `gcc`; on Windows the MSYS2 UCRT64 MinGW-w64 `gcc`, found on `PATH` or in the known `msys64` directories) and run on Linux, macOS and Windows. On Windows the bench library is a PE DLL shim over the harness executable, harness output is decoded as UTF-8, and the STOP/Sync timing uses the high-resolution Windows monotonic clock (`time.perf_counter_ns`; Windows `time.monotonic` ticks at 15.625 ms). The STOP UI-feedback probe (`test_finder_ui_phase15r4a3.py`) stamps the press and the C render probe with one shared fixture clock function (`tests/fixtures/esp32_finder/bench/p15_host_clock.h`), so `(probe - press)` is measured on a single clock on every host. The PE DLL export list (`.def`) keeps only symbols the bench objects define (`nm`), not header-only declarations that only the macOS shim forwards. Host harness children get the MinGW runtime directory first on `PATH` (the loader finds `libgcc_s`/`libwinpthread`), and `usb_r0` is run once (`STATUS`/`QUIT`) after it is built and again before a cached copy is reused (a failed probe forces a rebuild and reports the probe exit code), so a DLL-load failure is reported as a probe exit code instead of a later missing-file error. The launcher Settings page fits the 360×720 budget by measuring Tk's requested heights and reducing the seven rows to one common height when the host font lines are taller (for example Windows Microsoft YaHei UI). A host without any C compiler skips the host-C tests with an explicit reason. Nothing touches a serial port, board, SharpCap or Gateway.
- `python3 tools/phase15_acceptance.py --samples 5` runs the L1 simulation acceptance (host-compiled firmware STOP/Sync C logic, real `UsbLinkRelay` against in-process fakes, read-only main-axis resolver) with synthetic data only.
- On a busy CI host the formal STOP timing test re-runs a round once when its first pass failed only on a host-scheduling latency budget (`timing_retry_rounds` in the summary); STOP loss, duplicate stop, wrong confirmation or attribution failures are never retried.

### Clean-package tests

Copy the built package to a temporary directory before running its tests so `__pycache__` and artifacts never pollute `dist/`:

```powershell
python tools/build_package.py --out dist/TouchUI-for-SharpCap
Copy-Item -Recurse dist\TouchUI-for-SharpCap $env:TEMP\TouchUI-clean-test
Set-Location $env:TEMP\TouchUI-clean-test
python -m unittest discover -s tests -t tests -q
```

The clean package suite must not import internal source directories or connect to a real Gateway, SharpCap or device.

## Build the source package

```powershell
python tools/build_package.py --out dist/TouchUI-for-SharpCap
```

- The output directory must be fresh or empty; existing non-empty paths get a new staging sibling.
- The package manifest is the explicit file list in `packaging/package-files.txt` (`source => target`). Add every new runtime, doc, asset or shipped test file there; directories and wildcards are not accepted.
- `tools/build_package.py` validates sources, writes `release-manifest.json`, `release-scan.json` and a ZIP, and scans text files for local home paths, private environment addresses/hostnames and forbidden content. Allowed screenshot PNGs must live under `assets/readme/` and have a valid PNG signature.
- Current build markers are read from source automatically and recorded in the release manifest; update the expected values in `tests/test_package_build.py` whenever a marker changes.

## Windows installer staging/build

The installer is built on Windows with Inno Setup 7:

```powershell
python tools\build_windows_installer.py --version 0.1.0-preview-20261223 --out-dir <output-dir> [--runtime-dir <python-install-dir>]
```

- `packaging/windows/TouchUI-for-SharpCap.iss` defines a per-user install (`PrivilegesRequired=lowest`), default directory `%LOCALAPPDATA%\Programs\PocketHC`, Start-menu and optional desktop shortcuts, and bundled runtime paths.
- `tools/build_windows_installer.py` stages a clean product package (unless `--source-dir` is given), copies a trimmed CPython/Tcl-Tk runtime into `runtime/python`, and compiles with `ISCC.exe`.
- The installer is not built or validated on macOS; the current candidate binary still needs rebuilding on the Windows build host after manifest changes. Required package files are checked before compilation.

## UI and i18n conventions

- The Control page is a single self-contained `bridge/control_panel.html`; keep CSS/JS inline and avoid external requests or new runtime dependencies.
- Add new static Chinese markup keys to **both** `'en'` and `'zh-TW'` tables in `CONTROL_I18N` (Simplified Chinese is the key language). `tests/test_i18n.py` checks key parity, non-empty values, English values free of Chinese and static markup/attribute coverage.
- Launcher UI follows the V2 state model in `scripts/windows_launcher.py` (`classify_runtime_state`, `LauncherApp`) and page renderers in `scripts/launcher_ui.py`. Every background result is guarded by an operation generation or pairing flow ID; never let stale probes, LAN actions or pairing requests update newer UI. Pairing confirmation must remain evidence-based (`/api/pair/status` returning `redeemed`), never inferred from a displayed QR, elapsed time, browser visit or log line.
- Launcher translations live in `scripts/launcher_i18n.py`; Simplified Chinese source strings plus `EN` and `TW` tables must keep key and placeholder parity (`tests/test_i18n.py`). The shared `ui_language` preference in `bridge/config.py` defaults to English when missing or invalid; the launcher exposes a persistent globe language button in the header (three native-name choices, keyboard focus and Esc close), not inside Settings. Language changes must update visible text immediately while preserving the current page, busy state, countdown and QR without restarting the service or reissuing the code.
- Never store credentials or QR pairing codes in URLs after page load, logs, screenshots, command lines, `localStorage`, `sessionStorage` or persistent reports. `state.token` stays in page memory; the QR `#pair=` fragment is removed with `history.replaceState` before redemption. Display preferences may use `localStorage`, but lines touching `localStorage` must not contain credential data.
- Preserve the default loopback binding and explicit LAN opt-in; the launcher never changes firewall rules and never stops an externally started Gateway or SharpCap.
- Standalone startup (Phase 12) must stay opt-in with all options defaulting off; it may only manage its own marked Startup `.lnk`, must never inject scripts into a running SharpCap, never kill/auto-restart SharpCap, never auto-select/connect cameras or mounts, never auto-approve USB devices and never enable LAN. Level 1 (post-sign-in) only; do not present it as unattended cold-boot (Level 2).
- Keep mount safety invariants: no automatic Tracking/GoTo/Sync/Unpark/movement; explicit user actions only; stop only verified owned processes by PID/tree.

## Packaging and documentation checklist

When adding a feature:

1. Update relevant code, UI strings and tests.
2. Add new runtime files to `packaging/package-files.txt`; update `required` lists in `tools/build_windows_installer.py` / `tests/test_package_build.py` when public docs are added.
3. If changing build markers, update expected markers in `tests/test_package_build.py` and embedded subprocess assertions.
4. Update public docs under `docs/`, `CHANGELOG.md` and, when user-facing, the three READMEs. New launcher runtime modules must be listed in `packaging/package-files.txt` and the installer required-file check; keep development-only tools and prototypes out of the package.
5. Run internal tests, browser behavior tests, rebuild the clean package and run clean-package tests. Report verified items and unverified items plainly (physical phone Safari edge cases, other mount models/modes/firmware, long-run camera, explicit Solve + Sync and broader optics, installer code signing/upgrade, deployment host) instead of assuming success.
