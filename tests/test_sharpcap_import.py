"""Keep optional drawing dependencies out of the control adapter import path."""
import subprocess
import sys
import unittest


class ImportTests(unittest.TestCase):
    def test_adapter_import_does_not_require_drawing(self):
        code = '''
import sys, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
assert 'System.Drawing' not in sys.modules
assert 'clr' not in sys.modules
assert SharpCapAdapter(object()).name == 'sharpcap-experimental'
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_drawing_returns_error_and_releases_lock(self):
        code = '''
import sys, types, tempfile
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
import bridge.observing as observing_module
import bridge.sharpcap as adapter_module
from bridge.core import BridgeError
def fail():
    raise ImportError('test missing assembly')
observing_module.load_drawing = fail
with tempfile.TemporaryDirectory() as directory:
    adapter = adapter_module.SharpCapAdapter(object(), directory)
    for attempt in range(2):
        try:
            adapter._export_preview('displayed_frame')
        except BridgeError as error:
            assert error.code == 'preview_dependency', error.code
        else:
            raise AssertionError('Expected dependency error')
    assert adapter.preview_lock.acquire(False)
    adapter.preview_lock.release()
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_preview_is_suspended_before_touching_native_frames(self):
        code = '''
import sys, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError
try:
    SharpCapAdapter(object()).preview_snapshot()
except BridgeError as error:
    assert error.code == 'preview_suspended'
else:
    raise AssertionError('Preview must remain suspended')
assert 'clr' not in sys.modules
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_disconnected_camera_is_reported_without_native_frame_access(self):
        code = '''
import sys, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError

class Camera:
    IsOpen = False
    IsTestCamera = True
    Capturing = False
    Controls = types.SimpleNamespace()
    def __str__(self):
        return 'fake-camera'
class App:
    SelectedCamera = Camera()

adapter = SharpCapAdapter(App(), preview_budget=1)
try:
    adapter.copy_displayed_frame()
except BridgeError as error:
    assert error.code == 'camera_disconnected', error.code
else:
    raise AssertionError('Disconnected camera must be rejected')
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_camera_switch_during_capture_is_rejected_before_bitmap(self):
        code = '''
import sys, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError

class Stamp:
    def ToUniversalTime(self):
        return self
    def ToString(self, pattern):
        return '2026-12-07T00:00:00Z'
class Info:
    Width = 4
    Height = 3
    BitDepth = 8
    EffectiveBitDepth = 8
    ColourSpaceName = 'RGB24'
    ExposureMs = 50.0
    EndTimeStamp = Stamp()
class Frame:
    Index = 1
    Flags = 'FromCamera'
    Info = Info()
    def GetFrameBitmap(self):
        raise AssertionError('Bitmap must not be requested after a camera switch')
class Reference:
    Frame = Frame()
    def Dispose(self):
        pass
class Controls:
    pass
class Camera:
    IsOpen = True
    IsTestCamera = True
    Capturing = False
    Controls = Controls()
    def __init__(self, name, app=None, switch=False):
        self.name = name
        self.app = app
        self.switch = switch
    def __str__(self):
        return self.name
    def GetDisplayedFrame(self):
        if self.switch:
            self.app.SelectedCamera = Camera('cam-b')
        return Reference()
class App:
    def __init__(self):
        self.SelectedCamera = Camera('cam-a', self, switch=True)

adapter = SharpCapAdapter(App(), preview_budget=1)
try:
    adapter.copy_displayed_frame()
except BridgeError as error:
    assert error.code == 'camera_changed', error.code
else:
    raise AssertionError('Camera switch must invalidate the old capture')
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_single_frame_allowance_is_consumed_even_on_failure(self):
        code = '''
import sys, types
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError
adapter = SharpCapAdapter(object(), preview_budget=1)
calls = []
def fail(backend):
    calls.append(backend)
    raise ValueError('simulated export failure')
adapter._export_preview = fail
try:
    adapter.preview_snapshot()
except ValueError:
    pass
assert adapter.preview_budget == 0
try:
    adapter.preview_snapshot()
except BridgeError as error:
    assert error.code == 'preview_suspended'
else:
    raise AssertionError('Second request must be refused')
assert calls == ['displayed_frame']
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
