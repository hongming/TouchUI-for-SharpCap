# Development

This guide covers local setup, tests, packaging and the conventions used in this repository. For runtime internals see [ARCHITECTURE.md](ARCHITECTURE.md); for the security model see [SECURITY.md](SECURITY.md).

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
| `docs/` | Public technical documentation (see list in `.gitignore`); other local engineering records stay ignored |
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
- `tests/test_windows_launcher.py` is the fast launcher model/UI-state suite. For a real Tk smoke on a spare port (use a synthetic `POCKETHC_TOKEN` on development hosts, never a production token):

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
python tools\build_windows_installer.py --version 0.1.0-preview-20261217 --out-dir <output-dir> [--runtime-dir <python-install-dir>]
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
- Keep mount safety invariants: no automatic Tracking/GoTo/Sync/Unpark/movement; explicit user actions only; stop only verified owned processes by PID/tree.

## Packaging and documentation checklist

When adding a feature:

1. Update relevant code, UI strings and tests.
2. Add new runtime files to `packaging/package-files.txt`; update `required` lists in `tools/build_windows_installer.py` / `tests/test_package_build.py` when public docs are added.
3. If changing build markers, update expected markers in `tests/test_package_build.py` and embedded subprocess assertions.
4. Update public docs under `docs/`, `CHANGELOG.md` and, when user-facing, the three READMEs. New launcher runtime modules must be listed in `packaging/package-files.txt` and the installer required-file check; keep development-only tools and prototypes out of the package.
5. Run internal tests, browser behavior tests, rebuild the clean package and run clean-package tests. Report verified items and unverified items plainly (physical phone Safari edge cases, other mount models/modes/firmware, long-run camera, explicit Solve + Sync and broader optics, installer code signing/upgrade, deployment host) instead of assuming success.

## Public documentation set

- [QUICK_START.md](QUICK_START.md)
- [MOBILE_CONNECTION.md](MOBILE_CONNECTION.md)
- [COMPATIBILITY.md](COMPATIBILITY.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [SECURITY.md](SECURITY.md)
- [ARCHITECTURE.md](ARCHITECTURE.md)
- [DEVELOPMENT.md](DEVELOPMENT.md)
- [OBSERVING_EXPERIMENTAL.md](OBSERVING_EXPERIMENTAL.md)
- [RELEASE_REVIEW.md](RELEASE_REVIEW.md)
- [LIVE_PREVIEW_EVALUATION.md](LIVE_PREVIEW_EVALUATION.md) (supporting Phase 1 evaluation)
