import tempfile
import unittest
from pathlib import Path
from bridge.core import BridgeError
from bridge.preview import find_exported_png


class PreviewTests(unittest.TestCase):
    def test_native_stretch_suffix_and_settings_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'frame_WithDisplayStretch.png'
            image.write_bytes(b'placeholder')
            (Path(directory) / 'frame_WithDisplayStretch.CameraSettings.txt').write_text('settings')
            self.assertEqual(find_exported_png(directory), str(image))

    def test_missing_and_ambiguous_exports_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(BridgeError):
                find_exported_png(directory)
            for name in ('frame.png', 'frame_WithDisplayStretch.png'):
                (Path(directory) / name).write_bytes(b'placeholder')
            with self.assertRaises(BridgeError):
                find_exported_png(directory)
