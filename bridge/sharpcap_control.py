"""Control-only SharpCap adapter used by the default Control entry.

This module has no Observing, preview, frame-production or browser-annotation
implementation. The experimental Observing adapter lives separately in
bridge.sharpcap and is loaded only by manual entry; the default Control entry
uses only this adapter.
Import it inside SharpCap's embedded scripting runtime.
"""
import math
import os
import threading
import time
import traceback
import importlib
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
from bridge.mount import MountController
from bridge.solve import SolveController, native_identify_start
from bridge.sharpcap_features import SharpCapFeatureController
from bridge.thermal import read_thermal_status, set_cooler_on, set_target_temperature

# Delivery marker for the Control-only adapter build.
ADAPTER_BUILD = 'touchui-adapter-20261220b'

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

    def __init__(self, application, artifact_directory=None):
        self.application = application
        self.artifact_directory = artifact_directory
        self.adapter_build = self.ADAPTER_BUILD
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
            'annotation.identify.start': self.annotation_identify_start,
            'annotation.identify.status': self.annotation_identify_status,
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
            'mount.status': self.mount.status,
            'mount.list': self.mount.list_mounts,
            'mount.goto': self._mount_goto,
            'mount.stop': self.mount.stop,
            'mount.sync': self.mount.sync,
            'mount.tracking.set': self.mount.set_tracking,
            'mount.jog.rates': self.mount.jog_rates,
            'mount.jog.start': self._jog_start_priority,
            'mount.jog.status': self.mount.jog_status,
            'mount.jog.heartbeat': self.mount.jog_heartbeat,
            'mount.jog.stop': self.mount.jog_stop,
            'scope.keep_awake.set': self.scope_keep_awake_set,
            'scope.live_view.restore': self.scope_live_view_restore,
            'scope.night_mode.set': self.scope_night_mode_set,
            'scope.status': self.scope_status,
            'scope.target_name.set': self.scope_target_name_set,
        }
        if sorted(self.command_handlers) != sorted(CONTROL_ADAPTER_COMMANDS):
            raise RuntimeError('Control adapter command registration mismatch')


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


    def annotation_identify_start(self, params):
        """Start the annotation-purpose solve and return immediately."""
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not identify while a solve is active')
            if self.capture_busy():
                raise BridgeError('busy', 'Wait for the active capture or recording to finish')
            started = self.identify.start(params)
            # Re-identification invalidates the previous calibration as soon
            # as the new job is accepted.  If the new solve fails or is
            # cancelled, the old labels must not reappear against the new
            # attempt.
            self._after_identify_started()
            return started
        finally:
            self.solves.lock.release()


    def annotation_identify_status(self, params):
        return self.identify.status(params)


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
        if not isinstance(params, dict) or set(params) != {'index', 'device_name'}:
            raise BridgeError('invalid_params', 'camera.select needs index and device_name')
        index = params.get('index')
        device_name = params.get('device_name')
        if (isinstance(index, bool) or not isinstance(index, int) or
                not 0 <= index <= 255):
            raise BridgeError('invalid_params', 'index must be an integer from 0 to 255')
        if (not isinstance(device_name, str) or not device_name.strip() or
                len(device_name) > 256):
            raise BridgeError('invalid_params', 'device_name must be a non-empty string')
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
    def _after_identify_started(self):
        pass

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
                        'device_state': 'missing', 'controls': {}}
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
                    'camera': str(camera), 'build': self.adapter_build,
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
            return self._set_control(name, value)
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
            module = importlib.reload(bridge.sharpcap_control)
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

    def display_stretch(self, params):
        if not isinstance(params, dict) or set(params) != {'mode'}:
            raise BridgeError('invalid_params', 'display.stretch needs mode auto or reset')
        mode = params.get('mode')
        if mode not in ('auto', 'reset'):
            raise BridgeError('invalid_params', 'mode must be auto or reset')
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
                try:
                    if mode == 'auto':
                        model.CalcAutoStretch()
                    else:
                        model.Reset()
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
            return self.mount.start(params)
        finally:
            self.solves.lock.release()

    def _jog_start_priority(self, params):
        if self.control_priority.is_set():
            raise BridgeError('busy', 'A manual move is being admitted')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.capture_busy():
                raise BridgeError('busy', 'Stop capture before moving the mount')
            self.control_priority.set()
            try:
                return self.mount.jog_start(params)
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

