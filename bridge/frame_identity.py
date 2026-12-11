"""Pure helpers separating acquisition identity from presentation identity.

A displayed-frame wrapper can be re-issued by SharpCap on every call while the
underlying exposure is unchanged.  ``frame_index`` is therefore not a source
frame counter.  Source identity is built from the stable acquisition metadata
(camera + end timestamp + sensor geometry/format); presentation identity adds
the display and render settings that can require a fresh JPEG even when no new
exposure arrived.

The source-state helper deliberately does not use image content or
``frame_index``.  It distinguishes a normal long-exposure wait from an
unconfirmed or stalled identity using the exposure time, the producer poll
interval, and a bounded grace period.
"""
import json


SOURCE_FIELDS = ('camera', 'frame_end_utc', 'width', 'height', 'bit_depth',
                 'effective_bit_depth', 'colour_space', 'binning', 'crop')
PRESENTATION_FIELDS = ('camera', 'width', 'height', 'bit_depth', 'effective_bit_depth',
                       'colour_space', 'binning', 'crop', 'frame_flags')

SOURCE_STATE_LIVE = 'live'
SOURCE_STATE_WAITING = 'waiting'
SOURCE_STATE_STALLED = 'stalled'
SOURCE_STATE_IDENTITY_UNAVAILABLE = 'identity_unavailable'
SOURCE_STATE_EXPOSURE_UNKNOWN = 'exposure_unknown'
SOURCE_STATE_PENDING = 'pending'

# A camera whose exposure is unknown cannot be judged against a short poll
# interval.  Wait a bounded 30 s before calling it stalled; a known 30 s
# exposure gets a 90 s threshold instead of the old 10 s false-positive cap.
UNKNOWN_EXPOSURE_STALE_AFTER_SECONDS = 30.0
MAX_STALE_AFTER_SECONDS = 120.0

# A source that has not produced a second acquisition yet has no measured
# cadence.  A short exposure is not proof that frames arrive within 2.5 s:
# simulators and networked cameras can take seconds per frame.  Until one real
# interval is measured, use a conservative startup window instead.
STARTUP_STALE_AFTER_SECONDS = 15.0
# One unusually slow frame (a solver, a network hiccup) must not keep the
# learned cadence permanently large.
MAX_OBSERVED_INTERVAL_SECONDS = 10.0


def canonical(value):
    """Stable JSON text for comparison; never depends on dict insertion order."""
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def source_identity(frame):
    """Return (identity, quality) for one acquisition.

    A missing end timestamp yields ``(None, 'missing')``.  The adapter/Gateway
    must not invent a new acquisition from a call counter in that case.
    """
    timestamp = str((frame or {}).get('frame_end_utc') or '')
    if not timestamp:
        return None, 'missing'
    identity = {name: (frame or {}).get(name) for name in SOURCE_FIELDS}
    return identity, 'timestamp'


def presentation_identity(frame, render_spec=None):
    """Display/geometry/render identity, deliberately excluding frame time."""
    identity = {name: (frame or {}).get(name) for name in PRESENTATION_FIELDS}
    identity['display_levels'] = (frame or {}).get('display_levels') or {}
    if render_spec is not None:
        identity['render_spec'] = list(render_spec)
    return identity


def cache_identity(source, presentation):
    """The adapter cache key: source change OR presentation change invalidates."""
    return [source, presentation]


def source_timing(exposure_ms=None, poll_interval=0.0, observed_interval=None,
                  startup_grace=False):
    """Return the wait/fault thresholds for one source configuration.

    Known exposure: expected interval = max(exposure, poll interval, measured
    frame cadence).  A camera can legitimately deliver frames slower than its
    exposure (network download, driver scheduling, simulators), so a measured
    cadence widens the stall window.  A single very slow sample is capped so it
    cannot dominate forever.  Before the first measured interval the exposure
    alone is not evidence of a fast cadence, so ``startup_grace`` opens a
    conservative window.  The stall threshold is capped at 120 s only to keep a
    pathological configuration bounded.

    Unknown exposure: expected interval is unknown; the state is
    ``exposure_unknown`` for a bounded 30 s (or three measured intervals, if
    that is longer), then ``stalled``.
    """
    try:
        exposure = max(0.0, float(exposure_ms or 0) / 1000.0)
    except (TypeError, ValueError):
        exposure = 0.0
    try:
        interval = max(0.001, float(poll_interval or 0.0))
    except (TypeError, ValueError):
        interval = 0.001
    observed = None
    if observed_interval is not None:
        try:
            observed = max(0.0, float(observed_interval))
        except (TypeError, ValueError):
            observed = None
        if observed is not None:
            observed = min(observed, MAX_OBSERVED_INTERVAL_SECONDS)
    observed_ms = None if observed is None else round(observed * 1000, 1)
    if exposure <= 0:
        stale_after = UNKNOWN_EXPOSURE_STALE_AFTER_SECONDS
        if observed is not None:
            stale_after = max(stale_after, 3.0 * observed)
        stale_after = min(MAX_STALE_AFTER_SECONDS, stale_after)
        return {'known': False,
                'expected_interval_ms': None,
                'stale_after_ms': round(stale_after * 1000, 1),
                'expected_interval_seconds': None,
                'stale_after_seconds': stale_after,
                'observed_interval_ms': observed_ms}
    expected = max(exposure, interval, 0.0 if observed is None else observed)
    floor = STARTUP_STALE_AFTER_SECONDS if startup_grace else 2.5
    stale_after = min(MAX_STALE_AFTER_SECONDS, max(floor, 3.0 * expected))
    return {'known': True,
            'expected_interval_ms': round(expected * 1000, 1),
            'stale_after_ms': round(stale_after * 1000, 1),
            'expected_interval_seconds': expected,
            'stale_after_seconds': stale_after,
            'observed_interval_ms': observed_ms}


def classify_source(quality, age_seconds, exposure_ms=None, poll_interval=0.0,
                    observed_interval=None, startup_grace=False):
    """Classify a source identity without treating a long exposure as a fault.

    ``quality`` is the adapter's ``source_identity_quality``:
    ``timestamp``, ``duplicate``, ``rollback`` or ``missing``.
    ``age_seconds`` is the time since the Bridge last observed a new source
    identity, not the image's exposure age.  ``observed_interval`` is the
    measured cadence between recent new acquisitions; it widens the window for
    cameras that legitimately deliver slower than their exposure setting.
    """
    timing = source_timing(exposure_ms, poll_interval, observed_interval,
                           startup_grace)
    expected = timing['expected_interval_seconds']
    stale_after = timing['stale_after_seconds']
    if quality == 'missing':
        state = SOURCE_STATE_IDENTITY_UNAVAILABLE
    elif age_seconds is None:
        state = SOURCE_STATE_PENDING
    elif not timing['known']:
        state = (SOURCE_STATE_STALLED if age_seconds > stale_after
                 else SOURCE_STATE_EXPOSURE_UNKNOWN)
    elif age_seconds > stale_after:
        state = SOURCE_STATE_STALLED
    elif (quality == 'duplicate' and expected >= 0.5 and
          age_seconds > max(0.5 * expected, 2.0 * max(0.001, poll_interval or 0.0))):
        state = SOURCE_STATE_WAITING
    else:
        state = SOURCE_STATE_LIVE
    return {'state': state,
            'known': timing['known'],
            'expected_interval_ms': timing['expected_interval_ms'],
            'stale_after_ms': timing['stale_after_ms'],
            'observed_interval_ms': timing['observed_interval_ms']}
