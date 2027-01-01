"""Solve-result validity model for read-only overlay use.

The old overlay code only checked camera/resolution geometry: once a solve
succeeded, its WCS/MappingData was reused for as long as the camera geometry
looked identical.  That is unsafe for a manually moved telescope without
encoders: the star field can move while every camera property stays the same.

This module adds an explicit, conservative state machine:

    NO_SOLUTION -> SOLVING -> FRESH -> STALE
                         |        -> STALE (camera/geometry/mount/timeout)
                         +-> FAILED
                         +-> UNKNOWN (image binding or mapping unavailable)

``FRESH`` only means the geometry and known-motion checks passed and the
solution is inside a short time bound.  It does NOT mean the star field was
observed to be stationary; ``field_motion_verified`` is always False because
manual movement cannot be observed.  After the TTL, or on any known
invalidation event, the state becomes ``STALE`` and callers must hide
position-dependent overlays and ask for a new solve.

Pure Python (no SharpCap/.NET imports) so CPython tests cover every transition.
"""
import copy
import hashlib
import json
import math
import threading
import time

from bridge.core import BridgeError

STATE_NO_SOLUTION = 'NO_SOLUTION'
STATE_FRESH = 'FRESH'
STATE_STALE = 'STALE'
STATE_UNKNOWN = 'UNKNOWN'
STATE_SOLVING = 'SOLVING'
STATE_FAILED = 'FAILED'
STATES = (STATE_NO_SOLUTION, STATE_FRESH, STATE_STALE, STATE_UNKNOWN,
          STATE_SOLVING, STATE_FAILED)

# Conservative short validity window.  A tracking mount follows the sky and a
# manual Dob can move at any moment without any observable event; neither can
# be proven stationary by camera metadata alone.  Keep the window short and
# surface the age everywhere.
DEFAULT_TTL_SECONDS = 90.0

TRUST_BASIS = 'ttl_geometry_and_known_motion_events_only'


# Geometry that invalidates a solved image when changed.  Orientation and
# mirror are mapping properties computed per request (provider/WCS), not
# stable properties of the solved camera frame, so they are excluded here and
# remain covered by the calibration binding inside a single overlay request.
SOLUTION_GEOMETRY_FIELDS = ('camera_id', 'width', 'height', 'bit_depth',
                            'colour_space', 'binning', 'crop')


def frame_binding(frame, orientation_deg=None, mirror=None):
    """Create the binding object; frame is the adapter's scalar metadata."""
    if not isinstance(frame, dict) or not frame.get('frame_end_utc') or frame.get('frame_index') is None:
        raise BridgeError('no_frame', 'A displayed frame with identity is required')
    identity = [frame.get('camera'), int(frame['frame_index']), str(frame['frame_end_utc']),
                int(frame.get('width', 0)), int(frame.get('height', 0)),
                int(frame.get('bit_depth', 0)), str(frame.get('colour_space', '')),
                frame.get('binning')]
    frame_id = frame.get('frame_id') or json.dumps(identity, separators=(',', ':'), sort_keys=True)
    binding = {
        'image_id': frame_id, 'frame_id': frame_id,
        'camera_id': str(frame.get('camera', '')),
        'frame_index': int(frame['frame_index']),
        'frame_end_utc': str(frame['frame_end_utc']),
        'width': int(frame.get('width', 0)), 'height': int(frame.get('height', 0)),
        'bit_depth': int(frame.get('bit_depth', 0)),
        'colour_space': str(frame.get('colour_space', '')),
        'binning': frame.get('binning'),
        'crop': frame.get('crop') or [0, 0, int(frame.get('width', 0)), int(frame.get('height', 0))],
        'orientation_deg': None if orientation_deg is None else float(orientation_deg),
        'mirror': mirror,
    }
    return frame_id, binding


def solution_geometry_from_binding(binding):
    return {name: binding.get(name) for name in SOLUTION_GEOMETRY_FIELDS}


def solution_geometry_key(frame):
    """Stable camera/ROI/binning geometry key for solve validity."""
    _frame_id, binding = frame_binding(frame)
    geometry = solution_geometry_from_binding(binding)
    payload = json.dumps(geometry, sort_keys=True, separators=(',', ':'),
                         default=str)
    return 'solgeom-' + hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]


def binding_from_frame(frame, orientation_deg=None, mirror=None):
    """Capture the image identity and geometry binding for a solve start."""
    frame_id, binding = frame_binding(frame, orientation_deg, mirror)
    image_binding = copy.deepcopy(binding)
    geometry_key = solution_geometry_key(frame)
    return {'image_id': frame_id,
            'image_identity': image_binding,
            'geometry_key': geometry_key,
            'geometry': solution_geometry_from_binding(binding)}


def _utc_now(wall_clock):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(wall_clock()))


class SolveValidityTracker(object):
    """Thread-safe solve validity state (monotonic clock for ages)."""

    def __init__(self, ttl_seconds=DEFAULT_TTL_SECONDS, clock=time.monotonic,
                 wall_clock=time.time):
        self.ttl_seconds = float(ttl_seconds)
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._state = STATE_NO_SOLUTION
        self._reason = 'no_solution'
        self._solution = None
        self._pending_binding = None
        self._pending_motion_reason = None

    @property
    def state(self):
        with self._lock:
            self._expire_locked(self.clock())
            return self._state

    @property
    def solution_id(self):
        with self._lock:
            return None if self._solution is None else self._solution.get('solution_id')

    def solve_started(self, binding=None, solution_id=None):
        """A new solve attempt begins: the previous solution is invalidated."""
        with self._lock:
            self._state = STATE_SOLVING
            self._reason = None
            self._solution = None
            self._pending_binding = copy.deepcopy(binding) if isinstance(binding, dict) else None
            self._pending_solution_id = solution_id
            self._pending_motion_reason = None

    def invalidate(self, reason):
        """Record a known invalidation event (camera/geometry/mount/etc.)."""
        with self._lock:
            if self._state == STATE_FRESH and self._solution is not None:
                self._state = STATE_STALE
                self._reason = str(reason)
                self._solution['invalidated_reason'] = str(reason)
            elif self._state == STATE_SOLVING:
                # The in-flight solve saw a known motion/geometry event; do
                # not let its eventual result become FRESH.
                if self._pending_motion_reason is None:
                    self._pending_motion_reason = str(reason)

    def solve_succeeded(self, solution_id, mapping_source=None, solved_at_utc=None,
                        solved_monotonic=None):
        """Record a completed successful solve for the active attempt."""
        with self._lock:
            if self._state != STATE_SOLVING:
                return False
            pending_id = getattr(self, '_pending_solution_id', None)
            if pending_id is not None and str(solution_id) != str(pending_id):
                return False
            now = self.clock()
            solved_mono = now if solved_monotonic is None else float(solved_monotonic)
            if not math.isfinite(solved_mono):
                solved_mono = now
            binding = self._pending_binding
            image_identity = None
            geometry_key = None
            if isinstance(binding, dict):
                image_identity = copy.deepcopy(binding.get('image_identity'))
                geometry_key = binding.get('geometry_key')
            solution = {
                'solution_id': str(solution_id),
                'solved_at_utc': solved_at_utc or _utc_now(self.wall_clock),
                'solved_monotonic': solved_mono,
                'image_identity': image_identity,
                'geometry_key': geometry_key,
                'mapping_source': mapping_source,
                'invalidated_reason': None,
            }
            if self._pending_motion_reason is not None:
                solution['invalidated_reason'] = self._pending_motion_reason
                self._solution = solution
                self._state = STATE_STALE
                self._reason = self._pending_motion_reason
            elif image_identity is None or geometry_key is None:
                self._solution = solution
                self._state = STATE_UNKNOWN
                self._reason = 'image_identity_unavailable'
                solution['invalidated_reason'] = self._reason
            else:
                self._solution = solution
                self._state = STATE_FRESH
                self._reason = None
            self._pending_binding = None
            self._pending_motion_reason = None
            return True

    def solve_failed(self, reason='solve_failed'):
        """Record a failed/cancelled solve attempt; old solutions never revive."""
        with self._lock:
            if self._state != STATE_SOLVING:
                return False
            self._state = STATE_FAILED
            self._reason = str(reason or 'solve_failed')
            self._solution = None
            self._pending_binding = None
            self._pending_solution_id = None
            self._pending_motion_reason = None
            return True

    def note_mapping_source(self, source):
        with self._lock:
            if self._solution is not None and source:
                self._solution['mapping_source'] = str(source)

    def _expire_locked(self, now):
        if self._state != STATE_FRESH or self._solution is None:
            return
        age = now - self._solution['solved_monotonic']
        if age >= self.ttl_seconds:
            self._state = STATE_STALE
            self._reason = 'validity_timeout'
            self._solution['invalidated_reason'] = 'validity_timeout'

    def check(self, geometry_key=None, frame_id=None, now=None):
        """Validate geometry/time and return the public snapshot.

        ``frame_id`` is accepted for diagnostics; live exposures advance the
        frame id every frame, so only the stable geometry key can invalidate.
        """
        with self._lock:
            now = self.clock() if now is None else float(now)
            if (self._state == STATE_FRESH and self._solution is not None and
                    geometry_key is not None and
                    geometry_key != self._solution.get('geometry_key')):
                self._state = STATE_STALE
                self._reason = 'geometry_changed'
                self._solution['invalidated_reason'] = 'geometry_changed'
            self._expire_locked(now)
            return self._snapshot_locked(now)

    def snapshot(self, now=None):
        with self._lock:
            now = self.clock() if now is None else float(now)
            self._expire_locked(now)
            return self._snapshot_locked(now)

    def _snapshot_locked(self, now):
        solution = self._solution
        age = None
        expires_in = None
        if solution is not None and solution.get('solved_monotonic') is not None:
            age = max(0.0, now - float(solution['solved_monotonic']))
            expires_in = max(0.0, self.ttl_seconds - age)
        state = self._state
        reason = self._reason
        usable = state == STATE_FRESH
        historical = solution is not None and state != STATE_FRESH
        return {
            'state': state,
            'reason': reason,
            'solution_id': solution.get('solution_id') if solution else None,
            'solved_at_utc': solution.get('solved_at_utc') if solution else None,
            'age_seconds': None if age is None else round(age, 3),
            'ttl_seconds': self.ttl_seconds,
            'expires_in_seconds': None if expires_in is None else round(expires_in, 3),
            'image_identity': copy.deepcopy(solution.get('image_identity')) if solution else None,
            'geometry_key': solution.get('geometry_key') if solution else None,
            'mapping_source': solution.get('mapping_source') if solution else None,
            # Manual mounts have no observable motion state.  Never claim the
            # star field was verified stationary just because the TTL passed.
            'field_motion_verified': False,
            'trust_basis': TRUST_BASIS,
            'usable_for_overlay': usable,
            'historical': historical,
            'invalidated_reason': (solution.get('invalidated_reason') if solution else None),
        }


# ---------------------------------------------------------------------------
# Phase 14R5 (R12): read-only mount motion observation
# ---------------------------------------------------------------------------
MOUNT_IDENTITY_FIELDS = ('mount_name', 'driver_name', 'driver_description',
                         'driver_info', 'driver_version', 'ascom_type',
                         'mount_object_id', 'ascom_object_id')


def observe_mount_snapshot(snapshot):
    """Normalize a read-only ``read_mount_snapshot`` payload.

    Missing/unreadable fields stay ``None``/False (unknown); they are never
    guessed as False/stationary.  No mount command is issued here.
    """
    if not isinstance(snapshot, dict):
        return {'readable': False, 'selected': False, 'identity_key': None,
                'connected': None, 'connected_readable': False,
                'disconnected_confirmed': False,
                'slewing': None, 'slewing_readable': False,
                'tracking': None, 'tracking_readable': False}
    identity = snapshot.get('identity') if isinstance(snapshot.get('identity'), dict) else {}
    connection = snapshot.get('connection') if isinstance(snapshot.get('connection'), dict) else {}
    state = snapshot.get('state') if isinstance(snapshot.get('state'), dict) else {}
    selected = bool(snapshot.get('selected'))

    def flag(key, readable_key):
        if readable_key in connection:
            readable = bool(connection.get(readable_key))
            value = connection.get(key)
            if readable and value is not None:
                return bool(value), True
            return None, readable
        if key in state and isinstance(state.get(key), bool):
            return bool(state.get(key)), True
        return None, False

    connected, connected_ok = flag('connected', 'connected_readable')
    # read_mount_snapshot exposes confirmed connection booleans; prefer them
    # for disconnect because individual property reads can be partial.
    disconnected_confirmed = bool(connection.get('disconnected_confirmed'))
    if disconnected_confirmed:
        connected, connected_ok = False, True
    slewing, slewing_ok = flag('slewing', 'slewing_readable')
    tracking, tracking_ok = flag('tracking', 'tracking_readable')
    identity_key = None
    if identity:
        identity_key = tuple(identity.get(name) for name in MOUNT_IDENTITY_FIELDS)
    return {
        'readable': True,
        'selected': selected,
        'identity_key': identity_key,
        'connected': connected,
        'connected_readable': connected_ok,
        'disconnected_confirmed': disconnected_confirmed,
        'slewing': slewing,
        'slewing_readable': slewing_ok,
        'tracking': tracking,
        'tracking_readable': tracking_ok,
    }


def external_motion_invalidation(observation, baseline=None):
    """Return a conservative reason when a read-only mount observation shows
    external movement/disconnect/replacement, else None.

    Unreadable flags never produce an inference; the host TTL and board-side
    expiry still bound an unobservable manual move.
    """
    if not isinstance(observation, dict) or not observation.get('readable'):
        return None
    base = baseline if isinstance(baseline, dict) and baseline.get('readable') else None
    if base is not None and base.get('selected'):
        if not observation.get('selected'):
            return 'mount_disconnected'
        if observation.get('identity_key') != base.get('identity_key'):
            return 'mount_changed'
        if observation.get('disconnected_confirmed'):
            return 'mount_disconnected'
        if observation.get('connected_readable') and observation.get('connected') is False:
            return 'mount_disconnected'
    if observation.get('slewing_readable') and observation.get('slewing') is True:
        return 'mount_motion_observed'
    if (base is not None and base.get('selected') and
            base.get('tracking_readable') and observation.get('tracking_readable') and
            base.get('tracking') != observation.get('tracking')):
        return 'mount_tracking_changed'
    return None
