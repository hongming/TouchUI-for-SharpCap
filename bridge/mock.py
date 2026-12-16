import os
import threading
import time

from bridge.core import BridgeError, Router, Server
from bridge.edition import TOKEN_ENV_VAR


class MockAdapter:
    name = 'mock'

    def __init__(self):
        self.lock = threading.RLock()
        self.controls = {
            'Exposure': {'value': 100, 'min': 1, 'max': 10000, 'unit': 'ms', 'read_only': False},
            'Gain': {'value': 100, 'min': 0, 'max': 600, 'unit': None, 'read_only': False},
            'Binning': {'value': 1, 'min': 1, 'max': 1, 'unit': None, 'read_only': True},
        }

    def snapshot(self):
        with self.lock:
            return {'connected': True, 'camera': 'Mock Camera', 'controls': {k: dict(v) for k, v in self.controls.items()}}

    def set_control(self, name, value):
        with self.lock:
            control = self.controls[name]
            if control['read_only']:
                raise BridgeError('read_only', 'Control is read-only')
            if not control['min'] <= value <= control['max']:
                raise BridgeError('out_of_range', 'Value outside device range')
            control['value'] = value
            return self.snapshot()

    def describe(self, root):
        return {'root': root, 'members': sorted(self.controls) if root == 'controls' else ['Mock only']}


if __name__ == '__main__':
    server = Server(Router(os.environ.get(TOKEN_ENV_VAR), MockAdapter())).start()
    print('Mock adapter listening on 127.0.0.1:%s' % server.port)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
