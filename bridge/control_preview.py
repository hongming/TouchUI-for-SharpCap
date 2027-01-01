"""Minimal read-only live preview for the Control edition (Phase 1).

This module is intentionally self-contained and independent from the internal
Observing implementation (bridge.observing / bridge.stream /
bridge.frame_identity).  It provides a bounded preview session on the adapter,
single-frame JPEG export, and a minimal HTTP polling route served by the
Gateway.  No annotation, calibration, still download or image recording is
implemented here.
"""
import collections
import json
import os
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from bridge.core import BridgeError

LIVE_MAX_FRAMES_DEFAULT = 240
LIVE_MAX_SECONDS_DEFAULT = 60.0
LIVE_MAX_FRAMES_HARD = 600
LIVE_MAX_SECONDS_HARD = 120.0
LIVE_MAX_EDGE_DEFAULT = 960
LIVE_MAX_EDGE_CHOICES = (640, 720, 960, 1280)
LIVE_JPEG_QUALITY_DEFAULT = 72
LIVE_JPEG_QUALITY_MIN = 50
LIVE_JPEG_QUALITY_MAX = 85
LIVE_FRAME_MAX_BYTES = 2 * 1024 * 1024
LIVE_MAX_PUBLISHED_FILES = 120
LIVE_FRAME_TIMEOUT = 15.0

_DRAWING_TYPES = None
_JPEG_ENCODER_TYPES = None


def load_drawing():
    """Lazy .NET drawing references (only available inside SharpCap)."""
    global _DRAWING_TYPES
    if _DRAWING_TYPES is not None:
        return _DRAWING_TYPES
    import clr
    clr.AddReference('System.Drawing.Common')
    clr.AddReference('System.Drawing.Primitives')
    from System.Drawing import Bitmap, Graphics
    from System.Drawing.Imaging import ImageFormat, PixelFormat
    _DRAWING_TYPES = (Bitmap, Graphics, ImageFormat, PixelFormat)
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
    """Quality-controlled JPEG save with a safe default-encoder fallback."""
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



_WPF_IMAGING_TYPES = None


def load_wpf_imaging():
    """Lazy WPF/WIC imaging references (available inside SharpCap)."""
    global _WPF_IMAGING_TYPES
    if _WPF_IMAGING_TYPES is not None:
        return _WPF_IMAGING_TYPES
    import clr
    clr.AddReference('PresentationCore')
    clr.AddReference('WindowsBase')
    clr.AddReference('System.Drawing.Common')
    clr.AddReference('System.Drawing.Primitives')
    from System import Array, Byte
    from System.Drawing import Rectangle
    from System.Drawing.Imaging import ImageLockMode, PixelFormat
    from System.IO import File, MemoryStream
    from System.Runtime.InteropServices import Marshal
    from System.Windows.Media import ScaleTransform, PixelFormats
    from System.Windows.Media.Imaging import (BitmapFrame, BitmapSource,
        JpegBitmapEncoder, TransformedBitmap)
    _WPF_IMAGING_TYPES = (Array, Byte, Rectangle, ImageLockMode, PixelFormat,
        File, MemoryStream, Marshal, ScaleTransform, PixelFormats,
        BitmapFrame, BitmapSource, JpegBitmapEncoder, TransformedBitmap)
    return _WPF_IMAGING_TYPES


def encode_preview_wpf(source, width, height, quality, path):
    """Scale and JPEG-encode with WPF/WIC; return False for GDI+ fallback.

    GDI+'s bilinear scaling is extremely slow in the SharpCap process, while
    WPF/WIC scales and encodes in tens of milliseconds.  Unsupported pixel
    formats are converted to 24-bpp RGB once via GDI+ before locking.
    """
    try:
        (Array, Byte, Rectangle, ImageLockMode, PixelFormat, File, MemoryStream,
         Marshal, ScaleTransform, PixelFormats, BitmapFrame, BitmapSource,
         JpegBitmapEncoder, TransformedBitmap) = load_wpf_imaging()
    except Exception:
        return False
    sw, sh = int(source.Width), int(source.Height)
    formats = {
        'Format24bppRgb': (PixelFormats.Bgr24, PixelFormat.Format24bppRgb),
        'Format32bppArgb': (PixelFormats.Bgra32, PixelFormat.Format32bppArgb),
        'Format32bppRgb': (PixelFormats.Bgr32, PixelFormat.Format32bppRgb),
        'Format32bppPArgb': (PixelFormats.Pbgra32, PixelFormat.Format32bppPArgb),
    }
    converted = None
    try:
        selected = formats.get(str(source.PixelFormat))
        if selected is not None:
            wpf_format, lock_format = selected
            working = source
        else:
            lock_format = PixelFormat.Format24bppRgb
            converted = source.Clone(Rectangle(0, 0, sw, sh), lock_format)
            working = converted
            wpf_format = PixelFormats.Bgr24
        data = working.LockBits(Rectangle(0, 0, sw, sh),
                                ImageLockMode.ReadOnly, lock_format)
        try:
            stride = int(data.Stride)
            abs_stride = abs(stride)
            length = abs_stride * sh
            pixels = Array.CreateInstance(Byte, length)
            if stride > 0:
                Marshal.Copy(data.Scan0, pixels, 0, length)
            else:
                temp = Array.CreateInstance(Byte, abs_stride)
                for row in range(sh):
                    source_offset = data.Scan0 + (sh - 1 - row) * abs_stride
                    Marshal.Copy(source_offset, temp, 0, abs_stride)
                    Marshal.Copy(temp, 0, pixels, row * abs_stride, abs_stride)
        finally:
            working.UnlockBits(data)
        bitmap = BitmapSource.Create(sw, sh, 96.0, 96.0, wpf_format, None,
                                     pixels, abs_stride)
        bitmap.Freeze()
        if width == sw and height == sh:
            transformed = bitmap
        else:
            transform = ScaleTransform(float(width) / float(sw),
                                       float(height) / float(sh))
            transformed = TransformedBitmap(bitmap, transform)
        encoder = JpegBitmapEncoder()
        encoder.QualityLevel = int(quality)
        encoder.Frames.Add(BitmapFrame.Create(transformed))
        stream = MemoryStream()
        try:
            encoder.Save(stream)
            File.WriteAllBytes(path, stream.ToArray())
        finally:
            stream.Dispose()
        return True
    except Exception:
        return False
    finally:
        if converted is not None:
            try:
                converted.Dispose()
            except Exception:
                pass

def validate_live_params(params):
    """Validate the small, fixed parameter surface for live_preview.start."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise BridgeError('invalid_params', 'params must be an object')
    allowed = {'max_frames', 'max_seconds', 'max_edge', 'jpeg_quality',
               'auto_stretch', 'owner'}
    unknown = set(params) - allowed
    if unknown:
        raise BridgeError('invalid_params', 'Unsupported live preview parameters')
    max_frames = params.get('max_frames', LIVE_MAX_FRAMES_DEFAULT)
    if (isinstance(max_frames, bool) or not isinstance(max_frames, int) or
            not 1 <= max_frames <= LIVE_MAX_FRAMES_HARD):
        raise BridgeError('invalid_params', 'max_frames must be an integer 1..600')
    max_seconds = params.get('max_seconds', LIVE_MAX_SECONDS_DEFAULT)
    if (isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or
            not 1 <= float(max_seconds) <= LIVE_MAX_SECONDS_HARD):
        raise BridgeError('invalid_params', 'max_seconds must be 1..120')
    max_edge = params.get('max_edge', LIVE_MAX_EDGE_DEFAULT)
    if isinstance(max_edge, bool) or max_edge not in LIVE_MAX_EDGE_CHOICES:
        raise BridgeError('invalid_params', 'max_edge must be 640, 720, 960 or 1280')
    jpeg_quality = params.get('jpeg_quality', LIVE_JPEG_QUALITY_DEFAULT)
    if (isinstance(jpeg_quality, bool) or not isinstance(jpeg_quality, int) or
            not LIVE_JPEG_QUALITY_MIN <= jpeg_quality <= LIVE_JPEG_QUALITY_MAX):
        raise BridgeError('invalid_params', 'jpeg_quality must be an integer 50..85')
    auto_stretch = params.get('auto_stretch', False)
    if not isinstance(auto_stretch, bool):
        raise BridgeError('invalid_params', 'auto_stretch must be a boolean')
    result = {'max_frames': int(max_frames), 'max_seconds': float(max_seconds),
              'max_edge': int(max_edge), 'jpeg_quality': int(jpeg_quality),
              'auto_stretch': auto_stretch}
    if 'owner' in params:
        owner = params.get('owner')
        if (not isinstance(owner, str) or not 1 <= len(owner) <= 64 or
                any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-'
                    for ch in owner)):
            raise BridgeError('invalid_params', 'owner must be a short client identifier')
        result['owner'] = owner
    return result


def classify_preview_state(frame_age_ms, exposure_ms=None):
    """Classify frame freshness without inventing a new acquisition."""
    if frame_age_ms is None:
        return 'unknown'
    try:
        age = float(frame_age_ms)
    except (TypeError, ValueError):
        return 'unknown'
    if age < 0:
        age = 0.0
    try:
        exposure = float(exposure_ms) if exposure_ms is not None else 0.0
    except (TypeError, ValueError):
        exposure = 0.0
    if exposure > 0:
        live_limit = max(2500.0, exposure * 1.5)
        wait_limit = min(120000.0, max(15000.0, exposure * 3.0))
    else:
        live_limit = 2500.0
        wait_limit = 30000.0
    if age <= live_limit:
        return 'live'
    if age <= wait_limit:
        return 'waiting'
    return 'stalled'


def _valid_session_id(value):
    return isinstance(value, str) and 8 <= len(value) <= 128


class ControlPreviewController(object):
    """Bounded live-preview session and JPEG export on the Control adapter."""

    def __init__(self, adapter):
        self.adapter = adapter
        self.artifact_directory = getattr(adapter, 'artifact_directory', None)
        self.lock = threading.RLock()
        self.session = None
        self.cache = None
        self.published_paths = collections.deque()

    def _clear_locked(self):
        self.session = None
        self.cache = None

    def invalidate_cache(self):
        with self.lock:
            self.cache = None

    def session_active(self):
        with self.lock:
            session = self.session
            if session is None:
                return False
            now = time.monotonic()
            return (session['frames_remaining'] > 0 and
                    now < session['deadline'])

    def close(self):
        with self.lock:
            self._clear_locked()

    def _public_locked(self, session, owner=None):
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
        # A session has one owning client.  Joiners can read frames but must
        # not stop or replace a session they do not own.  Legacy callers that
        # omit owner only own legacy (ownerless) sessions; they never own a
        # session created by a tagged client such as the finder.
        owned = session.get('owner') == owner
        return {
            'state': state,
            'session_id': session['id'],
            'camera': session['camera'],
            'is_test_camera': session['is_test_camera'],
            'frames_remaining': session['frames_remaining'],
            'max_frames': session['max_frames'],
            'remaining_seconds': remaining,
            'max_seconds': session['max_seconds'],
            'max_edge': session['max_edge'],
            'jpeg_quality': session['jpeg_quality'],
            'started_utc': session['started_utc'],
            'expires_utc': session['expires_utc'],
            'owned': owned,
        }

    def start_prewarm(self):
        """Warm the preview code paths on a daemon thread at adapter start.

        IronPython compiles each method on first call and WPF/WIC assemblies
        load lazily.  Exercising the encode path with a tiny dummy bitmap in
        the background keeps the first user-visible preview frame fast
        without touching the camera or the UI dispatcher.
        """
        if getattr(self, '_prewarm_started', False):
            return
        self._prewarm_started = True
        thread = threading.Thread(target=self._run_prewarm,
                                  name='PocketHCPreviewPrewarm')
        try:
            thread.daemon = True
        except Exception:
            pass
        thread.start()

    def _run_prewarm(self):
        try:
            import clr  # noqa: F401
        except Exception:
            return
        directory = None
        try:
            artifact_root = self.artifact_directory
            if not artifact_root or not os.path.isdir(artifact_root):
                return
            load_wpf_imaging()
            directory = os.path.join(
                artifact_root, 'preview-prewarm-' + uuid.uuid4().hex[:8])
            os.makedirs(directory)
            Bitmap, Graphics, ImageFormat, PixelFormat = load_drawing()
            source = Bitmap(64, 48, PixelFormat.Format24bppRgb)
            try:
                encode_preview_wpf(source, 32, 24, 72,
                                   os.path.join(directory, 'warm.jpg'))
            except Exception:
                pass
            finally:
                try:
                    source.Dispose()
                except Exception:
                    pass
            warm = ControlPreviewController(self.adapter)
            warm.artifact_directory = directory
            source = Bitmap(64, 48, PixelFormat.Format24bppRgb)
            try:
                metadata = {
                    'camera': 'prewarm', 'frame_index': 0, 'frame_flags': 'None',
                    'frame_end_utc': '', 'frame_age_ms': None,
                    'exposure_ms': None, 'binning': None,
                }
                warm._encode_native({
                    'metadata': metadata, 'source': source,
                    'end_timestamp': None, 'cache_key': 'prewarm',
                    'max_edge': 32, 'jpeg_quality': 72,
                })
            except Exception:
                try:
                    source.Dispose()
                except Exception:
                    pass
            for callback in (
                    lambda: warm.start({'unknown': 1}),
                    lambda: warm.status({'unknown': 1}),
                    lambda: warm.stop({'unknown': 1}),
                    lambda: warm.frame({}),
                    lambda: classify_preview_state(100, 50)):
                try:
                    callback()
                except Exception:
                    pass
            warm.artifact_directory = None
            try:
                warm._acquire_native('prewarm', None, 960, 72)
            except Exception:
                pass
            for name in ('_live_preview_start', '_live_preview_status',
                         '_live_preview_stop', '_live_preview_frame'):
                try:
                    handler = getattr(self.adapter, name)
                    if name == '_live_preview_start':
                        handler({'unknown': 1})
                    else:
                        handler({})
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            if directory and os.path.isdir(directory):
                try:
                    shutil.rmtree(directory)
                except Exception:
                    pass

    def start(self, params):
        config = validate_live_params(params)
        owner = config.get('owner')
        priority = getattr(self.adapter, 'control_priority', None)
        if priority is not None and priority.is_set():
            raise BridgeError('control_priority', 'A manual move is being admitted')
        solves = getattr(self.adapter, 'solves', None)
        if solves is not None and not solves.lock.acquire(False):
            raise BridgeError('busy', 'Preview, control or solve is already active')
        try:
            if solves is not None and solves.is_active():
                raise BridgeError('busy', 'Do not start preview while solving')

            def begin():
                camera = self.adapter.camera()
                if not bool(getattr(camera, 'IsOpen', True)):
                    raise BridgeError('camera_disconnected', 'Selected camera is not open')
                if bool(getattr(camera, 'Capturing', False)) or bool(
                        getattr(camera, 'CapturingSingleFrame', False)):
                    raise BridgeError('busy', 'Do not start preview during a capture')
                capture_busy = getattr(self.adapter, 'capture_busy', None)
                if callable(capture_busy) and capture_busy():
                    raise BridgeError('busy', 'Do not start preview during a capture')
                self.adapter._note_device(camera)
                generation = int((getattr(self.adapter, '_device_state', None) or {}).get('generation') or 0)
                if config.get('auto_stretch'):
                    enable = getattr(self.adapter, '_enable_continuous_auto_stretch_native', None)
                    if callable(enable):
                        try:
                            enable()
                        except Exception:
                            pass
                return str(camera), bool(getattr(camera, 'IsTestCamera', False)), generation

            camera_name, is_test, generation = self.adapter.invoke(begin)
            now = time.monotonic()
            with self.lock:
                existing = self.session
                if existing is not None:
                    active = (existing['frames_remaining'] > 0 and
                              now < existing['deadline'] and
                              existing['camera'] == camera_name and
                              existing.get('device_generation') == generation)
                    if active:
                        # Another client joins the existing finite session; it
                        # does not renew or extend the frame/time budget and
                        # does not take ownership away from its creator.
                        return self._public_locked(existing, owner)
                    self._clear_locked()
                self.session = {
                    'id': str(uuid.uuid4()),
                    'camera': camera_name,
                    'is_test_camera': is_test,
                    'generation': generation,
                    'device_generation': generation,
                    'owner': owner,
                    'started': now,
                    'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'deadline': now + config['max_seconds'],
                    'expires_utc': time.strftime(
                        '%Y-%m-%dT%H:%M:%SZ',
                        time.gmtime(time.time() + config['max_seconds'])),
                    'max_frames': config['max_frames'],
                    'frames_remaining': config['max_frames'],
                    'max_seconds': config['max_seconds'],
                    'max_edge': config['max_edge'],
                    'jpeg_quality': config['jpeg_quality'],
                }
                self.cache = None
                return self._public_locked(self.session, owner)
        finally:
            if solves is not None:
                solves.lock.release()

    def status(self, params):
        if params:
            raise BridgeError('invalid_params', 'live_preview.status takes no parameters')
        with self.lock:
            return self._public_locked(self.session)

    def stop(self, params):
        if not isinstance(params, dict) or set(params) - {'session_id', 'owner'}:
            raise BridgeError('invalid_params', 'Unsupported live preview stop parameters')
        session_id = params.get('session_id')
        if session_id is not None and not _valid_session_id(session_id):
            raise BridgeError('invalid_params', 'session_id must be an 8..128 character string')
        owner = params.get('owner')
        if 'owner' in params and (
                not isinstance(owner, str) or not 1 <= len(owner) <= 64 or
                any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-'
                    for ch in owner)):
            raise BridgeError('invalid_params', 'owner must be a short client identifier')
        with self.lock:
            session = self.session
            if session is None:
                return {'state': 'idle', 'stopped': True}
            if session_id is not None and session_id != session['id']:
                raise BridgeError('session_not_found', 'Live preview session was not found')
            if session.get('owner') != owner:
                raise BridgeError('not_owner', 'Preview session belongs to another client')
            self._clear_locked()
            return {'state': 'stopped', 'stopped': True,
                    'session_id': session['id'],
                    'frames_remaining': session['frames_remaining']}

    def frame(self, params):
        if not isinstance(params, dict) or set(params) - {'session_id'}:
            raise BridgeError('invalid_params', 'Unsupported live preview frame parameters')
        session_id = params.get('session_id')
        if not _valid_session_id(session_id):
            raise BridgeError('invalid_params', 'session_id must be an 8..128 character string')
        with self.lock:
            session = self.session
            if session is None:
                raise BridgeError('preview_not_active', 'No live preview session is active')
            now = time.monotonic()
            if now >= session['deadline']:
                self._clear_locked()
                raise BridgeError('preview_session_expired', 'Live preview session expired; start preview again')
            if session['frames_remaining'] <= 0:
                self._clear_locked()
                raise BridgeError('preview_session_exhausted', 'Live preview session frame limit reached')
            if session_id != session['id']:
                raise BridgeError('session_not_found', 'Live preview session was not found')
            session['frames_remaining'] -= 1
            remaining = session['frames_remaining']
            camera_name = session['camera']
            device_generation = session.get('device_generation')
            max_edge = session['max_edge']
            jpeg_quality = session['jpeg_quality']
        current_generation = int((getattr(self.adapter, '_device_state', None) or {}).get('generation') or 0)
        if device_generation is not None and current_generation != device_generation:
            with self.lock:
                self._clear_locked()
            raise BridgeError('camera_reconnected', 'Camera was disconnected and reopened; start preview again')
        preview_lock = getattr(self.adapter, 'preview_lock', None)
        if preview_lock is not None and not preview_lock.acquire(False):
            raise BridgeError('busy', 'A preview export is already active')
        try:
            frame_started = time.monotonic()
            # Keep only the frame-read/bitmap-clone inside SharpCap's UI
            # dispatcher.  Scaling and JPEG encoding happen on the Bridge
            # request thread so the UI thread stays free between frames.
            try:
                invoke_started = time.monotonic()
                acquired = self.adapter.invoke(
                    lambda: self._acquire_native(camera_name, device_generation,
                                                 max_edge, jpeg_quality))
                invoke_ms = (time.monotonic() - invoke_started) * 1000.0
            except BridgeError as error:
                if error.code in ('camera_disconnected', 'camera_changed',
                                  'camera_reconnected'):
                    with self.lock:
                        self._clear_locked()
                raise
            except Exception as error:
                self._log_preview_error()
                raise BridgeError('preview_failed', str(error))
            if 'cached_result' in acquired:
                result = dict(acquired['cached_result'])
                result['encode_ms'] = 0.0
            else:
                encode_started = time.monotonic()
                result = dict(self._encode_native(acquired))
                result['encode_ms'] = round(
                    (time.monotonic() - encode_started) * 1000.0, 2)
            result['acquire_ms'] = round(invoke_ms, 2)
            result['total_ms'] = round((time.monotonic() - frame_started) * 1000.0, 2)
            result['frames_remaining'] = remaining
            result['session_id'] = session_id
            result['state'] = classify_preview_state(result.get('frame_age_ms'),
                                                     result.get('exposure_ms'))
            return result
        except BridgeError:
            raise
        except Exception as error:
            self._log_preview_error()
            raise BridgeError('preview_failed', str(error))
        finally:
            if preview_lock is not None:
                preview_lock.release()

    def _log_preview_error(self):
        if self.artifact_directory is None:
            return
        try:
            details = traceback.format_exc()
            with open(os.path.join(self.artifact_directory, 'live-preview-error.txt'), 'w') as stream:
                stream.write(details)
        except Exception:
            pass

    @staticmethod
    def _frame_age_ms(end_timestamp):
        if end_timestamp is None:
            return None
        try:
            from System import DateTime
            age_ms = float((DateTime.UtcNow - end_timestamp).TotalMilliseconds)
            return round(max(0.0, age_ms), 1)
        except Exception:
            return None

    def _published_path(self):
        directory = os.path.join(self.artifact_directory, 'frames')
        if not os.path.isdir(directory):
            os.makedirs(directory)
        return os.path.join(directory, 'live-' + uuid.uuid4().hex + '.jpg')

    def _remember_path(self, path):
        self.published_paths.append(path)
        while len(self.published_paths) > LIVE_MAX_PUBLISHED_FILES:
            expired = self.published_paths.popleft()
            if expired == path:
                continue
            try:
                if os.path.isfile(expired):
                    os.remove(expired)
            except Exception:
                pass

    def _acquire_native(self, camera_name, device_generation, max_edge, jpeg_quality):
        """UI-thread part: validate camera, read displayed frame, clone bitmap."""
        ui_started = time.monotonic()
        if self.artifact_directory is None:
            raise BridgeError('unsupported', 'Preview output directory not configured')
        camera = self.adapter.camera()
        if not bool(getattr(camera, 'IsOpen', True)):
            raise BridgeError('camera_disconnected', 'Selected camera is not open')
        if bool(getattr(camera, 'Capturing', False)) or bool(
                getattr(camera, 'CapturingSingleFrame', False)):
            raise BridgeError('busy', 'Do not preview during a capture')
        capture_busy = getattr(self.adapter, 'capture_busy', None)
        if callable(capture_busy) and capture_busy():
            raise BridgeError('busy', 'Do not preview during a capture')
        self.adapter._note_device(camera)
        if str(camera) != camera_name:
            raise BridgeError('camera_changed', 'Selected camera changed during preview')
        current_generation = int((getattr(self.adapter, '_device_state', None) or {}).get('generation') or 0)
        if device_generation is not None and current_generation != device_generation:
            raise BridgeError('camera_reconnected',
                              'Camera was disconnected and reopened; start preview again')
        reference = None
        bitmap = None
        source = None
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
            exposure_ms = None if info.ExposureMs is None else float(info.ExposureMs)
            end_timestamp = info.EndTimeStamp.ToUniversalTime()
            metadata = {
                'camera': camera_name,
                'camera_frame_size': [int(info.Width), int(info.Height)],
                'width': int(info.Width), 'height': int(info.Height),
                'frame_index': int(frame.Index), 'frame_flags': str(frame.Flags),
                'bit_depth': int(info.BitDepth),
                'effective_bit_depth': int(info.EffectiveBitDepth),
                'colour_space': str(info.ColourSpaceName),
                'exposure_ms': exposure_ms,
                'frame_end_utc': str(end_timestamp.ToString('o')),
                'binning': binning,
                'crop': [0, 0, int(info.Width), int(info.Height)],
            }
            levels = {}
            for name in ('DisplayBlackLevel', 'DisplayMidLevel',
                         'DisplayWhiteLevel', 'DisplayStretchEnable'):
                control = getattr(camera.Controls, name, None)
                if control is not None:
                    try:
                        value = control.Value
                        levels[name] = (bool(value) if isinstance(value, bool) else
                                        float(value) if isinstance(value, (int, float)) else
                                        str(value))
                    except Exception:
                        pass
            metadata['display_levels'] = levels
            if str(self.adapter.camera()) != camera_name:
                raise BridgeError('camera_changed',
                                  'Selected camera changed during frame export')
            frame_age_ms = self._frame_age_ms(end_timestamp)
            metadata['frame_age_ms'] = frame_age_ms
            cache_key = json.dumps({
                'camera': camera_name,
                'frame_end_utc': metadata['frame_end_utc'],
                'width': metadata['width'], 'height': metadata['height'],
                'bit_depth': metadata['bit_depth'],
                'effective_bit_depth': metadata['effective_bit_depth'],
                'colour_space': metadata['colour_space'],
                'binning': metadata['binning'],
                'exposure_ms': metadata['exposure_ms'],
                'display_levels': levels,
                'max_edge': max_edge,
                'jpeg_quality': jpeg_quality,
            }, sort_keys=True, separators=(',', ':'), default=str)
            cached = self.cache
            if (cached is not None and cached.get('key') == cache_key and
                    os.path.isfile(cached['result'].get('path') or '')):
                result = dict(cached['result'])
                for key in ('frame_index', 'frame_flags', 'frame_age_ms'):
                    result[key] = metadata[key]
                result['reused'] = True
                result['ui_acquire_ms'] = round(
                    (time.monotonic() - ui_started) * 1000.0, 2)
                return {'cached_result': result}
            bitmap = frame.GetFrameBitmap()
            source = bitmap.Clone()
            try:
                bitmap.Dispose()
            finally:
                bitmap = None
            # Ownership of the cloned bitmap transfers to _encode_native,
            # which disposes it after leaving the UI thread.
            transferred = source
            source = None
            return {'source': transferred, 'metadata': metadata,
                    'end_timestamp': end_timestamp, 'cache_key': cache_key,
                    'max_edge': max_edge, 'jpeg_quality': jpeg_quality,
                    'ui_acquire_ms': round(
                        (time.monotonic() - ui_started) * 1000.0, 2)}
        except BridgeError:
            raise
        except Exception as error:
            self._log_preview_error()
            raise BridgeError('preview_failed', str(error))
        finally:
            for resource in (source, bitmap):
                try:
                    if resource is not None:
                        resource.Dispose()
                except Exception:
                    pass
            if reference is not None:
                try:
                    reference.Dispose()
                except Exception:
                    pass

    def _encode_native(self, acquired):
        """Worker-thread part: scale cloned bitmap and encode bounded JPEG."""
        metadata = acquired['metadata']
        source = acquired.get('source')
        max_edge = acquired['max_edge']
        jpeg_quality = acquired['jpeg_quality']
        cache_key = acquired['cache_key']
        scaled = None
        graphics = None
        temporary = None
        try:
            if source is None:
                raise BridgeError('preview_failed', 'Acquired preview bitmap is missing')
            original_size = [int(source.Width), int(source.Height)]
            ratio = min(1.0, float(max_edge) / float(max(original_size)))
            width = max(1, int(original_size[0] * ratio))
            height = max(1, int(original_size[1] * ratio))
            path = self._published_path()
            temporary = path
            try:
                encoded = encode_preview_wpf(source, width, height,
                                             jpeg_quality, path)
            except Exception:
                encoded = False
            if not encoded:
                Bitmap, Graphics, ImageFormat, PixelFormat = load_drawing()
                if ratio >= 1.0:
                    image_to_save = source
                else:
                    scaled = Bitmap(width, height, PixelFormat.Format24bppRgb)
                    graphics = Graphics.FromImage(scaled)
                    mode = interpolation_mode('bilinear')
                    if mode is not None:
                        graphics.InterpolationMode = mode
                    graphics.DrawImage(source, 0, 0, width, height)
                    image_to_save = scaled
                save_jpeg(image_to_save, path, jpeg_quality, ImageFormat)
            jpeg_bytes = int(os.path.getsize(path))
            if jpeg_bytes <= 0 or jpeg_bytes > LIVE_FRAME_MAX_BYTES:
                try:
                    os.remove(path)
                except Exception:
                    pass
                temporary = None
                raise BridgeError('preview_too_large', 'Preview frame exceeds the size limit')
            temporary = None
            self._remember_path(path)
            frame_age_ms = self._frame_age_ms(acquired.get('end_timestamp'))
            if frame_age_ms is None:
                frame_age_ms = metadata.get('frame_age_ms')
            result = {
                'path': path,
                'jpeg_bytes': jpeg_bytes,
                'camera': metadata['camera'],
                'camera_frame_size': original_size,
                'output_size': [width, height],
                'frame_index': metadata['frame_index'],
                'frame_flags': metadata['frame_flags'],
                'frame_end_utc': metadata['frame_end_utc'],
                'frame_age_ms': frame_age_ms,
                'exposure_ms': metadata['exposure_ms'],
                'binning': metadata['binning'],
                'crop': metadata.get('crop'),
                'max_edge': max_edge,
                'jpeg_quality': jpeg_quality,
                'reused': False,
                'ui_acquire_ms': acquired.get('ui_acquire_ms'),
            }
            self.cache = {'key': cache_key, 'result': result}
            return result
        except BridgeError:
            raise
        except Exception as error:
            self._log_preview_error()
            raise BridgeError('preview_failed', str(error))
        finally:
            for resource in (graphics, scaled, source):
                try:
                    if resource is not None:
                        resource.Dispose()
                except Exception:
                    pass
            if temporary is not None:
                try:
                    if os.path.isfile(temporary):
                        os.remove(temporary)
                except Exception:
                    pass


class ControlLivePreviewHTTPExtension(object):
    """GET /api/live/frame polling route for the Control Gateway."""

    def __init__(self, token, bridge_port, artifact_directory=None, events=None,
                 exchange_fn=None):
        self.token = token
        self.bridge_port = bridge_port
        self.artifact_directory = artifact_directory
        self.events = events
        self.exchange_fn = exchange_fn

    def after_command(self, handler, request, response):
        if self.events is None:
            return
        command = request.get('command')
        if command == 'live_preview.start' and response.get('ok'):
            result = response.get('result') or {}
            if result.get('state') == 'active':
                self.events.log('live_preview_start',
                                session=result.get('session_id'),
                                camera=result.get('camera'),
                                max_frames=result.get('max_frames'),
                                max_seconds=result.get('max_seconds'),
                                max_edge=result.get('max_edge'))
        elif command == 'live_preview.stop':
            result = response.get('result') or {}
            self.events.log('live_preview_stop',
                            session=result.get('session_id') or
                            (request.get('params') or {}).get('session_id'),
                            state=result.get('state'))

    def handle_post(self, handler, path):
        return False

    def _read_jpeg(self, result):
        path = result.get('path')
        if not isinstance(path, str) or not path:
            raise ValueError('Missing preview frame path')
        root = Path(self.artifact_directory).resolve()
        candidate = Path(path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            raise ValueError('Preview path is outside the artifact root')
        with candidate.open('rb') as stream:
            jpeg = stream.read(LIVE_FRAME_MAX_BYTES + 1)
        if (len(jpeg) > LIVE_FRAME_MAX_BYTES or
                not jpeg.startswith(b'\xff\xd8') or
                not jpeg.endswith(b'\xff\xd9')):
            raise ValueError('Preview is not a complete bounded JPEG')
        if result.get('jpeg_bytes') is not None:
            try:
                if int(result['jpeg_bytes']) != len(jpeg):
                    raise ValueError('Preview JPEG length mismatch')
            except (TypeError, ValueError):
                raise ValueError('Preview JPEG length mismatch')
        return jpeg

    def _error_status(self, code):
        if code in ('preview_not_active', 'preview_session_expired',
                    'preview_session_exhausted'):
            return 410
        if code == 'session_not_found':
            return 404
        if code in ('busy', 'control_priority', 'not_owner'):
            return 429
        if code == 'invalid_params':
            return 400
        if code in ('camera_disconnected', 'camera_changed', 'camera_reconnected',
                    'no_frame', 'preview_too_large', 'unsupported'):
            return 503
        return 502

    def handle_get(self, handler, path):
        if path.split('?', 1)[0] != '/api/live/frame':
            return False
        if not handler.authorized():
            handler.reply(401, {'error': 'Unauthorized'})
            return True
        session_id = handler.headers.get('X-Preview-Session', '')
        if not _valid_session_id(session_id):
            handler.reply(400, {'error': 'Invalid preview session',
                                'code': 'invalid_params'})
            return True
        if self.exchange_fn is None:
            handler.reply(503, {'error': 'Preview is not configured'})
            return True
        try:
            response = self.exchange_fn(
                '127.0.0.1', self.bridge_port,
                {'id': str(uuid.uuid4()), 'token': self.token,
                 'command': 'live_preview.frame',
                 'params': {'session_id': session_id}},
                timeout=LIVE_FRAME_TIMEOUT)
        except (OSError, ValueError):
            handler.reply(502, {'error': 'Bridge unavailable or invalid response',
                                'code': 'bridge_unavailable'})
            return True
        if not isinstance(response, dict) or not response.get('ok'):
            error = response.get('error') if isinstance(response, dict) else None
            error = error if isinstance(error, dict) else {}
            code = error.get('code', 'preview_failed')
            handler.reply(self._error_status(code), {
                'error': error.get('message', 'Preview frame failed'), 'code': code})
            return True
        result = response.get('result') or {}
        if not isinstance(result, dict):
            handler.reply(502, {'error': 'Invalid preview result',
                                'code': 'preview_failed'})
            return True
        try:
            jpeg = self._read_jpeg(result)
        except (OSError, ValueError):
            handler.reply(502, {'error': 'Invalid preview frame',
                                'code': 'invalid_preview'})
            return True
        handler.send_response(200)
        handler.send_header('Content-Type', 'image/jpeg')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('Content-Length', str(len(jpeg)))
        handler.send_header('X-Live-State', str(result.get('state') or 'unknown'))
        for name, header in (('frame_age_ms', 'X-Frame-Age-Ms'),
                             ('exposure_ms', 'X-Exposure-Ms'),
                             ('frames_remaining', 'X-Frames-Remaining')):
            value = result.get(name)
            if value is not None:
                try:
                    handler.send_header(header, str(int(round(float(value)))))
                except (TypeError, ValueError):
                    pass
        handler.send_header('X-Live-Reused', '1' if result.get('reused') else '0')
        frame_end = result.get('frame_end_utc')
        if frame_end:
            # Read-only source metadata: lets the device tell a genuinely new
            # exposure from a re-issued/cached frame without parsing timestamps.
            handler.send_header('X-Frame-End-Utc', str(frame_end))
        frame_index = result.get('frame_index')
        if frame_index is not None:
            try:
                handler.send_header('X-Frame-Index', str(int(frame_index)))
            except (TypeError, ValueError):
                pass
        size = result.get('output_size') or []
        if isinstance(size, list) and len(size) == 2:
            handler.send_header('X-Preview-Width', str(int(size[0])))
            handler.send_header('X-Preview-Height', str(int(size[1])))
        frame_size = result.get('camera_frame_size') or []
        if isinstance(frame_size, list) and len(frame_size) == 2:
            handler.send_header('X-Camera-Frame-Width', str(int(frame_size[0])))
            handler.send_header('X-Camera-Frame-Height', str(int(frame_size[1])))
        binning = result.get('binning')
        if binning is not None:
            text = str(binning).replace('\r', '').replace('\n', '')[:24]
            if text:
                handler.send_header('X-Camera-Binning', text)
        crop = result.get('crop')
        if isinstance(crop, list) and len(crop) == 4:
            try:
                handler.send_header('X-Camera-Crop', '%d,%d,%d,%d' % (
                    int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3])))
            except (TypeError, ValueError):
                pass
        handler.end_headers()
        try:
            handler.wfile.write(jpeg)
        except (OSError, BrokenPipeError):
            pass
        return True
