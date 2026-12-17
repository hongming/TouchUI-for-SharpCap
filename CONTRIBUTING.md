# Contributing to TouchUI for SharpCap

Thanks for your interest in TouchUI for SharpCap! This project is maintained as a local-first, open-source companion for SharpCap, and contributions from observers, testers and developers are welcome.

If you are using an AI coding assistant, point it at [AGENTS.md](AGENTS.md) as well; it contains the detailed engineering rules that apply to automated contributors too.

## Ways to contribute

- **Bug reports:** use the bug report form (`.github/ISSUE_TEMPLATE/bug_report.yml`).
- **Hardware compatibility reports:** tell us what worked or failed with your camera, mount, Windows touch device or phone browser using the hardware compatibility form (`.github/ISSUE_TEMPLATE/hardware_compatibility.yml`).
- **Feature requests:** open a feature request (`.github/ISSUE_TEMPLATE/feature_request.yml`) with the problem you want to solve.
- **Code and documentation:** open a focused pull request with tests and documentation updates.
- **Security issues:** do **not** open a public issue. Follow [SECURITY.md](SECURITY.md).

## Before you start

Please read:

- [README.md](README.md) — what the product is and who it is for
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — components and runtime boundaries
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — test/packaging workflow and conventions
- [docs/SECURITY.md](docs/SECURITY.md) and [SECURITY.md](SECURITY.md) — credential and network rules
- [AGENTS.md](AGENTS.md) — detailed safety/security invariants, especially for AI-assisted work

## Development setup

[Try a first change without hardware](docs/developer/first-change.md) or [share a field report](docs/project/field-tests.md).

- Python 3.11 or newer with Tkinter for the launcher/tests (Windows is the target platform for real-device validation; macOS/Linux can run the automated suite).
- Optional `psutil` improves read-only launcher process details.
- Headless Chrome/Chromium is needed for `tools/control_behavior_test.py`.
- No new runtime dependencies should be added casually: the Control page, Gateway, pairing/QR and launcher are standard-library-first, and SharpCap's IronPython host cannot use pip packages.

## Testing

Default pytest discovery is scoped to `tests/` by `pytest.ini`.

```powershell
# Internal test suite
python -m pytest -q

# Targeted tests
python -m pytest -q tests/test_control_package.py
python -m pytest -q tests/test_i18n.py tests/test_control_page.py
python -m pytest -q tests/test_windows_launcher.py

# Headless-Chrome UI behavior scenarios
python tools/control_behavior_test.py
```

For packaging changes, build the source package and run the shipped clean-package tests from a temporary copy:

```powershell
python tools/build_package.py --out dist/TouchUI-for-SharpCap
# copy dist\TouchUI-for-SharpCap to a temp folder, cd into it, then:
python -m unittest discover -s tests -t tests -q
```

Please report what you ran, the pass/fail/skip counts, and whether anything was tested on real hardware or only with simulators/headless browsers.

## Pull request expectations

- Keep changes focused on one problem; do not reformat unrelated code.
- Add or update automated tests for behavior changes. Device/protocol changes need simulator tests; UI changes need contract or behavior tests.
- Update all three interface languages when changing UI text: the Control page `CONTROL_I18N` `'en'` / `'zh-TW'` tables plus Simplified Chinese source keys, and `scripts/launcher_i18n.py` EN/TW.
- Update public docs under `docs/` and the three READMEs when user-facing behavior changes. Keep the README lean; put technical detail in `docs/`.
- Add any new shipped file to `packaging/package-files.txt`; update `required` lists and build-marker expectations when relevant.
- Never commit credentials, pairing QR codes, session links, local machine paths or private network details; redact logs and screenshots.
- Keep connected ASCOM/ASCOM Alpaca mounts supported by default without vendor allowlists (see AGENTS.md), never change Tracking automatically, do not enable LAN by default, never expose long-term credentials, and do not bring experimental Observing into the default startup flow.
- Explain what you verified (simulator/automated vs Windows real hardware) and what remains unverified. Do not present field acceptance as complete without fresh evidence.

## Hardware and field testing

If you report hardware results, please include:

- Camera/mount/model and connection driver or simulator
- SharpCap version, Windows version, browser/phone model
- Exact steps, observed result, and whether the test used manual direction-pad movement or GoTo/Sync
- Redacted logs or screenshots (never include credentials, 6-digit codes, pairing QR codes or local network addresses)

Real-device tests are valuable but never touch production mounts remotely or leave motion running. Use safe, supervised setups.

## Code style and licensing

- Standard-library-first Python and vanilla HTML/CSS/JS are preferred.
- Keep modules and pages readable and avoid adding build tooling.
- By contributing, you agree that your contributions are licensed under the project's **MIT License** (see [LICENSE](LICENSE)); third-party data follows the notices in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Be respectful and constructive in issues and reviews.
