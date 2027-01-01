# TouchUI Finder firmware (ESP32-P4)

Product: **TouchUI Finder** (Electronic Finder & Visual Observing Assistant),
firmware version `0.2.0-finder.alpha.1`, link firmware ID `touchui-p4-0.2`
(`main/finder_config.h`).

Firmware for the **Waveshare ESP32-P4-WIFI6-Touch-LCD-4B** (ESP32-P4 rev1.x,
32 MB flash, 32 MB PSRAM, 4" 720x720 ST7703 MIPI-DSI panel, GT911 touch).
USB only — the ESP32-C6 WiFi coprocessor is not used.

The device is a viewer/assistant: status bar, camera exposure/gain presets,
live preview with touch zoom/pan, one-tap plate solve and a sky annotation
overlay drawn on the preview. Phase 14 adds low-latency preview work: preview
requests use a start-to-start minimum interval (removing the old extra
post-response wait), and an expanded default-off performance-diagnostics
build reports FPS/duplicate ratio/throughput/stage P50-P95/command wait/stack/
heap aggregates; no default preview parameter or USB protocol changed and the
hardware benchmark was measured on 2026-12-26 (90/105 matrix cells on real
ESP32-P4 + Surface Go 3 + SharpCap Test Camera 1; config F 800/65 blocked by
the Gateway max_edge contract) and four real-board fixes landed. See the
Phase 14 section below. Phase 12B adds explicit camera selection and
SharpCap hardware-startup linkage: after the user is paired/authenticated and
Gateway + SharpCap adapter are ready with no usable camera, the preview area
shows `SELECT CAMERA` (SharpCap's own `camera.list` entries with original
index, exact `device_name` and opaque `device_id`), a confirmation dialog warns
that opening a camera may let SharpCap connect preconfigured hardware, and one
user-confirmed `camera.select` opens it in the background. It never
auto-selects a camera on boot/reconnect/new-camera/disconnect, never resends a
timed-out select, and never sends mount/focuser connection or movement
commands. See the Phase 12B section below. Phase 09 adds Solve Assist: an 800 ms
long-press on the existing SOLVE button opens a temporary longer-exposure
panel (0.5/1/2/3/5 s, range-filtered, default 2 s) whose whole transaction
and original-exposure restore are owned by the PC adapter; a short press
keeps the ordinary Solve unchanged and no permanent Dock button is added.
Phase 08 adds session-only target lock: tap a
visible target label/marker to open a compact Lock/Cancel popup (ambiguous
nearby markers open a short candidate list), then lock one target for a hollow
bracket + circle highlight, compact chip offset/ring summary and Change/Clear
detail popup. The PC computes the true-sky great-circle offset from the
calibrated optical axis with a trusted FRESH WCS; the device never moves the
mount or writes camera/TargetName state and displays no Push-To arrows. Phase 02 adds four display themes (Day, Dusk,
Night, Deep Night), local red-monochrome night preview conversion (integer
RGB565 in-place on the newly decoded buffer), brightness quick +/- and a Menu
panel with theme/brightness slider/auto screen-off (OFF/15/30/60 s), long-press
status bar 1 s screen off with release-guarded touch wake, and a dark startup
guard (backlight stays 0% until the first frame or 1.5 s timeout). Mount, capture, focuser and the rest stay on
the hand controller, phone or browser `/control`. The PC bridge owns SharpCap
calls, astronomy calculations, catalogs and solve validity; the firmware owns
display, local interaction and display preferences only. See
`internal/specifications/ESP32-P4-USB-Touch-Display.md` and the Phase-managed
engineering records under `internal/esp32-finder/` (internal working
documents, ignored by Git and not shipped).

## Build

Requires ESP-IDF v5.5.6 (`export.sh`) and the board-manager helper:

```sh
python -m pip install esp-bmgr-assist
idf.py bmgr -b esp32_p4_wifi6_touch_lcd_4b   # once per checkout; generates components/gen_bmgr_codes
idf.py set-target esp32p4
idf.py build
```

After editing `main/Kconfig.projbuild`, run `idf.py reconfigure` (or clean
the build dir) so `sdkconfig` picks up the new options. Managed components
(`waveshare/waveshare_boards`, `espressif/esp_lvgl_adapter`, `lvgl/lvgl`) are
downloaded on first configure. Generated files (`components/gen_bmgr_codes`,
`managed_components`, `dependencies.lock`, `sdkconfig*`, `build/`) are not
committed.

## Configuration and logs

- Runtime/UI constants, timeouts, presets, geometry and versions live in
  `main/finder_config.h`; application code should not add new magic numbers.
- Display preferences (theme, brightness, screen timeout, reticle, overlay
  density, display rotation/flip) persist in NVS namespace `finder_prefs`
  (schema v9, 20-byte versioned magic + CRC32 blob, 800 ms debounced writes);
  USB pairing lives separately in namespace `touchui`. Password/key material
  is never stored there.
- Phase 12B last-used camera preference is stored separately under key
  `camera` in the same `finder_prefs` namespace (168-byte blob, magic `FCAM`,
  version 1, CRC32: `has_id`, opaque `device_id`, original `device_name`; never
  an array index and never in `touchui`). It is loaded at boot, saved only
  after `camera.get` confirms a user-selected camera actually opened, and is
  only a display preference: it never authorizes or triggers auto-open/switch.
- User-selectable build options live in `main/Kconfig.projbuild` (menu
  "TouchUI Finder"):
  - `CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS` (default off): high-rate UART
    diagnostics such as touch points, taps, pinch/zoom, preview cadence and
    overlay success. Never logs secrets, pairing codes, HMAC/tokens or
    credentials.
  - `CONFIG_TOUCHUI_FINDER_PREVIEW_MAX_EDGE` (640/720/960, default **720**):
    maximum preview edge requested from the Host Gateway.  Phase 05 measurements
    selected 720 px at quality 72 as the default (1:1 with the 720x540 preview
    area, ~31 KB/frame, lower USB time); 960 px (for example quality 72 or 60)
    remains available as the high-detail option for deeper zoom.
  - `CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY` (50–85, default 72): JPEG
    quality requested from the Host Gateway for live preview frames.
  - `CONFIG_TOUCHUI_FINDER_PERF_DIAG` (default off): opt-in 5 s aggregate
    `finder.perf` UART lines (Phase 14 expanded: `pv`/`pv_stage` request/new/
    jpeg-rx FPS, duplicate ratio, JPEG/BIN bytes and effective rate, P50/P95
    for RTT, USB lock wait/send/first byte/complete rx/COBS/CRC/HMAC, decode,
    red conversion, orientation, LVGL lock wait and image swap, slowest stage,
    retries/session restarts; `cmd`/`cmd_stage` queue wait/exec and USB link
    lock wait; stack high-water marks and heap).  Off by default; no high-rate
    logs unless explicitly enabled for measurement builds.  Never logs secrets,
    pairing codes, HMAC tags, tokens or JPEG data.
- Log tags (`main/app_log.h`): `finder` (app/state), `finder.link` (USB link),
  `finder.ui` (touch/UI), `finder.pv` (preview). High-rate diagnostics go
  through `FINDER_LOGD()`, which compiles to a no-op unless verbose logs are
  enabled. Warnings/errors stay visible at default level.
- UART monitor is for development diagnostics only; the product link uses the
  separate USB OTG CDC-ACM port.

## Phase 05 preview performance and reliability

- **Opt-in diagnostics** (`CONFIG_TOUCHUI_FINDER_PERF_DIAG`, default off):
  aggregate `finder.perf pv` / `finder.perf cmd` every 5 s using the monotonic
  `esp_timer_get_time()` clock.  Host and device clocks are never subtracted to
  produce an end-to-end latency claim; host `live_preview.frame` timings
  (`acquire_ms`, `ui_acquire_ms`, `encode_ms`, `total_ms`) are measured on the
  PC only.
- **Duplicate frame avoidance**: the USB relay detects consecutive identical
  JPEG bytes and sends a metadata-only BIN frame with `X-Frame-Repeat: 1`
  (same HMAC signing, sequence and buffer ownership).  The firmware refreshes
  preview freshness metadata from that frame but skips JPEG decode and LVGL
  image swap because the exact image is already displayed.  Reconnect clears
  the relay's last-frame digest so the first frame after reset is always sent
  in full.  Local render invalidation (theme switch, wake, new/renewed session)
  sends internal `X-Preview-Force-Full: 1` on the next request; the relay strips
  it before forwarding and sends one full JPEG so Night red conversion or a
  cleared/woken display never stays stale on a static image.
- **Bounded retries**: preview session start/frame failures back off
  exponentially (frame 300→2400 ms, session 1500→5000 ms) and reset on
  success; 404/410 still renews the finite session normally.
- **Overlay polling**: `sky.annotation.targets` is skipped while the screen is
  off or an opaque modal pauses the preview, and already skipped for stale/
  non-FRESH solutions.
- **Session configuration**: if `live_preview.start` joins an existing session
  whose `max_edge`/`jpeg_quality` differs from this firmware's configuration,
  the firmware stops that session and starts a fresh one with its parameters.
- **Continuous auto stretch for the field screen (2026-12-25)**: every
  finder `live_preview.start` includes `"auto_stretch":true`. Adapter
  `touchui-adapter-20261225d` treats this as an explicit opt-in during preview
  admission: it enables SharpCap `DisplayStretch.ContinuousAutoStretch = True`
  (verified by readback) and calls `CalcAutoStretch()` once, so SharpCap keeps
  re-stretching the displayed preview every frame/histogram update while the
  board is previewing. `GetFrameBitmap()` reflects SharpCap's display stretch,
  so the finder shows more faint stars without changing RAW capture, camera
  geometry, calibration or reticle coordinates. Browser preview calls that do
  not send the flag keep their previous behavior. Session renewal/reboot
  re-requests it (or `display.stretch {mode:"continuous"}` enables it
  explicitly; `continuous_off` disables it). If `ContinuousAutoStretch` is
  unavailable or SharpCap refuses the write, preview still starts (best effort)
  and the adapter logs the failure rather than claiming stretch is active.
- **Config comparison (host probe + device aggregate logs, SharpCap Test
  Camera Deep Sky, Exposure 50 ms, Gain 400, Day theme)**:

  | Config | Edge/Q | JPEG avg | Host req avg | Device req RTT | Decode avg | New FPS |
  |---|---|---|---|---|---|---|
  | A | 960/72 | 56,983 B | 79.2 ms | ~630 ms | 152 ms | ~1.2 |
  | B (default) | 720/72 | 30,745 B | 77.2 ms | ~410 ms | 84–109 ms | ~1.6 |
  | C | 720/65 | 25,532 B | 77.3 ms | ~375 ms | 104–106 ms | ~1.7 |
  | D | 720/55 | 20,564 B | 77.8 ms | ~346 ms | 104 ms | ~1.8 |
  | E | 960/60 | 41,222 B | 80.0 ms | ~555 ms | 188 ms | ~1.3 |

  B was chosen as the default (no JPEG quality reduction vs baseline, 1:1
  display pixels, ~46% fewer JPEG bytes and lower USB time); D was rejected
  for visible blocking/detail loss; 960 px remains selectable for high-detail
  zoom.  See `internal/esp32-finder/08_PHASE05_PERF_AND_V02_ACCEPTANCE.md` for
  full measurements, stability run results and limitations.

## Flash and monitor (CH343 "USB TO UART" Type-C port)

```sh
idf.py -p /dev/cu.usbmodemXXXX flash monitor    # macOS
idf.py -p COMx flash monitor                    # Windows
```

The product link uses the separate **USB OTG** Type-C port (native USB 2.0 HS
CDC-ACM); both ports may be connected at once.

## Layout

- `main/` — application (`main.c` LVGL UI/state/themes/modal/sleep-wake,
  `usb_link.c` COBS/HMAC USB protocol, `finder_config.h`, `app_log.h`,
  `Kconfig.projbuild`, `finder_prefs_core.{h,c}` schema/codec,
  `finder_prefs.{h,c}` NVS wrapper, `finder_red_preview.{h,c}` red monochrome
  RGB565 conversion, `finder_tap.{h,c}` pure-C single/double tap recognizer,
  `finder_coords.{h,c}` unified camera-raw/ROI/JPEG/view/screen transform,
  `finder_overlay.{h,c}` smart overlay priority/density/collision layout,
  `finder_freshness.{h,c}` preview freshness state model,
  `finder_calibration.{h,c}` camera-frame optical-axis calibration math;
  Phase 08 `finder_lock.{h,c}` target-lock ring/status/format/hit helpers;
  Phase 09 Solve Assist lives in `main.c` + schema v9 prefs (no new task,
  LVGL timer or PSRAM buffer);
  Phase 12B `finder_camera.{h,c}` (pure-C camera list/selection/last-used/
  mount-classification model, host-tested) and `finder_camera_store.{h,c}`
  (NVS key `camera` load/save);
  Phase 14 `finder_perf.{h,c}` (bounded 64-sample monotonic timing ring and
  nearest-rank percentile helpers for the default-off perf diagnostics);
  Phase 05 opt-in `finder.perf` instrumentation lives in `main.c` and compiles
  out by default).
- `host_tests/` — host unit tests for the pure-C preferences, red preview,
  tap, coordinates, overlay and freshness modules (run by
  `tests/test_finder_prefs.py`, `tests/test_finder_night_mode.py`,
  `tests/test_finder_ui_phase03.py`, `tests/test_finder_ui_phase04.py`,
  `tests/test_finder_ui_phase05.py`, `tests/test_finder_ui_phase06.py`,
  `tests/test_finder_ui_phase08.py` (`test_finder_lock.c`),
  `tests/test_finder_ui_phase09.py` (prefs v9/C + static assist checks) and
  Phase 12B `test_finder_camera.c` (run by
  `tests/test_finder_ui_phase12b.py`) and Phase 14 `test_finder_perf.c` (run by
  `tests/test_finder_ui_phase14.py`); not part of the firmware image).

## Finder UI layout (Phase 03)

- Top status bar (52 px): USB/Camera state on the left, live tappable `EXP`
  and `GAIN` readout buttons in the middle, solve result/age (or `Solving...`,
  `No solve`, `Solve failed`) right-aligned on the right. In the SIM-only
  (`CONFIG_TOUCHUI_FINDER_SIM_STOP=y`) build the compact `SIM ONLY` / `STOP`
  control sits in the top-right corner (x 510..690, y 2..50) on the top LVGL
  layer; it is not built in the default production firmware and never covers
  Settings content. Tapping EXP/GAIN opens
  a modal preset panel (current readback, range-filtered presets, active
  highlight, explicit Close that writes nothing). Presets come from the camera
  snapshot `min`/`max`; exposure presets are 1 ms, 10 ms, 50 ms, 100 ms,
  200 ms, 500 ms, 1 s, 2 s, 3 s, 5 s. Gain presets are built per live camera
  range by `finder_gain_build_presets()`: curated anchors 0/100/200/300/400/
  500/600/700/800/900/1000/1500/2000/3000/5000 are filtered to `[min,max]`,
  the exact camera minimum and maximum are always added, near-duplicates are
  merged and up to 15 buttons are laid out in a 5-column grid. For example the
  ZWO ASI585MC readback 50..1000 yields `50, 100, 200, ..., 1000`; the panel
  title shows `Gain (50-1000)` and the current maximum is directly selectable.
  Writes use `camera.set` and wait for real readback; a newer tap invalidates
  stale responses via a generation counter and non-preset values are never
  highlighted. Gain is formatted as a unitless numeric value (never ms/s).
  Preview polling pauses while the opaque EXP/GAIN or Settings modal is open so
  parameter writes do not wait behind an in-flight preview frame.
- **Phase 15R repair status (2026-12-30, offline only):** host-side and SIM-only
  firmware changes from Phase 15R were validated offline only (no board, no
  serial port, no flash): the STOP control is now a visible 180x80 block at
  x 510..690, y 2..82 (SIM builds shift page content below it by 84 px;
  the default build keeps its original geometry and has no STOP control)
  judged by one shared function
  (`finder_stop_view_eval`/`finder_stop_hit_test`/`finder_stop_press_judge`);
  STOP/Sync availability requires an authenticated simulation capability bound
  to the current USB connection (signed `host.diagnostics` challenge/response,
  never a HELLO session); the STOP deadline verdict is taken under the state
  lock at commit time (`now_ms >= deadline_ms` -> `Stop unconfirmed`, late
  success can never be promoted); `usb_link_stop_ui_observed(generation)` only
  promotes the generation the UI rendered; SIM builds add fixed-capacity
  counters + a bounded event ring + on-demand redacted JSON summary
  (`finder_obs.c`, BSP GT911 sample counters via `bsp_touch_diag_snapshot()`,
  30 s heartbeat log) and the default build contains none of it. All
  physical-touch, UART capture, isolated Test Camera/OmniSim and flash checks
  for Phase 15R remain **NOT_RUN** and require the operator's explicit 15R5
  instruction and real touches.
- **SIM STOP physical-touch validation status (2026-12-30):** the clean SIM-only
  build (`CONFIG_TOUCHUI_FINDER_SIM_STOP=y`, top-right `SIM ONLY / STOP` at
  x 510..690, y 2..50) was flashed to the physical board over the CH343 UART
  (`<operator-serial-device>`) with hash verification
  (`1,670,064` B / `0x197bb0`, SHA-256 `b8b64a0f6d1098eb384ed32078d7c89289a46361dbbfcc5753da260fa1e9d8f1`)
  and boot-verified (`ST7703`, `GT911`, TinyUSB CDC, `paired=1`, prefs kept,
  `TouchUI Finder 0.2.0-dev ready ... verbose logs 0`). A temporary diagnostic
  build with non-secret touch/STOP/LVGL DIAG logs was flashed and removed; a
  later physical user touch produced no captured UART touch/STOP DIAG line and
  no host `finder.stop` state change. The clean build compiles verbose logs off
  and the production relay/Gateway rejects `finder.stop` as an
  unknown command (no simulation binding), so physical GT911 touch → STOP →
  `finder.stop` confirmation remains **NOT_VERIFIED**; do not claim it passed.
- Preview area: 720×540 (4:3) at y=52. Single tap on a visible overlay target
  label, marker or enlarged nearby area opens the Phase 08 target popup/candidate
  list (or locked detail); a blank single tap enters/exits immersive mode
  (status bar, dock, feedback row and zoom buttons hidden; preview expands to
  720×720; overlay labels, reticle/lock marker and compact locked chip stay
  visible). Locked chip is excluded from preview gestures; double tap/pinch/
  drag/long-press/sleep-wake behavior is preserved. Default zoom is 1×
  with the full image ratio; a "Fill" crop mode is not implemented in this
  version. Single tap waits out the 350 ms double-tap window; double tap toggles
  1×/2× with pan reset; pinch stays within 1×–4× and ignores the remaining
  finger until all contacts lift (no ghost tap); drags cancel pending taps;
  touches starting on status/dock/modal controls never trigger image gestures.
- Bottom dock: one row of large buttons (84 px high) `Solve`, `Overlay`,
  `Settings` plus a compact feedback line.
- Settings modal (SIM build: `Close` and secondary-page `Back` buttons sit
  left of the reserved top-right STOP corner so both remain reachable): Theme (Day/Dusk/Night/Deep Night), Brightness (-/slider/+),
  Screen timeout (OFF/15s/30s/60s), Overlay summary + `Overlay settings...`
  secondary page (density Minimal/Normal/Explore and magnitude limit),
  `Optical Alignment...` secondary page (Phase 06), `Image Orientation...`
  secondary page (Phase 07/07R: optical axis/scale status + 0/90/180/270°
  rotation and H/V flips), Reset view, About/Firmware version plus live
  Preview and Solve validity status lines. A short hint line explains the
  preview RETICLE button; Settings has no eyepiece selector. Long-press the
  status bar background (not EXP/GAIN) still sleeps the screen; wake swallows
  the first touch until all fingers lift.

## Phase 04 reticle, smart overlay and solve validity

- **Reticle** (`refresh_reticle_ui`, `finder_coords`): Phase 07R supersedes the
  original Phase 04 fixed-pixel modes with OFF / CROSSHAIR (default) / TELRAD /
  PRECISION (see the Phase 07R section below). Thin 2 px theme-coloured lines
  with an empty centre; bound to the optical-axis **frame coordinate**, not
  the physical screen centre. The default optical axis is the image frame
  centre; pan/zoom moves it with the image. `finder_view_t.optical_axis_set/x/y`
  is fed by the host-resolved calibrated axis (Phase 06); when uncalibrated or
  recalibration is required it falls back to the image frame center.
- **Unified coordinates** (`finder_coords.{h,c}`): separates raw sensor pixel
  -> ROI/Binning frame pixel -> preview JPEG pixel -> contain fit + black bars
  + user zoom/pan -> screen pixel, with forward/inverse functions and host
  tests covering centre, edges, non-square 4:3/16:9/3:4, zoom 1x/2x/4x and
  extreme pan clamping.
- **Smart overlay** (`finder_overlay.{h,c}`): `sky.annotation.targets` stays
  compatible and now also supplies `priority_rank`, `mag` and axis distance.
  Density Minimal 3 / Normal 8 (default) / Explore 32 (moved to the secondary
  Overlay settings page together with magnitude limit, which still filters
  within catalog data). The device requests up to 32 targets, maps them through
  the unified transform, drops off-screen targets first, sorts by category
  (Messier, other deep-sky, bright star) then distance to the optical axis then
  magnitude, enforces the density cap, and places thin hollow 14 px markers
  with 4-side labels that avoid every selected target centre and each other.
  Low-priority labels hide on collision; zooming in spreads targets so more
  labels fit.
- **Solve validity** (`refresh_overlay`, `poll_validity_once`,
  `apply_validity_json`): mirrors the host `bridge/solve_validity.py` states
  NO_SOLUTION / FRESH / STALE / UNKNOWN / SOLVING / FAILED. Overlay targets are
  drawn only while FRESH and the request epoch matches the latest solve start,
  so an old solve result or late overlay response can never reappear. Stale /
  unknown / failed states hide labels, show an explicit prompt and display
  last solve time / age / reason in Settings without presenting historical RA
  as a live position. The top bar shows `Stale ...: re-solve`,
  `Unverified: re-solve`, `Solve failed` or `Solving...` as appropriate.
- **Preview freshness** (`finder_freshness.{h,c}`, `preview_task`): separate
  clocks for last valid USB payload, last genuinely different frame identity
  (`X-Frame-End-Utc`), actual exposure (`X-Exposure-Ms`) and host state
  (`X-Live-State`). Long exposures report WAITING (not a false freeze);
  STALLED requires host `stalled` or sustained lack of new frames beyond the
  exposure wait window; silent/lost USB is UNKNOWN. No precise end-to-end
  latency is fabricated when true capture time is unknown.
- See `docs/SOLVE_VALIDITY.md` for the state transition tables and the list of
  reliably detectable events versus remaining limitations (manual Dob motion
  is unobservable and is not claimed to be solved).
## Phase 06 optical-axis calibration and optics profiles

- **Use case**: primary telescope for visual observing plus an auxiliary
  camera; the software records the main eyepiece optical-axis position in the
  auxiliary camera image. Only an explicit calibration session selects/tunes
  a software crosshair point; it never commands telescope or camera motion.
- **Settings → `Optical Alignment...`**: shows the four-step guide (center a
  bright star in the eyepiece → tap the same star on the preview → fine-tune
  the crosshair with arrows/zoom → save alignment), current profile
  `Profile n/N` with `<`/`>` switching, calibrated/uncalibrated/
  recalibration-required status, stored point/camera/ROI/Binning/coordinate
  system/time details, `Calibrate`, `Reset alignment` (two-tap confirmation)
  and `Back`. A note states that software crosshair coordinates only are
  changed and that camera/eyepiece flexure or loose mounting must be fixed
  mechanically.
- **Calibration mode** (only after tapping `Calibrate`): ordinary reticle and
  overlay hide; an accent candidate crosshair (ring+dot+arms) is shown in the
  preview. Tap the preview to select a point (black bars/outside image are
  rejected), pinch zoom 1×–4× and pan for precision, use `< ^ v >` direction
  buttons (2 camera-frame pixels per step), `To center` (software candidate
  only, not saved), `Save`, or `Cancel`. Single-tap immersive and double-tap
  zoom are suppressed, long-press sleep and EXP/GAIN panels are disabled while
  calibrating. `Cancel` exits without sending any save; view zoom/pan is
  restored. If camera geometry changes mid-session, Save/fine-tune/center are
  disabled with a warning until Cancel and reopen.
- **Coordinates and storage**: point coordinates are always camera-frame
  pixels (stage 2 of `finder_coords`, post-ROI/Binning), coordinate system
  `camera_frame_px_v1`, version 1; screen pixels and zoom/pan are never stored.
  PC is authoritative in `%LOCALAPPDATA%\PocketHC\optics_profiles.json`
  (separate from token/USB secrets), `schema_version=1`, atomic writes,
  bounds/type checks, corruption quarantine (`.corrupt`) + default recovery;
  future schema versions are never overwritten and writes are refused. Each
  calibration stores profile ID, camera identity, image size, ROI/capture
  area, Binning, point, coordinate system/version, geometry version/key, UTC
  time and a display-only normalized copy.
- **Geometry safety**: exact camera-identity + image-size + ROI + Binning
  geometry-key match yields `calibrated`; any mismatch yields
  `recalibration_required` and the old point is not used (no unsafe
  cross-ROI/Binning migration; normalized data alone never restores). Reset
  clears the stored point so the reticle returns to the image center.
- **Commands** (minimal allowlist additions): `optics.profiles`,
  `optics.profile.select`, `optics.calibration.save`,
  `optics.calibration.reset`; preview frames also carry
  `X-Camera-Frame-Width/Height`, `X-Camera-Binning`, `X-Camera-Crop` headers.
  No mount/camera movement/parameter commands are added. Upgrading requires
  updating the PC package/Gateway and reloading the SharpCap adapter script
  (`touchui-adapter-20261224d`).
- **Not yet field-validated**: physical calibration touch/visual flow,
  multiple-profile UI switching, real camera/ROI/Binning behavior, real sky,
  and mechanical flexure/looseness limits; run the Phase 06 acceptance steps
  after updating the Windows host package.

## Phase 07 eyepiece FOV and orientation

- **Optics profiles (schema v2)**: each profile in
  `%LOCALAPPDATA%\PocketHC\optics_profiles.json` gains
  `telescope_aperture_mm`, `effective_focal_length_mm`,
  `focal_length_multiplier`, optional `pixel_scale_arcsec_per_px`, and an
  `eyepieces` list (up to 16 entries: `id`, `name`, `focal_length_mm`,
  `afov_deg`, optional `field_stop_mm`), plus `quick_eyepiece_ids` (max 3,
  default first three) and persisted `active_eyepiece_id`. Existing schema v1
  files are read and migrated on the next write; calibration is preserved.
  `effective_focal_length_mm` is the final optical-train focal length already
  including any Barlow/reducer. `focal_length_multiplier` is descriptive
  metadata only (default 1.0) and is **never** multiplied into the effective
  focal length again; metrics report
  `focal_length_multiplier_applied: false`.
- **Eyepiece TFOV math (`bridge/eyepiece_fov.py`)**: with a field stop,
  `TFOV_deg = 57.2958 * field_stop_mm / effective_focal_length_mm` (not
  estimated); without one, `Magnification = effective_focal_length_mm /
  eyepiece_focal_length_mm` and `TFOV_deg = AFOV_deg / Magnification`, marked
  `Estimated`. Optional exit pupil = `telescope_aperture_mm / Magnification`.
  Example: 1800 mm, 31 mm, 82° → 58.06×, 1.412° estimated, 3.44 mm exit pupil
  for a 200 mm aperture.
- **True FOV boundary**: centered on the calibrated optical-axis point (not
  necessarily the image center). With a trusted/fresh solve WCS (CD/TAN from
  `PixelPositionProvider`), the PC samples 96 points on the true angular circle
  through the TAN projection, so non-square pixels, CD rotation/mirror and
  projection distortion are preserved; a pixel circle is not assumed. Without
  a trusted WCS, a configured/validated pixel scale yields a clearly marked
  `Estimated from pixel scale` circle; otherwise no marker is drawn. The
  response (`optics.fov`) includes `source`, `estimated`, `trusted_wcs`,
  `exceeds_frame`, `north`/`east` unit frame vectors and calibration identity.
- **Orientation (display only)**: prefs schema v7 adds `view_rotation`
  (0/90/180/270° clockwise), `view_flip_h`, `view_flip_v`. Flips apply first
  in source image space, then clockwise rotation. The preview decodes into a
  dedicated PSRAM scratch buffer and writes the oriented RGB565 image into the
  non-displayed double buffer; SharpCap's original image/display stretch and
  saved files are never modified. The same `finder_coords` stage-2↔stage-3
  transform is used by the image, reticle, calibration marker/taps, smart
  overlay, FOV boundary and N/E markers.
- **UI (Phase 07; superseded on device by Phase 07R)**: Phase 07 originally
  added `Eyepiece & View...`, an eyepiece HUD, quick buttons and `optics.fov`
  N/E markers. Phase 07R removes all eyepiece/FOV workflow UI from the default
  ESP32 firmware (no aperture/FL/eyepiece/Barlow inputs, no quick switch or
  metrics HUD); the Page 07 host math, persistence and `optics.fov` command
  remain available for optional future precise eyepiece simulation. The
  device now keeps only calibrated optical-axis + angular-scale status and
  orientation controls on the `Image Orientation...` page.
- **Commands** (allowlist additions): `optics.eyepiece.select` (persist active
  eyepiece) and `optics.fov` (read-only FOV response). `optics.profiles`
  responses use a compact wire form (short eyepiece keys, active profile full
  fields) so worst-case 16 profiles × 16 eyepieces stays below the 8 KiB link
  buffer. Preview orientation is a local preference; no mount/camera/save
  commands are added. Adapter build `touchui-adapter-20261224e`; updating
  requires deploying the new package and reloading `scripts/sharpcap_start.py`
  (do not restart SharpCap).
- **Not yet field-validated**: physical touch of the view page/quick buttons/
  orientation controls, rotated/mirrored live preview on hardware, real-camera
  WCS/FOV sampling, real sky, and Surface deployment (host was unreachable at
  the end of this phase). Automated checks cover host math/WCS/store/adapter,
  C host tests for all 16 orientation states/clipping/N-E arrows, firmware
  static checks, clean package tests, auto-open view-page smoke and boot log.
## Phase 07R angular reticle and UI simplification

- **Product mode**: Electronic Finder / digital angular reticle uses fixed
  true-sky rings (Telrad-like) instead of real eyepiece TFOV simulation.
  Reticle modes (prefs schema v8): OFF (no reticle; overlay unaffected),
  CROSSHAIR (thin hollow crosshair at the optical axis, default), TELRAD
  (three rings with diameters 0.5° / 2° / 4°), PRECISION (0.25° / 0.5° / 1°).
  Never all five diameters at once. Old schema 6/7 preferences migrate:
  OFF stays OFF, old Open/Crosshair/Center-circle map to CROSSHAIR; schema
  < 6 defaults to CROSSHAIR.
- **Touch**: a compact `RETICLE` chip on the preview (top-left, hidden in
  immersive/calibration, excluded from preview gestures) short-press cycles
  OFF → CROSSHAIR → TELRAD → PRECISION → OFF without a modal or Settings
  detour. Transient auto-hiding feedback reads `Reticle off`, `Crosshair`,
  `Telrad 0.5° / 2° / 4°`, `Precision 0.25° / 0.5° / 1°`; persistence uses the
  existing 800 ms debounced prefs write (not a flash write per tap). There is
  no extra permanent bottom-Dock button.
- **Scale source** (`optics.angular_scale`, read-only, polled with
  `optics.profiles` every 3 s): priority fresh reliable WCS/plate solve →
  cached verified pixel scale under the same camera geometry/profile binding
  → explicit profile `pixel_scale_arcsec_per_px` estimate → unknown. States
  are `SCALE_SOLVED`, `SCALE_CACHED`, `SCALE_ESTIMATED`, `SCALE_UNKNOWN`.
  Ring radius pixels: `r_px = diameter_deg * 3600 / (2 * arcsec_per_px)`.
  Solve position validity is separate: after a solve expires or the mount
  moves, cached verified scale may still draw rings, but stale sky
  coordinates/overlay remain hidden by Phase 04 validity. Camera, sensor
  geometry, binning, ROI, resolution, profile, focal length/multiplier/
  aperture or pixel-scale edits change the binding key and discard the old
  scale; display rotation/flip/zoom/pan never do.
- **Unknown/estimated scale**: chosen reticle mode is preserved; if scale is
  unknown, rings are cleared and a plain hollow crosshair is shown with a
  brief `Scale unavailable` or `Solve for scale` hint; rings restore
  automatically when scale arrives. Estimated scale draws rings in the accent
  colour and shows `Estimated scale`; it is clearly marked, never presented as
  solved. No WCS is requested or computed on every preview frame.
- **Geometry/center**: every ring is sampled in camera-frame pixels around the
  Phase 06 calibrated optical axis (image frame center only when
  uncalibrated), then projected/clipped through the existing unified
  `finder_coords` + `finder_fov_polyline_to_screen` pipeline. Image, rings,
  center marker and calibration follow zoom/pan/rotation/flip together. Rings
  never shrink to fit; fully invisible rings are skipped; the center marker
  stays visible even when all rings are off-screen.
- **Drawing/labels**: transparent non-clickable custom-draw layer, 2 px
  round-cap lines, hollow centre, theme ring colour (Night/Deep Night pure
  red, below main text brightness), optional small diameter labels (inner
  rings have priority; labels leaving the visible image/black bars or
  overlapping earlier labels are hidden). No fill/flicker/animation. Ring
  geometry, segments and labels are static/cached and recomputed only when
  mode, axis, scale state/value, image/view geometry, zoom/pan or orientation
  changes; no new full-frame buffer, task or LVGL timer was added.
  Responsiveness tuning (2026-12-25): circle sampling adapts to projected
  radius (48 samples <=140 px, 64 <=360 px, 96 above, max 128), segments use
  2 px lines with `raw_end=1` and no rounded end-cap fills/masks, segments
  outside the current LVGL clip area are skipped, only the union of previous
  and new segment bounding boxes is invalidated instead of the whole 720x540
  layer, label text/color updates are cached, and arm hide/show placement is
  state-aware so unchanged 40 ms ticks do not cause full-layer redraws.
- **Removed device workflow**: no eyepiece/aperture/effective-FL/AFOV/field
  stop/Barlow/Reducer inputs, eyepiece list/name management, quick switcher,
  magnification, exit pupil, real eyepiece FOV entry, eyepiece default FOV
  circle or dedicated eyepiece HUD/status on the ESP32. Settings keeps Phase 06
  Optical Alignment and the new `Image Orientation...` page. Host eyepiece
  math/tests and persisted eyepiece config remain intact (not rewritten on
  startup, no eyepiece polling by default).
- **Commands/adapter**: new allowlisted read-only `optics.angular_scale`; the
  adapter keeps `optics.fov`/`optics.eyepiece.select` for optional host use
  but the default firmware never calls them. Adapter build
  `touchui-adapter-20261225a`.
- **Not yet field-validated**: physical board visual check of all four modes,
  rings/labels/night rendering, real camera/WCS ring scale alignment and
  performance; tests cover pure C host math/geometry, host scale/cache/adapter
  and firmware static checks.

## Phase 09 Solve Assist and observing workflow

- **Trigger/UI**: long-press the existing bottom-dock `Solve` button for 800 ms
to open the compact `SOLVE ASSIST` modal; releasing after a long press never
sends an ordinary Solve. A short press remains the ordinary Phase 04 Solve and
never writes Exposure. No new permanent Dock button. The panel shows current
Exposure, only the camera-range-supported presets among 0.5 s / 1 s / 2 s /
3 s / 5 s (default 2 s, range-filtered), `Gain unchanged`, host transaction
state/message, START/Close and CANCEL while active. It uses the active theme
palette including Night/Deep Night red-only rendering, disables START with a
visible reason when unavailable, pauses preview while open and prevents
auto-sleep while a job is active.
- **Preference**: schema v9 adds byte 5 `solve_assist_preset` (index 0..4 for
0.5/1/2/3/5 s; default 2 s; schema < 9 migrates to default; invalid values
fall back to default). It is updated only after the host reports a terminal
successful solve, stored in the existing debounced `finder_prefs` NVS blob;
the last chosen-but-failed/cancelled value is not persisted.
- **Ownership**: the entire transaction lives on the PC (`bridge/solve_assist.py`
in SharpCap adapter `touchui-adapter-20261225d`). The ESP32 sends only the
allowlisted `solve.assist.start` (chosen `exposure_ms`), `solve.assist.status`
(including reconnect adoption) and `solve.assist.cancel`; it never writes
Exposure/Gain/ROI/Binning/ColourSpace/WB/Gamma/stretch/cooler/camera/TargetName
or mount state. The background host thread continues after USB disconnect or
ESP32 reboot and restores the original Exposure before releasing the job.
- **Exposure strategy**: only `Exposure` is changed; the original Exposure is
recorded and read back. If auto Exposure or unreadable/out-of-range/read-only
Exposure prevents a safe transaction the job is refused with a reason. If the
original Exposure is already >= the selected preset, the current Exposure is
used without shortening or writing, and the solve still runs. Otherwise the
host applies the selected temporary Exposure, verifies readback and waits for
evidence of a genuinely new frame: matching camera identity/generation and
geometry, `Info.ExposureMs` matching the applied exposure (1% / min 0.05 ms
tolerance) and frame end timestamp newer than the baseline (never a fixed
sleep, JPEG size or guessed frame index). Timeout enters restore/unconfirmed
handling.
- **Restore safety**: on every exit (solve success/failure, cancel, timeout,
USB disconnect, device reboot, external exposure change, camera disconnect or
same-name/same-model replacement) the host restores only the original Exposure
when safe, verifies the readback, and refuses/blocks when camera identity
changed, camera disconnected, Exposure is read-only/auto, external change was
detected or restore readback fails. External changes are respected and never
overwritten; failed verification produces `restore_unconfirmed` and the
high-priority `Exposure unconfirmed` message which ordinary feedback cannot
overwrite. The device never claims restored without host confirmation.
- **Result/lock linkage**: a successful solve updates the normal solved
RA/Dec/validity and Phase 06/07R/08 scale/rings/overlay/lock-offset refresh;
restoring the short Exposure afterwards does not invalidate a solution merely
because exposure/frame metadata changed, while mount movement, new solve,
profile/geometry/calibration/frame change still invalidate as in earlier
phases. Lock identity survives the assist transaction but its position is
cleared while the temporary transaction/solve is pending and recomputed after
the terminal solve; feedback keeps `M82 · 3.2′` / `M82 · 0.5° ring` style
locked-target summaries and `M82 · Solve required` when no valid solve exists.
Cancelling during a solve waits for the real solve terminal state before
restore finishes; duplicate starts are rejected/busy, stale job IDs are
ignored, and no new permanent device-side solve control or V0.4 automatic flow
is added.

- **Verification status (2026-12-25)**: Phase 09 host/controller and firmware
  prefs/UI/worker passed targeted/full tests, clean package (122 files) and
  installed Surface package tests; firmware clean build
  `0x182f90` = 1,585,040 B (SHA-256
  `1de963338a93d898ee4470fdf9ab02e546fafdd08c435d67d4fc3c94ebe0f160`),
  flashed over UART (`<operator-serial-device>`) with hash verification and
  boot-verified (`paired=1`, prefs preserved, no panic). Physical board
  long-press/modal/night/auto-sleep visual-touch acceptance, real SharpCap 4.1
  Test Camera/real camera exposure timing and real sky remain
  HARDWARE_PENDING; the running Surface SharpCap process needs a manual
  Scripting → Run Script/hot reload to adapter `touchui-adapter-20261225d`.

- `components/esp32_p4_wifi6_touch_lcd_4b/` — vendored Waveshare BSP component
  (Apache-2.0, see its `LICENSE`). Local, documented modifications: GT911
  touch I2C pins use `GPIO_NUM_NC` instead of board-specific reset pins, and
  raw multi-touch accessors (`bsp_touch_raw_count`/`bsp_touch_raw_point`) are
  exposed while the BSP's own per-frame touch logging is removed (the app logs
  touch state itself, gated by `FINDER_LOGD`). The BSP backlight setter log was
  demoted from INFO to DEBUG so brightness slider drags do not spam UART
  (LEDC PWM: 10-bit, 5 kHz, 0–100%; low-end duty at 1–2% still needs visual
  stability validation).

## Phase 11 host diagnostics and System Status

The finder now reports evidence-based status instead of a single generic
waiting/camera line. `main/finder_diag.{h,c}` (pure C, host-tested) implements
a nine-layer model — Firmware, USB, Relay, Auth, Gateway, SharpCap, Adapter,
Camera, Preview — each with state (`Unknown`/`Starting`/`Ready`/`Unavailable`/
`Error`/`Recovering`), confirmation flag, short reason, optional detail and
update time. An upstream gap never asserts downstream components are stopped:
USB power alone is `Waiting for host`; USB silence turns downstream layers
`Unknown` (not `Frozen`); a stale host snapshot or old relay without
diagnostics yields `Host connected` with host layers `Unknown`.

The status bar shows the primary prompt (`Waiting for host`, `USB connected`,
`Pairing required` with the 6-digit code, `Authenticating`, `Host connected`,
`Gateway starting`, `Gateway offline`, `SharpCap offline`, `SharpCap
unavailable`, `Adapter unavailable`, `No camera`, `Waiting for camera...`,
`Camera ready`, `Starting preview`, `Restoring preview`, `Preview delayed`,
`Preview frozen`, `Ready`, `Reconnecting...`, `Authentication failed`).
Recovery/fault notices use the priority order Solve Assist restore-unconfirmed
> auth > USB > Gateway/Adapter > camera > preview > ordinary feedback > info;
higher-priority notices are never overwritten by ordinary messages.

Settings now contains **System Status...** (no new Dock button): CONNECTION
(USB, Relay, Auth, Gateway, SharpCap, Adapter, Last error), CAMERA (Camera,
Mount [Phase 12B read-only row], Exposure, Gain, Preview, Frame age, Update
FPS, Source FPS, Decode/Transport errors) and DEVICE (Firmware, Adapter build,
Uptime, Free heap, Free PSRAM).
Missing values show `N/A`/`Unknown`, never zero. **Refresh status** re-queries
diagnostics and camera immediately; **Retry preview** stops/restarts only this
device's own preview session. Preview keeps running while the page is open,
and all four themes (Day/Dusk/Night/Deep Night) use the existing palette.

`cmd_task` sends one authenticated `host.diagnostics` request every 5 s
(1.5 s while degraded or while System Status is open). The relay answers it
locally without calling the Gateway, so a Gateway outage is reported as
`Gateway offline` while diagnostics still work; an older relay rejects the
command with 403 and the device degrades safely. Host responses contain only
enums and sanitized short identifiers (build, backend, camera name, frame age,
error category); tokens, pairing codes, secrets, paths and process lists are
never included. The diagnostics command is not in the Gateway or forwarded
allowlists.

Preview health is computed from actual arrivals: last USB response, last
delivered update (JPEG or repeat-metadata refresh), last changed source frame
identity (`X-Frame-End-Utc`), exposure (`X-Exposure-Ms`) and host state.
Repeated identical JPEGs only refresh local update time — they never count as
new source frames. A 5 s sliding window gives Update FPS and Source FPS
(source FPS is `N/A` without reliable frame identity). Long exposures show
`Waiting exposure`; age past `max(2.5 s, 1.5×exposure)` becomes `Delayed`
after a 1.5 s hold and past `clamp(max(15 s, 3×exposure), 15 s, 120 s)` becomes
`Frozen`; a new source frame recovers immediately. Pauses (screen off or
another settings page) show `Unknown`/`Paused`, never frozen. Firmware build
for Phase 11: `0x188190` = 1,606,032 B, DIRAM 332,714 B (57.72%); **not
flashed; real Windows/USB/board acceptance remains pending.**

## Phase 12B camera selection and hardware startup

Explicit user authorization (2026-12-25) allows a paired and authenticated
ESP32, through user action only, to call SharpCap's own camera list and camera
selection through the existing adapter. USB adds exactly two device commands,
`camera.list` and `camera.select`; all other device permissions and all mount/
focuser connection or movement commands remain forbidden. SharpCap keeps
ownership of the camera pipeline, device list, selection/opening and any
preconfigured hardware auto-connect; TouchUI never modifies SharpCap's
auto-connect preferences and never simulates mouse/keyboard input.

- **Backend contract**: `camera.list` returns SharpCap's original order with
  `index`, exact `device_name`, optional opaque `device_id` (a 16-hex FNV-1a
  digest of `VideoDeviceId`) and `selected`. `camera.select` accepts only
  `index`, exact `device_name` and optional `device_id`, re-checks the live
  SharpCap list/identity (`camera_list_changed` on mismatch), refuses while
  preview, capture/recording, solve/identify, Solve Assist, annotation, mount
  jog/task or mounts are active, and confirms the selected object before
  returning `camera.get` readback. `live_preview.start/stop` accept an optional
  `owner`; the finder uses `owner="touchui-finder"` and can stop only its own
  session (`not_owner` otherwise). The relay allows only those two extra
  commands for authenticated devices and uses a 50 s HTTP timeout for
  `camera.select` (firmware waits 52 s; Gateway allows 45 s).
- **No usable camera UI**: only when the device is paired/authenticated and
  Gateway + SharpCap adapter are truly ready with no usable selected camera,
  the preview area shows `SELECT CAMERA` (large touch rows, 4 per page,
  `Prev`/`Next`, explicit `REFRESH`, no new Dock button). Exposure, Gain,
  Solve and Overlay are hidden/disabled with a reason; Settings, brightness,
  night mode and screen timeout remain usable. The panel is built once and
  refresh only updates cached labels/visibility, so polling never rebuilds
  the UI or jumps pages. If the adapter is not ready, Phase 11 diagnostics
  remain primary and no fake empty list is shown.
- **Last used**: after `camera.get` confirms the user's selected camera, a
  non-sensitive preference (opaque `device_id` when available + original
  name, never array index) is saved under NVS key `camera`. On later boots
  the reliably matched entry is shown first with `Last used` / star marking
  and remains a one-tap explicit selection; duplicate names without a unique
  match are not auto-identified, and an absent camera shows the normal list.
  The preference never auto-opens a camera on boot, USB reconnect, new-camera
  discovery or disconnect.
- **Explicit flow and timeout safety**: tapping a row re-validates the live
  list generation, shows the selected name and a confirmation warning that
  SharpCap may also connect preconfigured hardware, then sends exactly one
  `camera.select` on a background worker. UI stays responsive; repeated taps
  and concurrent selects are blocked. After return, `camera.get` must confirm
  actual identity (name + `device_id` when present), then a new frame from
  this finder's own preview session promotes `WAITING_FOR_FRAME` to `READY`
  (camera-open without a new frame is never shown as ready). On timeout or
  uncertain response the device enters `OPEN_UNCONFIRMED`, keeps the target
  identity, never resends automatically, and performs bounded read-only
  `camera.get` reconciliation (max 3 attempts, 1.5 s apart). If the target is
  confirmed preview resumes; if another camera is actually selected it is
  shown as the actual state without overwriting the external operation; if
  still unconfirmed the user gets manual `Retry`/`Cancel`. Manual Retry first
  re-checks `camera.get` and the fresh list before one user-triggered resend.
- **Switching from Finder**: Settings → `Camera...` shows the current actual/
  requested camera, status, last-used preference, and `Change Camera...` /
  `Refresh List`. Change confirmation warns that live preview is interrupted,
  old plate solves become invalid, electronic alignment must be rechecked for
  the new camera, and SharpCap may reinitialize hardware and auto-connect
  preconfigured devices. The sequence pauses new preview requests, stops and
  confirms only the finder's own preview session, holds `preview_task` so it
  cannot rebuild the just-stopped session, calls `camera.select`, confirms
  actual identity, then re-establishes preview. Other clients' preview/capture
  are never stopped; backend refusals for Capture/Recording/Solve/Identify/
  Solve Assist/active Annotation/Mount motion/exclusive tasks are preserved,
  never auto-cancelled. If the switch is cancelled/refused and the old camera
  is still usable, the old preview is restored safely.
- **State reset on camera change**: when `camera.get` shows a different actual
  camera identity, the device clears the old preview image/sizes, WCS/validity
  and solve result, Overlay targets, angular scale, electronic alignment
  geometry point (`uncalibrated`), old Exposure/Gain ranges and camera
  capabilities. Target Lock keeps celestial identity but clears its old image
  position/angular offset; electronic alignment and angular-reticle scale are
  restored only when reliably re-resolved for the new camera. Camera-independent
  display preferences (night theme, brightness, screen timeout, reticle mode,
  overlay density, rotation/flip) are preserved.
- **Hardware startup status**: the existing startup panel shows
  `STARTING HARDWARE` / `CAMERA OPEN UNCONFIRMED` / `CAMERA OPEN FAILED` with
  Camera, read-only Mount and Preview rows. Mount evidence comes only from
  `mount.status` (`CONNECTED` / `NOT CONNECTED` / `UNAVAILABLE` / `UNKNOWN`,
  transient `CHECKING`; never `CONNECTING` or `CONNECTED` without evidence).
  Opening a camera does not imply a mount is connected; mount not connected
  still allows preview/Finder/Solve, and no action waits forever for mount.
  System Status CAMERA also shows the separate Mount row and actual camera.
  No mount or focuser commands are sent by the firmware.

**SharpCap first-time hardware setup and headless startup**: select/connect
your camera, mount and optional accessories once inside SharpCap and configure
SharpCap's own auto-connect preferences there; TouchUI neither edits them nor
emulates GUI input. In Desktop mode start Launcher → Gateway → SharpCap
`/runscript` (`scripts/sharpcap_start.py`) with adapter
`touchui-adapter-20261225d`; in the opt-in Phase 12 Level 1 headless flow the
Launcher starts Gateway and (if not running) SharpCap via `/runscript` after
sign-in, and the paired ESP32 shows `SELECT CAMERA`. The user still taps and
confirms on the ESP32: neither boot, headless startup, USB reconnect nor the
last-used preference opens a camera automatically. When SharpCap itself is
configured to auto-connect hardware, opening a camera may connect that
hardware under SharpCap's native behavior; the device only warns and displays
the separately queried mount state.

**Verification and limits**: Phase 12B was verified by host C tests
(`firmware/host_tests/test_finder_camera.c`), Python contract/static tests
(`tests/test_finder_ui_phase12b.py`, `test_usb_link.py`,
`test_control_preview.py`, `test_control_package.py`) and an ESP-IDF default
build (`0x190190` = 1,638,800 B, DIRAM 378,274 B / 65.62%). Firmware was
**not flashed**; real SharpCap camera-list/driver timing, duplicate same-name
hardware, real USB interruption, real mount-state fields, physical touch and
the Windows acceptance list in
`internal/esp32-finder/20_PHASE12B_CAMERA_SELECTION_HARDWARE_STARTUP.md`
remain HARDWARE_PENDING.

## Phase 14 low-latency preview and performance diagnostics

This phase first reviewed the current chain (baseline: ESP-IDF v5.5.6, esp32p4,
32 MB flash, PSRAM 200 MHz, 720×720 LCD / 720×540 preview area, TinyUSB CDC
RX/TX 2048 B with 512 B read/write chunks, software `esp_new_jpeg`
(`esp_jpeg_dec`) RGB565_LE, existing two display buffers plus source decode
scratch, single in-flight
`/api/live/frame`, default max edge 720 / quality 72). On 2026-12-26 the
diagnostic build was flashed and a real-hardware matrix was measured with
ESP32-P4 + Surface Go 3 (Windows) + SharpCap 4.1.14325 Test Camera 1 +
loopback Gateway + USB CDC relay.

- **Request pacing (implemented)**: `PREVIEW_MIN_GAP_MS=200` is now a minimum
  **start-to-start** interval, not an extra wait after the response. When a
  request takes longer than 200 ms the next starts after frame processing;
  when it returns faster the remaining gap is waited in 20 ms steps so UI
  commands/pause/retry are noticed promptly. Single in-flight, frame timeout,
  retry backoff, digest-based repeat metadata (skip decode/swap only on a
  signed repeat), force-full after local invalidation, UI command priority/
  pause and Phase 12B preview hold are unchanged. No USB protocol change.
- **Diagnostics (default off, `CONFIG_TOUCHUI_FINDER_PERF_DIAG=y`)**: bounded
  pure-C 64-sample ring in `finder_perf.{h,c}` (no allocation) for nearest-rank
  P50/P95; compile-time instrumentation in `usb_link.c` records lock wait,
  send, first byte, complete receive, COBS, CRC and HMAC times; `main.c`
  reports 5 s aggregate `pv`/`pv_stage` and `cmd`/`cmd_stage` UART lines with
  source/JPEG-receive FPS, duplicate ratio, JPEG/BIN bytes, P50/P95 of every
  stage, slowest stage, retries, session restarts, user-command queue wait/
  exec and USB link-lock wait, plus task stack high-water marks and internal/
  PSRAM free heap. Default builds compile the high-rate logging out. `swap`
  is LVGL image-source submission time, **not** LCD panel scanout completion;
  LCD flush is not observed. No secrets, pairing codes, HMAC tags, tokens or
  JPEG data are logged.
- **Real-board fixes (2026-12-26)**: diagnostic aggregates are allocated in
  PSRAM (`heap_caps_calloc` with NULL guards) so the opt-in build does not
  starve internal RAM; the 12288 B preview task stack is created with
  `xTaskCreateWithCaps(..., MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)` (default
  sdkconfig already enables `CONFIG_SPIRAM_ALLOW_STACK_EXTERNAL_MEMORY`);
  `hmac_tag` is a stack-only SHA-256 HMAC with zeroized key/scratch and digest
  zeroed on failure (`auth tag compute failed rc=%d`); `send_frame` has a
  1500 ms deadline (`SEND_FRAME_TIMEOUT_MS`) so a closed/unread host CDC cannot
  spin forever. Protocol, authentication, single in-flight, timeouts and
  default 720/72 are unchanged.
- **Phase 14R5 status/refresh (2026-12-27, host/static/simulated only)**:
  day/identity frames decode directly into the inactive display buffer (no
  extra copy); Night/Deep Night red conversion and orientation are one
  combined traversal (`finder_image_transform.{h,c}`) from the scratch buffer
  into the inactive display buffer, still using only the two display buffers
  plus one scratch buffer. Solve validity is also bounded on the board
  (`finder_validity.{h,c}`, 90 s TTL + 15 s host-validation grace); link loss
  withdraws live overlays/offset/lock position while preserving the target
  name and requires a new solve (`link_lost_re_solve_required`). The host
  observes read-only mount `Slewing`/`Tracking`/connection/identity during
  validity/overlay refresh and invalidates on external motion, disconnect,
  replacement or tracking change; unreadable flags stay unknown. Preview
  diagnostics now separate source identity changes, JPEG payloads, rendered
  frames and meta-only repeats; renewal replies are classified
  (`finder_preview_policy.{h,c}`: expired/exhausted vs lost/not-active vs
  other) with visible pause/recovery timing. A successful overlay refresh
  supplies solve validity so the duplicate periodic validity poll is merged
  (`finder_poll_policy.{h,c}`); diagnostic `cmd_poll` logs separate poll
  categories (camera/list/mount/diag/solve/assist/validity/overlay/optics/
  angular/lock). Hardware timing/visuals, physical touch, Test Camera 2 and
  eight-hour soak remain **not tested**.
- **Preserved image/USB path**: software JPEG decode (default), two display
  buffers plus one scratch buffer (no third full image buffer added), relay
  digest repeat suppression, stale/late-response rejection, HMAC/CRC and
  allowlist/sequence protections are unchanged. **R06 note:** `esp_jpeg_dec`
  is the software `esp_new_jpeg` library, not the P4 hardware decoder. The
  ESP-IDF P4 native driver (`jpeg_new_decoder_engine`/`jpeg_decoder_process`)
  is only an opt-in, default-off experiment (`CONFIG_TOUCHUI_FINDER_JPEG_HW_DECODE`)
  with runtime software fallback; its 720/960 color/image/overlay comparison
  and timing on real hardware remain **not tested**, so the default stays on
  the software decoder.
- **Real-hardware matrix (2026-12-26)**: 90/105 cells measured — A, B, C, D,
  E, G × Day/Night/Deep Night × 50/100/200/500/1000 ms (59 cells ≥60 new
  frames, 31 cells ≥60 s; 35 cells each had one error/retry/session restart
  from preview-session renewal only; lockfail=0, decfail=0). Config F 800/65
  (15 cells) is **BLOCKED_INVALID_GATEWAY_PARAM**: Gateway
  `LIVE_MAX_EDGE_CHOICES=(640,720,960,1280)` rejects `max_edge=800` with 400
  `invalid_params` and the existing test enforces it; the F firmware rejection
  path was flashed, no values fabricated, no contract change. Example Day
  50 ms: B 720/72 1.46 new fps / 8,801 B / RTT P50 240.5 ms / decode P50
  201 ms; C 1.33 fps / 8,698 B; A 960/72 1.06 fps / 14,613 B; E 960/60
  1.28 fps / 13,735 B; G 640/65 1.62 fps / 7,037 B. B Night red conversion
  ~52–56 ms avg, Deep Night ~34 ms avg. Unique FPS range ~0.48–1.96; the
  3–5 fps target was not reached. Full data/artifacts:
  `artifacts/finder-performance/phase14-hardware-20261226/`.
- **Offline quality benchmark (dev-only)**: `tools/finder_preview_bench.py`
  (Pillow/numpy only in the development environment; not packaged) generates
  a deterministic 1280×960 synthetic star field and compares A–G × exposures
  50/100/200/500/1000 ms × Day/Night/Deep Night on the same source per
  exposure. The 105-row artifact is under
  `artifacts/finder-performance/phase14-offline-20261225/`; real dark-star
  visual check on the LCD remains pending. At 50 ms Day (offline): B 12,010 B
  (dark retention 0.964, faint contrast 0.739), C 9,535 B (0.929/0.662,
  blockiness 5.45 vs B 3.94), D 8,001 B (0.75/0.648, blockiness 8.65); these
  are synthetic host measurements, not ESP32/USB performance and not directly
  comparable to real Test Camera byte sizes.
- **Simulated evaluation**: Phase 13 `--profile performance` runs a
  deterministic scheduler model (not device data) over old completion+gap vs
  start-to-start: 46→71 requests/20 s (2.30→3.55 req/s, +54.35%), slow 420 ms
  RTT 1.80→2.40 req/s, fast RTT capped at 25 requests/5 s, command click wait
  model 320+80=400 ms, plus latest/late-response and duplicate-source checks.
- **Decisions, limits and restore state**: default remains **720 px / quality
  72** (Kconfig unchanged; 960 build option retained); no FINDER/DETAIL user
  mode or Settings entry was added. Physical touch command P95 (`cmds`),
  independent PC relay timings, real dark-star visual, real camera/sky and
  8 h soak remain pending; BIN KB/s is JPEG payload throughput only, `swap`
  is not LCD scanout, internal heap dipped transiently to 27 B (pv stack HWM
  min 6,876 B, cmd 1,684 B). Final default build `0x18f5b0` = 1,635,760 B
  (DIRAM 378,274 B / 65.62%) was flashed back with Day theme 0 / brightness
  77% / 720-72 preview / 50 ms exposure restored; final opt-in perf-diag
  build `0x192570` = 1,647,984 B. Measured diag image hashes are recorded in
  `flashes.jsonl` (only the non-triggered HMAC error log wording differs from
  final source). No Git write and Phase 15 not started.

## Phase 15R offline notes (15R4A-0…15R4A-6 repair round; offline only)

These notes cover the L1 offline work only (host C, fake serial/in-process
doubles, local loopback test servers, isolated ESP-IDF builds). Nothing here
was flashed, monitored or touched on a physical board.

- **SIM-only scope of the Phase 15R code.** All STOP / Solve & Sync UI, state
  machines, observability and capture helpers exist only with
  `CONFIG_TOUCHUI_FINDER_SIM_STOP=y` (default: `is not set`). CMake adds
  `finder_stop.c`, `finder_sync_ui.c` and `finder_obs.c` only for that option,
  and `FINDER_SIM_STOP_ENABLED` guards the remaining code in `usb_link.c` and
  `main.c`. The default build keeps only no-op stubs: no STOP/Sync control, no
  `finder.stop` / `finder.sync.*` request, no STOP worker or key-scan task, no
  observation ring (export length 0). Host tests for `finder_obs.c` and the
  `usb_link.c` STOP/Sync paths compile with the SIM option, so they do not
  exercise the default configuration.
- **Two default-off compile defects found and fixed (15R4A-6).** An isolated
  default-configuration ESP-IDF build failed on `usb_link.c` (`alloc_seq_ex`
  used the SIM-only challenge sequence record without the SIM guard); the SIM
  configuration then failed on `finder_obs.c` (the `ESP_PLATFORM` lock block
  defined `obs_exit` but not the `obs_enter` used by every record path). Both
  are fixed (`alloc_seq_ex` keeps the challenge reservation SIM-only,
  `obs_enter()` is defined with `taskENTER_CRITICAL`); regression tests are in
  `tests/test_finder_ui_phase15r4a.py::R4A6DefaultBuildRegressionTests`.
  Neither was covered by the previously built or flashed images.
- **What was re-verified offline.** Real relay wire-frame round trip for the
  signed capability handshake; formal 100 normal + 100 preemptible-slow STOP
  rounds on the linked C firmware / real `UsbLinkRelay` / fake Gateway /
  adapter / FakeMount chain (same host monotonic clock; UI commit and native
  entry P95 inside budget); off-axis Solve -> confirmed `SyncTo` (one call)
  with zero calls when STOP is accepted first; default relay/Gateway/adapter
  refusal of `finder.stop` and `finder.sync.*`; 38-sample offline replay of
  redacted observations. See `internal/esp32-finder/45_PHASE15R4A_PROGRESS.md`
  and the erratum in `internal/esp32-finder/43_PHASE15R_PROGRESS.md`
  (supersedes the earlier raw-frame success and the old 0.002 ms / ~7 ms
  latency readings).
- **Not measured / not run.** Real board minimum free heap, largest free
  block, task stack high-water marks, reset counts (NOT_MEASURED); physical
  GT911 touch -> STOP / Solve & Sync; real USB CDC timing; LCD flip; real
  camera / mount / sky; Windows + SharpCap L2 (NOT_RUN). SIM STOP is not a
  production emergency stop and must not be enabled on real equipment.
