"""SharpCap-native controls used by the no-image control page.

The control page deliberately transfers no images.  These commands therefore
delegate to SharpCap's own Deep Sky Annotation / plate-solve UI so the result
and any annotation overlay appear in SharpCap's window, while the page only
shows short status text.

Imported inside SharpCap's IronPython runtime; keep module-level imports to the
Python standard library so CPython tests can import it with a small fake
System module.
"""
import threading
import time

from bridge.core import BridgeError


class SharpCapFeatureController(object):
    def __init__(self, application, invoke, trace=None):
        self.application = application
        self.invoke = invoke
        self.trace = trace or (lambda stage: None)
        self.annotation_started_at = None
        self.annotation_mode = None

    def _validate(self, params, allowed):
        if not isinstance(params, dict):
            raise BridgeError('invalid_params', 'Expected a parameter object')
        extra = set(params) - set(allowed)
        if extra:
            raise BridgeError('invalid_params', 'Unsupported parameters: %s' %
                              ', '.join(sorted(str(key) for key in extra)))

    def _status_native(self):
        """Read annotation/provider state on SharpCap's UI thread."""
        annotation = getattr(self.application, 'DeepSkyAnnotation', None)
        provider = getattr(self.application, 'PixelPositionProvider', None)
        status = {
            'available': annotation is not None,
            'active': False,
            'has_plate_solve_info': False,
            'describe': None,
            'failure': None,
            'can_map_pixel': False,
            'can_goto': False,
        }
        if annotation is not None:
            try:
                status['active'] = bool(getattr(annotation, 'IsActive', False))
            except Exception:
                pass
            try:
                status['has_plate_solve_info'] = bool(
                    getattr(annotation, 'HasPlateSolveInfo', False))
            except Exception as error:
                status['failure'] = str(error)
        if provider is not None:
            for key, member in (('can_map_pixel', 'CanMapPixel'),
                                ('can_goto', 'CanGoto')):
                try:
                    value = getattr(provider, member, None)
                    status[key] = bool(value() if callable(value) else value)
                except Exception:
                    pass
            try:
                value = provider.DescribePlateSolveInfo()
                status['describe'] = None if value is None else str(value)
            except Exception:
                pass
            try:
                value = provider.FailureMessage
                if value is not None:
                    status['failure'] = str(value)
            except Exception:
                pass
        return status

    @staticmethod
    def _find_reticule(reticules, name):
        try:
            count = int(reticules.Count)
        except Exception:
            return None
        wanted = str(name).strip().lower()
        for index in range(count):
            try:
                item = reticules[index]
            except Exception:
                try:
                    item = reticules.get_Item(index)
                except Exception:
                    item = None
            if item is None:
                continue
            try:
                item_name = str(getattr(item, 'Name', '')).strip().lower()
            except Exception:
                item_name = ''
            if item_name == wanted:
                return item
        return None

    def _reticule_native(self):
        """Read SharpCap's native reticule selection on the UI thread."""
        status = {
            'available': False,
            'active': False,
            'selected': None,
            'visible': False,
            'crosshair_available': False,
            'no_reticule_available': False,
        }
        reticules = getattr(self.application, 'Reticules', None)
        if reticules is None:
            return status
        try:
            crosshair = self._find_reticule(reticules, 'Alternative Crosshair')
            none = self._find_reticule(reticules, 'No Reticule')
            selected_obj = reticules.SelectedReticule
            selected = (str(getattr(selected_obj, 'Name', ''))
                        if selected_obj is not None else None)
            visible = bool(getattr(reticules, 'IsVisible', False))
            selected_lower = (selected or '').strip().lower()
            status.update({
                'available': bool(crosshair is not None and none is not None),
                'active': bool(selected_lower == 'alternative crosshair' and visible),
                'selected': selected,
                'visible': visible,
                'crosshair_available': crosshair is not None,
                'no_reticule_available': none is not None,
            })
        except Exception as error:
            status['error'] = str(error)
        return status

    def reticule_status(self, params):
        self._validate(params, ())
        return self.invoke(self._reticule_native)

    def reticule_set(self, params):
        """Enable/disable only SharpCap's Alternative Crosshair reticule.

        Hiding is done by selecting SharpCap's built-in No Reticule entry
        because IReticules.IsVisible is read-only.  This only changes the
        SharpCap display overlay; it never touches the camera, mount, Tracking
        or motion state.
        """
        self._validate(params, ('enabled',))
        enabled = params.get('enabled')
        if not isinstance(enabled, bool):
            raise BridgeError('invalid_params', 'enabled must be true or false')

        def update():
            reticules = getattr(self.application, 'Reticules', None)
            if reticules is None:
                raise BridgeError('unsupported', 'SharpCap reticules are unavailable')
            target_name = 'Alternative Crosshair' if enabled else 'No Reticule'
            item = self._find_reticule(reticules, target_name)
            if item is None:
                raise BridgeError('unsupported',
                                  'SharpCap reticule mode is unavailable: %s' % target_name)
            actual_name = str(getattr(item, 'Name', target_name))
            self.trace('reticule set: %s' % actual_name)
            try:
                reticules.SelectedReticule = item
            except Exception as error:
                raise BridgeError('reticule_failed', str(error))
            status = self._reticule_native()
            selected = str(status.get('selected') or '').strip().lower()
            visible = bool(status.get('visible'))
            if selected != actual_name.strip().lower() or visible != enabled:
                raise BridgeError('reticule_failed',
                                  'SharpCap did not switch to %s' % actual_name)
            return status
        return self.invoke(update)

    def status(self, params):
        self._validate(params, ())
        def read():
            status = self._status_native()
            started = self.annotation_started_at
            status['mode'] = self.annotation_mode
            status['elapsed_seconds'] = (None if started is None else
                                         round(time.monotonic() - started, 1))
            return status
        return self.invoke(read)

    def start(self, params):
        """Start SharpCap's own Deep Sky Annotation plate solve."""
        self._validate(params, ('mode',))
        mode = str(params.get('mode', 'nearby')).strip().lower()
        if mode not in ('nearby', 'global'):
            raise BridgeError('invalid_params', 'mode must be nearby or global')

        def begin():
            camera = getattr(self.application, 'SelectedCamera', None)
            if camera is None:
                raise BridgeError('no_camera', 'No camera selected in SharpCap')
            if bool(getattr(camera, 'Capturing', False)) or bool(
                    getattr(camera, 'CapturingSingleFrame', False)):
                raise BridgeError('busy', 'Stop capture before starting annotation')
            annotation = getattr(self.application, 'DeepSkyAnnotation', None)
            if annotation is None:
                raise BridgeError('annotation_unavailable',
                                  'SharpCap Deep Sky Annotation is not available')
            method = getattr(annotation,
                             'StartPlateSolveGlobal' if mode == 'global'
                             else 'StartPlateSolveNearby', None)
            if not callable(method):
                raise BridgeError('annotation_unavailable',
                                  'SharpCap does not expose %s' % mode)
            # StartPlateSolveNearby/Global update the solve but do not open
            # the Deep Sky Annotation tool window; the overlay is only drawn
            # while that window is active.  Activate first so a page press
            # actually shows the labels in SharpCap.
            activate = getattr(annotation, 'Activate', None)
            if callable(activate):
                self.trace('annotation activate')
                try:
                    activate()
                except Exception as error:
                    raise BridgeError('annotation_start_failed', str(error))
            self.trace('annotation start: %s' % mode)
            try:
                result = method()
            except Exception as error:
                raise BridgeError('annotation_start_failed', str(error))
            # Some SharpCap versions may return an awaitable even though the
            # documented member has no return value.  Observe it off-thread so
            # a faulted task cannot become an unobserved .NET exception.
            wait = getattr(result, 'Wait', None)
            if callable(wait):
                def observe(task):
                    try:
                        task.Wait()
                    except Exception:
                        pass
                threading.Thread(target=observe, args=(result,),
                                 name='sharpcap-annotation-observer',
                                 daemon=True).start()
            self.annotation_started_at = time.monotonic()
            self.annotation_mode = mode
            return {'started': True, 'mode': mode,
                    'status': self._status_native()}
        return self.invoke(begin)
    def stop(self, params):
        """Close SharpCap's own Deep Sky Annotation window without solving."""
        self._validate(params, ())

        def close():
            annotation = getattr(self.application, 'DeepSkyAnnotation', None)
            if annotation is None:
                raise BridgeError('annotation_unavailable',
                                  'SharpCap Deep Sky Annotation is not available')
            deactivate = getattr(annotation, 'Deactivate', None)
            if not callable(deactivate):
                raise BridgeError('annotation_unavailable',
                                  'SharpCap does not expose annotation close')
            self.trace('annotation deactivate')
            try:
                deactivate()
            except Exception as error:
                raise BridgeError('annotation_stop_failed', str(error))
            self.annotation_started_at = None
            self.annotation_mode = None
            return {'closed': True, 'status': self._status_native()}
        return self.invoke(close)
