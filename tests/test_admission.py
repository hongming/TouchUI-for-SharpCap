"""Concurrency admission must refuse overlap instead of queueing transport workers."""
import subprocess
import sys
import unittest


class AdmissionTests(unittest.TestCase):
    def test_overlapping_preview_is_busy_without_consuming_budget(self):
        code = r'''
import sys, types, tempfile, threading, time
system = types.ModuleType('System')
system.Action = lambda callback: callback
sys.modules['System'] = system
from bridge.sharpcap import SharpCapAdapter
from bridge.core import BridgeError

adapter = SharpCapAdapter(object(), tempfile.mkdtemp(), preview_budget=3)
entered = threading.Event()
release = threading.Event()
calls = []

def export(backend):
    calls.append(backend)
    entered.set()
    release.wait(2)
    return {'ok': True}

adapter._export_preview = export
result = []
def run():
    try:
        result.append(adapter.preview_snapshot())
    except Exception as error:
        result.append(error)
thread = threading.Thread(target=run)
thread.start()
assert entered.wait(1), 'first capture did not start'

for label, operation in (
        ('snapshot', lambda: adapter.preview_snapshot()),
        ('reload', lambda: adapter.reload_adapter()),
        ('control', lambda: adapter.set_control('Exposure', 1))):
    started = time.monotonic()
    try:
        operation()
    except BridgeError as error:
        assert error.code == 'busy', (label, error.code)
    else:
        raise AssertionError(label + ' must be refused while a capture is active')
    assert time.monotonic() - started < 0.5, label + ' queued instead of returning busy'

assert adapter.preview_budget == 2, adapter.preview_budget
assert calls == ['displayed_frame'], calls
release.set()
thread.join(2)
assert not thread.is_alive(), 'first capture did not finish'
assert result and result[0] == {'ok': True}, result

# The admitted request released the operation lock and only it consumed budget.
assert adapter.preview_snapshot() == {'ok': True}
assert adapter.preview_budget == 1
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
