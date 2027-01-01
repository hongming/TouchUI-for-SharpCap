# Finder Reliability / Soak Harness (V0.4 Phase 13; Phase 14 performance model)

Development-only, deterministic reliability and soak-testing toolkit for
**TouchUI for SharpCap / ESP32 Electronic Finder**. It is intentionally
**not** listed in `packaging/package-files.txt` and must never be shipped in
the public Windows installer.

Default mode is **Level 1 — SIMULATED**: all tests run in-process against
synthetic USB, Gateway, SharpCap, camera, solve, overlay and target-lock
fakes. Simulated runs never open a serial port, never bind a TCP port, never
start SharpCap/Gateway and never read a real token or credential file.

> Software simulation is not physical hardware validation. Real ESP32 touch,
> physical screen-off/wake, physical USB plug/unplug/revoke, real SharpCap
> camera/solve behavior and real sky/mount remain manual/bench acceptance.

## Quick commands

Run from the repository root:

```bash
# Fast fault + simulated stress suite (seconds; includes all fixed stress counts and 4 fault layers)
python tools/finder_reliability/run.py --profile fault_injection --seed 1337

# Phase 14 preview pacing/command-priority scheduler model (simulated, not device perf)
python tools/finder_reliability/run.py --profile performance --seed 1337

# SIMULATED SMOKE (default about 120 s; override for a quick check with --duration)
python tools/finder_reliability/run.py --profile smoke --seed 1337
python tools/finder_reliability/run.py --profile smoke --duration 30 --seed 1337

# SIMULATED STANDARD (~30 min; continuous preview/renewal/periodic solve/assist/low-frequency faults)
python tools/finder_reliability/run.py --profile standard --seed 1337

# 8-hour OVERNIGHT soak — NEVER started automatically; run manually and keep the report
python tools/finder_reliability/run.py --profile overnight --seed 1337
```

Exit codes: `0` no FAIL and complete (PASS/WARNING/SKIPPED/NOT_TESTED), `1`
at least one scenario FAIL, `2` CLI/mode/configuration error, `130`
interrupted (outputs are still written and marked `INCOMPLETE`).

Useful options:

```bash
python tools/finder_reliability/run.py --list-profiles
python tools/finder_reliability/run.py --list-scenarios
python tools/finder_reliability/run.py --profile smoke --scenario resilience_loop --duration 10 --seed 7 --output artifacts/finder-reliability/my-run
python tools/finder_reliability/run.py --profile smoke --scenario resilience_loop --duration 30 --scenario-timeout 10
```

There is intentionally **no** CLI option for a real long-term token or pairing
code. Credentials are never accepted on the command line, printed or written.
All outputs are sanitized to redact credentials/pairing URLs and user home
paths.

## Profiles and scenarios

| Profile | Default duration | Scenarios | Purpose |
|---|---|---|---|
| `smoke` | 120 s (wall clock) | `startup_auth_preview`, `resilience_loop` | Startup/auth/Camera get/preview/normal Solve/Overlay/Target Lock/safe exit; continuous preview with natural renewals |
| `standard` | 1800 s (wall clock) | `startup_auth_preview`, `resilience_loop` (Solve Assist, periodic target validity change, preview/USB/image/gateway faults) | Extended continuous soak and recovery |
| `overnight` | 28800 s (wall clock) | `startup_auth_preview`, `resilience_loop` (lower-frequency periodic tasks/faults) | 8-hour resource trend / continuous preview / periodic tasks / low-frequency faults; **manual start only** |
| `fault_injection` | fast, simulated clock | `usb_reconnect_100`, `solve_operations`, `overlay_target_switching`, `preview_geometry_themes_screen`, `fault_usb_layer`, `fault_gateway_layer`, `fault_sharpcap_layer`, `fault_image_layer` | Deterministic fault paths and fixed simulated stress counts |
| `performance` | fast, simulated clock | `preview_pacing_performance` | Phase 14 deterministic scheduler model comparing completion+200 ms vs start-to-start pacing, command wait bound, latest/late-response and duplicate-source classification; **model only, not device/USB measurements** |

Fixed simulated stress counts (in `fault_injection`, simulated clock):

- USB disconnect/recover 100 cycles (reopen failure, COM port change, device
  restart, stale old-session response rejection, late response rejection;
  revoked/unpaired connect rejected with zero auto-approval)
- ordinary Solve 100 (80 success, 10 failed, 10 timeout; failures/timeouts
  never report success and never keep a valid target position)
- Solve Assist 50 transactions (35 completed, 5 failed, 5 cancelled, 3
  restore-unconfirmed, 2 external exposure change; only Exposure is written)
- Overlay toggles 200, target switches 100, stale WCS hidden
- Preview start/recover 200, image geometry transforms 500, theme state
  switches 100, screen-off state machine switches 100 (theme/screen-off are
  **logic-only simulation**; physical display/touch/screen-off are manual)
- Fault profiles: USB layer, Gateway layer, SharpCap business layer, image
  layer. Faults are injected only into controlled simulated objects, never
  against a real running service.

`--duration` overrides wall-clock soak duration for `smoke`, `standard` and
`overnight`; `--scenario` restricts the run (repeatable). Simulation time
and wall-clock time are recorded separately in every report; simulated time
is never substituted for real elapsed time.


## Phase 14 performance model (`--profile performance`)

`preview_pacing_performance` is a deterministic in-process scheduler model, not
a measurement of the ESP32, USB CDC link, SharpCap or the LCD. It models the
firmware's single in-flight preview request loop with the RTT pattern
`[80, 120, 420, 90, 450, 200, 150, 400]` ms over a 20 s horizon and a 200 ms
minimum interval, comparing the old "completion + 200 ms" behavior with the
Phase 14 start-to-start interval. It also models the user-command click wait
(one in-flight remainder + command execution; the single USB request lock is
not preemptible), checks that the next preview waits for the command to finish,
and reuses the real frame-identity/out-of-order rejection and duplicate-source
classification.

All emitted metrics carry `performance_scope:
simulated_scheduler_model_not_device` and remain model numbers: e.g. 46 vs 71
request opportunities per 20 s (+54.35% modeled gain), slow 420 ms RTT 1.80 vs
2.40 req/s, fast RTT capped at 25 requests/5 s, click wait 320 ms + 80 ms
execution = 400 ms total, modeled duplicate ratio 0.556 and 46.88 KB/s
effective payload. Do not present these as real FPS, USB throughput, decode
time, memory or hardware acceptance. Real hardware benchmark values are
`HARDWARE_BENCHMARK_PENDING` until measured on Windows + SharpCap Test Camera
+ a real ESP32-P4 under explicit authorization.

## Output files

Default output directory: `artifacts/finder-reliability/<run-id>/` (ignored by
Git). `--output` overrides it.

- `summary.json` — status, profile/mode/seed/parameters, versions, environment,
  per-scenario results/checks/expected faults/recovery events, latency
  summaries, counters, memory trends, ESP32 unavailable metrics and
  recommendations.
- `metrics.csv` — long-format `time_s,category,metric,value,unit,source` rows
  for resource samples and latency summaries.
- `events.jsonl` — append-only sanitized event stream (run/scenario events,
  failures/warnings, interruption); preserved on interruption.
- `failures.json` — failed/unexpected scenarios with reproduction command,
  seed/config and critical failure list.
- `report.md` — deterministic Chinese Markdown report generated by local code
  only (no external AI/network), with 12 required sections: 概览、软件与固件
  版本、环境与测试等级、实际运行时长、已执行场景、状态统计、关键性能统计、
  内存与资源趋势、异常与恢复、失败复现、未覆盖项目与人工验收、后续建议.

### Metrics and statistical rules

- Percentiles are nearest-rank; **P99 is reported only when sample count ≥
  100**, otherwise it is `null`/不可用. Sample counts are always reported.
- Latencies use a monotonic clock (`time.perf_counter`/monotonic); PC-side,
  ESP32-side, RTT and non-measurable end-to-end values are distinguished. No
  unsynchronized clocks are subtracted. In Level 1, real JPEG decode, real
  serial RTT and ESP32-side latencies are explicitly unavailable and never
  synthesized.
- Memory trend skips a warmup prefix, splits samples into contiguous windows
  and compares medians; it flags `POSSIBLE_LEAK` only for sustained decline,
  keeps `confirmed_leak: false`, and never confirms a leak from start/end
  values alone.
- ESP32 metrics (heap/PSRAM/task stack high-water/JPEG decode errors/USB
  timeout/preview session restarts/reset reason/watchdog/uptime) are only
  read from a real device status interface when available; in Level 1 every
  key is `unavailable` with value `null`.
- Critical failures (crash, unexpected firmware reset, deadlock, credential
  leak, stale solution position valid, camera identity mismatch, unauthorized
  camera write, automatic mount motion, failure shown as success, USB
  auto-approval, safety constraint violation) are never downgraded to warnings.
- Expected injected faults are counted separately from unexpected errors.

## Levels, mode isolation and controlled BENCH

- **Level 1 — SIMULATED** (default): macOS/Windows; in-process fakes; output
  records actual level. No device access.
- **Level 2 — BENCH**: Windows + SharpCap Test Camera + real ESP32. Requires
  **explicit** `--mode bench --device-id <paired-device-id>` and environment
  gate `FINDER_RELIABILITY_ALLOW_BENCH=1`; the runner checks Windows and that
  the device ID is present in the paired device store (reading only device
  IDs/labels, never printing secrets). It **never** auto-switches to real
  devices/Gateway/SharpCap just because they exist. In this preview, bench
  mode runs a gated preflight and records `NOT_TESTED` for automated hardware
  steps; no simulated result is ever labeled as BENCH.

Controlled BENCH procedure (manual, on Windows with the installed app):

1. Start the launcher and SharpCap Test Camera; run `scripts/sharpcap_start.py`
   inside SharpCap.
2. Pair the physical ESP32 through the launcher USB display settings and note
   its device ID (do not copy secrets or tokens anywhere).
3. In a PowerShell window at the repository root:
   ```powershell
   $env:FINDER_RELIABILITY_ALLOW_BENCH = "1"
   python tools\finder_reliability\run.py --profile smoke --mode bench --device-id <device-id> --seed 1337
   ```
4. Perform the manual bench checklist while observing the device: live
   preview, touch controls, physical screen-off/wake, physical USB unplug/
   replug and revoke/re-pair refusal, camera identity, no automatic mount
   motion, and safe exit. Record real results manually; later automated
   hardware scenarios can be added without changing the Level 1 guarantees.

- **Level 3 — REAL HARDWARE**: forbidden by default; this harness rejects
  `--mode real` (real-sky/mount motion tests are never run automatically and
  require separate explicit authorization).

## Manual acceptance items not replaced by simulation

- Real ESP32 touch/buttons and display rendering.
- Real auto screen-off/wake/backlight behavior.
- Physical USB plug/unplug, serial reopen, COM change, device revoke/re-pair.
- Real ESP32 runtime metrics and Phase 11 device status page (requires flashed
  supporting firmware).
- Real Windows + SharpCap Test Camera bench behavior and real camera/sky/mount
  (Level 3, separately authorized).

## Self-verification tests

```bash
python -m pytest -q tests/test_finder_reliability.py
```

Covers CLI arguments/profile/scenario/seed, simulated-mode isolation (no real
sockets/token files), statistics/P99 threshold, time windows/memory trend,
all four fault layers, timeout handling, interrupt/`INCOMPLETE` report
integrity, exit codes, cleanup with no leftover threads/ports, JSON/CSV/
Markdown/events/failures outputs, deterministic report generation and secret
redaction.

## Scope note

Firmware was not modified for Phase 13 itself (no firmware build was required
for that phase). Phase 14 later added default-off, lightweight aggregate
performance diagnostics in the firmware (`CONFIG_TOUCHUI_FINDER_PERF_DIAG`,
default `n`) and the dev-only offline preview benchmark tool; neither is
shipped in the public package. This harness reads firmware version macros from
`firmware/main/finder_config.h` only for report metadata. Any future firmware
diagnostic must remain lightweight, toggleable, read-only and must not emit
high-rate UART logs.
