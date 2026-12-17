# Your first change without hardware

Use a repository checkout for these steps. The Windows installation and release ZIP omit development tools. The tests below use simulated devices on Windows, macOS or Linux.

## Get a passing baseline

Use Python 3.11–3.13 with Tkinter and install Chrome or Chromium for the browser checks. Run from a terminal where `python` selects that interpreter.

```sh
git clone https://github.com/hongming/TouchUI-for-SharpCap.git
cd TouchUI-for-SharpCap
python -m venv .venv
```

Activate with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS/Linux.

```sh
python -m pip install pytest
python -m pytest -q tests/test_i18n.py tests/test_control_page.py
python tools/control_behavior_test.py 1H
```

The first command after installation checks translations and page structure. The browser test serves the actual console from a fake local server and drives headless Chrome. Look for a passing scenario in the terminal. No interactive window, SharpCap instance or personal connection code is needed.

## Try a small edit

Create a branch. In `bridge/control_panel.html`, find the Night button and follow its Chinese label into `CONTROL_I18N`. Try a wording change in both translations, preserving placeholders. Run the two checks above again. If changing the source label, update the matching keys and any affected assertions too.

## Where to start

| Change | Files in the checkout | Check |
|---|---|---|
| Console layout or language | `bridge/control_panel.html` | `tests/test_control_page.py`, `tests/test_i18n.py` |
| Launcher pages and strings | `scripts/launcher_ui.py`, `scripts/launcher_i18n.py` | `tests/test_windows_launcher.py`, `tests/test_i18n.py` |
| Startup and service ownership | `scripts/windows_launcher.py` | `tests/test_windows_launcher.py` |
| HTTP routing and pairing | `bridge/gateway_control.py`, `bridge/gateway_core.py`, `bridge/pairing.py` | `tests/test_control_package.py` |
| Preview or catalog | `bridge/control_preview.py`, `bridge/catalog.py` | `tools/control_behavior_test.py` |
| Device commands and motion guards | `bridge/control_api.py`, `bridge/sharpcap_control.py`, `bridge/mount.py` | Simulator tests in `tests/` |
| Distribution | `packaging/package-files.txt`, `tools/build_package.py` | `tests/test_package_build.py` |

The browser sends JSON to the CPython Gateway. It forwards allowed commands over loopback TCP to the IronPython adapter loaded by `scripts/sharpcap_start.py` inside SharpCap. System Python packages are unavailable there. Keep the experimental `bridge/gateway.py` and `scripts/sharpcap_observing_start.py` out of default startup. See [architecture](../ARCHITECTURE.md) and [device safety](../SECURITY.md).

## Before a pull request

Run `python -m pytest -q` and `python tools/control_behavior_test.py` without a selector. Follow the [packaging checks](../DEVELOPMENT.md) for shipped files. Include commands, results and any unverified hardware behavior in the [pull request](../../CONTRIBUTING.md).
