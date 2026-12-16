# Security Policy

TouchUI for SharpCap is a local-first companion for SharpCap. This repository's full technical security model, credential handling and LAN pairing details are documented in [docs/SECURITY.md](docs/SECURITY.md).

## Supported versions

The project is currently an early **preview / candidate** build. Security fixes are applied to the main development branch; older preview builds are not separately maintained.

## Reporting a vulnerability

Please report security issues **privately** rather than opening a public issue. On GitHub, use the repository's **Security** tab and choose **Report a vulnerability** (private vulnerability reporting / security advisory). Include:

- A short description of the issue and its impact
- Steps to reproduce or a proof of concept (do not include real credentials or private network details)
- Affected component (Control console, Gateway, launcher, QR pairing, packaging, SharpCap adapter, etc.)
- Whether you tested it locally, on a trusted LAN or with real hardware

Please **do not** include long-term credentials, 6-digit connection codes, pairing QR codes, session URLs, token files, unredacted logs or personal paths in reports, screenshots or public issues.

## Scope and known boundaries

- Default operation binds only to `127.0.0.1`. LAN access is an explicit opt-in in the launcher (`--allow-lan` + non-loopback bind) and Windows Firewall must be configured by the operator; the launcher never does that automatically.
- The service uses plain HTTP and has no account system beyond the credential and one-time QR pairing model. It is not intended to be exposed to the public internet or untrusted networks.
- SharpCap, the camera and the mount are never stopped or moved automatically by TouchUI. Only explicitly initiated mount actions are sent; Tracking is never changed automatically.
- The experimental Observing workspace is unsupported, disabled by default and outside the default Control security boundary.

See [docs/SECURITY.md](docs/SECURITY.md) for the full model and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for safe recovery guidance.

Thank you for helping keep TouchUI for SharpCap and its users safe.
