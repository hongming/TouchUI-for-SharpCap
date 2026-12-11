import importlib.util
import sys
import types
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.core import BridgeError


class FrameLifetimeTests(unittest.TestCase):
    def setUp(self):
        system = types.ModuleType('System')
        system.Action = lambda callback: callback
        path = Path(__file__).resolve().parents[1] / 'bridge' / 'sharpcap.py'
        spec = importlib.util.spec_from_file_location('_frame_adapter_test', path)
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'System': system}):
            spec.loader.exec_module(self.module)
        self.events = []
        self.copied = object()
        owner = self

        class Bitmap:
            PixelFormat = 'Format24bppRgb'
            def Clone(self):
                owner.events.append('clone')
                if owner.fail_clone:
                    raise ValueError('copy failed')
                return owner.copied
            def Dispose(self):
                owner.events.append('bitmap disposed')

        class Stamp:
            text = 'timestamp'
            def ToUniversalTime(self):
                return self
            def ToString(self, _format):
                return self.text
        self.stamp = Stamp()
        class Reference:
            Frame = types.SimpleNamespace(
                Info=types.SimpleNamespace(Width=1280, Height=960, BitDepth=8, EffectiveBitDepth=8, ExposureMs=8000,
                    ColourSpaceName='RGB24', EndTimeStamp=self.stamp),
                Index=1, Flags='FromCamera', GetFrameBitmap=lambda: Bitmap())
            def Dispose(self):
                owner.events.append('reference disposed')
        self.reference = Reference()
        def forbid_drawable():
            raise AssertionError('Writable DrawableBitmap must never be used for read-only preview')
        self.reference.Frame.GetDrawableBitmap = forbid_drawable
        camera = types.SimpleNamespace(GetDisplayedFrame=lambda: self.reference,
                                       Controls=types.SimpleNamespace(), IsTestCamera=True, Capturing=False)
        self.adapter = self.module.SharpCapAdapter(types.SimpleNamespace(SelectedCamera=camera))
        self.fail_clone = False

    def test_clone_is_owned_before_both_leases_are_released(self):
        copied, metadata = self.adapter.copy_displayed_frame()
        self.assertIs(copied, self.copied)
        self.assertEqual(metadata['camera_frame_size'], [1280, 960])
        self.assertIn('frame_id', metadata)
        self.assertEqual(metadata['frame_binding']['frame_id'], metadata['frame_id'])
        self.assertEqual(metadata['frame_binding']['width'], 1280)
        self.assertEqual(self.events, ['clone', 'bitmap disposed', 'reference disposed'])

    def test_failed_clone_still_releases_resources(self):
        self.fail_clone = True
        with self.assertRaisesRegex(ValueError, 'copy failed'):
            self.adapter.copy_displayed_frame()
        self.assertEqual(self.events, ['clone', 'bitmap disposed', 'reference disposed'])

    def test_empty_reference_is_disposed(self):
        self.reference.Frame = None
        with self.assertRaises(BridgeError):
            self.adapter.copy_displayed_frame()
        self.assertEqual(self.events, ['reference disposed'])

    def test_unchanged_frame_reuses_cache_without_allocating_a_bitmap(self):
        copied, metadata = self.adapter.copy_displayed_frame()
        self.assertIsNotNone(metadata['source_identity'])
        self.assertEqual(metadata['source_identity_quality'], 'timestamp')
        # SharpCap may re-issue the displayed-frame wrapper with a new call
        # index while the underlying exposure is unchanged.  That must not
        # defeat the cache or publish a new source frame.
        self.reference.Frame.Index = 2
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'preview.jpg'
            path.write_bytes(b'cached image placeholder')
            self.adapter.preview_cache = {'path': str(path), 'frame_identity': metadata['frame_identity']}
            copied, repeated = self.adapter.copy_displayed_frame()
            self.assertIsNone(copied)
            self.assertEqual(repeated['frame_identity'], metadata['frame_identity'])
            self.assertEqual(repeated['source_identity'], metadata['source_identity'])
        self.assertEqual(self.events, ['clone', 'bitmap disposed', 'reference disposed', 'reference disposed'])


    def test_duplicate_timestamp_is_marked_duplicate(self):
        copied, metadata = self.adapter.copy_displayed_frame()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'preview.jpg'
            path.write_bytes(b'cached image placeholder')
            self.adapter.preview_cache = {'path': str(path),
                                          'frame_identity': metadata['frame_identity']}
            self.reference.Frame.Index = 2
            copied, repeated = self.adapter.copy_displayed_frame()
            self.assertIsNone(copied)
            self.assertEqual(repeated['source_identity_quality'], 'duplicate')

    def test_timestamp_rollback_is_a_new_source(self):
        self.stamp.text = '2026-12-09T00:00:02Z'
        copied, metadata = self.adapter.copy_displayed_frame()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'preview.jpg'
            path.write_bytes(b'cached image placeholder')
            self.adapter.preview_cache = {'path': str(path),
                                          'frame_identity': metadata['frame_identity']}
            self.stamp.text = '2026-12-09T00:00:01Z'
            copied, repeated = self.adapter.copy_displayed_frame()
            self.assertIs(copied, self.copied)
            self.assertEqual(repeated['source_identity_quality'], 'rollback')
            self.assertNotEqual(repeated['source_identity'], metadata['source_identity'])

    def test_session_boundary_clears_cache_and_source_timestamp(self):
        self.adapter.preview_cache = {'path': 'old.jpg'}
        self.adapter._last_source_end_utc = '2026-12-09T00:00:00Z'
        self.adapter._clear_preview_identity()
        self.assertIsNone(self.adapter.preview_cache)
        self.assertIsNone(self.adapter._last_source_end_utc)

    def test_trial_rejects_real_camera_or_capture_before_acquiring_a_frame(self):
        camera = self.adapter.application.SelectedCamera
        for is_test, capturing, code in [(False, False, 'trial_restricted'), (True, True, 'busy')]:
            camera.IsTestCamera, camera.Capturing = is_test, capturing
            with self.assertRaises(BridgeError) as error:
                self.adapter.copy_displayed_frame()
            self.assertEqual(error.exception.code, code)
            self.assertEqual(self.events, [])
