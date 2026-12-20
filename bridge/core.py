"""Small standard-library-only protocol, compatible with IronPython syntax."""
import json
import math
import socket
import threading
import os
import time
import traceback
import select

MAX_REQUEST = 65536


class BridgeError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code


class Router(object):
    def __init__(self, token, adapter, allowed_commands=None):
        if not token or len(token) < 16:
            raise ValueError('Token must contain at least 16 characters')
        self.token = token
        self.adapter = adapter
        self.allowed_commands = (None if allowed_commands is None
                                 else frozenset(allowed_commands))
        declared = getattr(adapter, 'allowed_commands', None)
        self.adapter_allowed_commands = (
            None if declared is None else frozenset(declared))

    def handle(self, request):
        request_id = request.get('id') if isinstance(request, dict) else None
        try:
            if not isinstance(request, dict):
                raise BridgeError('invalid_request', 'Request must be an object')
            if request.get('token') != self.token:
                raise BridgeError('unauthorized', 'Invalid token')
            command = request.get('command')
            if not isinstance(command, str):
                raise BridgeError('invalid_request', 'command must be a string')
            if self.allowed_commands is not None and command not in self.allowed_commands:
                raise BridgeError('unknown_command', 'Command is not allowed')
            params = request.get('params', {})
            if not isinstance(params, dict):
                raise BridgeError('invalid_params', 'params must be an object')
            if command == 'ping':
                result = {'protocol': '0.2', 'backend': self.adapter.name,
                          'adapter_commands': sorted(getattr(self.adapter, 'command_handlers', {}))}
            elif command == 'camera.get':
                result = self.adapter.snapshot()
            elif command == 'camera.set':
                name, value = params.get('name'), params.get('value')
                if name not in ('Exposure', 'Gain', 'Binning'):
                    raise BridgeError('invalid_params', 'Unsupported control')
                if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value) or math.isinf(value):
                    raise BridgeError('invalid_params', 'value must be a finite number')
                result = self.adapter.set_control(name, value)
            elif command == 'bridge.reload_adapter':
                if params:
                    raise BridgeError('invalid_params', 'Adapter reload does not accept parameters')
                reload_adapter = getattr(self.adapter, 'reload_adapter', None)
                if reload_adapter is None:
                    raise BridgeError('unsupported', 'Adapter reload is unavailable')
                previous = self.adapter
                self.adapter = reload_adapter()
                replacement_allowed = getattr(self.adapter, 'allowed_commands', None)
                if replacement_allowed is not None:
                    replacement_allowed = frozenset(replacement_allowed)
                    # Refresh the Control allowlist only when the Router was
                    # using the adapter's own declared allowlist. A narrower
                    # explicit allowlist supplied by the caller stays intact.
                    if (self.allowed_commands is not None and
                            self.adapter_allowed_commands is not None and
                            self.allowed_commands == self.adapter_allowed_commands):
                        self.allowed_commands = replacement_allowed
                    self.adapter_allowed_commands = replacement_allowed
                close = getattr(previous, 'close', None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
                result = {'backend': self.adapter.name, 'reloaded': True}
            elif command == 'api.describe':
                root = params.get('root', 'application')
                if root not in ('application', 'camera', 'controls', 'exposure', 'gain',
                                'binning', 'display_stretch', 'frame_type'):
                    raise BridgeError('invalid_params', 'Unsupported inspector root')
                result = self.adapter.describe(root)
            else:
                # Trusted adapters register explicit command names. Never map
                # network strings to object paths, Python attributes or eval.
                handler = getattr(self.adapter, 'command_handlers', {}).get(command)
                if handler is None:
                    raise BridgeError('unknown_command', 'Command is not allowed')
                result = handler(params)
            return {'id': request_id, 'ok': True, 'result': result}
        except BridgeError as error:
            return {'id': request_id, 'ok': False, 'error': {'code': error.code, 'message': str(error)}}
        except Exception:
            return {'id': request_id, 'ok': False, 'error': {'code': 'backend_error', 'message': 'Backend operation failed; inspect local console'}}


class Server(object):
    def trace(self, stage):
        directory = getattr(self.router.adapter, 'artifact_directory', None)
        if directory:
            try:
                with open(os.path.join(directory, 'transport.log'), 'a') as stream:
                    stream.write('%s %s\n' % (time.time(), stage))
            except Exception:
                pass

    def __init__(self, router, host='127.0.0.1', port=8765):
        self.router = router
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind((host, port))
        self.socket.listen(8)
        # IronPython 3.4.2 retains a completed _acceptResult after a timed
        # accept. Reusing that result can hand the same native socket to two
        # workers. Poll readiness separately and keep accept blocking.
        self.socket.setblocking(True)
        self.port = self.socket.getsockname()[1]
        self.running = False
        self.slots = threading.BoundedSemaphore(8)

    def start(self):
        self.running = True
        thread = threading.Thread(target=self._serve)
        thread.daemon = True
        thread.start()
        return self

    def stop(self):
        self.running = False
        self.socket.close()

    def _serve(self):
        while self.running:
            try:
                readable, _, _ = select.select([self.socket], [], [], 0.5)
                if not readable or not self.running:
                    continue
                client, address = self.socket.accept()
            except socket.timeout:
                continue
            except (OSError, socket.error):
                break
            except Exception:
                self.trace('accept exception: ' + traceback.format_exc())
                break
            if not self.slots.acquire(False):
                client.close()
                continue
            thread = threading.Thread(target=self._client, args=(client,))
            thread.daemon = True
            thread.start()

    def _client(self, client):
        try:
            client.settimeout(5)
            data = b''
            while b'\n' not in data:
                block = client.recv(min(4096, MAX_REQUEST + 1 - len(data)))
                if not block:
                    return
                data += block
                if len(data) > MAX_REQUEST:
                    raise ValueError('Request too large')
            try:
                request = json.loads(data.split(b'\n', 1)[0].decode('utf-8'))
            except (ValueError, UnicodeError):
                response = {'id': None, 'ok': False, 'error': {'code': 'invalid_json', 'message': 'Invalid JSON'}}
            else:
                self.trace('handling request')
                response = self.router.handle(request)
                self.trace('handled request')
            client.sendall((json.dumps(response, allow_nan=False) + '\n').encode('utf-8'))
            self.trace('response sent')
        except (ValueError, socket.error):
            self.trace('client error: ' + traceback.format_exc())
        except Exception:
            self.trace('unexpected client error: ' + traceback.format_exc())
        finally:
            client.close()
            self.slots.release()
