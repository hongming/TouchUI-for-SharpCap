"""SharpCap 4.1 adapter; import only from its embedded scripting runtime."""
import collections
import json
import math
import os
import threading
import time
import traceback
import uuid

from System import Action
from bridge.controls import control_metadata, read_capture_area, reset_capture_area, write_control
from bridge.core import BridgeError
from bridge.mode import ModeController
from bridge.mount import MountController, device_key, read_mount_snapshot
from bridge.preview import find_exported_png
from bridge.recenter import RecenterController
from bridge.solve import SolveController, native_identify_start
from bridge.sharpcap_features import SharpCapFeatureController

# Development-only request budget. Normal startup and deployment leave this at
# zero; a bounded trial build may allow at most three single-frame requests.
PREVIEW_TRIAL_BUDGET = 0
PREVIEW_TRIAL_CAMERA = None
# Single delivery marker for this candidate build; exposed by camera.get so a
# running adapter can be checked against the deployed sources.
ADAPTER_BUILD = 'sharpcap-features-20261215b'
# A full-resolution still is a single explicitly requested export.  Keep a
# bounded response so a 4K JPEG cannot turn into an unbounded download.
STILL_MAX_BYTES = 12 * 1024 * 1024


_DRAWING_TYPES = None
_JPEG_ENCODER_TYPES = None


def load_drawing():
    # .NET 8's drawing namespace is supplied by referenced assemblies, not pip.
    # Lazy-load so an optional preview dependency cannot disable camera control.
    global _DRAWING_TYPES
    if _DRAWING_TYPES is not None:
        return _DRAWING_TYPES
    import clr
    clr.AddReference('System.Drawing.Common')
    clr.AddReference('System.Drawing.Primitives')
    from System.Drawing import Bitmap, Graphics
    from System.Drawing.Imaging import ImageFormat, PixelFormat
    from System.IO import File
    _DRAWING_TYPES = (Bitmap, Graphics, ImageFormat, PixelFormat, File)
    return _DRAWING_TYPES


def load_jpeg_encoder():
    global _JPEG_ENCODER_TYPES
    if _JPEG_ENCODER_TYPES is not None:
        return _JPEG_ENCODER_TYPES
    import clr
    clr.AddReference('System.Drawing.Common')
    from System import Int64
    from System.Drawing.Imaging import Encoder, EncoderParameter, EncoderParameters, ImageCodecInfo
    _JPEG_ENCODER_TYPES = (Int64, Encoder, EncoderParameter, EncoderParameters, ImageCodecInfo)
    return _JPEG_ENCODER_TYPES


def interpolation_mode(name):
    try:
        from System.Drawing.Drawing2D import InterpolationMode
        return {'bilinear': InterpolationMode.Bilinear,
                'low': InterpolationMode.Low,
                'nearest': InterpolationMode.NearestNeighbor}.get(
                    str(name), InterpolationMode.Bilinear)
    except Exception:
        return None


def save_jpeg(image, path, quality, ImageFormat):
    # Quality-controlled JPEG save; fall back to the default encoder rather
    # than failing a preview if a .NET overload is unavailable.
    try:
        Int64, Encoder, EncoderParameter, EncoderParameters, ImageCodecInfo = load_jpeg_encoder()
        codec = None
        jpeg_guid = str(ImageFormat.Jpeg.Guid)
        for candidate in ImageCodecInfo.GetImageEncoders():
            if str(candidate.FormatID) == jpeg_guid:
                codec = candidate
                break
        if codec is None:
            image.Save(path, ImageFormat.Jpeg)
            return
        parameters = EncoderParameters(1)
        try:
            parameters.Param[0] = EncoderParameter(Encoder.Quality, Int64(int(quality)))
            image.Save(path, codec, parameters)
        finally:
            parameters.Dispose()
    except Exception:
        image.Save(path, ImageFormat.Jpeg)


def check_drawing():
    """Exercise the Windows JPEG encoder without touching the camera."""
    Bitmap, Graphics, ImageFormat, PixelFormat, File = load_drawing()
    from System.IO import MemoryStream
    bitmap = Bitmap(2, 2, PixelFormat.Format24bppRgb)
    stream = MemoryStream()
    try:
        bitmap.Save(stream, ImageFormat.Jpeg)
        return int(stream.Length)
    finally:
        try:
            stream.Dispose()
        finally:
            bitmap.Dispose()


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


class SharpCapAdapter(object):
    name = 'sharpcap-experimental'

    def __init__(self, application, artifact_directory=None, preview_budget=0):
        if isinstance(preview_budget, bool) or not isinstance(preview_budget, int) or not 0 <= preview_budget <= 3:
            raise ValueError('Preview trial budget must be an integer from 0 to 3')
        self.application = application
        self.artifact_directory = artifact_directory
        # Lock order: solves.lock (admission/solve/control/reload) is always
        # taken before preview_lock (export resource).  Contenders use a
        # non-blocking acquire so overlapping work is refused rather than
        # queued behind a UI dispatch.
        self.preview_lock = threading.Lock()
        # Set while a manual-move command is being dispatched.  The preview
        # producer must stop feeding the SharpCap dispatcher so the short
        # MoveAxis call does not queue behind a continuous 4K export loop.
        self.control_priority = threading.Event()
        self.preview_cache = None
        self._last_source_end_utc = None
        self.trial_lock = threading.Lock()
        self.preview_budget = preview_budget
        self.solves = SolveController(application, self.invoke, self.read_snapshot, trace=self.trace_solve)
        self.identify = SolveController(application, self.invoke, self.read_snapshot,
                                        trace=self.trace_solve, starter=native_identify_start,
                                        require_test_camera=False, require_no_mount=False)
        self.mount = MountController(application, self.invoke, trace=self.trace_solve)
        self.features = SharpCapFeatureController(application, self.invoke, trace=self.trace_solve)
        self.mode = ModeController(
            self.invoke, self.camera, self.read_snapshot, self._mode_frame_native,
            self.solves.lock, self.solves.is_active, self.identify.is_active)
        self.preview_session = None
        self.session_lock = threading.RLock()
        self._published_exports = 0
        self._published_paths = collections.deque()
        self.annotation_calibration = None
        # The live adapter has no moving-sky solve provider this round.  The
        # recenter loop is fully unit-tested with injected controlled solves.
        self.recenter = RecenterController(self.mount, None, trace=self.trace_solve)
        self.command_handlers = {'solve.start': self.solves.start, 'solve.status': self.solves.status,
                                 'solve.cancel': self.solves.cancel, 'camera.format.set': self.set_format,
                                 'mount.inspect': self.mount_inspect, 'mount.status': self.mount.status,
                                 'mount.goto': self.mount.start, 'mount.stop': self.mount.stop,
                                 'mount.sync': self.mount.sync,
                                 'mount.tracking.set': self.mount.set_tracking,
                                 'annotation.inspect': self.annotation_inspect,
                                 'sharpcap.annotation.start': self.sharpcap_annotation_start,
                                 'sharpcap.annotation.status': self.sharpcap_annotation_status,
                                 'sharpcap.annotation.stop': self.sharpcap_annotation_stop,
                                 'sharpcap.annotation.inspect': self.sharpcap_annotation_inspect,
                                 'annotation.mapping': self.annotation_mapping,
                                 'annotation.frame': self.annotation_frame,
                                 'annotation.overlay': self.annotation_overlay,
                                 'annotation.identify.start': self.annotation_identify_start,
                                 'annotation.identify.status': self.annotation_identify_status,
                                 'annotation.identify.cancel': self.annotation_identify_cancel,
                                 'annotation.calibrate': self.annotation_calibrate,
                                 'annotation.overlay_calibrated': self.annotation_overlay_calibrated,
                                 'annotation.solve_mapping': self.annotation_solve_mapping,
                                 'catalog.query': self.catalog_query,
                                 'camera.mode.start': self.mode.start,
                                 'camera.mode.status': self.mode.status,
                                 'camera.mode.confirm': self.mode.confirm,
                                 'camera.save_viewed': self.save_viewed,
                                 'preview.still': self.preview_still,
                                 'preview.session.start': self.preview_session_start,
                                 'preview.session.status': self.preview_session_status,
                                 'preview.session.stop': self.preview_session_stop,
                                 'display.get': self.display_get,
                                 'display.stretch': self.display_stretch,
                                 'display.set': self.display_set,
                                 'mount.jog.rates': self.mount.jog_rates,
                                 'mount.jog.start': self._jog_start_priority,
                                 'mount.jog.status': self.mount.jog_status,
                                 'mount.jog.heartbeat': self.mount.jog_heartbeat,
                                 'mount.jog.stop': self.mount.jog_stop,
                                 'recenter.start': self.recenter.start,
                                 'recenter.status': self.recenter.status,
                                 'recenter.cancel': self.recenter.cancel}

    def _mode_frame_native(self):
        """Current displayed frame geometry for a mode task (dispatcher-safe)."""
        try:
            payload = self._annotation_frame_native()
        except BridgeError as error:
            return {'available': False, 'error': error.code}
        frame = payload.get('frame') or {}
        return {'available': True, 'width': frame.get('width'), 'height': frame.get('height'),
                'binning': frame.get('binning'), 'frame_index': frame.get('frame_index'),
                'frame_end_utc': frame.get('frame_end_utc'), 'crop': frame.get('crop')}

    def annotation_frame(self, params):
        """Read-only current displayed-frame identity; never acquires a bitmap."""
        if params:
            raise BridgeError('invalid_params', 'annotation.frame takes no parameters')
        return self.invoke(self._annotation_frame_native)

    def _annotation_frame_native(self):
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
            control = getattr(camera.Controls, 'Binning', None)
            if control is not None:
                try:
                    value = control.Value
                    binning = value if isinstance(value, (bool, int, float, str)) else str(value)
                except Exception:
                    binning = None
            metadata = {
                'camera': str(camera),
                'is_test_camera': bool(getattr(camera, 'IsTestCamera', False)),
                'frame_index': int(frame.Index),
                'frame_flags': str(frame.Flags),
                'width': int(info.Width), 'height': int(info.Height),
                'bit_depth': int(info.BitDepth),
                'effective_bit_depth': int(info.EffectiveBitDepth),
                'colour_space': str(info.ColourSpaceName),
                'exposure_ms': None if info.ExposureMs is None else float(info.ExposureMs),
                'frame_end_utc': str(info.EndTimeStamp.ToUniversalTime().ToString('o')),
                'binning': binning,
                'crop': [0, 0, int(info.Width), int(info.Height)],
            }
            # Stable identity for a frame binding.  Timestamp + index is
            # deliberately explicit; no private frame state is used.
            identity = [metadata['camera'], metadata['frame_index'], metadata['frame_end_utc'],
                        metadata['width'], metadata['height'], metadata['bit_depth'],
                        metadata['colour_space'], metadata['binning']]
            return {'frame': metadata, 'identity': identity,
                    'frame_id': json.dumps(identity, separators=(',', ':'), sort_keys=True)}
        finally:
            if reference is not None:
                try:
                    reference.Dispose()
                except Exception:
                    pass

    def annotation_overlay(self, params):
        """Bind the current frame to provider WCS and map a small target list.

        The frame is read without acquiring a bitmap.  If the provider's
        solve is not currently usable, or a caller-supplied frame/calibration
        identity does not match this frame, the response is explicitly stale
        and contains no target pixels.  The client must hide labels in that
        state.
        """
        if not isinstance(params, dict) or set(params) - {'targets', 'frame_id', 'calibration_id'}:
            raise BridgeError('invalid_params', 'Unsupported annotation overlay parameters')
        from bridge.annotation import (normalise_targets, frame_binding, calibration_digest,
                                       stale_reason, tan_world_to_pixel)
        targets = normalise_targets(params.get('targets', []))
        if any(target['epoch'] != 'J2000' for target in targets):
            raise BridgeError('invalid_params', 'annotation.overlay currently accepts J2000 targets only')
        expected_frame_id = params.get('frame_id')
        expected_calibration_id = params.get('calibration_id')
        if expected_frame_id is not None and not isinstance(expected_frame_id, str):
            raise BridgeError('invalid_params', 'frame_id must be a string')
        if expected_calibration_id is not None and not isinstance(expected_calibration_id, str):
            raise BridgeError('invalid_params', 'calibration_id must be a string')

        def read():
            from bridge.discovery import _scalar_members
            try:
                frame_payload = self._annotation_frame_native()
            except BridgeError as error:
                if error.code in ('no_frame', 'camera_disconnected'):
                    return {'stale': True, 'reason': error.code, 'frame': None, 'binding': None,
                            'calibration': None, 'targets': [], 'target_count': 0}
                raise
            frame = frame_payload['frame']
            provider = self.application.PixelPositionProvider
            can_map = bool(provider.CanMapPixel())
            try:
                failure_message = provider.FailureMessage
                failure_message = None if failure_message is None else str(failure_message)
            except Exception:
                failure_message = None
            try:
                orientation = provider.Orientation_UpDegreesEastOfNorth
                orientation = None if orientation is None else float(orientation)
            except Exception:
                orientation = None
            header = None
            header_values = None
            if can_map:
                from SharpCap.Base import Epoch
                try:
                    header = provider.GetCDHeaderInfo(Epoch.J2000)
                    if header is not None:
                        header_values = _scalar_members(header)
                        header_values['NAXIS1'] = int(frame['width'])
                        header_values['NAXIS2'] = int(frame['height'])
                except Exception as error:
                    failure_message = 'GetCDHeaderInfo(J2000): %s' % error
                    header = None
            frame_id, binding = frame_binding(frame, orientation,
                                              None if header_values is None else
                                              (header_values['CD1_1'] * header_values['CD2_2'] -
                                               header_values['CD1_2'] * header_values['CD2_1'] < 0))
            calibration_id = None
            if header_values is not None:
                calibration_id = calibration_digest(frame_id, header_values)
            reason = stale_reason(expected_frame_id, expected_calibration_id,
                                  frame_id, calibration_id, can_map and header_values is not None)
            calibration = {'source': 'PixelPositionProvider.GetCDHeaderInfo(J2000)',
                           'epoch': 'J2000', 'can_map_pixel': can_map,
                           'failure_message': failure_message,
                           'calibration_id': calibration_id,
                           'wcs': header_values,
                           'orientation_deg': orientation,
                           'binding': binding}
            result = {'stale': reason is not None, 'reason': reason,
                      'frame': frame, 'frame_id': frame_id, 'binding': binding,
                      'calibration': calibration,
                      'targets': [], 'target_count': len(targets)}
            if reason is not None:
                return result
            from SharpCap.Base import Epoch, RADecPosition
            from System.Drawing import PointF
            points = []
            for target in targets:
                entry = dict(target)
                try:
                    position = RADecPosition(target['ra_deg'] / 15.0, target['dec_deg'], Epoch.J2000, True)
                    point = provider.MapCoordinate(position)
                    if point is None:
                        entry.update({'pixel': None, 'inside': False, 'error': 'provider returned no pixel'})
                    else:
                        x, y = float(point.X), float(point.Y)
                        entry.update({'pixel': {'x': x, 'y': y},
                                      'inside': 0.0 <= x < float(frame['width']) and
                                                0.0 <= y < float(frame['height'])})
                        try:
                            tx, ty = tan_world_to_pixel(header_values, target['ra_deg'], target['dec_deg'])
                            entry['tan_pixel'] = {'x': tx, 'y': ty}
                            entry['tan_error_px'] = ((tx - x) ** 2 + (ty - y) ** 2) ** 0.5
                        except Exception as error:
                            entry['tan_error'] = str(error)
                except Exception as error:
                    entry.update({'pixel': None, 'inside': False, 'error': str(error)})
                points.append(entry)
            result['targets'] = points
            # Re-read the frame identity after mapping.  A frame that
            # advanced during the provider call must not be annotated with
            # pixels computed for the earlier frame.
            try:
                after_frame = self._annotation_frame_native()
                result['frame_after_id'] = after_frame['frame_id']
                if after_frame['frame_id'] != frame_id:
                    result.update({'stale': True, 'reason': 'frame_changed', 'targets': []})
            except BridgeError as error:
                result['frame_after_id'] = None
                result.update({'stale': True, 'reason': error.code, 'targets': []})
            return result
        return self.invoke(read)

    def _annotation_context_native(self):
        """Read the current frame plus provider mapping, without a bitmap."""
        from bridge.annotation import frame_binding, geometry_binding, geometry_calibration_digest
        from bridge.discovery import _scalar_members
        frame_payload = self._annotation_frame_native()
        frame = frame_payload['frame']
        provider = self.application.PixelPositionProvider
        can_map = bool(provider.CanMapPixel())
        try:
            failure_message = provider.FailureMessage
            failure_message = None if failure_message is None else str(failure_message)
        except Exception:
            failure_message = None
        try:
            orientation = provider.Orientation_UpDegreesEastOfNorth
            orientation = None if orientation is None else float(orientation)
        except Exception:
            orientation = None
        header_values = None
        header = None
        if can_map:
            from SharpCap.Base import Epoch
            try:
                header = provider.GetCDHeaderInfo(Epoch.J2000)
                if header is not None:
                    header_values = _scalar_members(header)
                    header_values['NAXIS1'] = int(frame['width'])
                    header_values['NAXIS2'] = int(frame['height'])
            except Exception as error:
                failure_message = 'GetCDHeaderInfo(J2000): %s' % error
                header = None
        mirror = None
        if header_values is not None:
            try:
                mirror = (header_values['CD1_1'] * header_values['CD2_2'] -
                          header_values['CD1_2'] * header_values['CD2_1'] < 0)
            except (KeyError, TypeError):
                mirror = None
        frame_id, binding = frame_binding(frame, orientation, mirror)
        geometry_id, geometry = geometry_binding(frame, orientation, mirror)
        calibration_id = None
        if header_values is not None:
            calibration_id = geometry_calibration_digest(geometry, header_values)
        return {'frame': frame, 'frame_id': frame_id, 'binding': binding,
                'geometry_id': geometry_id, 'geometry': geometry,
                'orientation_deg': orientation, 'mirror': mirror,
                'provider': provider, 'can_map': can_map,
                'failure_message': failure_message,
                'wcs': header_values, 'calibration_id': calibration_id}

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

    def sharpcap_annotation_inspect(self, params):
        # Resolve at call time, not construction time: an adapter reload must
        # not depend on the already-imported feature module exposing every
        # diagnostic member of the deployed source.
        inspect = getattr(self.features, 'inspect', None)
        if inspect is None:
            raise BridgeError('unsupported', 'Annotation inspection is unavailable')
        return inspect(params)

    def sharpcap_annotation_stop(self, params):
        return self.features.stop(params)

    def sharpcap_annotation_status(self, params):
        """Read SharpCap's Deep Sky Annotation / plate-solve status."""
        return self.features.status(params)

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
            self.annotation_calibration = None
            return started
        finally:
            self.solves.lock.release()

    def annotation_identify_status(self, params):
        return self.identify.status(params)

    def annotation_identify_cancel(self, params):
        return self.identify.cancel(params)

    def _mount_calibration_binding(self):
        snapshot = read_mount_snapshot(self.application)
        if not snapshot.get('selected'):
            raise BridgeError('mount_not_selected', 'Select the verified simulator mount before calibrating')
        identity = snapshot.get('identity') or {}
        if not identity.get('allowed'):
            raise BridgeError('mount_not_allowed', identity.get('reason') or 'Mount is not allowlisted')
        state = snapshot.get('state') or {}
        if state.get('slewing'):
            raise BridgeError('mount_slewing', 'Do not calibrate while the mount is slewing')
        if state.get('ra_hours') is None or state.get('dec_deg') is None:
            raise BridgeError('pointing_unavailable', 'Mount did not report a usable pointing position')
        return {'selected': True, 'device_key': device_key(identity),
                'identity': identity, 'state': state}

    def _identify_mapping_native(self):
        job = self.identify.current
        if job is None or job.get('state') != 'succeeded':
            return None
        mapping = job.get('mapping')
        if mapping is None:
            return None
        try:
            return mapping if bool(mapping.HasMapping) else None
        except Exception:
            return None

    def annotation_calibrate(self, params):
        """Capture a stable geometry+WCS+mount calibration; never solves/moves."""
        if params:
            raise BridgeError('invalid_params', 'annotation.calibrate takes no parameters')
        from bridge.annotation import geometry_calibration_digest
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not calibrate while a solve is active')

            def read():
                context = self._annotation_context_native()
                mount = self._mount_calibration_binding()
                mapping = self._identify_mapping_native()
                mode = None
                calibration_id = None
                field = None
                source = None
                if context['can_map'] and context['wcs'] is not None:
                    mode = 'provider_wcs'
                    calibration_id = context['calibration_id']
                    source = 'PixelPositionProvider.GetCDHeaderInfo(J2000)'
                    try:
                        wcs = context['wcs']
                        fov_x = math.hypot(float(wcs['CD1_1']), float(wcs['CD2_1'])) * float(wcs['NAXIS1'])
                        fov_y = math.hypot(float(wcs['CD1_2']), float(wcs['CD2_2'])) * float(wcs['NAXIS2'])
                        determinant = abs(float(wcs['CD1_1']) * float(wcs['CD2_2']) -
                                          float(wcs['CD1_2']) * float(wcs['CD2_1']))
                        field = {'center_ra_deg': float(wcs['CRVAL1']),
                                 'center_dec_deg': float(wcs['CRVAL2']),
                                 'width_deg': fov_x, 'height_deg': fov_y,
                                 'radius_deg': 0.5 * math.hypot(fov_x, fov_y),
                                 'pixel_scale_deg': math.sqrt(determinant)}
                    except (KeyError, TypeError, ValueError):
                        field = None
                elif mapping is not None:
                    # Provider WCS is gated by "mount near the plate-solve
                    # position".  We do NOT move/sync the mount to satisfy
                    # that gate.  The solve task's public MappingData is an
                    # accepted SharpCap mapping fallback; it is kept only in
                    # memory and never serialized as a WCS.
                    job = self.identify.current
                    result = (job or {}).get('result') or {}
                    position = result.get('position') or {}
                    ra_hours = position.get('right_ascension_raw')
                    dec_deg = position.get('declination_raw')
                    fov = result.get('field_size_degrees') or [None, None]
                    if ra_hours is None or dec_deg is None:
                        raise BridgeError('mapping_unavailable',
                                          'Solve result did not include a usable position')
                    mode = 'solve_mapping'
                    source = 'SolveResults.MappingData (in-memory)'
                    center_ra = float(ra_hours) * 15.0
                    orientation = result.get('orientation_raw')
                    if field is None:
                        try:
                            width_deg, height_deg = float(fov[0]), float(fov[1])
                            scale = math.sqrt((width_deg / float(context['geometry']['width'])) *
                                              (height_deg / float(context['geometry']['height'])))
                            field = {'center_ra_deg': center_ra,
                                     'center_dec_deg': float(dec_deg),
                                     'width_deg': width_deg, 'height_deg': height_deg,
                                     'radius_deg': 0.5 * math.hypot(width_deg, height_deg),
                                     'pixel_scale_deg': scale}
                        except (TypeError, ValueError, ZeroDivisionError):
                            field = None
                    digest_payload = {'mode': 'solve_mapping',
                                      'job_id': (job or {}).get('id'),
                                      'position': position, 'field_size_degrees': fov,
                                      'orientation_raw': orientation}
                    calibration_id = geometry_calibration_digest(context['geometry'], digest_payload)
                else:
                    raise BridgeError('provider_unavailable',
                                      context['failure_message'] or
                                      'SharpCap has no pixel-to-sky mapping; identify first')
                calibration = {
                    'calibration_id': calibration_id,
                    'geometry_id': context['geometry_id'],
                    'geometry': context['geometry'],
                    'wcs': context['wcs'],
                    'field': field,
                    'orientation_deg': context['orientation_deg'],
                    'mirror': context['mirror'],
                    'frame_id': context['frame_id'],
                    'mount': mount,
                    'mode': mode,
                    'mapping': mapping if mode == 'solve_mapping' else None,
                    'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'source': source,
                }
                self.annotation_calibration = calibration
                return {'calibrated': True, 'calibration_id': calibration['calibration_id'],
                        'geometry_id': calibration['geometry_id'],
                        'geometry': context['geometry'],
                        'frame_id': calibration['frame_id'],
                        'field': field, 'mode': mode, 'mapping_source': source,
                        'mount': {'identity': mount['identity'], 'state': mount['state']}}
            return self.invoke(read)
        finally:
            self.solves.lock.release()

    def annotation_overlay_calibrated(self, params):
        """Map targets with a stored calibration while live frames advance.

        The image frame identity is diagnostic only here; validity is bound to
        geometry, provider WCS, device identity and mount pointing.  Any
        mismatch returns stale with no labels, while the live image keeps
        flowing on its own endpoint.
        """
        if not isinstance(params, dict) or set(params) - {'targets', 'calibration_id'}:
            raise BridgeError('invalid_params', 'Unsupported calibrated overlay parameters')
        from bridge.annotation import normalise_targets, angular_separation_deg, tan_world_to_pixel
        targets = normalise_targets(params.get('targets', []))
        if any(target['epoch'] != 'J2000' for target in targets):
            raise BridgeError('invalid_params', 'annotation.overlay_calibrated accepts J2000 targets only')
        requested = params.get('calibration_id')
        if requested is not None and not isinstance(requested, str):
            raise BridgeError('invalid_params', 'calibration_id must be a string')

        def stale(reason, context=None, frame_id=None, calibration_id=None, detail=None):
            return {'stale': True, 'reason': reason, 'targets': [], 'target_count': len(targets),
                    'frame_id': frame_id, 'calibration_id': calibration_id,
                    'geometry_id': None if context is None else context.get('geometry_id'),
                    'detail': detail}

        def read():
            calibration = self.annotation_calibration
            if calibration is None:
                return stale('calibration_required')
            stored_id = calibration['calibration_id']
            if requested is not None and requested != stored_id:
                return stale('calibration_changed', calibration_id=stored_id,
                             detail='Requested calibration is not the stored calibration')
            try:
                context = self._annotation_context_native()
            except BridgeError as error:
                if error.code in ('no_frame', 'camera_disconnected'):
                    return stale(error.code, calibration_id=stored_id)
                raise
            frame_id = context['frame_id']
            if context['geometry_id'] != calibration['geometry_id']:
                return stale('geometry_changed', context, frame_id, stored_id)
            mapping_mode = calibration.get('mode') == 'solve_mapping'
            mapping = calibration.get('mapping') if mapping_mode else None
            if mapping_mode:
                if mapping is None:
                    return stale('mapping_unavailable', context, frame_id, stored_id,
                                 'Identify mapping is no longer available')
                try:
                    if not bool(mapping.HasMapping):
                        return stale('mapping_unavailable', context, frame_id, stored_id)
                except Exception:
                    return stale('mapping_unavailable', context, frame_id, stored_id)
            else:
                if not context['can_map'] or context['wcs'] is None:
                    return stale('provider_unavailable', context, frame_id, stored_id,
                                 context['failure_message'])
                if context['calibration_id'] != stored_id:
                    return stale('calibration_changed', context, frame_id, stored_id,
                                 'Provider WCS differs from the stored calibration')
            try:
                mount = read_mount_snapshot(self.application)
            except Exception as error:
                return stale('mount_unavailable', context, frame_id, stored_id, str(error))
            if not mount.get('selected'):
                return stale('mount_unavailable', context, frame_id, stored_id,
                             'No mount is selected')
            identity = mount.get('identity') or {}
            if not identity.get('allowed'):
                return stale('mount_not_allowed', context, frame_id, stored_id,
                             identity.get('reason'))
            if device_key(identity) != calibration['mount']['device_key']:
                return stale('mount_changed', context, frame_id, stored_id,
                             'Selected mount changed since calibration')
            state = mount.get('state') or {}
            stored_state = calibration['mount']['state']
            if state.get('slewing'):
                return stale('mount_slewing', context, frame_id, stored_id)
            if state.get('tracking') != stored_state.get('tracking'):
                return stale('tracking_changed', context, frame_id, stored_id,
                             'Mount tracking state changed since calibration')
            if str(state.get('epoch')) != str(stored_state.get('epoch')):
                return stale('pointing_epoch_changed', context, frame_id, stored_id)
            if state.get('ra_hours') is None or state.get('dec_deg') is None:
                return stale('pointing_unavailable', context, frame_id, stored_id)
            separation = angular_separation_deg(stored_state['ra_hours'], stored_state['dec_deg'],
                                                state['ra_hours'], state['dec_deg'])
            if separation > 0.02:
                return stale('pointing_changed', context, frame_id, stored_id,
                             'Mount moved %.6f degrees since calibration' % separation)
            from SharpCap.Base import Epoch, RADecPosition
            points = []
            for target in targets:
                entry = dict(target)
                try:
                    position = RADecPosition(target['ra_deg'] / 15.0, target['dec_deg'],
                                             Epoch.J2000, True)
                    mapper = mapping if mapping_mode else context['provider']
                    point = mapper.MapCoordinate(position)
                    if point is None:
                        entry.update({'pixel': None, 'inside': False,
                                      'error': 'mapper returned no pixel'})
                    else:
                        x, y = float(point.X), float(point.Y)
                        entry.update({'pixel': {'x': x, 'y': y},
                                      'inside': 0.0 <= x < float(context['frame']['width']) and
                                                0.0 <= y < float(context['frame']['height'])})
                        if not mapping_mode:
                            try:
                                tx, ty = tan_world_to_pixel(calibration['wcs'],
                                                            target['ra_deg'], target['dec_deg'])
                                entry['tan_error_px'] = ((tx - x) ** 2 + (ty - y) ** 2) ** 0.5
                            except Exception as error:
                                entry['tan_error'] = str(error)
                except Exception as error:
                    entry.update({'pixel': None, 'inside': False, 'error': str(error)})
                points.append(entry)
            # The frame may have advanced while mapping; geometry is what the
            # labels depend on, so a stable geometry keeps them valid.
            try:
                after = self._annotation_context_native()
                if after['geometry_id'] != calibration['geometry_id']:
                    return stale('geometry_changed', after, after['frame_id'], stored_id,
                                 'Frame geometry changed during mapping')
                after_mount = read_mount_snapshot(self.application)
                if not after_mount.get('selected'):
                    return stale('mount_unavailable', after, after['frame_id'], stored_id)
                after_state = after_mount.get('state') or {}
                if after_state.get('slewing'):
                    return stale('mount_slewing', after, after['frame_id'], stored_id)
                after_sep = angular_separation_deg(stored_state['ra_hours'], stored_state['dec_deg'],
                                                   after_state['ra_hours'], after_state['dec_deg'])
                if after_sep > 0.02:
                    return stale('pointing_changed', after, after['frame_id'], stored_id,
                                 'Mount moved during mapping')
            except BridgeError as error:
                if error.code in ('no_frame', 'camera_disconnected'):
                    return stale(error.code, context, frame_id, stored_id)
                raise
            return {'stale': False, 'reason': None, 'targets': points,
                    'target_count': len(points), 'frame_id': frame_id,
                    'calibration_id': stored_id,
                    'geometry_id': calibration['geometry_id'],
                    'pointing_delta_deg': separation,
                    'mount': {'state': state},
                    'mapping_source': calibration.get('source'),
                    'calibration_created_utc': calibration['created_utc']}
        return self.invoke(read)

    def catalog_query(self, params):
        """Pure local mini-catalog query; no camera or mount access."""
        from bridge.catalog import query
        return query(params)

    def annotation_solve_mapping(self, params):
        # Controlled diagnostic only: this is deliberately separate from
        # solve.start and requests setPixelPositionData=True exactly once to
        # test whether SharpCap exposes a public image<->sky mapping. It does
        # not issue mount commands or change capture settings.
        if params:
            raise BridgeError('invalid_params', 'annotation.solve_mapping takes no parameters')
        from bridge.discovery import annotation_mapping_details
        from bridge.solve import serialize_result
        from SharpCap.Base import Epoch
        from System import Enum
        from System.Threading import CancellationTokenSource
        started = time.monotonic()
        source = None
        try:
            def begin():
                camera = self.application.SelectedCamera
                if camera is None:
                    raise BridgeError('no_camera', 'No camera selected')
                if not bool(getattr(camera, 'IsTestCamera', False)):
                    raise BridgeError('trial_restricted', 'Mapping solve diagnostic requires Test Camera')
                if bool(getattr(camera, 'Capturing', False)):
                    raise BridgeError('busy', 'Camera is recording')
                solver = self.application.BlindSolver
                if solver is None or not bool(getattr(solver, 'IsAvailable', False)):
                    raise BridgeError('solver_unavailable', 'SharpCap reports solve-only is unavailable')
                method = solver.GetType().GetMethod('SolveExAsync')
                purpose_type = method.GetParameters()[0].ParameterType
                purpose = Enum.Parse(purpose_type, 'Annotation')
                token_source = CancellationTokenSource()
                token_source.CancelAfter(60000)
                before = self.snapshot()
                task = solver.SolveExAsync(purpose, token_source.Token, 180.0, None, True)
                return task, token_source, before
            task, source, before = self.invoke(begin)
            timed_out = not bool(task.Wait(65000))
            if timed_out:
                try:
                    source.Cancel()
                except Exception:
                    pass
                raise BridgeError('deadline_exceeded', 'Mapping solve diagnostic timed out')
            if task.IsCanceled:
                raise BridgeError('cancelled', 'Mapping solve diagnostic was cancelled')
            if task.IsFaulted:
                raise BridgeError('mapping_solve_failed', str(task.Exception.GetBaseException().Message))
            native_result = task.Result
            if native_result is None:
                raise BridgeError('no_result', 'SharpCap returned no solve result')
            mapping = native_result.MappingData
            mapping_values = {}
            mapping_samples = []
            if mapping is not None:
                from bridge.discovery import (_radec_details, _point_details, _scalar_members,
                                               _public_type_summary)
                try:
                    mapping_values['mapping_type'] = str(mapping.GetType())
                    mapping_values['mapping_type_summary'] = _public_type_summary(mapping.GetType())
                    mapping_values['mapping_scalars'] = _scalar_members(mapping)
                except Exception as error:
                    mapping_values['mapping_type_error'] = str(error)
                for name in ('IsFlipped', 'Solver', 'RefPoint', 'ReferencePosition'):
                    try:
                        value = getattr(mapping, name)
                        if value is None or isinstance(value, (bool, int, float, str)):
                            mapping_values[name] = value
                        else:
                            mapping_values[name] = str(value)
                    except Exception as error:
                        mapping_values[name] = 'ERROR: ' + str(error)
                try:
                    mapping_values['HasMapping'] = bool(mapping.HasMapping())
                except Exception as error:
                    mapping_values['HasMapping'] = 'ERROR: ' + str(error)
                try:
                    mapping_values['Matrix'] = _scalar_members(mapping.Matrix)
                except Exception as error:
                    mapping_values['Matrix'] = 'ERROR: ' + str(error)
                try:
                    from SharpCap.Base import RADecOffset
                    from System.Drawing import PointF
                    offset = RADecOffset(0.0, 0.0)
                    ref = mapping.RefPoint
                    points = [('ref', float(ref.X), float(ref.Y)),
                              ('top_left', 0.0, 0.0), ('top_right', 1279.0, 0.0),
                              ('bottom_left', 0.0, 959.0), ('bottom_right', 1279.0, 959.0),
                              ('center_1280x960', 640.0, 480.0)]
                    for label, x, y in points:
                        entry = {'label': label, 'pixel': {'x': x, 'y': y}}
                        try:
                            position = mapping.MapPixel(PointF(x, y), offset)
                            entry['radec'] = _radec_details(position)
                            try:
                                entry['back'] = _point_details(mapping.MapCoordinate(position, offset))
                            except Exception as error:
                                entry['back_error'] = str(error)
                        except Exception as error:
                            entry['error'] = str(error)
                        mapping_samples.append(entry)
                    for y in (0.0, 239.75, 479.5, 719.25, 959.0):
                        for x in (0.0, 319.75, 639.5, 959.25, 1279.0):
                            entry = {'label': 'grid_%g_%g' % (x, y), 'pixel': {'x': x, 'y': y}}
                            try:
                                position = mapping.MapPixel(PointF(x, y), offset)
                                entry['radec'] = _radec_details(position)
                                entry['back'] = _point_details(mapping.MapCoordinate(position, offset))
                            except Exception as error:
                                entry['error'] = str(error)
                            mapping_samples.append(entry)
                    try:
                        mapping_values['reference_back'] = _point_details(
                            mapping.MapCoordinate(mapping.ReferencePosition, offset))
                    except Exception as error:
                        mapping_values['reference_back_error'] = str(error)
                except Exception as error:
                    mapping_values['samples_error'] = str(error)
            provider = self.invoke(lambda: annotation_mapping_details(self.application))
            after = self.invoke(lambda: self.snapshot())
            return {'solve_semantics': 'diagnostic_mapping_only',
                    'set_pixel_position_data': True,
                    'elapsed_seconds': round(time.monotonic() - started, 3),
                    'result': serialize_result(native_result),
                    'mapping_data_present': mapping is not None,
                    'mapping_data': mapping_values, 'mapping_samples': mapping_samples,
                    'provider': provider, 'before': before, 'after': after}
        finally:
            if source is not None:
                try:
                    source.Dispose()
                except Exception:
                    pass

    def annotation_mapping(self, params):
        if params:
            raise BridgeError('invalid_params', 'annotation.mapping takes no parameters')
        from bridge.discovery import annotation_mapping_details
        return self.invoke(lambda: annotation_mapping_details(self.application))

    def annotation_inspect(self, params):
        if params:
            raise BridgeError('invalid_params', 'annotation.inspect takes no parameters')
        from bridge.discovery import annotation_details
        return self.invoke(lambda: annotation_details(self.application))

    def mount_inspect(self, params):
        if params:
            raise BridgeError('invalid_params', 'mount.inspect takes no parameters')
        from bridge.discovery import mount_details
        return self.invoke(lambda: mount_details(self.application))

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
                # (validation, busy, tracking/allowlist gate).  Do not print it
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

    def _clear_preview_identity(self):
        """Drop both the JPEG cache and the last source timestamp.

        Used for session start/stop/expiry, still capture and adapter close.
        Display-only changes clear the JPEG cache but must retain the source
        timestamp so the same exposure can be re-presented.
        """
        self.preview_cache = None
        self._last_source_end_utc = None

    def close(self):
        """Release adapter-owned references and background watchdog resources.

        Called only after re-identification, preview and mount work have been
        admitted as idle.  MappingData is owned by SharpCap and is not
        disposed; dropping references is the conservative lifecycle action.
        """
        self.annotation_calibration = None
        mode = getattr(self, 'mode', None)
        if mode is not None:
            mode.close()
        with self.session_lock:
            self.preview_session = None
            self._clear_preview_identity()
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
            return {'process_id': process_id, 'connected': False, 'device_open': False,
                    'device_state': 'missing', 'controls': {},
                    'preview_requests_remaining': self.preview_budget}
        self._note_device(camera)
        controls = {}
        for name in ('Exposure', 'Gain', 'Binning', 'ColourSpace'):
            control = getattr(camera.Controls, name, None)
            if control is not None:
                controls[name] = control_metadata(name, control)
        with self.session_lock:
            session = self._session_public_locked()
        capture_area = None
        try:
            capture_area = read_capture_area(camera)
        except Exception:
            capture_area = None
        device = dict(getattr(self, '_device_state', None) or
                      {'open': bool(camera.IsOpen), 'camera': str(camera), 'generation': 0})
        return {'process_id': process_id, 'connected': bool(camera.IsOpen), 'camera': str(camera),
                'build': ADAPTER_BUILD,
                'is_test_camera': bool(camera.IsTestCamera), 'capturing': bool(camera.Capturing),
                'device_open': bool(device.get('open')),
                'device_generation': int(device.get('generation') or 0),
                'device_state': 'open' if device.get('open') else 'not_open',
                'preview_requests_remaining': self.preview_budget,
                'preview_session': session, 'capture_area': capture_area,
                'controls': controls}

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
            with self.session_lock:
                if self.preview_session is not None:
                    raise BridgeError('busy', 'Stop the preview session before reloading')
            if self.mount.has_active_jog():
                raise BridgeError('busy', 'Stop mount motion before reloading')
            if self.mount.has_active_task():
                raise BridgeError('busy', 'Wait for the mount task to finish before reloading')
            return self._reload_adapter()
        finally:
            self.solves.lock.release()

    def _reload_adapter(self):
        # Fixed modules only, loaded from the locally deployed project. No path
        # or script parameters cross the network. The transport is not reloaded.
        if not self.preview_lock.acquire(False):
            raise BridgeError('busy', 'Cannot reload while exporting a preview')
        try:
            import importlib
            import bridge.controls
            import bridge.frame_identity
            import bridge.annotation
            import bridge.catalog
            import bridge.preview
            import bridge.diagnostics
            import bridge.discovery
            import bridge.mode
            import bridge.mount
            import bridge.recenter
            import bridge.solve
            import bridge.sharpcap_features
            import bridge.sharpcap
            importlib.reload(bridge.controls)
            importlib.reload(bridge.frame_identity)
            importlib.reload(bridge.annotation)
            importlib.reload(bridge.catalog)
            importlib.reload(bridge.preview)
            importlib.reload(bridge.diagnostics)
            importlib.reload(bridge.discovery)
            importlib.reload(bridge.mode)
            importlib.reload(bridge.mount)
            importlib.reload(bridge.recenter)
            importlib.reload(bridge.solve)
            importlib.reload(bridge.sharpcap_features)
            module = importlib.reload(bridge.sharpcap)
            replacement = module.SharpCapAdapter(self.application, self.artifact_directory,
                                                preview_budget=module.PREVIEW_TRIAL_BUDGET)
            # The old adapter has its own mount watchdog thread.  Close it
            # only after the replacement exists, and never while an admitted
            # task/session is still running (guarded above).
            try:
                self.close()
            except Exception:
                pass
            return replacement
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
                self.preview_cache = None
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
                self.preview_cache = None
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

    def preview_snapshot(self):
        if self.control_priority.is_set():
            raise BridgeError('control_priority', 'A manual move is being admitted')
        # A productized session has its own finite budget and is serialized
        # with control writes by the SharpCap UI dispatcher.  It must not die
        # merely because a control/display write briefly holds the admission
        # lock, so the session path bypasses that lock.  One-shot trials keep
        # the original strict admission behavior.
        with self.session_lock:
            has_session = self.preview_session is not None
        if has_session:
            return self._preview_session_snapshot()
        # The Gateway producer can still have a viewer attached for a moment
        # after Stop.  Never turn that race into a one-shot trial request for a
        # real/simulator camera: it is not an enabled trial and the expected
        # rejection would otherwise be printed as an export failure.
        try:
            camera = self.camera()
        except Exception:
            camera = None
        if (camera is not None and
                not bool(getattr(camera, 'IsTestCamera', False)) and
                str(camera) != PREVIEW_TRIAL_CAMERA):
            raise BridgeError('preview_suspended', 'No active preview session')
        # The HTTP Gateway has one producer thread, but a second caller can
        # still arrive from another process or a stale client.  Refuse it
        # immediately instead of occupying a transport worker behind the
        # dispatcher.  The allowance is consumed only by the admitted request.
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'A preview or camera operation is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not run frame trials while solving')
            return self._preview_trial_snapshot()
        finally:
            self.solves.lock.release()

    def _session_public_locked(self, client_id=None):
        session = self.preview_session
        if session is None:
            return {'state': 'idle'}
        now = time.monotonic()
        remaining = max(0.0, round(session['deadline'] - now, 3))
        if session['frames_remaining'] <= 0:
            state = 'exhausted'
        elif remaining <= 0:
            state = 'expired'
        else:
            state = 'active'
        result = {'state': state, 'session_id': session['id'],
                  'camera': session['camera'], 'is_test_camera': session['is_test_camera'],
                  'frames_remaining': session['frames_remaining'],
                  'max_frames': session['max_frames'],
                  'remaining_seconds': remaining,
                  'max_seconds': session['max_seconds'],
                  'max_edge': session.get('max_edge', 1280),
                  'jpeg_quality': session.get('jpeg_quality', 75),
                  'interpolation': session.get('interpolation', 'bilinear'),
                  'started_utc': session['started_utc'],
                  'expires_utc': session['expires_utc'],
                  'trigger': session.get('trigger')}
        if client_id is not None:
            # The first page owns the finite session; another page may attach
            # to the same session but must not be shown as its owner.  The
            # owner distinction is diagnostic/UI only; explicit Stop remains
            # available to the operator.
            result['owner'] = session.get('owner_client_id') == client_id
            result['shared'] = not result['owner']
        return result

    def preview_still(self, params):
        """Capture one full-resolution displayed frame on explicit request.

        This is deliberately not part of a live session: the page stops its
        MJPEG viewer and finite session first, so there is one producer.  The
        returned JPEG is the actual displayed-frame size (no upscaling), has
        its own published path, and is size-capped.
        """
        if not isinstance(params, dict) or set(params) - {'jpeg_quality'}:
            raise BridgeError('invalid_params', 'Unsupported still parameters')
        quality = params.get('jpeg_quality', 90)
        if (isinstance(quality, bool) or not isinstance(quality, int) or
                not 80 <= quality <= 95):
            raise BridgeError('invalid_params', 'jpeg_quality must be an integer 80..95')
        with self.session_lock:
            if self.preview_session is not None:
                raise BridgeError('preview_session_active',
                                  'Stop the live preview session before capturing a still')
            # A cached 1280 preview must never be mistaken for a full-resolution
            # still of the same frame.
            self._clear_preview_identity()
        if self.solves.is_active() or self.identify.is_active():
            raise BridgeError('busy', 'Do not capture a still while a solve or identify is active')
        result = self._export_preview('displayed_frame', max_edge=0,
                                      jpeg_quality=quality, interpolation='bilinear',
                                      full_resolution=True)
        result['preview_mode'] = 'still'
        result['captured_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        return result

    def preview_session_start(self, params):
        """Open a finite, explicitly requested live-view session.

        The old one-shot trial budget remains at zero and is untouched.  A
        session is a separate productized resource: bounded by both frames and
        wall-clock time, bound to one camera identity, and never renewed by
        this call.
        """
        if not isinstance(params, dict) or set(params) - {'max_frames', 'max_seconds', 'client_id',
                                                           'max_edge', 'jpeg_quality', 'interpolation',
                                                           'trigger'}:
            raise BridgeError('invalid_params', 'Unsupported preview session parameters')
        trigger = params.get('trigger')
        if trigger is not None and (not isinstance(trigger, str) or not 1 <= len(trigger) <= 32):
            raise BridgeError('invalid_params', 'trigger must be a 1..32 character string')
        client_id = params.get('client_id')
        if client_id is not None and (not isinstance(client_id, str) or
                                      not 8 <= len(client_id) <= 128):
            raise BridgeError('invalid_params', 'client_id must be an 8..128 character string')
        max_frames = params.get('max_frames', 300)
        if (isinstance(max_frames, bool) or not isinstance(max_frames, int) or
                not 1 <= max_frames <= 1800):
            raise BridgeError('invalid_params', 'max_frames must be an integer 1..1800')
        max_seconds = params.get('max_seconds', 120)
        if (isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or
                not 1 <= float(max_seconds) <= 600):
            raise BridgeError('invalid_params', 'max_seconds must be 1..600')
        max_edge = params.get('max_edge', 1280)
        if isinstance(max_edge, bool) or max_edge not in (640, 960, 1280):
            raise BridgeError('invalid_params', 'max_edge must be 640, 960 or 1280')
        jpeg_quality = params.get('jpeg_quality', 75)
        if (isinstance(jpeg_quality, bool) or not isinstance(jpeg_quality, int) or
                not 50 <= jpeg_quality <= 95):
            raise BridgeError('invalid_params', 'jpeg_quality must be an integer 50..95')
        interpolation = params.get('interpolation', 'bilinear')
        if interpolation not in ('bilinear', 'low', 'nearest'):
            raise BridgeError('invalid_params', 'interpolation must be bilinear, low or nearest')
        if not self.solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if self.solves.is_active():
                raise BridgeError('busy', 'Do not start preview while a solve is active')

            def begin():
                camera = self.camera()
                if not bool(getattr(camera, 'IsOpen', True)):
                    raise BridgeError('camera_disconnected', 'Selected camera is not open')
                if bool(getattr(camera, 'Capturing', False)):
                    raise BridgeError('busy', 'Camera is recording')
                self._note_device(camera)
                generation = int((getattr(self, '_device_state', None) or {}).get('generation') or 0)
                return str(camera), bool(getattr(camera, 'IsTestCamera', False)), generation
            camera_name, is_test, device_generation = self.invoke(begin)
            now = time.monotonic()
            with self.session_lock:
                existing = self.preview_session
                if existing is not None:
                    expired = (time.monotonic() >= existing['deadline'] or
                               existing['frames_remaining'] <= 0)
                    camera_changed = existing.get('camera') != camera_name
                    if camera_changed:
                        # A camera switch makes the old session unusable.  Do
                        # not let a new camera inherit the old calibration or
                        # mapping reference.
                        self.annotation_calibration = None
                    if not expired and not camera_changed:
                        # A second page joins the existing finite session; it
                        # does not renew or extend the budget.  The first page
                        # remains the owner for display.
                        return self._session_public_locked(client_id)
                    # A dead or camera-stale session must not block the next
                    # explicit start.
                    self.preview_session = None
                    self._clear_preview_identity()
                self.preview_session = {
                    'id': str(uuid.uuid4()), 'camera': camera_name,
                    'owner_client_id': client_id,
                    'is_test_camera': is_test, 'started': now,
                    'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'deadline': now + float(max_seconds),
                    'expires_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                                  time.gmtime(time.time() + float(max_seconds))),
                    'max_frames': max_frames, 'frames_remaining': max_frames,
                    'max_seconds': float(max_seconds),
                    'max_edge': int(max_edge), 'jpeg_quality': int(jpeg_quality),
                    'interpolation': interpolation,
                    'trigger': trigger or 'unspecified',
                    'device_generation': device_generation,
                }
                self._clear_preview_identity()
            try:
                self._cleanup_published()
            except Exception:
                pass
            return self._session_public_locked(client_id)
        finally:
            self.solves.lock.release()

    def preview_session_status(self, params):
        if params:
            raise BridgeError('invalid_params', 'preview.session.status takes no parameters')
        with self.session_lock:
            return self._session_public_locked()

    def preview_session_stop(self, params):
        if not isinstance(params, dict) or set(params) - {'session_id'}:
            raise BridgeError('invalid_params', 'Unsupported preview session stop parameters')
        session_id = params.get('session_id')
        if session_id is not None and not isinstance(session_id, str):
            raise BridgeError('invalid_params', 'session_id must be a string')
        with self.session_lock:
            session = self.preview_session
            if session is None:
                return {'state': 'idle', 'stopped': True}
            if session_id is not None and session_id != session['id']:
                raise BridgeError('session_not_found', 'Preview session was not found')
            self.preview_session = None
            self._clear_preview_identity()
            return {'state': 'stopped', 'stopped': True, 'session_id': session['id'],
                    'frames_remaining': session['frames_remaining']}

    def _session_schema(self):
        with self.session_lock:
            session = self.preview_session
            if session is None:
                return 1280, 75, 'bilinear'
            return (int(session.get('max_edge', 1280)), int(session.get('jpeg_quality', 75)),
                    session.get('interpolation', 'bilinear'))

    def _preview_session_snapshot(self):
        with self.session_lock:
            session = self.preview_session
            if session is None:
                raise BridgeError('preview_suspended', 'No preview session is active')
            now = time.monotonic()
            if now >= session['deadline']:
                self.preview_session = None
                self._clear_preview_identity()
                raise BridgeError('preview_session_expired', 'Preview session expired; start preview again')
            if session['frames_remaining'] <= 0:
                self.preview_session = None
                self._clear_preview_identity()
                raise BridgeError('preview_session_exhausted', 'Preview session frame limit reached')
            session['frames_remaining'] -= 1
            session_id = session['id']
            session_generation = session.get('device_generation')
        current_generation = int((getattr(self, '_device_state', None) or {}).get('generation') or 0)
        if session_generation is not None and current_generation != session_generation:
            with self.session_lock:
                self.preview_session = None
            self._clear_preview_identity()
            raise BridgeError('camera_reconnected',
                              'Camera was disconnected and reopened; start preview again')
        schema = self._session_schema()
        result = self._export_preview('displayed_frame', max_edge=schema[0], jpeg_quality=schema[1],
                                      interpolation=schema[2])
        # Gateway idle cleanup uses this id to stop only the session that
        # actually lost its last viewer, never a newer session that started
        # during the idle grace period.
        result['preview_session_id'] = session_id
        return result

    def _preview_trial_snapshot(self):
        with self.session_lock:
            has_session = self.preview_session is not None
        if has_session:
            return self._preview_session_snapshot()
        # A trial consumes its allowance before any native work, including on
        # failure. The default remains suspended; this never enables a stream.
        with self.trial_lock:
            if self.preview_budget <= 0:
                raise BridgeError('preview_suspended', 'Preview suspended; no single-frame trial allowance remains')
            self.preview_budget -= 1
        return self._export_preview('displayed_frame')

    def native_preview_snapshot(self):
        # Retained only as the known-good visual reference / spike fallback.
        return self._export_preview('native')

    def copy_displayed_frame(self, allow_real_camera=False, render_spec=None):
        camera = self.camera()
        camera_name = str(camera)
        is_open = getattr(camera, 'IsOpen', None)
        if is_open is not None and not bool(is_open):
            raise BridgeError('camera_disconnected', 'Selected camera is not open')
        with self.session_lock:
            session = self.preview_session
        if session is not None:
            if camera_name != session['camera']:
                raise BridgeError('camera_changed', 'Selected camera changed during preview session')
        elif (not allow_real_camera and not camera.IsTestCamera and
              camera_name != PREVIEW_TRIAL_CAMERA):
            raise BridgeError('trial_restricted', 'Camera is not enabled for this bounded frame trial')
        if camera.Capturing:
            raise BridgeError('busy', 'Do not run frame trials during a capture')
        reference = camera.GetDisplayedFrame()
        if reference is None:
            raise BridgeError('no_frame', 'No displayed frame available')
        bitmap = None
        try:
            frame = reference.Frame
            if frame is None:
                raise BridgeError('no_frame', 'Displayed frame reference is empty')
            info = frame.Info
            binning = None
            control = getattr(camera.Controls, 'Binning', None)
            if control is not None:
                try:
                    value = control.Value
                    binning = value if isinstance(value, (bool, int, float, str)) else str(value)
                except Exception:
                    binning = None
            exposure_ms = None if info.ExposureMs is None else float(info.ExposureMs)
            configured_exposure_ms = None
            exposure_control = getattr(camera.Controls, 'Exposure', None)
            if exposure_control is not None:
                try:
                    value = exposure_control.ExposureMs
                    configured_exposure_ms = None if value is None else float(value)
                except Exception:
                    configured_exposure_ms = None
            metadata = {'camera_frame_size': [int(info.Width), int(info.Height)],
                        'camera': camera_name,
                        'width': int(info.Width), 'height': int(info.Height),
                        'frame_index': int(frame.Index), 'frame_flags': str(frame.Flags),
                        'bit_depth': int(info.BitDepth), 'effective_bit_depth': int(info.EffectiveBitDepth),
                        'colour_space': str(info.ColourSpaceName),
                        'exposure_ms': exposure_ms,
                        'exposure_ms_configured': configured_exposure_ms,
                        'frame_end_utc': str(info.EndTimeStamp.ToUniversalTime().ToString('o')),
                        'binning': binning,
                        'crop': [0, 0, int(info.Width), int(info.Height)]}
            levels = {}
            for name in ('DisplayBlackLevel', 'DisplayMidLevel', 'DisplayWhiteLevel', 'DisplayStretchEnable'):
                control = getattr(camera.Controls, name, None)
                if control is not None and control.Available:
                    value = control.Value
                    levels[name] = (bool(value) if isinstance(value, bool) else
                                    float(value) if isinstance(value, (int, float)) else str(value))
            metadata['display_levels'] = levels
            from bridge.frame_identity import (source_identity, presentation_identity,
                                               cache_identity)
            source, source_quality = source_identity(metadata)
            previous_end = self._last_source_end_utc
            if source_quality == 'timestamp':
                if previous_end is not None and metadata['frame_end_utc'] == previous_end:
                    source_quality = 'duplicate'
                elif previous_end is not None and metadata['frame_end_utc'] < previous_end:
                    source_quality = 'rollback'
                self._last_source_end_utc = metadata['frame_end_utc']
            presentation = presentation_identity(metadata, render_spec)
            metadata['source_identity'] = source
            metadata['source_identity_quality'] = source_quality
            metadata['presentation_identity'] = presentation
            metadata['frame_identity'] = cache_identity(source, presentation)
            try:
                from System import DateTime
                age = (DateTime.UtcNow - info.EndTimeStamp.ToUniversalTime()).TotalMilliseconds
                metadata['frame_age_ms'] = round(float(age), 1)
            except Exception:
                pass
            # The Gateway must use exactly the same frame identity that
            # annotation.overlay validates.  Building it from the scalar
            # metadata above (never from the bitmap) keeps the JPEG and the
            # label transaction bindable without a second native frame read.
            from bridge.annotation import frame_binding
            metadata['frame_id'], metadata['frame_binding'] = frame_binding(metadata)
            # Re-read the selection on the UI thread before touching the
            # bitmap or cache.  A camera switch during capture must not let an
            # old request publish a frame from the newly selected device.
            if str(self.camera()) != camera_name:
                raise BridgeError('camera_changed', 'Selected camera changed during frame export')
            if (self.preview_cache is not None and
                    metadata['frame_identity'] == self.preview_cache['frame_identity'] and
                    os.path.isfile(self.preview_cache['path'])):
                return None, metadata
            bitmap = frame.GetFrameBitmap()
            metadata['bitmap_pixel_format'] = str(bitmap.PixelFormat)
            # GetFrameBitmap creates and populates an owned Bitmap in 4.1.
            # Never use GetDrawableBitmap here: its Dispose writes back to the
            # parent frame, which violates this read-only preview path.
            # The clone is the validated ownership rule: the returned bitmap
            # must not depend on the frame lease after this callback returns.
            copied = bitmap.Clone()
            return copied, metadata
        finally:
            try:
                if bitmap is not None:
                    bitmap.Dispose()
            finally:
                reference.Dispose()

    def _published_path(self):
        directory = os.path.join(self.artifact_directory, 'frames')
        if not os.path.isdir(directory):
            os.makedirs(directory)
        return os.path.join(directory, 'preview-' + uuid.uuid4().hex + '.jpg')

    def _cleanup_published(self):
        # Readers open the exact path returned for their request. Keep a
        # bounded history so a slow reader cannot lose a file it is opening.
        directory = os.path.join(self.artifact_directory, 'frames')
        try:
            names = [os.path.join(directory, name) for name in os.listdir(directory)
                     if name.startswith('preview-') and name.endswith('.jpg')]
            if len(names) <= 320:
                return
            names.sort(key=os.path.getmtime)
            for path in names[:-300]:
                try:
                    os.remove(path)
                except Exception:
                    pass
        except Exception:
            pass

    def _export_preview(self, backend, max_edge=1280, jpeg_quality=75, interpolation='bilinear',
                        full_resolution=False):
        if self.artifact_directory is None:
            raise BridgeError('unsupported', 'Preview output directory not configured')
        if not self.preview_lock.acquire(False):
            raise BridgeError('busy', 'A snapshot is already being exported')
        temporary = os.path.join(self.artifact_directory, 'snapshot-' + str(uuid.uuid4()))
        requested_path = os.path.join(temporary, 'frame.png')
        source = scaled = graphics = None
        File = None
        started = time.monotonic()
        try:
            if backend == 'native':
                self.preview_cache = None
                os.makedirs(temporary)
            try:
                Bitmap, Graphics, ImageFormat, PixelFormat, File = load_drawing()
            except Exception as error:
                print('Preview .NET assembly load failed: %s' % error)
                raise BridgeError('preview_dependency',
                                  'Cannot load System.Drawing.Common; check SharpCap console')
            if backend == 'native':
                def save():
                    camera = self.camera()
                    info = camera.GetCurrentFrameInfo()
                    if info is None:
                        raise BridgeError('no_frame', 'No current frame')
                    dimensions = [int(info.Width), int(info.Height)]
                    if not camera.SaveAsViewed(requested_path):
                        raise BridgeError('preview_failed', 'SharpCap SaveAsViewed returned false')
                    return dimensions
                frame_size = self.invoke(save)
                raw_path = find_exported_png(temporary)
                source = Bitmap(raw_path)
                frame_metadata = {'native_filename': os.path.basename(raw_path)}
            else:
                dispatch_started = time.monotonic()
                render_spec = (int(max_edge), int(jpeg_quality), str(interpolation),
                               bool(full_resolution))
                if full_resolution:
                    source, frame_metadata = self.invoke(
                        lambda: self.copy_displayed_frame(allow_real_camera=True,
                                                          render_spec=render_spec))
                else:
                    source, frame_metadata = self.invoke(
                        lambda: self.copy_displayed_frame(render_spec=render_spec))
                dispatch_ms = (time.monotonic() - dispatch_started) * 1000
                frame_size = frame_metadata['camera_frame_size']
                if source is None:
                    if full_resolution:
                        raise BridgeError('preview_reused',
                                          'Full-resolution still cannot reuse a scaled cache')
                    if self.preview_cache is None:
                        raise BridgeError('preview_cache_miss',
                                          'Preview frame was reused without a cached JPEG')
                    result = dict(self.preview_cache)
                    for key in ('frame_index', 'frame_end_utc', 'frame_age_ms',
                                'frame_id', 'frame_binding', 'source_identity',
                                'source_identity_quality', 'presentation_identity',
                                'frame_identity'):
                        if key in frame_metadata:
                            result[key] = frame_metadata[key]
                    result['reused'] = True
                    result['dispatch_ms'] = round(dispatch_ms, 1)
                    result['acquire_ms'] = round((time.monotonic() - started) * 1000, 1)
                    result['total_ms'] = result['acquire_ms']
                    return result
            saved_at = time.monotonic()
            original_size = [int(source.Width), int(source.Height)]
            ratio = 1.0 if full_resolution else min(1.0, float(max_edge) / max(original_size))
            width, height = max(1, int(source.Width * ratio)), max(1, int(source.Height * ratio))
            if ratio >= 1.0:
                # Never allocate a second full-resolution bitmap just to copy
                # it; the acquired owned bitmap is already the output image.
                image_to_save = source
                scaled_at = saved_at
            else:
                scaled = Bitmap(width, height, PixelFormat.Format24bppRgb)
                graphics = Graphics.FromImage(scaled)
                mode = interpolation_mode(interpolation)
                if mode is not None:
                    graphics.InterpolationMode = mode
                graphics.DrawImage(source, 0, 0, width, height)
                image_to_save = scaled
                scaled_at = time.monotonic()
            # Each export gets its own file. Overwriting a fixed path allows
            # a concurrent reader to observe a truncated JPEG; File.Replace
            # also hung on this host (see docs/CRASH_INVESTIGATION.md). The
            # gateway reads the exact path returned with this request.
            latest = self._published_path()
            save_jpeg(image_to_save, latest, jpeg_quality, ImageFormat)
            encoded_at = time.monotonic()
            jpeg_bytes = int(os.path.getsize(latest))
            if full_resolution and jpeg_bytes > STILL_MAX_BYTES:
                try:
                    os.remove(latest)
                except Exception:
                    pass
                raise BridgeError('still_too_large',
                                  'Full-resolution still exceeds the size limit')
            self._published_exports += 1
            # Remove one old export per new one instead of listing the whole
            # directory inside the capture path.  The previous periodic
            # cleanup caused a ~300 ms stall every 30 frames.
            self._published_paths.append(latest)
            while len(self._published_paths) > 360:
                expired = self._published_paths.popleft()
                try:
                    os.remove(expired)
                except Exception:
                    pass
            result = {'backend': 'SaveAsViewed-spike' if backend == 'native' else 'GetDisplayedFrame',
                      'camera_frame_size': frame_size,
                      'saved_image_size': original_size, 'output_size': [width, height],
                      'frame_dimensions_match': original_size == frame_size,
                      'bridge_crop': False, 'jpeg_bytes': jpeg_bytes,
                      'max_edge': None if full_resolution else int(max_edge),
                      'full_resolution': bool(full_resolution),
                      'jpeg_quality': int(jpeg_quality),
                      'interpolation': interpolation,
                      'dispatch_ms': round(dispatch_ms, 1) if backend != 'native' else None,
                      'acquire_ms': round((saved_at - started) * 1000, 1),
                      'scale_ms': round((scaled_at - saved_at) * 1000, 1),
                      'encode_ms': round((encoded_at - scaled_at) * 1000, 1),
                      'total_ms': round((time.monotonic() - started) * 1000, 1),
                      'path': latest,
                      'stretch_match': 'pending visual verification'}
            result.update(frame_metadata)
            result['reused'] = False
            if backend != 'native' and not full_resolution:
                self.preview_cache = dict(result)
            return result
        except Exception as error:
            details = traceback.format_exc()
            if not isinstance(error, BridgeError) or error.code not in (
                    'trial_restricted', 'preview_suspended', 'busy', 'no_frame',
                    'preview_session_expired', 'preview_session_exhausted'):
                print('Preview export failed: %s' % error)
            try:
                with open(os.path.join(self.artifact_directory, 'preview-error.txt'), 'w') as stream:
                    stream.write(details)
            except Exception as log_error:
                print('Could not write preview error log: %s' % log_error)
            if isinstance(error, BridgeError):
                raise
            raise BridgeError('preview_failed', str(error))
        finally:
            try:
                for resource in (graphics, scaled, source):
                    try:
                        if resource is not None:
                            resource.Dispose()
                    except Exception as error:
                        print('Preview resource cleanup failed: %s' % error)
                if os.path.isdir(temporary):
                    try:
                        for name in os.listdir(temporary):
                            os.remove(os.path.join(temporary, name))
                        os.rmdir(temporary)
                    except Exception as error:
                        print('Preview temporary file cleanup failed: %s' % error)
            finally:
                self.preview_lock.release()

    def describe(self, root):
        def inspect():
            if root == 'application':
                obj = self.application
                from bridge.discovery import solver_capabilities
                return {'root': root,
                        'members': sorted(name for name in dir(obj) if not name.startswith('_')),
                        'capabilities': solver_capabilities(obj)}
            elif root == 'display_stretch':
                obj = self.application.DisplayStretch
            elif root == 'frame_type':
                from bridge.diagnostics import collect_frame_lifetime, find_loaded_type
                camera = self.application.SelectedCamera
                camera_kind = camera.GetType() if camera is not None else find_loaded_type('SharpCap.Models.Camera')
                if camera_kind is None:
                    raise BridgeError('unsupported', 'Camera type is not loaded')
                kind = camera_kind.GetMethod('GetDisplayedFrame').ReturnType
                frame_kind = kind.GetProperty('Frame').PropertyType
                drawable = frame_kind.GetMethod('GetDrawableBitmap').ReturnType
                return {'root': root, 'details': describe_type(kind),
                        'drawable_bitmap': describe_type(drawable),
                        'lifetime': collect_frame_lifetime(self.application)}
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
