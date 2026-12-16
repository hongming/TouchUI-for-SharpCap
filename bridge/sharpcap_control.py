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
from bridge.control_api import CONTROL_ADAPTER_COMMANDS
from bridge.control_preview import ControlPreviewController
from bridge.controls import control_metadata, read_capture_area, write_control
from bridge.core import BridgeError
from bridge.mount import MountController
from bridge.solve import SolveController, native_identify_start
from bridge.sharpcap_features import SharpCapFeatureController

# Delivery marker for the Control-only adapter build.
ADAPTER_BUILD = 'pockethc-adapter-20261217b'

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

    def __init__(self, application, artifact_directory=None):
        self.application = application
        self.artifact_directory = artifact_directory
        self.adapter_build = self.ADAPTER_BUILD
        # Lock order: solves.lock (admission/solve/control/reload) is always
        # taken before preview_lock (serialized native save/export resource).
        self.preview_lock = threading.Lock()
        # Set while a manual-move command is being dispatched.
        self.control_priority = threading.Event()
        self.solves = SolveController(application, self.invoke, self.read_snapshot,
                                      trace=self.trace_solve)
        self.identify = SolveController(application, self.invoke, self.read_snapshot,
                                        trace=self.trace_solve, starter=native_identify_start,
                                        require_test_camera=False, require_no_mount=False)
        self.mount = MountController(application, self.invoke, trace=self.trace_solve)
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
            'camera.format.set': self.set_format,
            'camera.save_viewed': self.save_viewed,
            'display.get': self.display_get,
            'display.stretch': self.display_stretch,
            'display.set': self.display_set,
            'live_preview.frame': self._live_preview_frame,
            'live_preview.start': self._live_preview_start,
            'live_preview.status': self._live_preview_status,
            'live_preview.stop': self._live_preview_stop,
            'mount.status': self.mount.status,
            'mount.goto': self.mount.start,
            'mount.stop': self.mount.stop,
            'mount.sync': self.mount.sync,
            'mount.tracking.set': self.mount.set_tracking,
            'mount.jog.rates': self.mount.jog_rates,
            'mount.jog.start': self._jog_start_priority,
            'mount.jog.status': self.mount.jog_status,
            'mount.jog.heartbeat': self.mount.jog_heartbeat,
            'mount.jog.stop': self.mount.jog_stop,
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
        for name in ('Exposure', 'Gain', 'Binning', 'ColourSpace'):
            control = getattr(camera.Controls, name, None)
            if control is not None:
                controls[name] = control_metadata(name, control)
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
            return self._set_control(name, value)
        finally:
            self.solves.lock.release()

    def _set_control(self, name, value):
        def update():
            camera = self.camera()
            if camera.Capturing:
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
            import bridge.catalog
            import bridge.solar
            import bridge.mount
            import bridge.solve
            import bridge.sharpcap_features
            import bridge.sharpcap_control
            importlib.reload(bridge.control_api)
            importlib.reload(bridge.controls)
            importlib.reload(bridge.control_preview)
            importlib.reload(bridge.catalog)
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
        return values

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


    def _jog_start_priority(self, params):
        self.control_priority.set()
        try:
            return self.mount.jog_start(params)
        finally:
            self.control_priority.clear()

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
                    if bool(getattr(camera, 'Capturing', False)):
                        raise BridgeError('busy', 'Stop capture before saving a viewed image')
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

