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


def source_timing(exposure_ms=None, poll_interval=0.0):
    """Return the wait/fault thresholds for one source configuration.

    Known exposure: expected interval = max(exposure, poll interval), stall
    after three expected intervals.  The old 10 s ceiling is deliberately
    removed: a normal 15 s or 30 s exposure would otherwise be reported as a
    fault while it is still exposing.  The threshold is capped at 120 s only
    to keep a pathological configuration bounded.

    Unknown exposure: expected interval is unknown; the state is
    ``exposure_unknown`` for a bounded 30 s, then ``stalled``.  This is an
    explicit uncertainty state, not a claim that the camera is healthy or
    broken.
    """
    try:
        exposure = max(0.0, float(exposure_ms or 0) / 1000.0)
    except (TypeError, ValueError):
        exposure = 0.0
    try:
        interval = max(0.001, float(poll_interval or 0.0))
    except (TypeError, ValueError):
        interval = 0.001
    if exposure <= 0:
        return {'known': False,
                'expected_interval_ms': None,
                'stale_after_ms': round(UNKNOWN_EXPOSURE_STALE_AFTER_SECONDS * 1000, 1),
                'expected_interval_seconds': None,
                'stale_after_seconds': UNKNOWN_EXPOSURE_STALE_AFTER_SECONDS}
    expected = max(exposure, interval)
    stale_after = min(MAX_STALE_AFTER_SECONDS, max(2.5, 3.0 * expected))
    return {'known': True,
            'expected_interval_ms': round(expected * 1000, 1),
            'stale_after_ms': round(stale_after * 1000, 1),
            'expected_interval_seconds': expected,
            'stale_after_seconds': stale_after}


def classify_source(quality, age_seconds, exposure_ms=None, poll_interval=0.0):
    """Classify a source identity without treating a long exposure as a fault.

    ``quality`` is the adapter's ``source_identity_quality``:
    ``timestamp``, ``duplicate``, ``rollback`` or ``missing``.
    ``age_seconds`` is the time since the Bridge last observed a new source
    identity, not the image's exposure age.
    """
    timing = source_timing(exposure_ms, poll_interval)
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
            'stale_after_ms': timing['stale_after_ms']}
