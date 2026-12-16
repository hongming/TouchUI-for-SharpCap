"""Adapter-level native SaveAsViewed trigger tests in an isolated CPython process."""
import subprocess
import sys
import unittest


class SaveViewedTests(unittest.TestCase):
    def test_capture_triggers_native_display_save_without_bridge_file_management(self):
        code = r'''
import os, sys, types, tempfile
system = types.ModuleType('System')
system.Action = lambda callback: callback
class Environment:
    ProcessId = 4242
system.Environment = Environment
sys.modules['System'] = system

from bridge.sharpcap import SharpCapAdapter, ADAPTER_BUILD
from bridge.core import BridgeError

class DisplayStretch:
    def __init__(self):
        self.calls = 0
        self.fail = False
    def SaveAsViewed(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError('native save failed')

class Camera:
    def __init__(self):
        self.IsOpen = True
        self.Capturing = False
        self.IsTestCamera = True
        self.Controls = type('Controls', (), {})()
        self.native_path_calls = 0
    def __str__(self):
        return 'Test Cameras::Test Camera 1 (Deep Sky)'
    def SaveAsViewed(self, path):
        self.native_path_calls += 1
        return True

class Dispatcher:
    def Invoke(self, callback):
        return callback()

class Application:
    def __init__(self, camera):
        self.SelectedCamera = camera
        self.Dispatcher = Dispatcher()
        self.DisplayStretch = DisplayStretch()
        self.CaptureFolder = r'C:\Users\observer\Desktop\SharpCap Captures'

camera = Camera()
artifact_dir = tempfile.mkdtemp()
adapter = SharpCapAdapter(Application(camera), artifact_dir, preview_budget=0)
assert 'camera.save_viewed' in adapter.command_handlers
assert ADAPTER_BUILD == 'sharpcap-features-20261216f', ADAPTER_BUILD

result = adapter.save_viewed({})
assert result['backend'] == 'DisplayStretch.SaveAsViewed', result
assert result['triggered'] is True, result
assert result['folder'] == r'C:\Users\observer\Desktop\SharpCap Captures', result
assert adapter.application.DisplayStretch.calls == 1
assert camera.native_path_calls == 0
assert os.listdir(artifact_dir) == [], os.listdir(artifact_dir)

for bad in ({'x': 1}, {'format': 'jpeg'}):
    try:
        adapter.save_viewed(bad)
    except BridgeError as error:
        assert error.code == 'invalid_params', error.code
    else:
        raise AssertionError('capture accepted parameters: %r' % (bad,))

camera.Capturing = True
try:
    adapter.save_viewed({})
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('capture allowed while SharpCap is capturing')
camera.Capturing = False

camera.IsOpen = False
try:
    adapter.save_viewed({})
except BridgeError as error:
    assert error.code == 'camera_disconnected', error.code
else:
    raise AssertionError('capture allowed with a closed camera')
camera.IsOpen = True

adapter.application.DisplayStretch.fail = True
try:
    adapter.save_viewed({})
except BridgeError as error:
    assert error.code == 'save_viewed_failed', error.code
else:
    raise AssertionError('native SaveAsViewed exception was not reported')
assert os.listdir(artifact_dir) == [], os.listdir(artifact_dir)

adapter.close()
print('native capture trigger ok')
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
