# Solve validity and preview freshness

TouchUI's read-only sky overlay is only useful if the plate-solve result still
matches the image on screen. A wrong annotation is more dangerous than no
annotation, so older TouchUI builds' implicit rule ("the camera geometry did
not change, therefore the old WCS stays valid") is replaced by an explicit,
conservative state machine in `bridge/solve_validity.py`.

Nothing in this model moves a mount, changes Tracking, triggers a solve or
writes a camera control. Solve Assist / calibration remain separate explicit
user actions (Phase 09 / Phase 06 in the ESP32 Finder roadmap).

## Two different kinds of validity

1. **Geometry / image identity validity** — the solution belongs to the
   current camera image geometry (camera identity, width, height, bit depth,
   colour space, binning, crop) and no known invalidation event happened.
2. **Star-field validity** — the actual stars on the sensor have not moved
   since the solve. For an encoder-less manual Dob (or any mount moved outside
   TouchUI), this can be **unobservable**. TouchUI never claims it observed
   stationarity: every snapshot sets `field_motion_verified = false` and
   `trust_basis = "ttl_geometry_and_known_motion_events_only"`.

`FRESH` therefore means: geometry matched, no known invalidation event, and the
age is still inside the short validity window (default TTL **90 s**). Time not
yet expired is **not** evidence that the star field stayed still. On the
device, the top bar shows the age, the Settings/About page labels the result
as historical with field motion unverified, and after any invalidation or TTL
expiry the overlay is hidden and the user is prompted to re-solve.

## States

| State | Meaning | Position-dependent overlay |
|---|---|---|
| `NO_SOLUTION` | No successful solve exists for this adapter session (startup) | hidden |
| `SOLVING` | A new solve attempt is running; any previous solution is discarded | hidden |
| `FRESH` | Solved, geometry matched, no known invalidation, within TTL | shown (with age + unverified notice) |
| `STALE` | A previous solution exists but is no longer trusted (timeout, known motion, geometry/camera change, motion during solve) | hidden; prompt re-solve |
| `UNKNOWN` | Cannot establish validity: no image binding, mapping/provider unavailable, or image identity unavailable | hidden or refused; prompt re-solve / retry |
| `FAILED` | The latest solve attempt failed or was cancelled | hidden; old labels never reappear |

### Transitions

```text
NO_SOLUTION --solve start--> SOLVING
FAILED / STALE / UNKNOWN --solve start--> SOLVING   (old solution cleared)
SOLVING --success + binding + no event--> FRESH
SOLVING --success but motion/geometry event during solve--> STALE
SOLVING --success but binding missing--> UNKNOWN
SOLVING --failure/cancel--> FAILED
FRESH --TTL expiry--> STALE (validity_timeout)
FRESH --camera switched--> STALE (camera_changed)
FRESH --camera disconnected--> STALE (camera_disconnected)
FRESH --Binning / ColourSpace / OutputFormat changed--> STALE (geometry_changed)
FRESH --GoTo / jog / stop / Sync / Tracking changed--> STALE (mount_*)
FRESH --frame geometry key mismatch--> STALE (geometry_changed)
FRESH --mapping/provider unavailable on request--> UNKNOWN (only that request; tracker stays FRESH) and overlay refused
STALE / UNKNOWN / FAILED --new solve start--> SOLVING
```

Important details:

- A new solve start bumps the device overlay request epoch. A late
  `sky.annotation.targets` response that started before the new solve is
  dropped on the device and can never resurrect old labels. The adapter's
  validity tracker discards the previous solution/mapping on solve start;
  the Observing extension additionally clears its own calibration.
- A solve that succeeds after a known motion/geometry event is `STALE`, not
  `FRESH`.
- A completion for a different `solution_id` than the pending start is
  ignored.
- Once `STALE` because geometry changed, the state does not silently return to
  `FRESH`; a new solve is required.
- Timeout/transport failures do not write a newer state over an older one:
  the firmware checks the overlay epoch after every USB request and keeps
  non-fresh validity out of the overlay path.

## Solution fields

Both `annotation.identify.status` and `sky.annotation.targets` include a
`validity` snapshot with:

- `state`, `reason` / `invalidated_reason`
- `solution_id`, `solved_at_utc`, `age_seconds`, `ttl_seconds`,
  `expires_in_seconds`
- `image_identity`, `geometry_key`
- `mapping_source` (for example `SharpCap Identify (annotation)`)
- `field_motion_verified` (always `false`), `trust_basis`
- `usable_for_overlay`, `historical`

`solution_geometry_key` hashes camera_id, width, height, bit_depth,
colour_space, binning and crop. Orientation and mirror are excluded because
they are mapping properties evaluated per overlay request via the provider
calibration binding; a mapping mismatch still refuses that overlay response.

## Reliably detectable events

- Camera switch (`camera_changed`) and camera disconnect (`camera_disconnected`).
- ROI / Binning / ColourSpace / OutputFormat changes through
  `camera.set` (`geometry_changed`). Exposure/Gain changes do not invalidate
  geometry.
- Known mount motion commands issued through this Control adapter: GoTo, jog
  start, stop, Sync, and an actual Tracking state change (`mount_goto`,
  `mount_jog`, `mount_stop`, `mount_sync`, `mount_tracking_changed`). These
  are conservative: a stop while already idle also invalidates.
- New solve start, solve failure/cancellation, and a stale/mismatched job id.
- Frame identity / geometry mismatch against the binding captured at solve
  start (checked on each overlay/status request).
- Short validity timeout (90 s) and camera disconnect detected while reading
  the current frame.
- Preview freshness: last valid USB payload time, last genuinely different
  frame identity (`X-Frame-End-Utc`), camera exposure (`X-Exposure-Ms`), and
  the host-computed `X-Live-State` (`live` / `waiting` / `stalled`).

## Remaining limitations (not solved by this model)

- **Manual telescope movement without encoders** (for example hand-moving a
  Dob or releasing tracking) cannot be observed. It is caught only by the
  short TTL or a later known invalidation, never immediately. This model does
  not claim to solve unobservable manual motion.
- **Mount actions performed outside TouchUI** (hand controller, SharpCap UI,
  another client) are not seen as mount commands. Only frame-geometry checks,
  camera events, provider mapping failures and TTL apply.
- A solution that is still inside the TTL is **not** "star field verified
  stationary"; it is only "recent, geometry-matched and not known-invalid".
- Orientation/mirror are not part of the solve-validity geometry key; they are
  guarded per overlay request.
- Preview freshness uses host read-only metadata and source timestamps when
  available. It deliberately does not display a precise end-to-end latency
  when the true capture/transfer time cannot be established. Long exposures
  report `WAITING`, not frozen; only sustained lack of new frames or a host
  `stalled` state reports `STALLED`, and a silent USB link reports `UNKNOWN`
  rather than a false freeze.
- The optical axis defaults to the image frame centre. Phase 06 calibration
  will replace that frame-coordinate seam; calibration itself is not
  implemented here.

## Verification status

Automated CPython tests cover all state transitions, TTL expiry, geometry
mismatch, known camera/mount events, late/mismatched solve completion,
out-of-order/stale overlay gating and adapter wiring (`tests/test_solve_validity.py`,
`tests/test_sky_overlay.py`, `tests/test_control_preview.py`). Firmware pure-C
host tests cover the unified coordinate transform, smart overlay layout and
preview freshness model (`firmware/host_tests/` via
`tests/test_finder_ui_phase04.py`). Real-sky/real-mount behavior (manual
movement, driver timing, external SharpCap actions) and visual acceptance on
the physical display remain unverified until field-tested.
