"""Guard the direct published-path save against the File.Replace hang."""
import subprocess
import sys
import unittest


class PreviewExportTests(unittest.TestCase):
    def test_displayed_frame_writes_directly_without_file_replace(self):
        code = '''
import os, sys, tempfile, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
import bridge.observing as observing
import bridge.sharpcap as module

class FakeFile:
    replaced = []
    @staticmethod
    def Exists(path):
        return True
    @staticmethod
    def Replace(*args):
        FakeFile.replaced.append(args)
        raise AssertionError('File.Replace must not be used for preview output')
    @staticmethod
    def Move(*args):
        raise AssertionError('File.Move must not be used for preview output')

class FakeBitmap:
    def __init__(self, *args):
        if isinstance(args[0], str):
            self.Width, self.Height = 4, 3
        else:
            self.Width, self.Height = args[0], args[1]
        self.PixelFormat = 'fake'
    def Save(self, path, image_format):
        with open(path, 'wb') as stream:
            stream.write(b'JPEG')
    def Dispose(self):
        pass

class FakeGraphics:
    @staticmethod
    def FromImage(image):
        return FakeGraphics()
    def DrawImage(self, *args):
        pass
    def Dispose(self):
        pass

class FakeImageFormat:
    Jpeg = 'jpeg'

class FakePixelFormat:
    Format24bppRgb = 'rgb'

observing.load_drawing = lambda: (FakeBitmap, FakeGraphics, FakeImageFormat, FakePixelFormat, FakeFile)
with tempfile.TemporaryDirectory() as directory:
    adapter = module.SharpCapAdapter(object(), directory)
    adapter.invoke = lambda callback: callback()
    adapter.copy_displayed_frame = lambda **kwargs: (
        FakeBitmap('source'), {'camera_frame_size': [4, 3], 'frame_identity': ['fake']})
    result = adapter._export_preview('displayed_frame')
    assert FakeFile.replaced == []
    assert result['output_size'] == [4, 3], result['output_size']
    assert result['jpeg_bytes'] == 4, result['jpeg_bytes']
    assert os.path.dirname(result['path']) == os.path.join(directory, 'frames')
    assert os.path.basename(result['path']).startswith('preview-')
    assert os.path.isfile(result['path'])
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
