"""Adapter-level preview session/display tests in an isolated CPython process."""
import subprocess
import sys
import unittest


class ObservingAdapterTests(unittest.TestCase):
    def test_preview_session_is_finite_and_independent_of_trial_budget(self):
        code = r'''
import sys, types, tempfile
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system

from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError

class Control:
    def __init__(self, value=0.0):
        self.Value = value

class Display:
    BlackLevelControl = Control(0.0)
    MidLevelControl = Control(0.5)
    WhiteLevelControl = Control(1.0)
    StretchEnabled = Control(1)
    NegativeDisplay = False
    ContinuousAutoStretch = False
    def __init__(self): self.auto = 0; self.reset = 0
    def CalcAutoStretch(self): self.auto += 1
    def Reset(self): self.reset += 1

class Camera:
    IsOpen = True
    Capturing = False
    IsTestCamera = True
    Controls = type('Controls', (), {})()
    def __str__(self): return 'Test Cameras::Test Camera 1 (Deep Sky)'

class Dispatcher:
    def Invoke(self, callback): return callback()

class Application:
    SelectedCamera = Camera()
    Dispatcher = Dispatcher()
    DisplayStretch = Display()

app = Application()
adapter = SharpCapAdapter(app, tempfile.mkdtemp(), preview_budget=0)
seen = {}
def fake_export(backend, **kwargs):
    seen.update(kwargs)
    return {'backend': backend, 'frame_identity': ['x']}
adapter._export_preview = fake_export
started = adapter.preview_session_start({'max_frames': 2, 'max_seconds': 10})
assert started['state'] == 'active', started
assert adapter.preview_budget == 0
try:
    adapter.preview_still({})
except BridgeError as error:
    assert error.code == 'preview_session_active', error.code
else:
    raise AssertionError('still capture must not compete with a live session')
snapshot = adapter.preview_snapshot()
assert snapshot['backend'] == 'displayed_frame'
assert snapshot['preview_session_id'] == started['session_id'], snapshot
assert seen == {'max_edge': 1280, 'jpeg_quality': 75, 'interpolation': 'bilinear'}, seen
assert started['max_edge'] == 1280 and started['jpeg_quality'] == 75, started
assert adapter.preview_snapshot()['backend'] == 'displayed_frame'
try:
    adapter.preview_snapshot()
except BridgeError as error:
    assert error.code == 'preview_session_exhausted', error.code
else:
    raise AssertionError('session limit not enforced')
assert adapter.preview_session_status({})['state'] == 'idle'
try:
    adapter.preview_snapshot()
except BridgeError as error:
    assert error.code == 'preview_suspended', error.code
else:
    raise AssertionError('trial budget changed')

second = adapter.preview_session_start({'max_frames': 3, 'max_seconds': 10,
                                        'max_edge': 640, 'jpeg_quality': 85})
assert second['max_edge'] == 640 and second['jpeg_quality'] == 85, second
adapter.preview_snapshot()
assert seen == {'max_edge': 640, 'jpeg_quality': 85, 'interpolation': 'bilinear'}, seen
for bad in ({'max_edge': 720}, {'jpeg_quality': 40}, {'jpeg_quality': True}, {'interpolation': 'cubic'}):
    try:
        adapter.preview_session_start(dict({'max_frames': 1, 'max_seconds': 5}, **bad))
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('invalid preview schema accepted: %r' % (bad,))
stopped = adapter.preview_session_stop({'session_id': second['session_id']})
assert stopped['stopped'] is True
assert adapter.preview_session_status({})['state'] == 'idle'

still = adapter.preview_still({})
assert still['preview_mode'] == 'still', still
assert still['captured_utc'], still
assert seen == {'max_edge': 0, 'jpeg_quality': 90, 'interpolation': 'bilinear',
                'full_resolution': True}, seen
for bad in ({'jpeg_quality': 79}, {'jpeg_quality': 96}, {'jpeg_quality': True},
            {'max_edge': 1280}):
    try:
        adapter.preview_still(dict(bad))
    except BridgeError as error:
        assert error.code == 'invalid_params', (bad, error.code)
    else:
        raise AssertionError('invalid still parameters accepted: %r' % (bad,))

values = adapter.display_get({})
assert values['black'] == 0.0 and values['mid'] == 0.5 and values['enabled'] is True
updated = adapter.display_set({'mid': 0.3, 'enabled': False})
assert updated['mid'] == 0.3 and updated['enabled'] is False
auto = adapter.display_stretch({'mode': 'auto'})
assert auto['available'] is True and app.DisplayStretch.auto == 1
reset = adapter.display_stretch({'mode': 'reset'})
assert reset['available'] is True and app.DisplayStretch.reset == 1

# A second page joins the existing finite session without renewing it.
owner = adapter.preview_session_start({'max_frames': 5, 'max_seconds': 10,
                                       'client_id': 'client-page-a'})
assert owner['owner'] is True and owner['shared'] is False, owner
joined = adapter.preview_session_start({'max_frames': 1500, 'max_seconds': 300,
                                       'client_id': 'client-page-b'})
assert joined['session_id'] == owner['session_id'], joined
assert joined['owner'] is False and joined['shared'] is True, joined
assert joined['frames_remaining'] == owner['frames_remaining'], joined
again = adapter.preview_session_start({'max_frames': 1, 'max_seconds': 1,
                                       'client_id': 'client-page-a'})
assert again['session_id'] == owner['session_id'] and again['owner'] is True, again

# Starting identify invalidates the stored calibration immediately.
adapter.annotation_calibration = {'calibration_id': 'old'}
adapter.identify.start = lambda params: {'state': 'running', 'job_id': 'new-job'}
started_identify = adapter.annotation_identify_start({})
assert started_identify['job_id'] == 'new-job'
assert adapter.annotation_calibration is None

# Reload is refused while a preview session is active.
try:
    adapter.reload_adapter()
except BridgeError as error:
    assert error.code == 'busy', error.code
else:
    raise AssertionError('reload was allowed during an active preview')

# Changing camera must clear the old session and calibration.
class CameraTwo(Camera):
    def __str__(self): return 'Test Cameras::Test Camera 2 (Deep Sky)'
app.SelectedCamera = CameraTwo()
adapter.annotation_calibration = {'calibration_id': 'old-camera'}
replacement_session = adapter.preview_session_start({'max_frames': 5, 'max_seconds': 10,
                                                     'client_id': 'client-page-a'})
assert replacement_session['session_id'] != owner['session_id'], replacement_session
assert replacement_session['owner'] is True
assert adapter.annotation_calibration is None

# A stale idle callback carrying the old session id must not stop the new
# session; only the matching id may be stopped.
try:
    adapter.preview_session_stop({'session_id': owner['session_id']})
except BridgeError as error:
    assert error.code == 'session_not_found', error.code
else:
    raise AssertionError('stale session id stopped the new session')
assert adapter.preview_session_status({})['session_id'] == replacement_session['session_id']
assert adapter.preview_session_stop({'session_id': replacement_session['session_id']})['stopped'] is True

# Closing the adapter stops its mount lease watchdog thread.
watchdog = adapter.mount._jog_watchdog
assert watchdog.is_alive()
adapter.close()
assert not watchdog.is_alive()
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()


class ReconnectSemanticsTests(unittest.TestCase):
    def test_session_ends_when_camera_reopens_and_never_resumes(self):
        code = r'''
import sys, types, tempfile
system = types.ModuleType('System')
system.Action = lambda callback: callback
class Environment:
    ProcessId = 4242
system.Environment = Environment
sys.modules['System'] = system

from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError

class Camera:
    def __init__(self):
        self.IsOpen = True
        self.Capturing = False
        self.IsTestCamera = True
        self.Controls = type('Controls', (), {})()
    def __str__(self):
        return 'Test Cameras::Test Camera 1 (Deep Sky)'

class Dispatcher:
    def Invoke(self, callback):
        return callback()

class Application:
    def __init__(self, camera):
        self.SelectedCamera = camera
        self.Dispatcher = Dispatcher()

camera = Camera()
adapter = SharpCapAdapter(Application(camera), tempfile.mkdtemp(), preview_budget=0)
adapter._export_preview = lambda backend, **kwargs: {'backend': backend}
started = adapter.preview_session_start({'max_frames': 20, 'max_seconds': 30,
                                        'trigger': 'button'})
assert started['state'] == 'active', started
assert started['trigger'] == 'button', started
assert adapter.snapshot()['device_open'] is True
camera.IsOpen = False
assert adapter.snapshot()['device_open'] is False
camera.IsOpen = True
assert adapter.snapshot()['device_open'] is True
try:
    adapter.preview_snapshot()
except BridgeError as error:
    assert error.code == 'camera_reconnected', error.code
else:
    raise AssertionError('a session must not survive a device close/reopen')
assert adapter.preview_session_status({})['state'] == 'idle'
# Snapshot path proves the camera is open again but the session is gone: the
# next live view can only come from an explicit start.
assert adapter.snapshot()['device_open'] is True
assert adapter.snapshot()['preview_session']['state'] == 'idle'
restarted = adapter.preview_session_start({'max_frames': 2, 'max_seconds': 10})
assert restarted['state'] == 'active' and restarted['session_id'] != started['session_id']
assert restarted['trigger'] == 'unspecified', restarted
print('reconnect semantics ok')
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
