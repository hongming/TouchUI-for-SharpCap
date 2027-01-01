"""Control-only SharpCap adapter used by the default Control entry.

This module has no Observing, preview, frame-production or browser-annotation
implementation. The experimental Observing adapter lives separately in
bridge.sharpcap and is loaded only by manual entry; the default Control entry
uses only this adapter.
Import it inside SharpCap's embedded scripting runtime.
"""
import copy
import math
import os
import threading
import time
import traceback
import importlib
import json
import sys

from System import Action
# Hot reload of an already loaded adapter must refresh the shared command
# allowlist module too; otherwise CONTROL_ADAPTER_COMMANDS stays stale in
# SharpCap's IronPython runtime while this module registers new handlers.
if 'bridge.control_api' in sys.modules:
    importlib.reload(sys.modules['bridge.control_api'])
from bridge.capture import CaptureController, parse_output_format
from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
from bridge.control_preview import ControlPreviewController
from bridge.controls import control_metadata, read_capture_area, write_control
from bridge.core import BridgeError
from bridge.focuser import FocuserController
from bridge.livestack import LiveStackController
from bridge.mount import (MountController, finder_mount_signature,
                          mount_sync_prerequisites, read_mount_snapshot,
                          selected_mount)
from bridge.solve import SolveController, native_identify_start
from bridge.solve_validity import (SolveValidityTracker, binding_from_frame,
                                   external_motion_invalidation,
                                   observe_mount_snapshot, solution_geometry_key)
from bridge.sharpcap_features import SharpCapFeatureController
from bridge.eyepiece_fov import (AngularScaleCache, SCALE_SOLVED,
                                 angular_scale_cache_key,
                                 angular_separation_deg,
                                 build_angular_scale_response,
                                 build_fov_response, pixel_to_world,
                                 wcs_values)
from bridge.optics_profiles import (OpticsProfileError, OpticsProfileStore,
                                    default_config_path, geometry_from_frame,
                                    wire_describe)
from bridge.target_lock import (build_target_resolve_response,
                                parse_resolve_params)
from bridge.solve_assist import SolveAssistController, exposure_matches
from bridge.thermal import read_thermal_status, set_cooler_on, set_target_temperature
from bridge import finder_stop, finder_sync
from bridge.main_axis import (ALLOWED_MAPPING_SOURCE, ALLOWED_WCS_SOURCE,
                              SYNC_UNAVAILABLE_MESSAGE as MAIN_AXIS_UNAVAILABLE,
                              adapt_sharpcap_provider_header,
                              main_axis_calibration_digest,
                              normalize_wcs_header,
                              resolve_main_axis_j2000)

# Delivery marker for the Control-only adapter build.
ADAPTER_BUILD = 'touchui-adapter-20261225d'

# Phase 15E confirm recheck tolerances.  Real SharpCap Test Camera provider
# reads showed CRVAL1 jitter of a few microdegrees (~0.01 arcsec) between
# identical same-solve reads while the CD matrix and CRPIX stayed constant.
# These tolerances accept only immaterial numeric jitter; material WCS,
# mapping-evidence, calibration or coordinate changes are still rejected.
FINDER_SYNC_RECHECK_SKY_ARCSEC = 0.5
FINDER_SYNC_RECHECK_CD_DEG = 1e-9
FINDER_SYNC_RECHECK_CRPIX_PX = 1e-3
FINDER_SYNC_RECHECK_EVIDENCE_PX = 0.05


def _finder_sync_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _finder_sync_wcs_equivalent(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict):
        return left == right
    if set(left) != set(right):
        return False
    for key in left:
        if key in ('CRVAL1', 'CRVAL2'):
            continue
        if key in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2'):
            a = _finder_sync_number(left[key])
            b = _finder_sync_number(right[key])
            if a is None or b is None or abs(a - b) > FINDER_SYNC_RECHECK_CD_DEG:
                return False
        elif key in ('CRPIX1', 'CRPIX2'):
            a = _finder_sync_number(left[key])
            b = _finder_sync_number(right[key])
            if (a is None or b is None or
                    abs(a - b) > FINDER_SYNC_RECHECK_CRPIX_PX):
                return False
        elif left[key] != right[key]:
            return False
    values = []
    for key in ('CRVAL1', 'CRVAL2'):
        a = _finder_sync_number(left.get(key))
        b = _finder_sync_number(right.get(key))
        if a is None or b is None:
            return False
        values.append((a, b))
    separation = angular_separation_deg(
        values[0][0], values[1][0], values[0][1], values[1][1]) * 3600.0
    return separation <= FINDER_SYNC_RECHECK_SKY_ARCSEC


def _finder_sync_evidence_equivalent(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict):
        return left == right
    if set(left) != set(right):
        return False
    for key in left:
        if key == 'points':
            continue
        if left[key] != right[key]:
            return False
    left_points = left.get('points')
    right_points = right.get('points')
    if not isinstance(left_points, list) or not isinstance(right_points, list):
        return left_points == right_points
    if len(left_points) != len(right_points):
        return False
    for old_point, new_point in zip(left_points, right_points):
        if not isinstance(old_point, dict) or not isinstance(new_point, dict):
            return old_point == new_point
        if set(old_point) != set(new_point):
            return False
        for key in ('x', 'y'):
            a = _finder_sync_number(old_point.get(key))
            b = _finder_sync_number(new_point.get(key))
            if a is None or b is None or abs(a - b) > 1e-6:
                return False
        for key in ('mapped_x', 'mapped_y'):
            a = _finder_sync_number(old_point.get(key))
            b = _finder_sync_number(new_point.get(key))
            if (a is None or b is None or
                    abs(a - b) > FINDER_SYNC_RECHECK_EVIDENCE_PX):
                return False
        ra_a = _finder_sync_number(old_point.get('ra_deg'))
        dec_a = _finder_sync_number(old_point.get('dec_deg'))
        ra_b = _finder_sync_number(new_point.get('ra_deg'))
        dec_b = _finder_sync_number(new_point.get('dec_deg'))
        if None in (ra_a, dec_a, ra_b, dec_b):
            return False
        separation = angular_separation_deg(
            ra_a, dec_a, ra_b, dec_b) * 3600.0
        if separation > FINDER_SYNC_RECHECK_SKY_ARCSEC:
            return False
        for key in old_point:
            if key in ('x', 'y', 'ra_deg', 'dec_deg',
                       'mapped_x', 'mapped_y'):
                continue
            if old_point[key] != new_point[key]:
                return False
    return True


def _finder_sync_binding_equivalent(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict):
        return left == right
    if set(left) != set(right):
        return False
    for key in left:
        if key == 'normalized_wcs':
            if not _finder_sync_wcs_equivalent(left[key], right[key]):
                return False
        elif key == 'mapping_evidence':
            if not _finder_sync_evidence_equivalent(left[key], right[key]):
                return False
        elif left[key] != right[key]:
            return False
    return True

def describe_type(kind, depth=0, seen=None):
    seen = set() if seen is None else seen
    name = str(kind)
    if name in seen:
        return {'type': name}
    seen.add(name)
    result = {'type': name,
              'properties': [{'name': p.Name, 'type': str(p.PropertyType),
                              'can_read': bool(p.CanRead), 'can_write': bool(p.CanWrite)}
                             for p in kind.GetProperties()],
              'fields': [{'name': f.Name, 'type': str(f.FieldType)} for f in kind.GetFields()],
              'methods': [str(m) for m in kind.GetMethods() if not m.IsSpecialName],
              'interfaces': [str(i) for i in kind.GetInterfaces()]}
    if depth < 2:
        children = []
        candidates = [p.PropertyType for p in kind.GetProperties()]
        candidates += [f.FieldType for f in kind.GetFields()]
        for child in candidates:
            if str(child).startswith('SharpCap.') and str(child) not in seen:
                children.append(describe_type(child, depth + 1, seen))
        result['children'] = children
    return result


class SharpCapControlAdapter(object):
    name = 'sharpcap-experimental'
    ADAPTER_BUILD = ADAPTER_BUILD
    allowed_commands = CONTROL_ALLOWED_COMMANDS

    def __init__(self, application, artifact_directory=None, sim_finder_stop=None):
        self.application = application
        self.artifact_directory = artifact_directory
        self.adapter_build = self.ADAPTER_BUILD
        # Phase 15B: finder.stop is closed unless the caller explicitly
        # supplies an exact simulation device/session binding.  The normal
        # SharpCap entry point and production Gateway never do.
        self._finder_stop_binding = None
        if sim_finder_stop is not None:
            if (not isinstance(sim_finder_stop, dict) or
                    set(sim_finder_stop) != set(('device_id', 'session_id'))):
                raise ValueError('sim_finder_stop needs exact device_id and session_id')
            try:
                self._finder_stop_binding = {
                    'device_id': finder_stop.validate_device_id(
                        sim_finder_stop.get('device_id')),
                    'session_id': finder_stop.validate_session_id(
                        sim_finder_stop.get('session_id')),
                }
            except finder_stop.FinderStopProtocolError as error:
                raise ValueError(str(error))
        self._finder_intent_lock = threading.Lock()
        self._finder_write_generation = 0
        self._finder_stop_serial = 0
        # Phase 15E: host-owned one-time intents exist only with the explicit
        # simulation binding.  Production adapter keeps the handlers closed.
        self._finder_sync_authority = (
            finder_sync.FinderSyncAuthority(self._finder_stop_binding)
            if self._finder_stop_binding is not None else None)
        self._finder_sync_optics_generation = 0
        self._finder_sync_mount_generation = 0
        self._finder_sync_mount_seen = None
        # Set when the last priority STOP did not confirm stopped; Sync is
        # refused until a later explicit STOP confirms stopped.
        self._finder_stop_unconfirmed = None
        self._identify_axis_meta = None
        # Legacy Phase 15B hook retained for STOP unit coverage; STOP cancels
        # any pending Sync placeholder as well as authority intents.
        self._pending_finder_sync = None
        # Lock order: solves.lock (admission/solve/control/reload) is always
        # taken before preview_lock (serialized native save/export resource).
        self.preview_lock = threading.Lock()
        # Set while a manual-move command is being dispatched.
        self.control_priority = threading.Event()
        self.capture = CaptureController(application, self.invoke, trace=self.trace_solve)
        self.solves = SolveController(application, self.invoke, self.read_snapshot,
                                      trace=self.trace_solve, extra_busy=self.capture.busy)
        self.identify = SolveController(application, self.invoke, self.read_snapshot,
                                        trace=self.trace_solve, starter=native_identify_start,
                                        require_test_camera=False, require_no_mount=False,
                                        extra_busy=self.capture.busy)
        self.mount = MountController(application, self.invoke, trace=self.trace_solve)
        self.focuser = FocuserController(application)
        self.livestack = LiveStackController(application)
        self.features = SharpCapFeatureController(application, self.invoke, trace=self.trace_solve)
        self.solution_validity = SolveValidityTracker()
        self._solution_mount_baseline = None
        optics_path = default_config_path()
        if not optics_path:
            base = artifact_directory or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            optics_path = os.path.join(base, 'optics_profiles.json')
        self.optics_store = OpticsProfileStore(optics_path)
        # Phase 07R: last WCS-verified pixel angular scale, bound to geometry/profile.
        self.angular_scale_cache = AngularScaleCache()
        # Phase 09: whole temporary-exposure Solve Assist transaction.
        self.solve_assist = SolveAssistController(self)
        self.control_preview = ControlPreviewController(self)
        try:
            self.control_preview.start_prewarm()
        except Exception:
            pass
        self.command_handlers = {
            'sharpcap.annotation.start': self.sharpcap_annotation_start,
            'sharpcap.annotation.status': self.sharpcap_annotation_status,
            'sharpcap.annotation.stop': self.sharpcap_annotation_stop,
            'sharpcap.reticule.set': self.sharpcap_reticule_set,
            'sharpcap.reticule.status': self.sharpcap_reticule_status,
            'solve.assist.start': self.solve_assist_start,
            'solve.assist.status': self.solve_assist_status,
            'solve.assist.cancel': self.solve_assist_cancel,
            'annotation.identify.start': self.annotation_identify_start,
            'annotation.identify.status': self.annotation_identify_status,
            'sky.annotation.targets': self.sky_annotation_targets,
            'sky.target.resolve': self.sky_target_resolve,
            'catalog.query': self.catalog_query,
            'camera.capture.cancel': self.camera_capture_cancel,
            'camera.capture.status': self.camera_capture_status,
            'camera.capture.still': self.camera_capture_still,
            'camera.format.set': self.set_format,
            'camera.list': self.camera_list,
            'camera.output_format.set': self.set_output_format,
            'camera.recording.start': self.camera_recording_start,
            'camera.recording.stop': self.camera_recording_stop,
            'camera.save_viewed': self.save_viewed,
            'camera.select': self.camera_select,
            'camera.thermal.set': self.camera_thermal_set,
            'camera.thermal.status': self.camera_thermal_status,
            'display.get': self.display_get,
            'display.stretch': self.display_stretch,
            'focuser.move': self.focuser_move,
            'focuser.status': self.focuser_status,
            'focuser.stop': self.focuser_stop,
            'livestack.action': self.livestack_action,
            'livestack.save': self.livestack_save,
            'livestack.status': self.livestack_status,
            'display.set': self.display_set,
            'display.zoom.set': self.display_zoom_set,
            'live_preview.frame': self._live_preview_frame,
            'live_preview.start': self._live_preview_start,
            'live_preview.status': self._live_preview_status,
            'live_preview.stop': self._live_preview_stop,
            'mount.status': self._mount_status_finder_observed,
            'mount.list': self.mount.list_mounts,
            'mount.goto': self._mount_goto,
            'mount.stop': self._mount_stop,
            'mount.sync': self._mount_sync,
            'mount.tracking.set': self._mount_tracking_set,
            'mount.jog.rates': self.mount.jog_rates,
            'mount.jog.start': self._jog_start_priority,
            'mount.jog.status': self.mount.jog_status,
            'mount.jog.heartbeat': self.mount.jog_heartbeat,
            'mount.jog.stop': self.mount.jog_stop,
            'optics.angular_scale': self.optics_angular_scale,
            'optics.calibration.reset': self.optics_calibration_reset,
            'optics.calibration.save': self.optics_calibration_save,
            'optics.eyepiece.select': self.optics_eyepiece_select,
            'optics.fov': self.optics_fov,
            'optics.profile.select': self.optics_profile_select,
            'optics.profiles': self.optics_profiles,
            'scope.keep_awake.set': self.scope_keep_awake_set,
            'scope.live_view.restore': self.scope_live_view_restore,
            'scope.night_mode.set': self.scope_night_mode_set,
            'scope.status': self.scope_status,
            'scope.target_name.set': self.scope_target_name_set,
        }
        if self._finder_stop_binding is not None:
            self.command_handlers[finder_stop.FINDER_STOP_COMMAND] = self._finder_stop
            self.command_handlers[finder_sync.FINDER_SYNC_PREPARE_COMMAND] = \
                self._finder_sync_prepare
            self.command_handlers[finder_sync.FINDER_SYNC_CONFIRM_COMMAND] = \
                self._finder_sync_confirm
            self.command_handlers[finder_sync.FINDER_SYNC_CANCEL_COMMAND] = \
                self._finder_sync_cancel
            self.command_handlers[finder_sync.FINDER_SYNC_STATUS_COMMAND] = \
                self._finder_sync_status
            expected_handlers = tuple(CONTROL_ADAPTER_COMMANDS) + (
                finder_stop.FINDER_STOP_COMMAND,) + tuple(
                    sorted(finder_sync.FINDER_SYNC_COMMANDS))
        else:
            expected_handlers = CONTROL_ADAPTER_COMMANDS
        if sorted(self.command_handlers) != sorted(expected_handlers):
            raise RuntimeError('Control adapter command registration mismatch')

    def finder_stop_simulation_binding(self):
        """Return the exact simulation STOP binding, or None when closed."""
        if self._finder_stop_binding is None:
            return None
        return dict(self._finder_stop_binding)

    def finder_sync_simulation_binding(self):
        """Return the simulation Sync binding, or None when closed."""
        if self._finder_sync_authority is None:
            return None
        return {
            'device_id': self._finder_sync_authority.device_id,
            'session_id': self._finder_sync_authority.session_id,
        }

    @property
    def finder_write_generation(self):
        authority = getattr(self, '_finder_sync_authority', None)
        if authority is not None:
            return authority.current_generation
        with self._finder_intent_lock:
            return self._finder_write_generation

    def _register_pending_finder_sync(self, pending):
        """Legacy Phase 15B hook: STOP cancels any pending Finder Sync."""
        with self._finder_intent_lock:
            self._pending_finder_sync = pending
            authority = getattr(self, '_finder_sync_authority', None)
            return authority.current_generation if authority is not None \
                else self._finder_write_generation

    def _invalidate_finder_intents(self, reason, stop=True):
        """Advance control generation and cancel unsubmitted Finder intents."""
        legacy_cancelled = False
        legacy_callback = None
        with self._finder_intent_lock:
            pending = self._pending_finder_sync
            self._pending_finder_sync = None
            if pending is not None:
                legacy_cancelled = True
                if isinstance(pending, dict):
                    pending['cancelled'] = True
                    pending['cancel_reason'] = reason
                    callback = pending.get('cancel')
                    if callable(callback):
                        legacy_callback = callback
            authority = getattr(self, '_finder_sync_authority', None)
            if authority is None:
                self._finder_write_generation += 1
                if stop:
                    self._finder_stop_serial += 1
                generation = self._finder_write_generation
                stop_serial = self._finder_stop_serial
                cancelled_intents = 0
                submitted = 0
            else:
                summary = authority.invalidate(reason, stop=stop)
                generation = summary['write_generation']
                stop_serial = summary['stop_serial']
                cancelled_intents = summary['cancelled']
                submitted = summary['submitted_not_revoked']
                self._finder_write_generation = generation
                self._finder_stop_serial = stop_serial
        if legacy_callback is not None:
            try:
                legacy_callback()
            except Exception:
                pass
        return {
            'write_generation': generation,
            'stop_serial': stop_serial,
            'pending_sync_cancelled': bool(legacy_cancelled or
                                           cancelled_intents > 0),
            'cancelled_intents': int(cancelled_intents),
            'submitted_not_revoked': int(submitted),
        }

    def _finder_optics_generation(self):
        return int(getattr(self, '_finder_sync_optics_generation', 0))

    def _finder_invalidate_validity(self, reason):
        tracker = getattr(self, 'solution_validity', None)
        if tracker is not None:
            tracker.invalidate(reason)

    def _finder_bump_optics_generation(self):
        lock = getattr(self, '_finder_intent_lock', None)
        if lock is None:
            self._finder_sync_optics_generation = \
                self._finder_optics_generation() + 1
            return
        with lock:
            self._finder_sync_optics_generation = \
                self._finder_optics_generation() + 1

    def _finder_control_changed(self, reason, stop=False):
        """Cancel Finder intents when a bound device/solve config changes."""
        if (getattr(self, '_finder_stop_binding', None) is None and
                getattr(self, '_pending_finder_sync', None) is None):
            return None
        return self._invalidate_finder_intents(reason, stop=stop)

    def _finder_require_sync(self):
        authority = getattr(self, '_finder_sync_authority', None)
        if authority is None:
            raise BridgeError('forbidden', 'Finder Sync simulation path is disabled')
        return authority

    def _finder_check_sync_binding(self, checked):
        """Phase 15R2: the capability binding key must match this adapter's
        simulation channel (when one is attached)."""
        channel = getattr(self, '_finder_sim_channel_ref', None)
        if channel is not None and (
                checked.get('finder_sim_request') !=
                channel.bound_request_key()):
            raise BridgeError('forbidden', 'Finder Sync simulation binding mismatch')
        return checked

    def _finder_note_mount_snapshot_locked(self, snapshot):
        """Observe mount selection/connection transitions as a generation."""
        if not isinstance(snapshot, dict) or not snapshot.get('selected'):
            signature = ('none',)
        else:
            identity = snapshot.get('identity') if isinstance(snapshot.get('identity'), dict) else {}
            connection = snapshot.get('connection') if isinstance(snapshot.get('connection'), dict) else {}
            signature = (
                finder_mount_signature(identity),
                bool(connection.get('connected_confirmed')),
                bool(connection.get('disconnected_confirmed')),
            )
        changed = False
        with self._finder_intent_lock:
            previous = self._finder_sync_mount_seen
            if previous is not None and previous != signature:
                self._finder_sync_mount_generation += 1
                changed = True
            self._finder_sync_mount_seen = signature
            generation = self._finder_sync_mount_generation
        if changed:
            # Observed selection/connection replacement cancels every
            # unsubmitted same-scope Sync intent, advances the generation and
            # invalidates the old solve (a switched-away-and-back mount must
            # not revive it by final name).
            try:
                self.solution_validity.invalidate('mount_binding_changed')
            except Exception:
                pass
            try:
                self._finder_control_changed('mount_binding_changed')
            except Exception:
                pass
        return generation

    def _finder_stop_unconfirmed_reason(self):
        with self._finder_intent_lock:
            return self._finder_stop_unconfirmed

    def _mount_status_finder_observed(self, params):
        result = self.mount.status(params)
        if self._finder_stop_binding is not None and isinstance(result, dict):
            try:
                self._finder_note_mount_snapshot_locked(result.get('mount'))
            except Exception:
                pass
        return result

    # ---- Phase 06: optical equipment profiles / alignment config --------

    def _current_optics_geometry_native(self):
        snapshot = self.read_snapshot()
        if not snapshot.get('connected'):
            return None
        try:
            payload = self._sky_frame_native()
        except BridgeError:
            return None
        frame = payload.get('frame') if isinstance(payload, dict) else None
        return geometry_from_frame(snapshot, frame)

    def _current_optics_geometry(self):
        try:
            return self.invoke(self._current_optics_geometry_native)
        except Exception:
            return None

    @staticmethod
    def _optics_raise(error):
        raise BridgeError(error.code, error.message)

    def optics_profiles(self, params):
        if params is None:
            params = {}
        if not isinstance(params, dict) or params:
            raise BridgeError('invalid_params', 'optics.profiles takes no parameters')
        geometry = self._current_optics_geometry()
        return wire_describe(self.optics_store.describe(geometry))

    def optics_profile_select(self, params):
        if not isinstance(params, dict) or set(params) != {'profile_id'}:
            raise BridgeError('invalid_params', 'optics.profile.select needs profile_id')
        profile_id = params.get('profile_id')
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise BridgeError('invalid_params', 'profile_id must be a non-empty string')
        try:
            self.optics_store.select(profile_id.strip())
        except OpticsProfileError as error:
            self._optics_raise(error)
        self._finder_bump_optics_generation()
        self._finder_invalidate_validity('optics_profile_changed')
        self._finder_control_changed('optics_profile_changed')
        try:
            self.angular_scale_cache.clear()
        except Exception:
            pass
        geometry = self._current_optics_geometry()
        return wire_describe(self.optics_store.describe(geometry))

    def optics_calibration_save(self, params):
        if not isinstance(params, dict) or set(params) != {'profile_id', 'point', 'geometry_key'}:
            raise BridgeError('invalid_params',
                              'optics.calibration.save needs profile_id, point and geometry_key')
        profile_id = params.get('profile_id')
        point = params.get('point')
        expected_key = params.get('geometry_key')
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise BridgeError('invalid_params', 'profile_id must be a non-empty string')
        if not isinstance(point, dict) or set(point) != {'x', 'y'}:
            raise BridgeError('invalid_params', 'point must contain x and y')
        if not isinstance(expected_key, str) or not expected_key:
            raise BridgeError('invalid_params', 'geometry_key is required')
        geometry = self._current_optics_geometry()
        if geometry is None:
            raise BridgeError('no_camera',
                              'No displayed camera frame geometry is available for calibration')
        try:
            self.optics_store.save_calibration(profile_id.strip(), point, geometry,
                                               expected_geometry_key=expected_key)
        except OpticsProfileError as error:
            self._optics_raise(error)
        self._finder_bump_optics_generation()
        self._finder_invalidate_validity('calibration_changed')
        self._finder_control_changed('calibration_changed')
        try:
            self.angular_scale_cache.clear()
        except Exception:
            pass
        return wire_describe(self.optics_store.describe(geometry))

    def optics_calibration_reset(self, params):
        if not isinstance(params, dict) or set(params) != {'profile_id'}:
            raise BridgeError('invalid_params', 'optics.calibration.reset needs profile_id')
        profile_id = params.get('profile_id')
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise BridgeError('invalid_params', 'profile_id must be a non-empty string')
        try:
            self.optics_store.reset_calibration(profile_id.strip())
        except OpticsProfileError as error:
            self._optics_raise(error)
        self._finder_bump_optics_generation()
        self._finder_invalidate_validity('calibration_changed')
        self._finder_control_changed('calibration_changed')
        try:
            self.angular_scale_cache.clear()
        except Exception:
            pass
        geometry = self._current_optics_geometry()
        return wire_describe(self.optics_store.describe(geometry))


    def optics_eyepiece_select(self, params):
        if not isinstance(params, dict) or set(params) != {'profile_id', 'eyepiece_id'}:
            raise BridgeError('invalid_params',
                              'optics.eyepiece.select needs profile_id and eyepiece_id')
        profile_id = params.get('profile_id')
        eyepiece_id = params.get('eyepiece_id')
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise BridgeError('invalid_params', 'profile_id must be a non-empty string')
        if not isinstance(eyepiece_id, str) or not eyepiece_id.strip():
            raise BridgeError('invalid_params', 'eyepiece_id must be a non-empty string')
        try:
            self.optics_store.select_eyepiece(profile_id.strip(), eyepiece_id.strip())
        except OpticsProfileError as error:
            self._optics_raise(error)
        geometry = self._current_optics_geometry()
        return wire_describe(self.optics_store.describe(geometry))

    def _optics_fov_inputs_native(self):
        snapshot = self.read_snapshot()
        if not snapshot.get('connected'):
            return {'geometry': None, 'frame': None, 'wcs': None,
                    'validity': self.solution_validity.snapshot(),
                    'wcs_reason': 'camera_unavailable'}
        try:
            payload = self._sky_frame_native()
        except BridgeError as error:
            return {'geometry': None, 'frame': None, 'wcs': None,
                    'validity': self.solution_validity.snapshot(),
                    'wcs_reason': error.code}
        frame = payload['frame']
        geometry = geometry_from_frame(snapshot, frame)
        validity = self.solution_validity.check(
            geometry_key=solution_geometry_key(frame))
        wcs = None
        wcs_reason = None
        if validity.get('state') != 'FRESH':
            wcs_reason = validity.get('reason') or 'solution_not_fresh'
        else:
            provider = getattr(self.application, 'PixelPositionProvider', None)
            if provider is None:
                wcs_reason = 'provider_unavailable'
            else:
                can_map = False
                try:
                    can_map = bool(provider.CanMapPixel())
                except Exception:
                    can_map = False
                if not can_map:
                    wcs_reason = 'provider_cannot_map'
                else:
                    try:
                        from bridge.sky_overlay import _default_read_header, wcs_from_header
                        header = _default_read_header(provider)
                        wcs = wcs_from_header(header, frame['width'], frame['height'])
                    except Exception:
                        wcs = None
                    if wcs is None:
                        wcs_reason = 'wcs_unavailable'
        return {'geometry': geometry, 'frame': frame, 'wcs': wcs,
                'validity': validity, 'wcs_reason': wcs_reason}

    def optics_fov(self, params):
        if params is None:
            params = {}
        if not isinstance(params, dict) or params:
            raise BridgeError('invalid_params', 'optics.fov takes no parameters')
        self._sync_solution_from_identify()
        try:
            self._refresh_solution_geometry()
        except Exception:
            pass
        inputs = self.invoke(self._optics_fov_inputs_native)
        geometry = inputs.get('geometry') if isinstance(inputs, dict) else None
        described = self.optics_store.describe(geometry)
        active_id = described.get('active_profile_id')
        entry = None
        for profile in described.get('profiles', []):
            if profile.get('id') == active_id:
                entry = profile
                break
        if entry is None:
            entry = {'id': active_id, 'name': '', 'state': 'unavailable',
                     'reason': 'no_active_profile', 'active_point': None,
                     'optics': {'effective_focal_length_mm': None,
                                'eyepieces': [], 'active_eyepiece_id': ''}}
        return build_fov_response(
            entry, geometry,
            inputs.get('frame') if isinstance(inputs, dict) else None,
            wcs=inputs.get('wcs') if isinstance(inputs, dict) else None,
            validity=inputs.get('validity') if isinstance(inputs, dict) else None,
            wcs_reason=inputs.get('wcs_reason') if isinstance(inputs, dict) else 'unavailable')


    def optics_angular_scale(self, params):
        """Return the fixed angular-reticle scale, independent of eyepieces.

        The pixel angular scale is separate from current-pointing validity:
        a FRESH WCS supplies SCALE_SOLVED and updates the in-memory cache;
        after a solve expires or the telescope moves, the cached scale is
        reused only while camera geometry and optics profile binding are
        unchanged (SCALE_CACHED).  If no verified scale is available, an
        explicit profile pixel-scale estimate is returned as SCALE_ESTIMATED,
        otherwise SCALE_UNKNOWN.  No sky coordinates or overlay positions are
        ever reused from an expired solve.
        """
        if params is None:
            params = {}
        if not isinstance(params, dict) or params:
            raise BridgeError('invalid_params', 'optics.angular_scale takes no parameters')
        self._sync_solution_from_identify()
        try:
            self._refresh_solution_geometry()
        except Exception:
            pass
        inputs = self.invoke(self._optics_fov_inputs_native)
        geometry = inputs.get('geometry') if isinstance(inputs, dict) else None
        described = self.optics_store.describe(geometry)
        active_id = described.get('active_profile_id')
        entry = None
        for profile in described.get('profiles', []):
            if profile.get('id') == active_id:
                entry = profile
                break
        if entry is None:
            entry = {'id': active_id, 'name': '', 'state': 'unavailable',
                     'active_point': None, 'optics': {}}
        frame = inputs.get('frame') if isinstance(inputs, dict) else None
        key = angular_scale_cache_key(entry, geometry, frame)
        self.angular_scale_cache.observe(key)
        cached = self.angular_scale_cache.get(key)
        response = build_angular_scale_response(
            entry, geometry, frame,
            wcs=inputs.get('wcs') if isinstance(inputs, dict) else None,
            validity=inputs.get('validity') if isinstance(inputs, dict) else None,
            wcs_reason=(inputs.get('wcs_reason') if isinstance(inputs, dict)
                        else 'unavailable'),
            cached=cached)
        if response.get('state') == SCALE_SOLVED and key:
            self.angular_scale_cache.remember(
                key, response.get('pixel_scale_arcsec_per_px'))
        return response

    def sharpcap_annotation_start(self, params):
        """Start SharpCap's native Deep Sky Annotation plate solve.

        The solve/overlay is owned by SharpCap; this only triggers it and
        returns short status text.  It never moves the mount or changes
        Tracking.
        """
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active() or self.identify.is_active():
                raise BridgeError('busy',
                                  'Cancel or finish the active solve before annotation')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before annotation')
            return self.features.start(params)
        finally:
            self.solves.lock.release()


    def sharpcap_annotation_stop(self, params):
        return self.features.stop(params)

    def sharpcap_annotation_status(self, params):
        """Read SharpCap's Deep Sky Annotation / plate-solve status."""
        return self.features.status(params)

    def sharpcap_reticule_status(self, params):
        """Read SharpCap's native reticule selection (UI-only, no motion)."""
        return self.features.reticule_status(params)

    def sharpcap_reticule_set(self, params):
        """Enable/disable SharpCap's Alternative Crosshair reticule (UI-only)."""
        return self.features.reticule_set(params)


    # ---- Phase 09: Solve Assist host callbacks and command handlers ----

    def solve_assist_active(self):
        controller = getattr(self, 'solve_assist', None)
        return bool(controller is not None and controller.active())

    def _assist_context_native(self):
        """Short UI-thread sampler used by the transaction (never blocks)."""
        camera = self.application.SelectedCamera
        if camera is None:
            return {'camera_present': False, 'connected': False,
                    'exposure': {'error': 'no_camera'}, 'frame': None,
                    'capturing': False, 'capturing_single_frame': False,
                    'livestack_active': False, 'mount_active': False}
        self._note_device(camera)
        device = dict(getattr(self, '_device_state', None) or {})
        connected = bool(getattr(camera, 'IsOpen', True))
        identity = self._assist_camera_identity_native(camera)
        control = getattr(getattr(camera, 'Controls', None), 'Exposure', None)
        if control is None:
            exposure = {'error': 'Exposure control is unavailable'}
        else:
            try:
                exposure = control_metadata('Exposure', control)
            except Exception as error:
                exposure = {'error': str(error)}
        frame = None
        frame_error = None
        try:
            payload = self._sky_frame_native()
            frame = payload.get('frame') if isinstance(payload, dict) else None
        except BridgeError as error:
            frame_error = error.code
        except Exception as error:
            frame_error = str(error)
        try:
            capturing = bool(getattr(camera, 'Capturing', False))
        except Exception:
            capturing = False
        try:
            capturing_single = bool(getattr(camera, 'CapturingSingleFrame', False))
        except Exception:
            capturing_single = False
        livestack_active = False
        try:
            raw = getattr(self.application, 'IsLiveStacking', None)
            if raw is not None:
                livestack_active = bool(raw)
            else:
                livestack_active = getattr(self.application, 'LiveStacking', None) is not None
        except Exception:
            livestack_active = False
        deep_sky_active = False
        try:
            annotation = getattr(self.application, 'DeepSkyAnnotation', None)
            deep_sky_active = bool(getattr(annotation, 'IsActive', False)) if annotation is not None else False
        except Exception:
            deep_sky_active = False
        mount_active = False
        try:
            mount_active = bool(self.mount.has_active_jog() or self.mount.has_active_task())
            mounts = getattr(self.application, 'Mounts', None)
            mount = getattr(mounts, 'SelectedMount', None) if mounts is not None else None
            if mount is not None and bool(getattr(mount, 'Slewing', False)):
                mount_active = True
        except Exception:
            pass
        return {
            'camera_present': True,
            'camera_ref': camera,
            'identity': identity,
            'device_generation': int(device.get('generation') or 0),
            'connected': connected,
            'exposure': exposure,
            'frame': frame,
            'frame_error': frame_error,
            'capturing': capturing,
            'capturing_single_frame': capturing_single,
            'livestack_active': livestack_active,
            'other_conflict': ('Deep Sky Annotation is active; close it in SharpCap first'
                               if deep_sky_active else None),
            'mount_active': mount_active,
        }

    def read_context(self):
        context = self.invoke(self._assist_context_native)
        if isinstance(context, dict):
            context = dict(context)
            context['capture_busy'] = bool(self.capture_busy())
            try:
                context['identify_active'] = bool(self.identify.is_active())
            except Exception:
                context['identify_active'] = False
            try:
                context['solve_active'] = bool(self.solves.is_active())
            except Exception:
                context['solve_active'] = False
        return context

    def _assist_camera_identity_native(self, camera):
        return {
            'name': str(camera),
            'video_device_id': self._camera_text(camera, 'VideoDeviceId'),
            'device_name': self._camera_text(camera, 'DeviceName') or self._camera_name(camera),
            'is_test_camera': bool(getattr(camera, 'IsTestCamera', False)),
        }

    @staticmethod
    def _assist_guard_reject(code, message):
        error = BridgeError(code, message)
        # Proof from the same dispatcher callback: the control was not written.
        error.write_attempted = False
        return error

    def _assist_guard_check_native(self, camera, guard):
        """Recheck camera/control/busy/current state immediately before a write.

        Runs inside the same SharpCap dispatcher callback as the actual control
        write.  Any rejection is raised with write_attempted=False so the
        controller never pretends a write happened or overwrites a new value.
        """
        reject = self._assist_guard_reject
        if camera is None:
            raise reject('no_camera', 'No camera selected in SharpCap')
        if not bool(getattr(camera, 'IsOpen', True)):
            raise reject('camera_disconnected', 'Selected camera is not open')
        expected_ref = guard.get('camera_ref')
        if expected_ref is not None and camera is not expected_ref:
            raise reject('camera_changed',
                         'Selected camera changed before exposure write; new camera untouched')
        expected_identity = guard.get('identity')
        current_identity = self._assist_camera_identity_native(camera)
        if not isinstance(expected_identity, dict) or expected_identity != current_identity:
            raise reject('camera_changed',
                         'Camera identity changed before exposure write; new camera untouched')
        try:
            self._note_device(camera)
        except Exception:
            pass
        device = dict(getattr(self, '_device_state', None) or {})
        current_generation = int(device.get('generation') or 0)
        expected_generation = guard.get('device_generation')
        if expected_generation is not None and current_generation != expected_generation:
            raise reject('camera_changed',
                         'Camera connection generation changed before exposure write')
        control = getattr(getattr(camera, 'Controls', None), 'Exposure', None)
        if control is None:
            raise reject('exposure_unavailable', 'Exposure control is unavailable')
        try:
            metadata = control_metadata('Exposure', control)
        except Exception as error:
            raise reject('exposure_unavailable', 'Exposure control is unreadable: %s' % error)
        if not metadata.get('available') or not metadata.get('connected'):
            raise reject('exposure_unavailable',
                         'Exposure control is unavailable or disconnected')
        if metadata.get('read_only') or not metadata.get('manual_available', True):
            raise reject('exposure_read_only', 'Manual exposure control is unavailable')
        if metadata.get('automatic'):
            raise reject('auto_exposure_enabled',
                         'Automatic exposure is active; disable it in SharpCap first')
        expected_current = guard.get('expected_current_ms')
        if expected_current is not None:
            current = metadata.get('value')
            if isinstance(current, bool) or not isinstance(current, (int, float)):
                raise reject('exposure_unreadable', 'Current exposure could not be read')
            if not exposure_matches(current, expected_current, metadata.get('resolution')):
                raise reject('exposure_changed',
                             'Exposure changed in SharpCap before write; later value kept')
        # Busy guards evaluated live in the same callback (never rely only on
        # the earlier worker-thread snapshot).
        try:
            capturing = bool(getattr(camera, 'Capturing', False)) or bool(
                getattr(camera, 'CapturingSingleFrame', False))
        except Exception:
            capturing = False
        if capturing:
            raise reject('capture_active',
                         'SharpCap capture/recording is active; exposure not changed')
        try:
            if self.capture_busy():
                raise reject('capture_active',
                             'A TouchUI capture or recording is active; exposure not changed')
        except BridgeError:
            raise
        except Exception:
            pass
        try:
            livestack_active = False
            raw = getattr(self.application, 'IsLiveStacking', None)
            if raw is not None:
                livestack_active = bool(raw)
            else:
                livestack_active = getattr(self.application, 'LiveStacking', None) is not None
            if livestack_active:
                raise reject('livestack_active',
                             'Live Stacking is active; exposure not changed')
        except BridgeError:
            raise
        except Exception:
            pass
        try:
            annotation = getattr(self.application, 'DeepSkyAnnotation', None)
            if annotation is not None and bool(getattr(annotation, 'IsActive', False)):
                raise reject('busy',
                             'Deep Sky Annotation is active; exposure not changed')
        except BridgeError:
            raise
        except Exception:
            pass
        try:
            mount_active = bool(self.mount.has_active_jog() or self.mount.has_active_task())
            mounts = getattr(self.application, 'Mounts', None)
            mount = getattr(mounts, 'SelectedMount', None) if mounts is not None else None
            if mount is not None and bool(getattr(mount, 'Slewing', False)):
                mount_active = True
            if mount_active:
                raise reject('mount_active',
                             'A mount task or slew is active; exposure not changed')
        except BridgeError:
            raise
        except Exception:
            pass
        return control, metadata

    def _assist_apply_exposure_native(self, value_ms, guard=None):
        camera = self.application.SelectedCamera
        if camera is None:
            raise BridgeError('no_camera', 'No camera selected in SharpCap')
        if not bool(getattr(camera, 'IsOpen', True)):
            raise BridgeError('camera_disconnected', 'Selected camera is not open')
        control = getattr(getattr(camera, 'Controls', None), 'Exposure', None)
        if control is None:
            raise BridgeError('unsupported', 'Exposure control is unavailable')
        if guard is not None:
            control, _metadata = self._assist_guard_check_native(camera, guard)
        # R04: the same dispatcher callback that rechecked the guard performs
        # the single control write.  After that point the write result is
        # unknown until read back, so a readback/context failure must never be
        # reported as "write_attempted=False".
        try:
            write_control('Exposure', control, float(value_ms))
        except BridgeError as error:
            error.write_attempted = False
            raise
        except Exception as error:
            failure = BridgeError('exposure_write_failed',
                                 'Exposure write failed: %s' % error)
            failure.write_attempted = True
            raise failure
        try:
            self._note_device(camera)
        except Exception:
            pass
        try:
            return {'exposure': control_metadata('Exposure', control)}
        except Exception as error:
            failure = BridgeError('exposure_readback_failed',
                                 'Exposure readback failed after write: %s' % error)
            failure.write_attempted = True
            raise failure

    def apply_exposure(self, value_ms, guard=None):
        return self.invoke(lambda: self._assist_apply_exposure_native(value_ms, guard))

    def _assist_start_identify_adapter(self, binding):
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'A solve or control is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'A solve is already active')
            if self.identify.is_active():
                raise BridgeError('busy', 'An identify task is already active')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            if self.mount.has_active_jog() or self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the active mount task to finish')
            started = self.identify.start({})
            self._after_identify_started(binding)
            return started
        finally:
            self.solves.lock.release()

    def start_identify(self, binding):
        return self._assist_start_identify_adapter(binding)

    def identify_status(self):
        result = self.identify.status({})
        self._sync_solution_from_identify()
        self._refresh_solution_geometry()
        if isinstance(result, dict):
            result = dict(result)
            result['validity'] = self.solution_validity.snapshot()
        return result

    def cancel_identify(self, job_id):
        return self.identify.cancel({'job_id': job_id})

    def solve_assist_start(self, params):
        if self.solve_assist_active():
            raise BridgeError('busy', 'Solve Assist is already active')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solve_assist_active():
                raise BridgeError('busy', 'Solve Assist is already active')
            if self.solves.is_active():
                raise BridgeError('busy', 'A solve is already active')
            if self.identify.is_active():
                raise BridgeError('busy', 'An identify task is already active')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            if self.mount.has_active_jog() or self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the active mount task to finish')
            return self._assist_with_validity(self.solve_assist.start(params))
        finally:
            self.solves.lock.release()

    def solve_assist_status(self, params):
        return self._assist_with_validity(self.solve_assist.status(params))

    def solve_assist_cancel(self, params):
        return self._assist_with_validity(self.solve_assist.cancel(params))

    def _assist_with_validity(self, result):
        try:
            self._sync_solution_from_identify()
        except Exception:
            pass
        if isinstance(result, dict):
            result = dict(result)
            if result.get('state') != 'IDLE':
                try:
                    result['validity'] = self.solution_validity.snapshot()
                except Exception:
                    pass
        return result

    def annotation_identify_start(self, params):
        """Start the annotation-purpose solve and return immediately."""
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not identify while a solve is active')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before solving')
            started = self.identify.start(params)
            # Capture the image identity/geometry binding of the current frame
            # before the solve result can be used.  It is used only for the
            # validity model; never moves the mount or writes files.
            binding = self._capture_solve_binding()
            # Re-identification invalidates the previous calibration as soon
            # as the new job is accepted.  If the new solve fails or is
            # cancelled, the old labels must not reappear against the new
            # attempt.
            self._after_identify_started(binding)
            return started
        finally:
            self.solves.lock.release()


    def _capture_solve_binding(self):
        try:
            payload = self.invoke(self._sky_frame_native)
            return binding_from_frame(payload['frame'])
        except Exception:
            return None


    def _sync_solution_from_identify(self):
        """Mirror the current identify job into the validity state machine."""
        job = self.identify.current
        if job is None:
            return
        state = job.get('state')
        if state in ('running', 'cancelling'):
            if self.solution_validity.state != 'SOLVING':
                self.solution_validity.solve_started(None, job.get('id'))
        elif state == 'succeeded':
            if self.solution_validity.state == 'SOLVING':
                result = job.get('result') or {}
                if result.get('success'):
                    self.solution_validity.solve_succeeded(
                        job.get('id'),
                        mapping_source='SharpCap Identify (annotation)',
                        solved_at_utc=job.get('finished_at_utc'),
                        solved_monotonic=job.get('finished'))
                else:
                    self.solution_validity.solve_failed('solve_failed')
        elif state in ('failed', 'cancelled'):
            if self.solution_validity.state == 'SOLVING':
                self.solution_validity.solve_failed(
                    'solve_cancelled' if state == 'cancelled' else 'solve_failed')


    def _read_mount_observation_native(self):
        """Read-only mount state for R12 external-motion observation."""
        try:
            return observe_mount_snapshot(read_mount_snapshot(self.application))
        except Exception:
            return None

    def _observe_solution_motion_native(self):
        """Invalidate a FRESH solve on observed external motion/disconnect.

        Runs on the SharpCap UI dispatcher (inside ``invoke`` or called from a
        callback already on it).  Unreadable motion flags are left unknown and
        bounded by the host TTL plus the board-side expiry timer.
        """
        observation = self._read_mount_observation_native()
        reason = external_motion_invalidation(
            observation, getattr(self, '_solution_mount_baseline', None))
        if reason:
            self.solution_validity.invalidate(reason)
        return observation

    def _refresh_solution_geometry(self):
        """Catch external ROI/Binning/camera changes while a solution is fresh."""
        state = self.solution_validity.state
        if state == 'SOLVING':
            # A known external motion during the solve must make its eventual
            # completion STALE; observe it without reading solve geometry.
            try:
                self.invoke(self._observe_solution_motion_native)
            except Exception:
                pass
            return
        if state != 'FRESH':
            return

        def observe():
            payload = self._sky_frame_native()
            self._observe_solution_motion_native()
            return payload

        try:
            payload = self.invoke(observe)
            self.solution_validity.check(
                geometry_key=solution_geometry_key(payload['frame']))
        except BridgeError as error:
            if error.code in ('camera_disconnected', 'no_camera'):
                self.solution_validity.invalidate('camera_disconnected')
        except Exception:
            pass


    def annotation_identify_status(self, params):
        result = self.identify.status(params)
        self._sync_solution_from_identify()
        self._refresh_solution_geometry()
        if isinstance(result, dict):
            result = dict(result)
            result['validity'] = self.solution_validity.snapshot()
        return result


    def sky_annotation_targets(self, params):
        """Read-only overlay targets for the touch display.

        Projects nearby offline-catalog objects onto the current frame using
        SharpCap's solved PixelPositionProvider mapping.  Never moves the
        mount, changes Tracking, writes files or triggers a solve.
        """
        from bridge.sky_overlay import annotation_targets, parse_params, solve_job_fallback
        parse_params(params)
        if self.identify.is_active():
            raise BridgeError('busy', 'Wait for the active solve to finish')
        self._sync_solution_from_identify()

        def read():
            self._observe_solution_motion_native()
            job = self.identify.current
            return annotation_targets(self.application, self._sky_frame_native, params,
                                      solve_fallback=solve_job_fallback(job),
                                      validity=self.solution_validity)
        return self.invoke(read)


    def sky_target_resolve(self, params):
        """Stable target identity + read-only angular offset from the optical axis.

        Stateless read-only query: resolves a catalog ID/alias, requires the
        same FRESH validity and trusted provider CD/TAN WCS as Phase 07/07R,
        computes the great-circle separation between the calibrated Phase 06
        optical axis and the target (J2000), and maps the target to a
        camera-frame pixel for local display.  Never moves the mount, changes
        Tracking, writes camera state, triggers a solve, or modifies SharpCap's
        TargetName.
        """
        from bridge.catalog import resolve_target
        target_id = parse_resolve_params(params)
        target = resolve_target(target_id)
        self._sync_solution_from_identify()
        try:
            self._refresh_solution_geometry()
        except Exception:
            pass
        inputs = self.invoke(self._optics_fov_inputs_native)
        geometry = inputs.get('geometry') if isinstance(inputs, dict) else None
        described = self.optics_store.describe(geometry)
        active_id = described.get('active_profile_id')
        entry = None
        for profile in described.get('profiles', []):
            if profile.get('id') == active_id:
                entry = profile
                break
        if entry is None:
            entry = {'id': active_id, 'name': '', 'state': 'unavailable',
                     'reason': 'no_active_profile', 'active_point': None,
                     'optics': {}}
        return build_target_resolve_response(
            target, entry, geometry,
            inputs.get('frame') if isinstance(inputs, dict) else None,
            wcs=inputs.get('wcs') if isinstance(inputs, dict) else None,
            validity=inputs.get('validity') if isinstance(inputs, dict) else None,
            wcs_reason=(inputs.get('wcs_reason') if isinstance(inputs, dict)
                        else 'unavailable'))


    def _sky_frame_native(self):
        """Current displayed-frame identity without acquiring a bitmap."""
        camera = self.camera()
        if not bool(getattr(camera, 'IsOpen', True)):
            raise BridgeError('camera_disconnected', 'Selected camera is not open')
        reference = None
        try:
            reference = camera.GetDisplayedFrame()
            if reference is None:
                raise BridgeError('no_frame', 'No displayed frame available')
            frame = reference.Frame
            if frame is None:
                raise BridgeError('no_frame', 'Displayed frame reference is empty')
            info = frame.Info
            binning = None
            control = getattr(getattr(camera, 'Controls', None), 'Binning', None)
            if control is not None:
                try:
                    value = control.Value
                    binning = value if isinstance(value, (bool, int, float, str)) else str(value)
                except Exception:
                    binning = None
            metadata = {
                'camera': str(camera),
                'frame_index': int(frame.Index),
                'frame_end_utc': str(info.EndTimeStamp.ToUniversalTime().ToString('o')),
                'width': int(info.Width), 'height': int(info.Height),
                'bit_depth': int(info.BitDepth),
                'colour_space': str(info.ColourSpaceName),
                'binning': binning,
                'crop': [0, 0, int(info.Width), int(info.Height)],
                'exposure_ms': (None if getattr(info, 'ExposureMs', None) is None
                                else float(info.ExposureMs)),
            }
            identity = [metadata['camera'], metadata['frame_index'],
                        metadata['frame_end_utc'], metadata['width'],
                        metadata['height'], metadata['bit_depth'],
                        metadata['colour_space'], metadata['binning']]
            return {'frame': metadata,
                    'frame_id': json.dumps(identity, separators=(',', ':'), sort_keys=True)}
        finally:
            if reference is not None:
                try:
                    reference.Dispose()
                except Exception:
                    pass


    def catalog_query(self, params):
        """Static local catalog query, or read Solar System entries from SharpCap.

        The Gateway normally answers static searches locally.  Requests whose
        kind is ``solar-system`` are routed here to read SharpCap's public
        ``application.Catalog`` dynamic entries inside the UI dispatcher.
        """
        if isinstance(params, dict) and params.get('kinds') == ['solar-system']:
            from bridge.solar import query_solar
            return self.invoke(lambda: query_solar(self.application, params))
        from bridge.catalog import query
        return query(params)


    def set_format(self, params):
        if set(params) != {'value'} or not isinstance(params['value'], str):
            raise BridgeError('invalid_params', 'Expected one colour space value')
        return self.set_control('ColourSpace', params['value'])

    def set_output_format(self, params):
        if set(params) != {'value'} or not isinstance(params['value'], str):
            raise BridgeError('invalid_params', 'Expected one output format value')
        return self.set_control('OutputFormat', params['value'])

    @staticmethod
    def _camera_text(camera, name):
        try:
            value = getattr(camera, name, None)
        except Exception:
            value = None
        if value is None:
            return None
        try:
            text = str(value).strip()
        except Exception:
            return None
        return text or None

    def _camera_name(self, camera):
        if camera is None:
            return None
        return (self._camera_text(camera, 'DeviceName') or
                self._camera_text(camera, 'Name') or str(camera))

    def _camera_identity(self, camera):
        """Return a stable, non-sensitive device identity token.

        SharpCap exposes VideoDeviceId for cameras/drivers that support it.
        The raw driver identifier is never sent to the touch display; a
        deterministic 64-bit digest is enough to tell equal-name cameras apart
        without exposing driver internals or system paths.
        """
        text = self._camera_text(camera, 'VideoDeviceId')
        if not text:
            return None
        value = 1469598103934665603
        for byte in text.encode('utf-8'):
            value ^= byte
            value = (value * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        return '%016x' % value

    def _camera_items_native(self):
        try:
            cameras = getattr(self.application, 'Cameras', None)
        except Exception:
            return None
        if cameras is None:
            return None
        items = []
        try:
            count = int(cameras.Count)
        except Exception:
            count = None
        if count is not None:
            if count < 0 or count > 256:
                return items
            for index in range(count):
                try:
                    item = cameras[index]
                except Exception:
                    try:
                        item = cameras.get_Item(index)
                    except Exception:
                        item = None
                if item is not None:
                    items.append(item)
            return items
        try:
            for item in cameras:
                if item is not None:
                    items.append(item)
            return items
        except Exception:
            return None

    def _camera_list_native(self):
        selected = self.application.SelectedCamera
        items = self._camera_items_native()
        if items is None:
            return {'available': False, 'cameras': [], 'selected': None,
                    'selected_index': None}
        selected_index = None
        if selected is not None:
            for index, item in enumerate(items):
                if item is selected:
                    selected_index = index
                    break
            if selected_index is None:
                try:
                    selected_text = str(selected)
                except Exception:
                    selected_text = None
                if selected_text:
                    for index, item in enumerate(items):
                        try:
                            if str(item) == selected_text:
                                selected_index = index
                                break
                        except Exception:
                            pass
            if selected_index is None:
                selected_name = self._camera_name(selected)
                for index, item in enumerate(items):
                    if selected_name and self._camera_name(item) == selected_name:
                        selected_index = index
                        break
        entries = []
        for index, item in enumerate(items):
            entries.append({'index': index,
                            'device_name': self._camera_name(item),
                            'device_id': self._camera_identity(item),
                            'selected': index == selected_index})
        selected_name = self._camera_name(selected) if selected is not None else None
        return {'available': True, 'cameras': entries,
                'selected': selected_name, 'selected_index': selected_index}

    def camera_list(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.list takes no parameters')
        return self.invoke(self._camera_list_native)

    def capture_busy(self):
        controller = getattr(self, 'capture', None)
        return bool(controller is not None and controller.busy())

    def _check_capture_extension(self):
        pass

    def camera_capture_status(self, params):
        return self.capture.status(params)

    def camera_capture_cancel(self, params):
        return self.capture.cancel_still(params)

    def camera_capture_still(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.capture.still takes no parameters')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before taking a still')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before taking a still')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before taking a still')
            if self.control_preview.session_active():
                raise BridgeError('busy', 'Stop the live preview session before taking a still')
            self._check_capture_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before taking a still')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before taking a still')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A preview export or save is already active')
            try:
                return self.capture.start_still(params)
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()

    def camera_recording_start(self, params):
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before recording')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before recording')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before recording')
            if self.control_preview.session_active():
                raise BridgeError('busy', 'Stop the live preview session before recording')
            self._check_capture_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before recording')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before recording')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A preview export or save is already active')
            try:
                return self.capture.start_recording(params)
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()

    def camera_recording_stop(self, params):
        return self.capture.stop_recording(params)

    # --- Camera temperature / cooling: capability-gated -----------------
    def camera_thermal_status(self, params):
        if params:
            raise BridgeError('invalid_params', 'camera.thermal.status takes no parameters')
        def read():
            return read_thermal_status(self.application.SelectedCamera)
        return self.invoke(read)

    def camera_thermal_set(self, params):
        if not isinstance(params, dict) or not params:
            raise BridgeError('invalid_params',
                              'camera.thermal.set needs target_temperature or cooler_on')
        keys = set(params)
        if keys == {'target_temperature'}:
            value = params.get('target_temperature')
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise BridgeError('invalid_params',
                                  'target_temperature must be a finite number')
            try:
                numeric_value = float(value)
            except (OverflowError, ValueError, TypeError):
                raise BridgeError('invalid_params',
                                  'target_temperature must be a finite number')
            if not math.isfinite(numeric_value):
                raise BridgeError('invalid_params',
                                  'target_temperature must be a finite number')
            action = 'target'
        elif keys == {'cooler_on'}:
            if not isinstance(params.get('cooler_on'), bool):
                raise BridgeError('invalid_params', 'cooler_on must be true or false')
            action = 'cooler'
        else:
            raise BridgeError('invalid_params',
                              'camera.thermal.set needs exactly one of target_temperature or cooler_on')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Camera control or preview is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not change controls while solving')
            if self.identify.is_active():
                raise BridgeError('busy', 'Do not change controls while identifying')
            if self.capture_busy():
                raise BridgeError('busy', 'Do not change controls during a capture')
            def update():
                camera = self.camera()
                if bool(getattr(camera, 'Capturing', False)) or bool(
                        getattr(camera, 'CapturingSingleFrame', False)):
                    raise BridgeError('busy', 'Do not change controls during a capture')
                if action == 'target':
                    return set_target_temperature(camera, params.get('target_temperature'))
                return set_cooler_on(camera, params.get('cooler_on'))
            return self.invoke(update)
        finally:
            self.solves.lock.release()

    # --- Electric focuser: capability-gated explicit moves ---------------
    def focuser_status(self, params):
        if params:
            raise BridgeError('invalid_params', 'focuser.status takes no parameters')
        return self.invoke(self.focuser.status)

    def _check_focuser_extension(self):
        pass

    def _focuser_move_native(self, position):
        camera = getattr(self.application, 'SelectedCamera', None)
        if camera is not None and (
                bool(getattr(camera, 'Capturing', False)) or
                bool(getattr(camera, 'CapturingSingleFrame', False))):
            raise BridgeError('busy', 'Wait for the active capture or recording to finish')
        annotation = getattr(self.application, 'DeepSkyAnnotation', None)
        if annotation is not None and bool(getattr(annotation, 'IsActive', False)):
            raise BridgeError('busy', 'Close Deep Sky Annotation before moving the focuser')
        return self.focuser.move(position)

    def focuser_move(self, params):
        if not isinstance(params, dict) or set(params) != {'position'}:
            raise BridgeError('invalid_params', 'focuser.move needs position')
        position = params.get('position')
        if isinstance(position, bool) or not isinstance(position, int):
            raise BridgeError('invalid_params', 'position must be an integer step value')
        if position < 0:
            raise BridgeError('out_of_range', 'Focuser position must not be negative')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before moving the focuser')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before moving the focuser')
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before moving the focuser')
            self._check_focuser_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before moving the focuser')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before moving the focuser')
            return self.invoke(lambda: self._focuser_move_native(position))
        finally:
            self.solves.lock.release()

    def focuser_stop(self, params):
        if params:
            raise BridgeError('invalid_params', 'focuser.stop takes no parameters')
        return self.invoke(self.focuser.stop)

    # --- SharpCap Live Stacking: active session control only --------------
    def livestack_status(self, params):
        if params:
            raise BridgeError('invalid_params', 'livestack.status takes no parameters')
        return self.invoke(self.livestack.status)

    def _check_livestack_extension(self):
        pass

    def livestack_action(self, params):
        if not isinstance(params, dict) or set(params) != {'action'}:
            raise BridgeError('invalid_params', 'livestack.action needs action')
        action = params.get('action')
        if action not in ('pause', 'resume', 'reset', 'auto_stretch',
                          'auto_white_balance'):
            raise BridgeError('invalid_params',
                              'action must be pause, resume, reset, auto_stretch or auto_white_balance')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before changing Live Stacking')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before changing Live Stacking')
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before changing Live Stacking')
            self._check_livestack_extension()
            return self.invoke(lambda: self.livestack.action(action))
        finally:
            self.solves.lock.release()

    def livestack_save(self, params):
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Wait for the active solve to finish before saving the live stack')
            if self.identify.is_active():
                raise BridgeError('busy', 'Wait for the active identification to finish before saving the live stack')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish before saving the live stack')
            self._check_livestack_extension()
            if self.mount.has_active_jog() or self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for mount motion to finish before saving the live stack')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A preview export or save is already active')
            try:
                return self.invoke(lambda: self.livestack.save(params))
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()

    # --- SharpCap target name, night mode, keep-awake and live view ------
    @staticmethod
    def _safe_bool(obj, name):
        try:
            value = getattr(obj, name, None)
        except Exception:
            return None
        return None if value is None else bool(value)

    def _target_name_native(self):
        try:
            value = getattr(self.application, 'TargetName', None)
        except Exception as error:
            return {'available': False, 'value': None, 'error': str(error)}
        if value is None:
            return {'available': False, 'value': None, 'error': None}
        return {'available': True, 'value': str(value), 'error': None}

    def _night_mode_native(self):
        try:
            control = getattr(self.application, 'NightModeControl', None)
        except Exception as error:
            return {'available': False, 'enabled': None, 'controllable': False,
                    'error': str(error)}
        if control is None:
            return {'available': False, 'enabled': None, 'controllable': False,
                    'error': None}
        try:
            enabled = bool(control.Enabled)
        except Exception as error:
            return {'available': False, 'enabled': None, 'controllable': False,
                    'error': str(error)}
        return {'available': True, 'enabled': enabled, 'controllable': True,
                'error': None}

    def _keep_awake_native(self):
        try:
            value = getattr(self.application, 'KeepAwake', None)
        except Exception as error:
            return {'available': False, 'enabled': None, 'controllable': False,
                    'error': str(error)}
        if value is None:
            return {'available': False, 'enabled': None, 'controllable': False,
                    'error': None}
        return {'available': True, 'enabled': bool(value), 'controllable': True,
                'error': None}

    def _live_view_status_native(self):
        camera = getattr(self.application, 'SelectedCamera', None)
        if camera is None:
            return {'available': False, 'reason': 'no_camera', 'opened': False,
                    'live_view': None, 'is_previewing': None,
                    'can_run_in_live_mode': None, 'paused': None,
                    'can_start_preview': False, 'error': None}
        opened = self._safe_bool(camera, 'IsOpen')
        live_view = self._safe_bool(camera, 'LiveView')
        is_previewing = self._safe_bool(camera, 'IsPreviewing')
        can_live = self._safe_bool(camera, 'CanRunInLiveMode')
        paused = self._safe_bool(camera, 'Paused')
        try:
            can_start = callable(getattr(camera, 'StartPreview', None))
        except Exception:
            can_start = False
        available = any(value is not None for value in (live_view, is_previewing))
        return {'available': available, 'reason': None,
                'opened': opened if opened is not None else True,
                'live_view': live_view, 'is_previewing': is_previewing,
                'can_run_in_live_mode': can_live, 'paused': paused,
                'can_start_preview': can_start, 'error': None}

    def _scope_status_native(self):
        return {'target_name': self._target_name_native(),
                'night_mode': self._night_mode_native(),
                'keep_awake': self._keep_awake_native(),
                'live_view': self._live_view_status_native()}

    def scope_status(self, params):
        if params:
            raise BridgeError('invalid_params', 'scope.status takes no parameters')
        return self.invoke(self._scope_status_native)

    def scope_target_name_set(self, params):
        if not isinstance(params, dict) or set(params) != {'value'}:
            raise BridgeError('invalid_params', 'scope.target_name.set needs value')
        raw = params.get('value')
        if not isinstance(raw, str):
            raise BridgeError('invalid_params', 'value must be a string')
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise BridgeError('invalid_params', 'Target name contains control characters')
        value = raw.strip()
        if not value:
            raise BridgeError('invalid_params', 'Target name must not be empty')
        if len(value) > 128:
            raise BridgeError('invalid_params', 'Target name must be 128 characters or fewer')
        if any(ch in '/\\:*?"<>|' for ch in value) or value in ('.', '..'):
            raise BridgeError('invalid_params',
                              'Target name cannot contain path or reserved filename characters')
        def update():
            try:
                current = getattr(self.application, 'TargetName')
            except Exception as error:
                raise BridgeError('unsupported',
                                  'SharpCap TargetName is unavailable: %s' % error)
            if current is None:
                raise BridgeError('unsupported', 'SharpCap TargetName is unavailable')
            try:
                self.application.TargetName = value
            except Exception as error:
                raise BridgeError('target_name_failed',
                                  'Could not set SharpCap TargetName: %s' % error)
            readback = None
            try:
                readback = str(self.application.TargetName)
            except Exception:
                pass
            return {'requested': value, 'readback': readback,
                    'confirmed': readback == value,
                    'scope': self._scope_status_native()}
        return self.invoke(update)

    def scope_night_mode_set(self, params):
        if not isinstance(params, dict) or set(params) != {'enabled'}:
            raise BridgeError('invalid_params', 'scope.night_mode.set needs enabled')
        if not isinstance(params.get('enabled'), bool):
            raise BridgeError('invalid_params', 'enabled must be true or false')
        enabled = params['enabled']
        def update():
            try:
                control = getattr(self.application, 'NightModeControl', None)
            except Exception as error:
                raise BridgeError('unsupported',
                                  'SharpCap NightModeControl is unavailable: %s' % error)
            if control is None:
                raise BridgeError('unsupported', 'SharpCap NightModeControl is unavailable')
            try:
                getattr(control, 'Enabled')
            except Exception as error:
                raise BridgeError('unsupported',
                                  'SharpCap night mode state is unavailable: %s' % error)
            try:
                control.Enabled = enabled
            except Exception as error:
                raise BridgeError('night_mode_failed',
                                  'Could not change SharpCap night mode: %s' % error)
            readback = None
            try:
                readback = bool(control.Enabled)
            except Exception:
                pass
            return {'requested': enabled, 'readback': readback,
                    'confirmed': readback == enabled,
                    'scope': self._scope_status_native()}
        return self.invoke(update)

    def scope_keep_awake_set(self, params):
        if not isinstance(params, dict) or set(params) != {'enabled'}:
            raise BridgeError('invalid_params', 'scope.keep_awake.set needs enabled')
        if not isinstance(params.get('enabled'), bool):
            raise BridgeError('invalid_params', 'enabled must be true or false')
        enabled = params['enabled']
        def update():
            try:
                current = getattr(self.application, 'KeepAwake')
            except Exception as error:
                raise BridgeError('unsupported',
                                  'SharpCap KeepAwake is unavailable: %s' % error)
            if current is None:
                raise BridgeError('unsupported', 'SharpCap KeepAwake is unavailable')
            try:
                self.application.KeepAwake = enabled
            except Exception as error:
                raise BridgeError('keep_awake_failed',
                                  'Could not change SharpCap keep-awake: %s' % error)
            readback = None
            try:
                readback = bool(self.application.KeepAwake)
            except Exception:
                pass
            return {'requested': enabled, 'readback': readback,
                    'confirmed': readback == enabled,
                    'scope': self._scope_status_native()}
        return self.invoke(update)

    def _check_live_view_extension(self):
        pass

    def _live_view_restore_native(self):
        camera = self.camera()
        opened = self._safe_bool(camera, 'IsOpen')
        if opened is False:
            raise BridgeError('camera_closed', 'Camera is not open in SharpCap')
        if bool(getattr(camera, 'Capturing', False)) or bool(
                getattr(camera, 'CapturingSingleFrame', False)):
            raise BridgeError('busy', 'Wait for the active capture or recording to finish')
        annotation = getattr(self.application, 'DeepSkyAnnotation', None)
        if annotation is not None and bool(getattr(annotation, 'IsActive', False)):
            raise BridgeError('busy', 'Close Deep Sky Annotation before restoring live view')
        before = self._live_view_status_native()
        if not before.get('available'):
            raise BridgeError('unsupported', 'SharpCap camera live view state is unavailable')
        changes = []
        if (before.get('live_view') is False and
                before.get('can_run_in_live_mode') is not False):
            try:
                camera.LiveView = True
            except Exception as error:
                raise BridgeError('live_view_failed',
                                  'Could not enable SharpCap live view: %s' % error)
            changes.append('live_view')
        mid = self._live_view_status_native()
        if mid.get('is_previewing') is False:
            try:
                starter = getattr(camera, 'StartPreview', None)
            except Exception:
                starter = None
            if not callable(starter):
                raise BridgeError('unsupported',
                                  'SharpCap camera preview cannot be started')
            try:
                starter()
            except Exception as error:
                raise BridgeError('live_view_failed',
                                  'Could not start SharpCap preview: %s' % error)
            changes.append('start_preview')
        after = self._live_view_status_native()
        preview_ok = after.get('is_previewing') is True
        live_ok = not (after.get('live_view') is False and
                       after.get('can_run_in_live_mode') is not False)
        return {'requested': 'restore_live_view', 'before': before, 'after': after,
                'changes': changes, 'changed': bool(changes),
                'confirmed': bool(preview_ok and live_ok),
                'scope': self._scope_status_native()}

    def scope_live_view_restore(self, params):
        if params:
            raise BridgeError('invalid_params', 'scope.live_view.restore takes no parameters')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Camera control or preview is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before restoring live view')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before restoring live view')
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before restoring live view')
            if self.control_preview.session_active():
                raise BridgeError('busy', 'Stop the live preview session before restoring live view')
            self._check_live_view_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before restoring live view')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before restoring live view')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A preview export or save is already active')
            try:
                result = self.invoke(self._live_view_restore_native)
                if result.get('changed'):
                    self._display_cache_invalidated()
                return result
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()

    def _check_camera_change_extension(self):
        pass

    def _after_camera_changed(self):
        pass

    def camera_select(self, params):
        if (not isinstance(params, dict) or
                set(params) not in ({'index', 'device_name'},
                                    {'index', 'device_name', 'device_id'})):
            raise BridgeError('invalid_params', 'camera.select needs index and device_name')
        index = params.get('index')
        device_name = params.get('device_name')
        if (isinstance(index, bool) or not isinstance(index, int) or
                not 0 <= index <= 255):
            raise BridgeError('invalid_params', 'index must be an integer from 0 to 255')
        if (not isinstance(device_name, str) or not device_name.strip() or
                len(device_name) > 256):
            raise BridgeError('invalid_params', 'device_name must be a non-empty string')
        expected_id = params.get('device_id')
        if 'device_id' in params and (
                not isinstance(expected_id, str) or not expected_id or
                len(expected_id) > 64):
            raise BridgeError('invalid_params', 'device_id must be a non-empty string')
        expected_name = device_name.strip()
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before switching cameras')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before switching cameras')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before switching cameras')
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before switching cameras')
            if self.control_preview.session_active():
                raise BridgeError('busy', 'Stop the live preview session before switching cameras')
            self._check_camera_change_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before switching cameras')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before switching cameras')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A preview export or save is already active')
            try:
                def switch():
                    current = self.application.SelectedCamera
                    if current is not None and (
                            bool(getattr(current, 'Capturing', False)) or
                            bool(getattr(current, 'CapturingSingleFrame', False))):
                        raise BridgeError('busy', 'Stop capture before switching cameras')
                    annotation = getattr(self.application, 'DeepSkyAnnotation', None)
                    if annotation is not None:
                        try:
                            active = bool(getattr(annotation, 'IsActive', False))
                        except Exception:
                            active = False
                        if active:
                            raise BridgeError('busy', 'Close Deep Sky Annotation before switching cameras')
                    mounts = getattr(self.application, 'Mounts', None)
                    mount = getattr(mounts, 'SelectedMount', None) if mounts is not None else None
                    if mount is not None:
                        try:
                            slewing = bool(getattr(mount, 'Slewing', False))
                        except Exception:
                            slewing = False
                        if slewing:
                            raise BridgeError('busy', 'Stop mount motion before switching cameras')
                    items = self._camera_items_native()
                    if items is None:
                        raise BridgeError('unsupported', 'SharpCap camera list is unavailable')
                    if index >= len(items):
                        raise BridgeError('camera_list_changed',
                                          'Camera list changed; refresh the list and try again')
                    target = items[index]
                    if self._camera_name(target) != expected_name:
                        raise BridgeError('camera_list_changed',
                                          'Camera list changed; refresh the list and try again')
                    if expected_id is not None:
                        target_id = self._camera_identity(target)
                        if not target_id or target_id != expected_id:
                            raise BridgeError('camera_list_changed',
                                              'Camera list changed; refresh the list and try again')
                    if not self._same_camera_native(target, current):
                        try:
                            self.application.SelectedCamera = target
                        except Exception as error:
                            raise BridgeError('camera_select_failed', str(error))
                    selected = self.application.SelectedCamera
                    if selected is None or not self._same_camera_native(selected, target, expected_name):
                        raise BridgeError('camera_select_failed',
                                          'SharpCap did not select the requested camera')
                    self._display_cache_invalidated()
                    self._finder_control_changed('camera_changed')
                    self._after_camera_changed()
                    return self.read_snapshot()
                result = self.invoke(switch)
                # The callback runs on SharpCap's UI thread while this request
                # thread holds solves.lock.  Clearing terminal solve/identify
                # state from inside the callback would block the UI thread on
                # that same RLock and deadlock camera switching.  Do it here
                # after the dispatcher round-trip returns, while solves.lock is
                # still held (reentrant on this thread).
                self.solves.clear_terminal()
                self.identify.clear_terminal()
                self.solution_validity.invalidate('camera_changed')
                return result
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()

    def _same_camera_native(self, item, selected, expected_name=None):
        if item is None or selected is None:
            return False
        if item is selected:
            return True
        left = self._camera_name(item)
        right = self._camera_name(selected)
        if expected_name is not None and right != expected_name:
            return False
        left_id = self._camera_text(item, 'VideoDeviceId')
        right_id = self._camera_text(selected, 'VideoDeviceId')
        if left_id and right_id and left_id != right_id:
            return False
        try:
            if str(item) == str(selected):
                return True
        except Exception:
            pass
        if not left or not right or left != right:
            return False
        if left_id and right_id:
            return left_id == right_id
        return True

    def trace_solve(self, stage):
        if self.artifact_directory:
            try:
                with open(os.path.join(self.artifact_directory, 'solve-debug.log'), 'a') as stream:
                    stream.write('%s %s\n' % (time.time(), stage))
            except Exception:
                pass

    def invoke(self, callback):
        result, errors = [], []

        def action():
            try:
                result.append(callback())
            except Exception as error:
                errors.append(error)
                # Structured BridgeError is an expected protocol refusal
                # (validation, busy, connected-mount/Tracking gate).  Do not print it
                # as a SharpCap backend failure; only log unexpected exceptions.
                if not isinstance(error, BridgeError):
                    self.log_backend_error('UI callback')
        self.application.Dispatcher.Invoke(Action(action))
        if errors:
            if not isinstance(errors[0], BridgeError):
                print('Bridge backend error: %s' % errors[0])
            raise errors[0]
        return result[0]


    def log_backend_error(self, stage):
        if self.artifact_directory is None:
            return
        try:
            with open(os.path.join(self.artifact_directory, 'backend-errors.log'), 'a') as stream:
                stream.write('\n%s UTC %s\n%s\n' %
                             (time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()),
                              stage, traceback.format_exc()))
        except Exception as error:
            print('Could not write backend error log: %s' % error)


    def _live_preview_start(self, params):
        return self.control_preview.start(params)

    def _live_preview_status(self, params):
        return self.control_preview.status(params)

    def _live_preview_stop(self, params):
        return self.control_preview.stop(params)

    def _live_preview_frame(self, params):
        return self.control_preview.frame(params)

    # Explicit extension hooks; the Control-only adapter leaves them as no-ops.
    def _capture_solve_axis_meta_native(self):
        """Capture calibration/profile/optics generation when a solve starts."""
        try:
            snapshot = self.read_snapshot()
            if not snapshot.get('connected'):
                return None
            payload = self._sky_frame_native()
        except Exception:
            return None
        frame = dict(payload['frame'])
        frame['camera_device_id'] = snapshot.get('device_id')
        frame['connection_generation'] = snapshot.get('device_generation')
        geometry = geometry_from_frame(snapshot, frame)
        if geometry is None:
            return None
        try:
            described = self.optics_store.describe(geometry)
            active_id = described.get('active_profile_id')
            matches = [item for item in described.get('profiles', [])
                       if isinstance(item, dict) and item.get('id') == active_id]
            entry = matches[0] if len(matches) == 1 else {}
            digest = main_axis_calibration_digest(described, geometry)
        except Exception:
            return None
        return {
            'profile_id': active_id,
            'profile_name': entry.get('name'),
            'optics_generation': self._finder_optics_generation(),
            'calibration_digest': digest,
            'installation_configuration': entry.get('installation_configuration'),
            'geometry_key': geometry.get('geometry_key'),
            'camera_id': frame.get('camera'),
            'camera_device_id': geometry.get('camera_device_id'),
            'connection_generation': geometry.get('connection_generation'),
            'orientation_deg': frame.get('orientation_deg'),
            'mirror': frame.get('mirror'),
        }

    def _after_identify_started(self, binding=None):
        # Phase 04: every new solve attempt starts from SOLVING and invalidates
        # any previous solution/mapping.  R12 also captures a read-only mount
        # baseline so a later external slew/tracking change/disconnect can
        # invalidate the result without issuing any mount command.
        try:
            self._solution_mount_baseline = self.invoke(
                self._read_mount_observation_native)
        except Exception:
            self._solution_mount_baseline = None
        try:
            self._identify_axis_meta = self.invoke(
                self._capture_solve_axis_meta_native)
        except Exception:
            self._identify_axis_meta = None
        self.solution_validity.solve_started(binding)

    def _close_extension(self):
        controller = getattr(self, 'control_preview', None)
        if controller is not None:
            controller.close()

    def _extend_snapshot(self, snapshot):
        pass

    def _display_cache_invalidated(self):
        controller = getattr(self, 'control_preview', None)
        if controller is not None:
            controller.invalidate_cache()

    def _check_reload_extension(self):
        controller = getattr(self, 'control_preview', None)
        if controller is not None and controller.session_active():
            raise BridgeError('busy', 'Stop the live preview session before reloading')

    def close(self):
        """Release adapter-owned references and background watchdog resources."""
        try:
            controller = getattr(self, 'solve_assist', None)
            if controller is not None:
                controller.close()
        except Exception:
            pass
        try:
            self.capture.close()
        except Exception:
            pass
        self._close_extension()
        self.identify.clear_terminal()
        try:
            self.mount.close()
        except Exception:
            pass


    def camera(self):
        camera = self.application.SelectedCamera
        if camera is None:
            raise BridgeError('no_camera', 'No camera selected')
        self._note_device(camera)
        return camera

    def _note_device(self, camera):
        # Device liveness evidence for status only.  SharpCap keeps the
        # selected-camera object across a USB replug, so ``IsOpen`` is the
        # only honest signal here; it is never used to claim a new session.
        try:
            is_open = bool(getattr(camera, 'IsOpen', True))
        except Exception:
            is_open = False
        name = str(camera)
        previous = getattr(self, '_device_state', None)
        if previous is None:
            self._device_state = {'open': is_open, 'camera': name, 'generation': 0}
            return
        if previous['open'] != is_open or previous['camera'] != name:
            if previous['open'] and not is_open:
                self._device_state['generation'] = previous['generation'] + 1
            self._device_state['open'] = is_open
            self._device_state['camera'] = name


    def read_snapshot(self):
        from System import Environment
        process_id = int(Environment.ProcessId)
        camera = self.application.SelectedCamera
        if camera is None:
            snapshot = {'process_id': process_id, 'connected': False, 'device_open': False,
                        'device_state': 'missing', 'device_id': None, 'controls': {}}
            self._extend_snapshot(snapshot)
            return snapshot
        self._note_device(camera)
        controls = {}
        for name in ('Exposure', 'Gain', 'Binning', 'ColourSpace', 'OutputFormat'):
            control = getattr(camera.Controls, name, None)
            if control is not None:
                try:
                    controls[name] = control_metadata(name, control)
                except Exception as error:
                    if name != 'OutputFormat':
                        raise
                    controls[name] = {'available': False, 'read_only': True,
                                      'connected': False, 'error': str(error)}
        capture_area = None
        try:
            capture_area = read_capture_area(camera)
        except Exception:
            capture_area = None
        device = dict(getattr(self, '_device_state', None) or
                      {'open': bool(camera.IsOpen), 'camera': str(camera), 'generation': 0})
        snapshot = {'process_id': process_id, 'connected': bool(camera.IsOpen),
                    'camera': str(camera), 'device_id': self._camera_identity(camera),
                    'build': self.adapter_build,
                    'is_test_camera': bool(camera.IsTestCamera),
                    'capturing': bool(camera.Capturing),
                    'device_open': bool(device.get('open')),
                    'device_generation': int(device.get('generation') or 0),
                    'device_state': 'open' if device.get('open') else 'not_open',
                    'capture_area': capture_area, 'controls': controls}
        self._extend_snapshot(snapshot)
        return snapshot


    def snapshot(self):
        return self.invoke(self.read_snapshot)

    def set_control(self, name, value):
        # Do not queue a control write behind a preview/solve.  A request that
        # arrives late must not land on a camera selected after the caller's
        # snapshot was taken.
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Camera control or preview is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not change controls while solving')
            if self.identify.is_active():
                raise BridgeError('busy', 'Do not change controls while identifying')
            if self.capture_busy():
                raise BridgeError('busy', 'Do not change controls during a capture')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before changing controls')
            result = self._set_control(name, value)
            if name in ('Binning', 'ColourSpace', 'OutputFormat'):
                # ROI/Binning/format changes invalidate the solved image
                # geometry binding; Exposure/Gain do not move the star field.
                self.solution_validity.invalidate('geometry_changed')
                self._finder_control_changed('geometry_changed')
            return result
        finally:
            self.solves.lock.release()

    def _set_control(self, name, value):
        def update():
            camera = self.camera()
            if bool(getattr(camera, 'Capturing', False)) or bool(
                    getattr(camera, 'CapturingSingleFrame', False)):
                raise BridgeError('busy', 'Do not change controls during a capture')
            control = getattr(camera.Controls, name, None)
            if control is None:
                raise BridgeError('unsupported', 'Control not available')
            write_control(name, control, value)
            snapshot = self.read_snapshot()
            if name == 'Binning':
                # A plain control write must not change a user-selected ROI.
                # Only the explicit camera.mode.start task restores the full
                # capture area; here the area is reported read-only.
                snapshot['capture_area'] = read_capture_area(camera)
            return snapshot
        return self.invoke(update)


    def reload_adapter(self):
        # Reload is an admission decision, not a queue: if a capture or solve
        # owns the operation lock, report busy and leave the current adapter
        # untouched.  This avoids waiting on a UI dispatch held by preview.
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Cancel or finish the active solve before reloading')
            if self.identify.is_active():
                raise BridgeError('busy', 'Cancel or finish identification before reloading')
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before reloading')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before reloading')
            self._check_reload_extension()
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before reloading')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before reloading')
            return self._reload_adapter()
        finally:
            self.solves.lock.release()


    def _reload_adapter(self):
        # Fixed modules only, loaded from the locally deployed project.  The
        # Control-only reload never imports an Observing/extension module.
        if not self.preview_lock.acquire(False):
            raise BridgeError('busy', 'Cannot reload while an export or save is active')
        try:
            import importlib
            import bridge.control_api
            import bridge.controls
            import bridge.control_preview
            import bridge.focuser
            import bridge.livestack
            import bridge.capture
            import bridge.catalog
            import bridge.thermal
            import bridge.solar
            import bridge.mount
            import bridge.solve
            import bridge.sharpcap_features
            import bridge.eyepiece_fov
            import bridge.optics_profiles
            import bridge.target_lock
            import bridge.sharpcap_control
            importlib.reload(bridge.control_api)
            importlib.reload(bridge.controls)
            importlib.reload(bridge.control_preview)
            importlib.reload(bridge.focuser)
            importlib.reload(bridge.livestack)
            importlib.reload(bridge.capture)
            importlib.reload(bridge.catalog)
            importlib.reload(bridge.thermal)
            importlib.reload(bridge.solar)
            importlib.reload(bridge.mount)
            importlib.reload(bridge.solve)
            importlib.reload(bridge.sharpcap_features)
            importlib.reload(bridge.eyepiece_fov)
            importlib.reload(bridge.optics_profiles)
            importlib.reload(bridge.target_lock)
            module = importlib.reload(bridge.sharpcap_control)
            # Phase 15B: never inherit a simulation STOP binding across reload.
            replacement = module.SharpCapControlAdapter(self.application, self.artifact_directory)
            try:
                self.close()
            except Exception:
                pass
            return replacement
        except Exception:
            self.log_backend_error('reload_adapter')
            raise
        finally:
            self.preview_lock.release()


    def _display_state_native(self):
        model = getattr(self.application, 'DisplayStretch', None)
        if model is None:
            raise BridgeError('unsupported', 'DisplayStretch model is unavailable')
        values = {}
        for key, name in (('black', 'BlackLevelControl'), ('mid', 'MidLevelControl'),
                          ('white', 'WhiteLevelControl'), ('enabled', 'StretchEnabled')):
            control = getattr(model, name, None)
            if control is None:
                raise BridgeError('unsupported', 'Display control %s is unavailable' % name)
            try:
                value = control.Value
            except Exception as error:
                raise BridgeError('unsupported', 'Cannot read display control %s: %s' % (name, error))
            if key == 'enabled':
                values[key] = bool(value)
            else:
                values[key] = float(value)
        values['negative'] = bool(getattr(model, 'NegativeDisplay', False))
        values['continuous_auto_stretch'] = bool(getattr(model, 'ContinuousAutoStretch', False))
        values['available'] = True
        values.update(self._zoom_state_native())
        return values

    def _zoom_state_native(self):
        application = self.application
        if not hasattr(application, 'ZoomPercent'):
            return {'zoom_available': False, 'zoom': None}
        try:
            value = float(application.ZoomPercent)
        except Exception:
            return {'zoom_available': False, 'zoom': None}
        if not math.isfinite(value) or value < 0:
            return {'zoom_available': False, 'zoom': None}
        return {'zoom_available': True, 'zoom': value}

    def display_zoom_set(self, params):
        if not isinstance(params, dict) or set(params) != {'zoom'}:
            raise BridgeError('invalid_params', 'display.zoom.set needs zoom')
        zoom = params.get('zoom')
        if (isinstance(zoom, bool) or not isinstance(zoom, (int, float)) or
                not math.isfinite(float(zoom)) or float(zoom) != int(zoom) or
                not 0 <= int(zoom) <= 1600):
            raise BridgeError('invalid_params',
                              'zoom must be an integer from 0 to 1600 (0 = Auto)')

        def update():
            application = self.application
            if not hasattr(application, 'ZoomPercent'):
                raise BridgeError('unsupported', 'SharpCap ZoomPercent is unavailable')
            try:
                application.ZoomPercent = int(zoom)
            except Exception as error:
                raise BridgeError('display_zoom_failed', str(error))
            values = self._display_state_native()
            if not values.get('zoom_available'):
                raise BridgeError('unsupported', 'SharpCap ZoomPercent readback is unavailable')
            return values
        return self.invoke(update)

    def display_get(self, params):
        if params:
            raise BridgeError('invalid_params', 'display.get takes no parameters')
        return self.invoke(self._display_state_native)

    def _enable_continuous_auto_stretch_native(self):
        """Best-effort continuous auto stretch for a device preview request.

        Runs on SharpCap's UI dispatcher inside the preview-start admission
        lock; failure never blocks the read-only preview itself.
        """
        model = getattr(self.application, 'DisplayStretch', None)
        if model is None:
            return False
        try:
            if not hasattr(model, 'ContinuousAutoStretch'):
                return False
            model.ContinuousAutoStretch = True
            enabled = bool(getattr(model, 'ContinuousAutoStretch', False))
            if enabled:
                try:
                    model.CalcAutoStretch()
                except Exception:
                    pass
                self._display_cache_invalidated()
            return enabled
        except Exception:
            self.log_backend_error('enable_continuous_auto_stretch')
            return False


    def display_stretch(self, params):
        if not isinstance(params, dict) or set(params) != {'mode'}:
            raise BridgeError('invalid_params',
                              'display.stretch needs mode auto, reset, continuous or continuous_off')
        mode = params.get('mode')
        if mode not in ('auto', 'reset', 'continuous', 'continuous_off'):
            raise BridgeError('invalid_params',
                              'mode must be auto, reset, continuous or continuous_off')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not change display stretch while solving')
            if self.identify.is_active():
                raise BridgeError('busy', 'Do not change display stretch while identifying')

            def update():
                model = getattr(self.application, 'DisplayStretch', None)
                if model is None:
                    raise BridgeError('unsupported', 'DisplayStretch model is unavailable')
                if mode == 'auto':
                    try:
                        model.CalcAutoStretch()
                    except Exception as error:
                        raise BridgeError('display_stretch_failed', str(error))
                elif mode == 'reset':
                    try:
                        model.Reset()
                    except Exception as error:
                        raise BridgeError('display_stretch_failed', str(error))
                else:
                    if not hasattr(model, 'ContinuousAutoStretch'):
                        raise BridgeError('unsupported',
                                          'ContinuousAutoStretch is unavailable')
                    want = mode == 'continuous'
                    try:
                        model.ContinuousAutoStretch = want
                    except Exception as error:
                        raise BridgeError('display_stretch_failed', str(error))
                    try:
                        actual = bool(getattr(model, 'ContinuousAutoStretch', not want))
                    except Exception as error:
                        raise BridgeError('display_stretch_failed', str(error))
                    if actual != want:
                        raise BridgeError('display_stretch_unconfirmed',
                                          'SharpCap did not confirm continuous auto stretch')
                    if want:
                        try:
                            model.CalcAutoStretch()
                        except Exception as error:
                            raise BridgeError('display_stretch_failed', str(error))
                self._display_cache_invalidated()
                return self._display_state_native()
            return self.invoke(update)
        finally:
            self.solves.lock.release()


    def display_set(self, params):
        allowed = {'black', 'mid', 'white', 'enabled'}
        if not isinstance(params, dict) or not params or set(params) - allowed:
            raise BridgeError('invalid_params', 'display.set accepts black, mid, white, enabled')
        for key in ('black', 'mid', 'white'):
            if key in params:
                value = params[key]
                if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                        not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0):
                    raise BridgeError('invalid_params', '%s must be a finite number in [0,1]' % key)
        if 'enabled' in params and not isinstance(params['enabled'], bool):
            raise BridgeError('invalid_params', 'enabled must be a boolean')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not change display stretch while solving')
            if self.identify.is_active():
                raise BridgeError('busy', 'Do not change display stretch while identifying')

            def update():
                model = getattr(self.application, 'DisplayStretch', None)
                if model is None:
                    raise BridgeError('unsupported', 'DisplayStretch model is unavailable')
                mapping = {'black': 'BlackLevelControl', 'mid': 'MidLevelControl',
                           'white': 'WhiteLevelControl', 'enabled': 'StretchEnabled'}
                for key, name in mapping.items():
                    if key not in params:
                        continue
                    control = getattr(model, name, None)
                    if control is None:
                        raise BridgeError('unsupported', 'Display control %s is unavailable' % name)
                    try:
                        control.Value = 1 if (key == 'enabled' and params[key]) else (
                            0 if key == 'enabled' else float(params[key]))
                    except Exception as error:
                        raise BridgeError('display_write_failed', str(error))
                self._display_cache_invalidated()
                return self._display_state_native()
            return self.invoke(update)
        finally:
            self.solves.lock.release()


    def _finder_stop(self, params):
        """Simulation-only priority STOP (exact command `finder.stop`).

        Does not acquire solves.lock, preview_lock or any ordinary task lock:
        Stop must be schedulable while preview/solve/select work is blocked.
        It still uses MountController.stop -> Dispatcher.Invoke and all ASCOM
        identity/capability checks; this method never touches native devices
        directly.
        """
        binding = self._finder_stop_binding
        if binding is None:
            raise BridgeError('forbidden', 'finder.stop is disabled')
        try:
            checked = finder_stop.validate_stop_params(params)
        except finder_stop.FinderStopProtocolError as error:
            raise BridgeError('invalid_params', str(error))
        if (checked['device_id'] != binding['device_id'] or
                checked['session_id'] != binding['session_id']):
            raise BridgeError('forbidden', 'finder.stop simulation binding mismatch')
        channel = getattr(self, '_finder_sim_channel_ref', None)
        if channel is not None and (
                checked.get('finder_sim_request') !=
                channel.bound_request_key()):
            raise BridgeError('forbidden', 'finder.stop simulation binding mismatch')
        invalidated = self._invalidate_finder_intents('finder_stop', stop=True)
        write_generation = invalidated['write_generation']
        pending_cancelled = invalidated['pending_sync_cancelled']
        stop_serial = invalidated['stop_serial']
        submitted_not_revoked = invalidated['submitted_not_revoked']
        # Invalidate an old solution and any in-flight solve turn before the
        # mount call; a later solve completion cannot become FRESH/Sync-able.
        self.solution_validity.invalidate('finder_stop')
        accepted = False
        stopped = False
        reason = None
        error_message = None
        mount_result = None
        try:
            mount_result = self.mount.stop({})
            accepted = True
            stopped = bool(mount_result.get('stopped') is True)
            reason = mount_result.get('reason')
        except BridgeError as error:
            reason = error.code
            error_message = str(error)
            if (error.code in ('mount_stop_failed', 'jog_stop_pending') or
                    getattr(error, 'native_attempted', False)):
                # The native Stop was submitted or attempted; outcome is not
                # confirmed.  Never report stopped without fresh false Slewing.
                accepted = True
                stopped = False
            else:
                accepted = False
                stopped = False
        except Exception as error:
            # Unexpected dispatcher/native failure before a known Stop success.
            reason = 'finder_stop_error'
            error_message = type(error).__name__
            accepted = False
            stopped = False
        if not accepted:
            state = 'unavailable'
        elif stopped:
            state = 'stopped'
        else:
            state = 'unconfirmed'
        with self._finder_intent_lock:
            if accepted and stopped:
                self._finder_stop_unconfirmed = None
            elif accepted and not stopped:
                self._finder_stop_unconfirmed = str(reason or 'stop_unconfirmed')
        result = {
            'stop_id': checked['stop_id'],
            'device_id': checked['device_id'],
            'session_id': checked['session_id'],
            'link_generation': checked['link_generation'],
            'accepted': accepted,
            'stopped': bool(stopped and accepted),
            'unconfirmed': bool(accepted and not stopped),
            'state': state,
            'reason': reason,
            'write_generation': write_generation,
            'stop_serial': stop_serial,
            'pending_sync_cancelled': pending_cancelled,
            'cancelled_sync_intents': invalidated['cancelled_intents'],
            'submitted_sync_not_revoked': submitted_not_revoked,
        }
        if error_message:
            result['error'] = error_message
        if mount_result is not None:
            result['stop_call_ms'] = mount_result.get('stop_call_ms')
            result['observe_ms'] = mount_result.get('observe_ms')
            result['timings'] = mount_result.get('timings')
            result['tracking'] = mount_result.get('tracking')
            mount_payload = mount_result.get('mount')
            state = mount_payload.get('state') if isinstance(mount_payload, dict) else None
            if isinstance(state, dict):
                result['slewing'] = state.get('slewing')
                result['slewing_readable'] = state.get('slewing_readable')
        else:
            result['tracking'] = None
        return result


    # ---- Phase 15E simulation-only explicit Solve & Sync ------------------

    @staticmethod
    def _finder_sync_failure(reason, message=None, detail=''):
        return {'ok': False, 'reason': str(reason or 'sync_unavailable'),
                'message': message if message is not None else MAIN_AXIS_UNAVAILABLE,
                'detail': str(detail or '')}

    def _finder_sync_build_mapping_evidence(self, job, solution, header, frame):
        """Same-job SolveResults.MappingData samples (forward cross-check only)."""
        if not isinstance(job, dict) or header is None:
            return None
        mapping = job.get('mapping')
        if mapping is None:
            return None
        try:
            if not bool(getattr(mapping, 'HasMapping', False)):
                return None
            width = int(frame['width'])
            height = int(frame['height'])
            if width <= 0 or height <= 0:
                return None
            normalized_header = normalize_wcs_header(header, width, height)
            normalized = wcs_values(normalized_header, width, height)
            if normalized is None:
                return None
            from SharpCap.Base import Epoch, RADecPosition
            # SharpCap's provider WCS is TAN while MappingData can carry
            # distortion; on the real Test Camera the two agree to ~0.01 px
            # near the frame center and diverge to ~0.8 px at the corners.
            # Sample a non-collinear cluster near the center where the strict
            # resolver thresholds remain meaningful instead of relaxing them.
            radius = min(140.0, 0.20 * min(float(width), float(height)))
            if radius <= 0.0:
                return None
            center_x = float(width) / 2.0
            center_y = float(height) / 2.0
            offsets = ((-0.8, -0.5), (0.8, -0.5), (-0.4, 0.8), (0.15, 0.0))
            points = []
            for ox, oy in offsets:
                x = center_x + ox * radius
                y = center_y + oy * radius
                if not (0.5 <= x <= width - 0.5 and 0.5 <= y <= height - 0.5):
                    return None
                ra_deg, dec_deg = pixel_to_world(normalized, x, y)
                ra_deg = float(ra_deg) % 360.0
                dec_deg = float(dec_deg)
                if not (math.isfinite(ra_deg) and math.isfinite(dec_deg)):
                    return None
                position = RADecPosition(ra_deg / 15.0, dec_deg, Epoch.J2000, True)
                mapped = mapping.MapCoordinate(position)
                if mapped is None:
                    return None
                mapped_x = float(getattr(mapped, 'X'))
                mapped_y = float(getattr(mapped, 'Y'))
                if not (math.isfinite(mapped_x) and math.isfinite(mapped_y)):
                    return None
                points.append({'x': x, 'y': y, 'ra_deg': ra_deg,
                               'dec_deg': dec_deg, 'mapped_x': mapped_x,
                               'mapped_y': mapped_y})
            return {
                'source': ALLOWED_MAPPING_SOURCE,
                'solution_id': solution['solution_id'],
                'job_id': solution['job_id'],
                'geometry_key': solution['geometry_key'],
                'camera_id': solution['camera_id'],
                'camera_device_id': solution['camera_device_id'],
                'connection_generation': solution['connection_generation'],
                'profile_id': solution['profile_id'],
                'optics_generation': solution['optics_generation'],
                'calibration_digest': solution['calibration_digest'],
                'installation_configuration':
                    solution['installation_configuration'],
                'points': points,
            }
        except Exception:
            return None

    def _finder_sync_collect_native(self, requested_solution_id=None):
        """UI-dispatcher read-only collection + Phase 15D trusted resolution."""
        try:
            snapshot = self.read_snapshot()
        except Exception as error:
            return self._finder_sync_failure('camera_unavailable',
                                             MAIN_AXIS_UNAVAILABLE,
                                             type(error).__name__)
        if not snapshot.get('connected'):
            return self._finder_sync_failure('camera_unavailable',
                                             MAIN_AXIS_UNAVAILABLE)
        try:
            payload = self._sky_frame_native()
        except BridgeError as error:
            return self._finder_sync_failure(error.code, MAIN_AXIS_UNAVAILABLE)
        except Exception as error:
            return self._finder_sync_failure('frame_unavailable',
                                             MAIN_AXIS_UNAVAILABLE,
                                             type(error).__name__)
        frame = dict(payload['frame'])
        frame['camera_device_id'] = snapshot.get('device_id')
        frame['connection_generation'] = snapshot.get('device_generation')
        geometry = geometry_from_frame(snapshot, frame)
        if geometry is None:
            return self._finder_sync_failure('geometry_unavailable',
                                             MAIN_AXIS_UNAVAILABLE)
        try:
            described = self.optics_store.describe(geometry)
        except Exception as error:
            return self._finder_sync_failure('calibration_unavailable',
                                             MAIN_AXIS_UNAVAILABLE,
                                             type(error).__name__)
        try:
            self._sync_solution_from_identify()
        except Exception:
            pass
        try:
            self._observe_solution_motion_native()
        except Exception:
            pass
        try:
            validity = self.solution_validity.check(
                geometry_key=solution_geometry_key(frame))
        except Exception as error:
            return self._finder_sync_failure('validity_unavailable',
                                             MAIN_AXIS_UNAVAILABLE,
                                             type(error).__name__)
        job = self.identify.current
        if not isinstance(job, dict):
            return self._finder_sync_failure('solve_required',
                                             MAIN_AXIS_UNAVAILABLE)
        if job.get('state') != 'succeeded':
            return self._finder_sync_failure('solve_not_ready',
                                             MAIN_AXIS_UNAVAILABLE)
        result = job.get('result')
        if not isinstance(result, dict) or not result.get('success'):
            return self._finder_sync_failure('solve_failed',
                                             MAIN_AXIS_UNAVAILABLE)
        job_id = str(job.get('id') or '')
        solution_id = job_id
        if not job_id:
            return self._finder_sync_failure('solve_not_current',
                                             MAIN_AXIS_UNAVAILABLE)
        if requested_solution_id is not None and \
                requested_solution_id != solution_id:
            return self._finder_sync_failure('solve_not_current',
                                             MAIN_AXIS_UNAVAILABLE,
                                             'requested solve is not the current solve')
        if (validity.get('state') != 'FRESH' or
                validity.get('solution_id') != solution_id):
            return self._finder_sync_failure(
                'solve_not_fresh', MAIN_AXIS_UNAVAILABLE,
                str(validity.get('reason') or 'solution_not_fresh'))
        meta = getattr(self, '_identify_axis_meta', None)
        if not isinstance(meta, dict):
            return self._finder_sync_failure(
                'solve_binding_unavailable', MAIN_AXIS_UNAVAILABLE,
                'solve start calibration binding is unavailable')
        solution = {
            'job_id': job_id,
            'purpose': 'Annotation',
            'state': 'succeeded',
            'success': True,
            'solution_id': solution_id,
            'camera_id': meta.get('camera_id'),
            'camera_device_id': meta.get('camera_device_id'),
            'connection_generation': meta.get('connection_generation'),
            'geometry_key': meta.get('geometry_key'),
            'profile_id': meta.get('profile_id'),
            'optics_generation': meta.get('optics_generation'),
            'calibration_digest': meta.get('calibration_digest'),
            'installation_configuration': meta.get('installation_configuration'),
            'orientation_deg': meta.get('orientation_deg'),
            'mirror': meta.get('mirror'),
            'wcs_source': ALLOWED_WCS_SOURCE,
        }
        provider = getattr(self.application, 'PixelPositionProvider', None)
        provider_can_map = None
        header = None
        wcs_reason = None
        if provider is None:
            wcs_reason = 'provider_unavailable'
        else:
            try:
                provider_can_map = bool(provider.CanMapPixel())
            except Exception:
                provider_can_map = False
            if provider_can_map:
                try:
                    from bridge.sky_overlay import _default_read_header
                    raw_header = _default_read_header(provider)
                    header = adapt_sharpcap_provider_header(
                        raw_header, frame.get('width'), frame.get('height'))
                except Exception:
                    header = None
                    wcs_reason = 'wcs_unavailable'
            else:
                wcs_reason = 'provider_cannot_map'
        mapping_evidence = None
        if header is not None:
            mapping_evidence = self._finder_sync_build_mapping_evidence(
                job, solution, header, frame)
        inputs = {
            'described': described,
            'geometry': geometry,
            'frame': frame,
            'validity': validity,
            'solution': solution,
            'header': header,
            'mapping_evidence': mapping_evidence,
            'wcs_source': ALLOWED_WCS_SOURCE,
            'provider_can_map': provider_can_map,
            'wcs_reason': wcs_reason,
            'optics_generation': self._finder_optics_generation(),
        }
        resolved = resolve_main_axis_j2000(inputs)
        if not resolved.get('ok'):
            return self._finder_sync_failure(
                resolved.get('reason') or 'sync_unavailable',
                resolved.get('message') or MAIN_AXIS_UNAVAILABLE,
                resolved.get('detail'))
        return {
            'ok': True,
            'resolved': resolved,
            'validity': validity,
            'job': job,
            'result': result,
            'frame': frame,
            'geometry': geometry,
            'described': described,
            'solution': solution,
            'header': header,
            'mapping_evidence': mapping_evidence,
            'job_id': job_id,
            'solution_id': solution_id,
            'solve_age_seconds': validity.get('age_seconds'),
            'solve_expires_in_seconds': validity.get('expires_in_seconds'),
        }

    def _finder_sync_binding_native(self, collected, mount_generation, prereq,
                                    authority):
        resolved = collected['resolved']
        frame = collected['frame']
        return {
            'solution_id': resolved['solution_id'],
            'job_id': resolved['job_id'],
            'camera_id': resolved['camera_id'],
            'camera_device_id': resolved['camera_device_id'],
            'connection_generation': resolved['connection_generation'],
            'geometry_key': resolved['geometry_key'],
            'frame_geometry': {
                'camera': frame.get('camera'),
                'width': frame.get('width'),
                'height': frame.get('height'),
                'bit_depth': frame.get('bit_depth'),
                'colour_space': frame.get('colour_space'),
                'binning': frame.get('binning'),
                'crop': list(frame.get('crop') or []),
                'orientation_deg': frame.get('orientation_deg'),
                'mirror': frame.get('mirror'),
            },
            'wcs_source': resolved.get('wcs_source'),
            'normalized_wcs': copy.deepcopy(resolved.get('normalized_wcs')),
            'mapping_evidence_source': resolved.get('mapping_source'),
            'mapping_evidence': copy.deepcopy(collected.get('mapping_evidence')),
            'profile_id': resolved.get('profile_id'),
            'profile_name': resolved.get('profile_name'),
            'optics_generation': resolved.get('optics_generation'),
            'calibration_digest': resolved.get('calibration_digest'),
            'installation_configuration':
                resolved.get('installation_configuration'),
            'active_point': copy.deepcopy(resolved.get('active_point')),
            'mount_binding': {
                'signature': copy.deepcopy(prereq.get('signature')),
                'mount_generation': int(mount_generation),
                'device_id': authority.device_id,
                'session_id': authority.session_id,
                'mount_epoch': prereq.get('epoch'),
            },
        }

    def _finder_sync_prepare_native(self, requested_solution_id):
        authority = self._finder_require_sync()
        # Native capture/recording flags are authoritative even when the
        # capture controller has not observed an external SharpCap recording.
        camera = getattr(self.application, 'SelectedCamera', None)
        if camera is None or not bool(getattr(camera, 'IsOpen', True)):
            return self._finder_sync_failure(
                'camera_unavailable', 'Sync unavailable \u2014 no connected camera')
        for flag_name in ('Capturing', 'CapturingSingleFrame'):
            try:
                active = bool(getattr(camera, flag_name, False))
            except Exception:
                return self._finder_sync_failure(
                    'capture_unreadable', 'Sync unavailable \u2014 capture state is unreadable')
            if active:
                return self._finder_sync_failure(
                    'capture_active',
                    'Sync unavailable \u2014 Wait for the active capture or recording to finish')
        # Mount prerequisites are read before the solve/WCS collection so a
        # Tracking-off request reports the explicit host-tracking hint (and a
        # slew/park/disconnect is reported as such) without treating the
        # prerequisite change as a stale-WCS failure.  Nothing is written.
        snapshot_mount = read_mount_snapshot(self.application)
        mount = selected_mount(self.application)
        if mount is None or not snapshot_mount.get('selected'):
            return self._finder_sync_failure(
                'mount_not_selected', 'Sync unavailable \u2014 no connected mount')
        mount_generation = self._finder_note_mount_snapshot_locked(snapshot_mount)
        try:
            prereq = mount_sync_prerequisites(
                mount, snapshot_mount.get('identity'))
        except BridgeError as error:
            return self._finder_sync_failure(error.code, str(error))
        except Exception as error:
            return self._finder_sync_failure(
                'mount_state_unreadable', 'Sync unavailable \u2014 mount state unreadable',
                type(error).__name__)
        collected = self._finder_sync_collect_native(requested_solution_id)
        if not collected.get('ok'):
            return collected
        resolved = collected['resolved']
        validity = collected['validity']
        state = snapshot_mount.get('state') if isinstance(
            snapshot_mount.get('state'), dict) else {}
        identity = snapshot_mount.get('identity') if isinstance(
            snapshot_mount.get('identity'), dict) else {}
        mount_name = (identity.get('mount_name') or
                      state.get('identity', {}).get('mount_name') or '')
        mount_epoch = state.get('epoch')
        camera_offset = None
        try:
            pos = collected['result'].get('position') or {}
            ra_raw = pos.get('right_ascension_raw')
            dec_raw = pos.get('declination_raw')
            if (ra_raw is not None and dec_raw is not None and
                    'J2000' in str(pos.get('epoch') or '').upper()):
                cam_ra_deg = (float(ra_raw) % 24.0) * 15.0
                cam_dec = float(dec_raw)
                if math.isfinite(cam_ra_deg) and math.isfinite(cam_dec):
                    camera_offset = angular_separation_deg(
                        resolved['ra_deg'], resolved['dec_deg'],
                        cam_ra_deg, cam_dec)
                    if not math.isfinite(camera_offset):
                        camera_offset = None
        except Exception:
            camera_offset = None
        mount_separation = None
        try:
            if 'J2000' in str(mount_epoch or '').upper():
                mra = state.get('ra_hours')
                mdec = state.get('dec_deg')
                if mra is not None and mdec is not None:
                    mra_deg = (float(mra) % 24.0) * 15.0
                    mdec = float(mdec)
                    if math.isfinite(mra_deg) and math.isfinite(mdec):
                        mount_separation = angular_separation_deg(
                            resolved['ra_deg'], resolved['dec_deg'],
                            mra_deg, mdec)
                        if not math.isfinite(mount_separation):
                            mount_separation = None
        except Exception:
            mount_separation = None
        binding = self._finder_sync_binding_native(
            collected, mount_generation, prereq, authority)
        preview = {
            'label': finder_sync.SYNC_LABEL,
            'epoch': 'J2000',
            'profile_id': resolved.get('profile_id'),
            'profile_name': resolved.get('profile_name'),
            'mount_name': mount_name,
            'mount_epoch': mount_epoch,
            'solve_age_seconds': collected.get('solve_age_seconds'),
            'solve_expires_in_seconds': validity.get('expires_in_seconds'),
            'camera_center_offset_deg': camera_offset,
            'mount_separation_deg': mount_separation,
            'will_update': finder_sync.SYNC_WILL_UPDATE_TEXT,
            'cancel_default': True,
        }
        return {
            'ok': True,
            'job_id': collected['job_id'],
            'solution_id': collected['solution_id'],
            'ra_hours': resolved['ra_hours'],
            'dec_deg': resolved['dec_deg'],
            'epoch': 'J2000',
            'binding': binding,
            'preview': preview,
            'solve_age_seconds': collected.get('solve_age_seconds'),
            'solve_expires_in_seconds': collected.get('solve_expires_in_seconds'),
        }

    def _finder_sync_prepare(self, params):
        authority = self._finder_require_sync()
        try:
            checked = finder_sync.validate_prepare_params(params)
        except finder_sync.FinderSyncError as error:
            raise BridgeError('invalid_params', str(error))
        self._finder_check_sync_binding(checked)
        stop_unconfirmed = self._finder_stop_unconfirmed_reason()
        if stop_unconfirmed is not None:
            return finder_sync.rejection_result(
                checked['operation_id'], 'stop_unconfirmed',
                'Sync unavailable \u2014 Confirm mount stop first',
                solution_id=checked['solution_id'],
                device_id=authority.device_id,
                session_id=authority.session_id,
                write_generation=authority.current_generation,
                stop_serial=authority.current_stop_serial)
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            reason = None
            message = None
            if self.control_priority.is_set():
                reason, message = 'busy', 'A manual move is being admitted'
            elif self.solve_assist_active():
                reason, message = 'solve_assist_active', \
                    'Wait for Solve Assist to finish before syncing'
            elif self.identify.is_active():
                reason, message = 'solve_in_progress', \
                    'Wait for the active solve to finish'
            elif self.solves.is_active():
                reason, message = 'busy', 'Wait for the active solve to finish'
            elif self.capture_busy():
                reason, message = 'capture_active', \
                    'Wait for the active capture or recording to finish'
            elif self.mount.has_active_jog() or self.mount.has_active_task():
                reason, message = 'mount_busy', \
                    'Wait for the mount task or jog to finish'
            if reason is not None:
                return finder_sync.rejection_result(
                    checked['operation_id'], reason,
                    'Sync unavailable \u2014 ' + message,
                    solution_id=checked['solution_id'],
                    device_id=authority.device_id,
                    session_id=authority.session_id,
                    write_generation=authority.current_generation,
                    stop_serial=authority.current_stop_serial)
            generation_before = authority.current_generation
            outcome = self.invoke(
                lambda: self._finder_sync_prepare_native(checked['solution_id']))
            if not outcome.get('ok'):
                return finder_sync.rejection_result(
                    checked['operation_id'],
                    outcome.get('reason') or 'sync_unavailable',
                    outcome.get('message') or MAIN_AXIS_UNAVAILABLE,
                    solution_id=checked['solution_id'],
                    device_id=authority.device_id,
                    session_id=authority.session_id,
                    write_generation=authority.current_generation,
                    stop_serial=authority.current_stop_serial)
            data = {
                'job_id': outcome['job_id'],
                'ra_hours': outcome['ra_hours'],
                'dec_deg': outcome['dec_deg'],
                'epoch': outcome['epoch'],
                'preview': outcome['preview'],
                'solve_age_seconds': outcome.get('solve_age_seconds'),
                'solve_expires_in_seconds': outcome.get('solve_expires_in_seconds'),
                'binding': outcome['binding'],
            }
            return authority.prepare(
                checked['operation_id'], checked['solution_id'], data,
                expected_generation=generation_before)
        except finder_sync.FinderSyncProtocolError as error:
            raise BridgeError('invalid_params', str(error))
        finally:
            self.solves.lock.release()

    def _finder_sync_confirm(self, params):
        authority = self._finder_require_sync()
        try:
            checked = finder_sync.validate_confirm_params(params)
        except finder_sync.FinderSyncError as error:
            raise BridgeError('invalid_params', str(error))
        self._finder_check_sync_binding(checked)
        if self._finder_stop_unconfirmed_reason() is not None:
            return finder_sync.rejection_result(
                checked['operation_id'], 'stop_unconfirmed',
                'Sync unavailable \u2014 Confirm mount stop first',
                intent_id=checked['intent_id'],
                device_id=authority.device_id,
                session_id=authority.session_id,
                write_generation=authority.current_generation,
                stop_serial=authority.current_stop_serial)
        claim = authority.claim_confirm(
            checked['operation_id'], checked['intent_id'])
        if not claim.get('claimed'):
            return claim.get('result')
        intent = claim['intent']
        intent_id = intent['intent_id']
        operation_id = intent['operation_id']
        if not self.solves.lock.acquire(False):
            return authority.finish(
                intent_id, operation_id, 'rejected', reason='busy',
                message='Sync unavailable \u2014 Preview, control or solve is active')
        holder = {'submitted': False}
        try:
            def reject(code, message):
                return authority.finish(
                    intent_id, operation_id, 'rejected', reason=code,
                    message=message)

            if self.control_priority.is_set():
                return reject('busy', 'Sync unavailable \u2014 A manual move is being admitted')
            if self.solve_assist_active():
                return reject('solve_assist_active',
                              'Sync unavailable \u2014 Wait for Solve Assist to finish')
            if self.identify.is_active() or self.solves.is_active():
                return reject('solve_in_progress',
                              'Sync unavailable \u2014 solve is still active')
            if self.capture_busy():
                return reject('capture_active',
                              'Sync unavailable \u2014 capture or recording is active')
            if self.mount.has_active_jog() or self.mount.has_active_task():
                return reject('mount_busy',
                              'Sync unavailable \u2014 mount task or jog is active')
            try:
                self._sync_solution_from_identify()
            except Exception:
                pass
            try:
                self._refresh_solution_geometry()
            except Exception:
                pass

            def precheck(mount, identity):
                if selected_mount(self.application) is not mount:
                    raise BridgeError('mount_changed',
                                      'Selected mount changed; Sync was refused')
                if self.solve_assist_active():
                    raise BridgeError('solve_assist_active',
                                      'Wait for Solve Assist to finish')
                camera = getattr(self.application, 'SelectedCamera', None)
                if camera is None or not bool(getattr(camera, 'IsOpen', True)):
                    raise BridgeError('camera_unavailable',
                                      'Selected camera is unavailable')
                for flag_name in ('Capturing', 'CapturingSingleFrame'):
                    try:
                        active = bool(getattr(camera, flag_name, False))
                    except Exception:
                        raise BridgeError('capture_unreadable',
                                          'Capture state is unreadable')
                    if active:
                        raise BridgeError('capture_active',
                                          'Wait for the active capture or recording to finish')
                prereq = mount_sync_prerequisites(mount, identity)
                mount_snapshot = read_mount_snapshot(self.application)
                observed_generation = self._finder_note_mount_snapshot_locked(
                    mount_snapshot)
                expected_mount = intent['binding'].get('mount_binding') or {}
                if (int(observed_generation) != int(expected_mount.get('mount_generation', -1)) or
                        prereq.get('signature') != expected_mount.get('signature')):
                    raise BridgeError('sync_target_changed',
                                      'Mount binding changed; solve and confirm again')
                collected = self._finder_sync_collect_native(intent['solution_id'])
                if not collected.get('ok'):
                    raise BridgeError(
                        collected.get('reason') or 'sync_unavailable',
                        collected.get('message') or MAIN_AXIS_UNAVAILABLE)
                resolved = collected['resolved']
                current_binding = self._finder_sync_binding_native(
                    collected, observed_generation, prereq, authority)
                if not _finder_sync_binding_equivalent(
                        intent.get('binding'), current_binding):
                    raise BridgeError('sync_target_changed',
                                      'Sync target or WCS/geometry/calibration changed; solve and confirm again')
                separation = angular_separation_deg(
                    float(intent['ra_hours']) * 15.0, float(intent['dec_deg']),
                    float(resolved['ra_hours']) * 15.0,
                    float(resolved['dec_deg'])) * 3600.0
                if (resolved.get('epoch') != intent.get('epoch') or
                        separation > FINDER_SYNC_RECHECK_SKY_ARCSEC):
                    raise BridgeError('sync_target_changed',
                                      'Main-axis coordinate changed; solve and confirm again')
                # Only sub-tolerance provider jitter was observed; write the
                # exact unrounded coordinate the operator confirmed.
                return {'ra_hours': intent['ra_hours'],
                        'dec_deg': intent['dec_deg'],
                        'epoch': 'J2000'}

            def commit(commit_identity, commit_mount, target):
                if selected_mount(self.application) is not commit_mount:
                    raise BridgeError('mount_changed',
                                      'Selected mount changed before Sync')
                ok, why = authority.mark_submitting(
                    intent_id, operation_id,
                    intent['write_generation'], intent['stop_serial'])
                if not ok:
                    raise BridgeError(
                        'sync_superseded',
                        'Sync confirmation is no longer valid' +
                        ('' if why is None else ' (%s)' % why))
                holder['submitted'] = True
                # Any real write attempt invalidates old solve/projections.
                # Electronic coaxial calibration and target identity remain.
                self.solution_validity.invalidate('finder_sync')
                try:
                    self.angular_scale_cache.clear()
                except Exception:
                    pass
                try:
                    self._display_cache_invalidated()
                except Exception:
                    pass
                try:
                    self._finder_control_changed('finder_sync_write', stop=False)
                except Exception:
                    pass

            try:
                mount_result = self.mount.finder_sync_submit(precheck, commit)
            except BridgeError as error:
                if getattr(error, 'native_attempted', False) or holder.get('submitted'):
                    return authority.finish(
                        intent_id, operation_id, 'unconfirmed',
                        reason=error.code)
                return authority.finish(
                    intent_id, operation_id, 'rejected',
                    reason=error.code, message=str(error))
            except Exception as error:
                if holder.get('submitted'):
                    return authority.finish(
                        intent_id, operation_id, 'unconfirmed',
                        reason='dispatcher_uncertain')
                return authority.finish(
                    intent_id, operation_id, 'rejected',
                    reason='dispatch_failed',
                    message='Sync unavailable \u2014 host dispatch failed')
            return authority.finish(
                intent_id, operation_id, 'accepted',
                native_target=mount_result.get('target'))
        finally:
            self.solves.lock.release()

    def _finder_sync_cancel(self, params):
        authority = self._finder_require_sync()
        try:
            checked = finder_sync.validate_cancel_params(params)
        except finder_sync.FinderSyncError as error:
            raise BridgeError('invalid_params', str(error))
        self._finder_check_sync_binding(checked)
        return authority.cancel(
            checked['operation_id'],
            intent_id=checked.get('intent_id'),
            solution_id=checked.get('solution_id'))

    def _finder_sync_status(self, params):
        authority = self._finder_require_sync()
        try:
            checked = finder_sync.validate_status_params(params)
        except finder_sync.FinderSyncError as error:
            raise BridgeError('invalid_params', str(error))
        self._finder_check_sync_binding(checked)
        try:
            return authority.status(checked['operation_id'])
        except finder_sync.FinderSyncError as error:
            raise BridgeError(error.code, 'Finder Sync operation not found')

    def _mount_goto(self, params):
        # Serialize admission with capture starts and every other exclusive
        # UI operation without taking a lock inside the SharpCap callback.
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before moving the mount')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before moving the mount')
            result = self.mount.start(params)
            self.solution_validity.invalidate('mount_goto')
            self._finder_control_changed('mount_goto')
            return result
        finally:
            self.solves.lock.release()

    def _mount_stop(self, params):
        result = self.mount.stop(params)
        self.solution_validity.invalidate('mount_stop')
        self._finder_control_changed('mount_stop')
        return result

    def _mount_sync(self, params):
        if self.solve_assist_active():
            raise BridgeError('busy', 'Wait for Solve Assist to finish before syncing the mount')
        result = self.mount.sync(params)
        self.solution_validity.invalidate('mount_sync')
        self._finder_control_changed('mount_sync')
        return result

    def _mount_tracking_set(self, params):
        if self.solve_assist_active():
            raise BridgeError('busy', 'Wait for Solve Assist to finish before changing Tracking')
        result = self.mount.set_tracking(params)
        if isinstance(result, dict) and result.get('changed'):
            self.solution_validity.invalidate('mount_tracking_changed')
            self._finder_control_changed('mount_tracking_changed')
        return result

    def _jog_start_priority(self, params):
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before moving the mount')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before moving the mount')
            self.control_priority.set()
            try:
                result = self.mount.jog_start(params)
                self.solution_validity.invalidate('mount_jog')
                self._finder_control_changed('mount_jog')
                return result
            finally:
                self.control_priority.clear()
        finally:
            self.solves.lock.release()

    def save_viewed(self, params):
        """Trigger SharpCap's native 'save image exactly as shown' action.

        Calls the public DisplayStretch.SaveAsViewed() method without a path so
        SharpCap chooses its configured capture folder and filename template.
        The bridge must not invent or move files: SharpCap's own notification
        points at the saved file and must remain valid.
        """
        if params:
            raise BridgeError('invalid_params', 'camera.save_viewed takes no parameters')
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Wait for the active solve to finish')
            if self.identify.is_active():
                raise BridgeError('busy', 'Wait for the active identification to finish')
            if self.solve_assist_active():
                raise BridgeError('busy', 'Wait for Solve Assist to finish before saving')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            if not self.preview_lock.acquire(False):
                raise BridgeError('busy', 'A snapshot export is already active')
            try:
                if self.mount.has_active_jog() or self.mount.has_active_task():
                    raise BridgeError('busy', 'Wait for mount motion to finish before saving')
                started = time.monotonic()

                def save():
                    try:
                        camera = self.camera()
                    except BridgeError as error:
                        if error.code == 'no_camera':
                            raise BridgeError('camera_disconnected', 'No camera selected')
                        raise
                    if not bool(getattr(camera, 'IsOpen', True)):
                        raise BridgeError('camera_disconnected', 'Selected camera is not open')
                    if bool(getattr(camera, 'Capturing', False)) or bool(
                            getattr(camera, 'CapturingSingleFrame', False)):
                        raise BridgeError('busy', 'Stop capture before saving a viewed image')
                    if self.capture_busy():
                        raise BridgeError('busy', 'Wait for the active capture or recording to finish')
                    format_control = getattr(getattr(camera, 'Controls', None), 'OutputFormat', None)
                    if format_control is not None:
                        try:
                            format_value = getattr(format_control, 'Value', None)
                        except Exception:
                            format_value = None
                        if parse_output_format(format_value)['kind'] == 'video':
                            raise BridgeError(
                                'capture_format_unsupported',
                                'Switch OutputFormat to PNG or FITS to save the viewed image')
                    model = getattr(self.application, 'DisplayStretch', None)
                    save_viewed = getattr(model, 'SaveAsViewed', None)
                    if not callable(save_viewed):
                        raise BridgeError('unsupported', 'SharpCap SaveAsViewed is unavailable')
                    try:
                        save_viewed()
                    except Exception as error:
                        raise BridgeError('save_viewed_failed', str(error))
                    folder = ''
                    try:
                        folder = str(getattr(self.application, 'CaptureFolder', '') or '')
                    except Exception:
                        folder = ''
                    return {'camera': str(camera), 'folder': folder}

                try:
                    details = self.invoke(save)
                except BridgeError:
                    raise
                except Exception as error:
                    raise BridgeError('save_viewed_failed', str(error))
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                return {'backend': 'DisplayStretch.SaveAsViewed', 'triggered': True,
                        'elapsed_ms': elapsed_ms, 'camera': details.get('camera'),
                        'folder': details.get('folder')}
            finally:
                self.preview_lock.release()
        finally:
            self.solves.lock.release()


    def describe(self, root):
        def inspect():
            if root == 'application':
                obj = self.application
                return {'root': root,
                        'members': sorted(name for name in dir(obj) if not name.startswith('_'))}
            elif root == 'display_stretch':
                obj = self.application.DisplayStretch
            elif root == 'frame_type':
                raise BridgeError('unsupported', 'Frame type inspection is unavailable')
            else:
                obj = self.camera()
                if root == 'controls':
                    obj = obj.Controls
                elif root in ('exposure', 'gain', 'binning'):
                    obj = getattr(obj.Controls, root.capitalize(), None)
            if obj is None:
                return {'root': root, 'available': False}
            return {'root': root, 'members': sorted(n for n in dir(obj) if not n.startswith('_')),
                    'details': describe_type(obj.GetType()) if root in
                    ('exposure', 'gain', 'binning', 'display_stretch') else None}
        return self.invoke(inspect)

