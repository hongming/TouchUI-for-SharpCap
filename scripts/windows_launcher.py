#!/usr/bin/env python3
"""Lightweight Windows launcher for the control/observing web pages.

The launcher starts/reuses/stops the Gateway process, reports process, Bridge
and Gateway status, and can start SharpCap with the fixed Bridge script via
SharpCap's documented /runscript option for a one-click startup.  It does not
display video, control the camera or mount, embed a browser, change firewall
settings, or stop a process it did not create (including SharpCap).  The
default page is the no-image /control panel and default Gateway binding is
loopback only; optional LAN access requires an explicit launcher toggle and
shows a one-time pairing QR code that never contains the long-term token.
The existing live-view /observing page remains available unchanged.

Standard-library tkinter is used for the window so the launcher has no new
runtime dependency.  psutil (already present on the linked Windows host) is
used when available for read-only process details; it is optional.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from bridge.config import (UI_LANGUAGE_DEFAULT, load_ui_language,
                           normalize_ui_language, save_ui_language)
from bridge.edition import (DATA_DIR_NAME, EDITION, OBSERVING, PRODUCT_NAME,
                            TOKEN_ENV_VAR, GATEWAY_MODULE as EDITION_GATEWAY_MODULE,
                            GATEWAY_SOURCE as EDITION_GATEWAY_SOURCE)
try:
    from scripts.launcher_i18n import (UI_LANGUAGE_NAMES, has_key as has_ui_key,
                                       translate)
except ImportError:
    from launcher_i18n import (UI_LANGUAGE_NAMES, has_key as has_ui_key, translate)
try:
    from scripts import headless_startup
except ImportError:
    import headless_startup
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8080
BRIDGE_PORT = 8765
PREVIEW_FPS = 12.0
GATEWAY_MODULE = EDITION_GATEWAY_MODULE
GATEWAY_SOURCE = EDITION_GATEWAY_SOURCE
TOKEN_PATH_PARTS = (DATA_DIR_NAME, 'token')
RUNTIME_PYTHON_PARTS = ('runtime', 'python')
SHARPCAP_SCRIPT_PARTS = ('scripts', 'sharpcap_start.py')
APP_ICON_PARTS = ('assets', 'pockethc.ico')
SHARPCAP_RUNSCRIPT_TIMEOUT = 45.0


def _utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def resolve_python_executable(root=PROJECT_ROOT, windowed=True):
    """Prefer the per-user bundled runtime, then the running interpreter."""
    names = ('pythonw.exe', 'python.exe') if windowed else ('python.exe', 'pythonw.exe')
    base = Path(root).joinpath(*RUNTIME_PYTHON_PARTS)
    for name in names:
        candidate = base / name
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def read_expected_build(root=PROJECT_ROOT, source=None):
    """Read the build marker from the local source, never from a running process."""
    source_path = Path(source or EDITION_GATEWAY_SOURCE)
    try:
        text = (Path(root) / source_path).read_text(encoding='utf-8')
    except OSError:
        return None
    match = re.search(r"^GATEWAY_BUILD\s*=\s*'([^']+)'", text, re.MULTILINE)
    return match.group(1) if match else None


def read_token(root=PROJECT_ROOT, language=UI_LANGUAGE_DEFAULT):
    """Load the existing token without returning it in any user-facing text."""
    token = os.environ.get(TOKEN_ENV_VAR)
    if not token:
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            return None, translate(language, '未找到 LOCALAPPDATA，无法读取现有 token')
        path = Path(local).joinpath(*TOKEN_PATH_PARTS)
        try:
            token = path.read_text(encoding='utf-8').strip()
        except OSError:
            return None, translate(language, '无法读取现有 token 文件（不显示路径内容）')
    if not token or len(token) < 16:
        return None, translate(language, '现有 token 长度不足，未用于启动或探测')
    return token, None


def _psutil_module():
    try:
        import psutil
        return psutil
    except Exception:
        return None


def find_processes(names):
    """Return read-only process records for the given executable names."""
    wanted = {name.lower() for name in names}
    psutil = _psutil_module()
    found = []
    if psutil is not None:
        for proc in psutil.process_iter(['pid', 'name', 'create_time']):
            try:
                name = (proc.info.get('name') or '').lower()
                if name in wanted:
                    found.append({'pid': proc.info['pid'], 'name': name,
                                  'create_time': proc.info.get('create_time')})
            except Exception:
                continue
        return found
    if os.name != 'nt':
        return found
    try:
        output = subprocess.check_output(
            ['tasklist', '/FO', 'CSV', '/NH'], timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        for row in csv.reader(io.StringIO(output.decode('mbcs', 'replace'))):
            if len(row) >= 2 and row[0].lower() in wanted:
                try:
                    found.append({'pid': int(row[1]), 'name': row[0].lower(),
                                  'create_time': None})
                except ValueError:
                    continue
    except (OSError, subprocess.SubprocessError):
        pass
    return found


def process_info(pid):
    psutil = _psutil_module()
    if psutil is None:
        return None
    try:
        proc = psutil.Process(pid)
        return {'pid': pid, 'create_time': proc.create_time(),
                'cmdline': proc.cmdline(), 'name': proc.name()}
    except Exception:
        return None


def _windows_listener_pid(port):
    """Read the owning PID of a listening TCP port via built-in netstat.

    Used when psutil is unavailable (for example in the bundled runtime).
    Parse the ASCII columns only: TCP lines with a matching local port and a
    zero remote port are listeners, independent of Windows display language.
    """
    try:
        output = subprocess.check_output(
            ['netstat', '-ano', '-p', 'tcp'], stderr=subprocess.DEVNULL,
            timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return None
    for line in output.decode('ascii', 'replace').splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != 'TCP':
            continue
        local, remote, pid = parts[1], parts[2], parts[4]
        if local.rsplit(':', 1)[-1] != str(int(port)):
            continue
        if remote.rsplit(':', 1)[-1] != '0':
            continue
        if pid.isdigit():
            return int(pid)
    return None


def listener_pid(port):
    psutil = _psutil_module()
    if psutil is not None:
        try:
            for conn in psutil.net_connections(kind='inet'):
                if (conn.status == psutil.CONN_LISTEN and conn.laddr and
                        conn.laddr.port == int(port) and conn.pid):
                    return conn.pid
        except Exception:
            pass
    if os.name == 'nt':
        return _windows_listener_pid(port)
    # Optional read-only fallback so ownership checks still work when psutil
    # is not installed (for example on the macOS/Linux development hosts).
    try:
        output = subprocess.check_output(
            ['lsof', '-nP', '-iTCP:%d' % int(port), '-sTCP:LISTEN', '-t'],
            stderr=subprocess.DEVNULL, timeout=3)
        for line in output.decode('utf-8', 'replace').splitlines():
            value = line.strip()
            if value.isdigit():
                return int(value)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def tcp_open(host, port, timeout=0.7):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def find_sharpcap_exe():
    """Locate the installed SharpCap executable without touching settings."""
    override = os.environ.get('SHARPCAP_EXE')
    if override and Path(override).is_file():
        return Path(override)
    roots = []
    for variable in ('ProgramFiles', 'ProgramFiles(x86)'):
        value = os.environ.get(variable)
        if value:
            roots.append(Path(value))
    for root in roots:
        for folder in ('SharpCap 4.1 (64 bit)', 'SharpCap 4.1 (32 bit)',
                       'SharpCap 4.0 (64 bit)', 'SharpCap 4.0 (32 bit)'):
            candidate = root / folder / 'SharpCap.exe'
            if candidate.is_file():
                return candidate
        try:
            matches = sorted(root.glob('SharpCap*/SharpCap.exe'))
        except OSError:
            matches = []
        if matches:
            return matches[-1]
    return None


def _bridge_ui_probe(token, host, port, timeout):
    """Ask the adapter for one tiny UI-thread command after ping.

    A Bridge listener thread can stay alive while SharpCap's UI dispatcher is
    frozen (for example after a direct-deadlock or modal dialog).  ``ping`` is
    answered by the bridge listener and does not prove the UI thread can run;
    ``display.get`` goes through the adapter's dispatcher invoke.  Returns
    ``(responsive, error_code_or_type)``.
    """
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as conn:
            conn.settimeout(timeout)
            request = {'id': str(uuid.uuid4()), 'token': token,
                       'command': 'display.get', 'params': {}}
            conn.sendall((json.dumps(request) + '\n').encode('utf-8'))
            data = conn.makefile('rb').readline(1024 * 1024)
            if not data:
                return False, 'closed'
            body = json.loads(data.decode('utf-8'))
            if not isinstance(body, dict):
                return False, 'invalid_response'
            if body.get('ok') is True:
                return True, None
            error = body.get('error')
            code = error.get('code') if isinstance(error, dict) else None
            # display.get is always dispatched to the SharpCap UI thread, so a
            # structured refusal produced inside that callback proves the UI
            # is responsive even when the request itself cannot succeed.  A
            # fresh SharpCap with no camera selected returns "unsupported"
            # (for example BlackLevelControl unavailable); that must not be
            # reported as an unresponsive UI.  Listener-level errors such as
            # unknown_command or unauthorized never reach the UI dispatcher.
            if code in ('unsupported', 'backend_error'):
                return True, None
            return False, code or 'bridge_error'
    except socket.timeout:
        return False, 'timeout'
    except (OSError, ValueError, UnicodeError) as error:
        return False, type(error).__name__


def bridge_ping(token, host=DEFAULT_HOST, port=BRIDGE_PORT, timeout=1.5,
               ui_timeout=3.0, ui_probe=True):
    """Probe the Bridge protocol and (optionally) its SharpCap UI dispatcher.

    ``ui_probe=False`` is used by the periodic Phase 11 host diagnostics
    sampler: the listener ``ping`` proves the adapter is loaded without
    queuing a ``display.get`` command on SharpCap's UI thread every cycle.
    """
    # ui_ok is tri-state: True/False from a real UI probe, None when the
    # probe was deliberately skipped (ui_probe=False) or ping never worked.
    result = {'reachable': False, 'ping_ok': False, 'protocol': None,
              'backend': None, 'adapter_commands': None, 'error': None,
              'ui_ok': None, 'ui_error': None}
    if not token:
        result['error'] = 'token_unavailable'
        return result
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as conn:
            result['reachable'] = True
            conn.settimeout(timeout)
            request = {'id': str(uuid.uuid4()), 'token': token,
                       'command': 'ping', 'params': {}}
            conn.sendall((json.dumps(request) + '\n').encode('utf-8'))
            data = conn.makefile('rb').readline(1024 * 1024)
            if not data:
                result['error'] = 'Bridge closed the connection'
                return result
            body = json.loads(data.decode('utf-8'))
            if body.get('ok'):
                info = body.get('result') or {}
                result.update(ping_ok=True, protocol=info.get('protocol'),
                              backend=info.get('backend'),
                              adapter_commands=info.get('adapter_commands'))
            else:
                error = body.get('error') or {}
                result['error'] = error.get('code') or 'bridge_error'
    except (OSError, ValueError, UnicodeError) as error:
        result['error'] = type(error).__name__
    if result['ping_ok'] and ui_probe:
        ui_ok, ui_error = _bridge_ui_probe(token, host, port, ui_timeout)
        result['ui_ok'] = ui_ok
        result['ui_error'] = ui_error
    return result


def http_json(host, port, timeout=2.0, path='/health'):
    """Read a small JSON endpoint; distinguishes HTTP errors from no listener."""
    url = 'http://%s:%d%s' % (host, int(port), path)
    try:
        request = Request(url, headers={'Accept': 'application/json'})
        with urlopen(request, timeout=timeout) as response:
            payload = response.read(256 * 1024)
            return {'connected': True, 'status': response.status,
                    'json': json.loads(payload.decode('utf-8')), 'error': None}
    except HTTPError as error:
        return {'connected': True, 'status': error.code, 'json': None,
                'error': 'HTTP %s' % error.code}
    except URLError as error:
        reason = getattr(error, 'reason', error)
        return {'connected': False, 'status': None, 'json': None,
                'error': type(reason).__name__}
    except (OSError, ValueError, UnicodeError) as error:
        return {'connected': False, 'status': None, 'json': None,
                'error': type(error).__name__}


def http_post_json(host, port, path, payload, token=None, timeout=3.0):
    """POST a small JSON body (optionally Bearer-authenticated) without logging it."""
    url = 'http://%s:%d%s' % (host, int(port), path)
    data = json.dumps(payload if payload is not None else {}).encode('utf-8')
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + str(token)
    try:
        request = Request(url, data=data, method='POST', headers=headers)
        with urlopen(request, timeout=timeout) as response:
            body = response.read(64 * 1024)
            return {'connected': True, 'status': response.status,
                    'json': json.loads(body.decode('utf-8')), 'error': None}
    except HTTPError as error:
        return {'connected': True, 'status': error.code, 'json': None,
                'error': 'HTTP %s' % error.code}
    except URLError as error:
        reason = getattr(error, 'reason', error)
        return {'connected': False, 'status': None, 'json': None,
                'error': type(reason).__name__}
    except (OSError, ValueError, UnicodeError) as error:
        return {'connected': False, 'status': None, 'json': None,
                'error': type(error).__name__}


def create_pair_request(host, port, token, timeout=4.0):
    return http_post_json(host, port, '/api/pair/create', {}, token=token,
                          timeout=timeout)


def create_local_login_request(host, port, token, timeout=4.0):
    """Mint a one-time loopback login code with the full local credential.

    The returned code is only placed in the page URL fragment by the launcher
    and is redeemed once for an in-memory loopback session.  It is never the
    long-term credential and must not be logged.
    """
    return http_post_json(host, port, '/api/local/create', {}, token=token,
                          timeout=timeout)


def pairing_status_request(host, port, token, flow_id, timeout=2.0):
    """Query redemption state for an opaque pairing flow on loopback only."""
    if not isinstance(flow_id, str) or not 8 <= len(flow_id) <= 64:
        return {'connected': False, 'status': None, 'json': None,
                'error': 'invalid_flow_id'}
    url = 'http://%s:%d/api/pair/status?flow_id=%s' % (
        host, int(port), quote(flow_id, safe=''))
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + str(token)
    try:
        request = Request(url, headers=headers)
        with urlopen(request, timeout=timeout) as response:
            body = response.read(64 * 1024)
            return {'connected': True, 'status': response.status,
                    'json': json.loads(body.decode('utf-8')), 'error': None}
    except HTTPError as error:
        payload = None
        try:
            payload = json.loads(error.read(64 * 1024).decode('utf-8'))
        except Exception:
            payload = None
        return {'connected': True, 'status': error.code, 'json': payload,
                'error': 'HTTP %s' % error.code}
    except URLError as error:
        reason = getattr(error, 'reason', error)
        return {'connected': False, 'status': None, 'json': None,
                'error': type(reason).__name__}
    except (OSError, ValueError, UnicodeError) as error:
        return {'connected': False, 'status': None, 'json': None,
                'error': type(error).__name__}


def detect_lan_address():
    """Best-effort local IPv4 address for sharing a LAN pairing link."""
    for target in (('10.255.255.255', 1), ('192.168.1.1', 80), ('8.8.8.8', 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.2)
                sock.connect(target)
                address = sock.getsockname()[0]
            if address and not address.startswith(('127.', '169.254.', '0.')):
                return address
        except OSError:
            continue
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address and not address.startswith(('127.', '169.254.', '0.')):
                return address
    except OSError:
        pass
    return None


def host_is_loopback(host):
    return host in ('127.0.0.1', 'localhost', '::1')


def _tail(path, lines=20):
    try:
        data = Path(path).read_bytes()[-8192:]
    except OSError:
        return ''
    return '\n'.join(data.decode('utf-8', 'replace').splitlines()[-lines:])


class LauncherBackend(object):
    """Testable launcher model; all device/process actions are read-only except
    starting and stopping the Gateway child created by this instance."""

    def __init__(self, root=PROJECT_ROOT, host=DEFAULT_HOST, port=DEFAULT_PORT,
                 bridge_port=BRIDGE_PORT, token=None, token_error=None,
                 expected_build=None, health_getter=http_json,
                 bridge_probe_fn=bridge_ping, process_finder=find_processes,
                 process_lookup=process_info, listener_lookup=listener_pid,
                 tcp_probe=tcp_open, spawn_factory=None, sleep=time.sleep,
                 clock=time.time, sharpcap_exe=None,
                 sharpcap_exe_finder=find_sharpcap_exe,
                 sharpcap_script=None, language=None, capabilities=None,
                 gateway_module=None, gateway_source=None, expected_edition=None,
                 include_preview_fps=None, allow_lan=False,
                 lan_address_finder=detect_lan_address,
                 pair_request_fn=create_pair_request,
                 pairing_status_fn=pairing_status_request,
                 usb_manager=None, usb_store_path=None, usb_settings_path=None,
                 usb_transport_factory=None, usb_discover_ports_fn=None,
                 usb_token_loader=None, usb_events=None, usb_probe_timeout=6.0,
                 process_probe_reliable=None, standalone_settings_path=None,
                 startup_shortcut=None, startup_dir=None,
                 startup_platform=None, startup_installed=None,
                 camera_probe_fn=None, preview_probe_fn=None):
        self.root = Path(root)
        self.language = normalize_ui_language(
            language if language is not None else load_ui_language())
        self.host = host
        self.port = int(port)
        self.bridge_port = int(bridge_port)
        self.token = token
        self.token_error = token_error
        self.gateway_module = gateway_module or GATEWAY_MODULE
        self.gateway_source = gateway_source or EDITION_GATEWAY_SOURCE
        self.expected_edition = (expected_edition if expected_edition is not None
                                 else EDITION)
        self.include_preview_fps = (bool(OBSERVING) if include_preview_fps is None
                                    else bool(include_preview_fps))
        self.expected_build = (expected_build if expected_build is not None
                               else read_expected_build(self.root, self.gateway_source))
        self.health_getter = health_getter
        self.bridge_probe_fn = bridge_probe_fn
        self.process_finder = process_finder
        self.process_lookup = process_lookup
        self.listener_lookup = listener_lookup
        self.tcp_probe = tcp_probe
        self.spawn_factory = spawn_factory or subprocess.Popen
        self.sleep = sleep
        self.clock = clock
        self.sharpcap_exe = Path(sharpcap_exe) if sharpcap_exe else None
        self.sharpcap_exe_finder = sharpcap_exe_finder
        self.sharpcap_script = (Path(sharpcap_script) if sharpcap_script
                                else self.root.joinpath(*SHARPCAP_SCRIPT_PARTS))
        self.capabilities = (dict(capabilities) if capabilities is not None
                             else {'observing': bool(OBSERVING)})
        self.allow_lan = bool(allow_lan)
        self.lan_address_finder = lan_address_finder
        self.pair_request_fn = pair_request_fn
        self.pairing_status_fn = pairing_status_fn
        self.usb_manager = usb_manager
        self.usb_store_path = usb_store_path
        self.usb_settings_path = usb_settings_path
        self.usb_transport_factory = usb_transport_factory
        self.usb_discover_ports_fn = usb_discover_ports_fn
        self.usb_token_loader = usb_token_loader
        self.usb_events = usb_events
        self.usb_probe_timeout = usb_probe_timeout
        if process_probe_reliable is None:
            # The default finder is reliable on Windows (tasklist) and when
            # psutil is available; injected finders (tests) are trusted too.
            process_probe_reliable = (process_finder is not find_processes or
                                      os.name == 'nt' or _psutil_module() is not None)
        self.process_probe_reliable = bool(process_probe_reliable)
        self.standalone_settings_path = standalone_settings_path
        self.startup_shortcut = startup_shortcut
        self.startup_dir = startup_dir
        self.startup_platform = startup_platform
        self.startup_installed = startup_installed
        self.camera_probe_fn = camera_probe_fn
        self.preview_probe_fn = preview_probe_fn
        self._lock = threading.RLock()
        self._owned = None

    def _t(self, key, **variables):
        return translate(self.language, key, **variables)

    def _capability_matches(self, body):
        expected = self.expected_edition
        if not expected:
            return True
        observed = body.get('edition')
        caps = body.get('capabilities')
        if expected == 'internal':
            if observed is None:
                return True
            if observed != 'internal':
                return False
            if isinstance(caps, dict):
                if caps.get('control') is not True:
                    return False
                if bool(caps.get('observing')) != bool(self.capabilities.get('observing')):
                    return False
            return True
        if observed != 'control':
            return False
        if not isinstance(caps, dict) or caps.get('control') is not True:
            return False
        if caps.get('observing') is not False:
            return False
        features = body.get('features')
        if not isinstance(features, list) or 'control-only' not in features:
            return False
        forbidden = ('observing-panel', 'annotation-browser-page', 'preview-session',
                     'shared-producer', 'same-frame-annotation-frame')
        if any(feature in features for feature in forbidden):
            return False
        return True

    def _bridge_capability_matches(self, bridge):
        if self.expected_edition != 'control' or not bridge.get('ping_ok'):
            return True
        commands = bridge.get('adapter_commands')
        if not isinstance(commands, list):
            return False
        try:
            from bridge.control_api import CONTROL_ADAPTER_COMMANDS
        except Exception:
            return False
        return set(commands) <= set(CONTROL_ADAPTER_COMMANDS)

    # -- status -----------------------------------------------------------
    def _probe_gateway(self):
        result = {'running': False, 'health_ok': False, 'port_occupied': False,
                  'occupied_by_other': False, 'build': None,
                  'expected_build': self.expected_build,
                  'build_matches': False, 'capability_matches': True,
                  'edition': None, 'capabilities': None, 'features': [],
                  'lan_enabled': False,
                  'pid': None, 'owned': False,
                  'owned_pid': self._owned['pid'] if self._owned else None,
                  'error': None}
        if not self.tcp_probe(self.host, self.port, 0.7):
            return result
        result['port_occupied'] = True
        health = self.health_getter(self.host, self.port, 2.0)
        result['pid'] = self.listener_lookup(self.port)
        body = health.get('json') or {}
        if body.get('gateway') == 'up':
            result.update(running=True, health_ok=True,
                          build=body.get('build'),
                          build_matches=(body.get('build') == self.expected_build),
                          edition=body.get('edition'),
                          capabilities=body.get('capabilities'),
                          features=body.get('features') or [],
                          lan_enabled=bool(body.get('lan_enabled')),
                          capability_matches=self._capability_matches(body))
        else:
            result.update(occupied_by_other=True,
                          error=health.get('error') or self._t('health 响应不是 {product} Gateway', product=PRODUCT_NAME))
        result['owned'] = bool(result['pid'] and self._owned and
                               result['pid'] == self._owned['pid'] and
                               self._owned_verified())
        return result

    def _probe_bridge(self, ui_probe=True):
        if self.token:
            if not ui_probe:
                try:
                    return self.bridge_probe_fn(self.token, self.host,
                                                self.bridge_port, ui_probe=False)
                except TypeError:
                    pass
            return self.bridge_probe_fn(self.token, self.host, self.bridge_port)
        return {'reachable': self.tcp_probe(self.host, self.bridge_port, 0.7),
                'ping_ok': False, 'protocol': None, 'backend': None,
                'error': self.token_error or 'token_unavailable'}

    def probe(self, ui_probe=True):
        sharpcap = self.process_finder(['sharpcap.exe'])
        bridge = self._probe_bridge(ui_probe=ui_probe)
        bridge['capability_matches'] = self._bridge_capability_matches(bridge)
        gateway = self._probe_gateway()
        return {'checked_utc': _utc(),
                'sharpcap': {'running': bool(sharpcap), 'processes': sharpcap},
                'bridge': bridge,
                'gateway': gateway,
                'usb': self.usb_status(),
                'token_available': bool(self.token),
                'token_error': self.token_error,
                'owned_alive': self._owned_alive()}

    def standalone_probe(self):
        """Periodic workflow evidence without queuing a UI-thread probe.

        Reuses the existing Gateway health check, SharpCap process detection,
        Bridge listener ping (``ui_probe=False``) and USB relay snapshot so the
        standalone loop does not add another status source or compete with
        preview/solve work on SharpCap's UI dispatcher.
        """
        return self.probe(ui_probe=False)

    # -- ownership --------------------------------------------------------
    def _owned_alive(self):
        owned = self._owned
        return bool(owned and owned['process'].poll() is None)

    def _owned_verified(self):
        owned = self._owned
        if not owned:
            return False
        process = owned['process']
        if process.poll() is not None:
            return False
        info = self.process_lookup(owned['pid'])
        if info is not None:
            created = info.get('create_time')
            if owned.get('create_time') and created:
                if abs(float(created) - float(owned['create_time'])) > 1.5:
                    return False
            cmdline = info.get('cmdline') or []
            if cmdline:
                joined = ' '.join(str(part) for part in cmdline)
                if self.gateway_module not in joined or '--port' not in joined:
                    return False
        return True

    def shutdown_notice(self, snapshot=None):
        owned = self._owned
        if owned and owned['process'].poll() is None:
            return self._t('关闭启动器时将自动停止本启动器启动的 Gateway（PID {pid}）；不会停止 SharpCap、相机或底座。', pid=owned['pid'])
        gateway = ((snapshot or {}).get('gateway') or {})
        if not gateway and self._probe_gateway().get('running'):
            gateway = {'running': True, 'owned': False}
        if gateway.get('running'):
            return self._t('当前 Gateway 不是本启动器启动的，退出启动器不会影响它。启动器也不会停止它。')
        return self._t('当前没有运行中的 Gateway；退出启动器不会停止 SharpCap 或改变设备。')

    # -- actions ----------------------------------------------------------
    def gateway_command(self):
        bind_host = '0.0.0.0' if self.allow_lan else self.host
        command = [resolve_python_executable(self.root), '-u', '-m', self.gateway_module,
                   '--host', bind_host, '--port', str(self.port)]
        if self.allow_lan:
            command.append('--allow-lan')
        if self.include_preview_fps:
            command += ['--preview-fps', '%g' % PREVIEW_FPS]
        return command

    def native_console_command(self):
        script = self.root / 'scripts' / 'native_console.py'
        python = resolve_python_executable(self.root, windowed=True)
        if os.name == 'nt' and Path(python).name.lower() == 'python.exe':
            sibling = Path(python).with_name('pythonw.exe')
            if sibling.is_file():
                python = str(sibling)
        return [python, str(script), '--port', str(self.port), '--language', self.language]

    def open_native_console(self):
        """Start the optional native Tkinter console as a separate local process."""
        script = self.root / 'scripts' / 'native_console.py'
        if not script.is_file():
            return {'ok': False, 'action': 'native_missing',
                    'message': self._t('原生控制台脚本不存在。')}
        command = self.native_console_command()
        kwargs = {'cwd': str(self.root)}
        if os.name == 'nt':
            kwargs['creationflags'] = (
                getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) |
                getattr(subprocess, 'DETACHED_PROCESS', 0))
        try:
            process = self.spawn_factory(command, **kwargs)
        except Exception as error:
            return {'ok': False, 'action': 'native_spawn_failed',
                    'message': self._t('启动原生控制台失败：{type}',
                                       type=type(error).__name__)}
        return {'ok': True, 'action': 'native_started',
                'pid': getattr(process, 'pid', None),
                'message': self._t('原生控制台已打开；关闭本启动器不会自动关闭它。')}

    def _load_usb_token(self):
        if self.token:
            return self.token
        from bridge.config import load_token
        return load_token()

    def _ensure_usb_manager(self):
        # The startup supervisor (start_usb_auto) and a concurrent probe
        # (usb_status from the standalone/periodic poll) can race here; two
        # UsbRelayManager instances would each try to open the same COM port
        # (one gets access denied and the launcher reports the loser's
        # state forever).  Create the single manager under the backend lock.
        with self._lock:
            if self.usb_manager is None:
                from bridge.usb_session import UsbRelayManager
                self.usb_manager = UsbRelayManager(
                    gateway_port=self.port, gateway_host=self.host,
                    store_path=self.usb_store_path,
                    settings_path=self.usb_settings_path,
                    transport_factory=self.usb_transport_factory,
                    token_loader=self.usb_token_loader or self._load_usb_token,
                    events=self.usb_events,
                    discover_ports_fn=self.usb_discover_ports_fn,
                    probe_timeout=self.usb_probe_timeout,
                    host_probe=self.diagnostics_probe)
            return self.usb_manager

    def diagnostics_probe(self):
        """Read-only, secret-free host probe for the device System Status page.

        Reuses the existing Gateway /health check, the launcher's SharpCap
        process detection and the Bridge listener ping.  Never returns the
        token, paths or process lists.
        """
        result = {'gateway': {'status': 'unknown', 'build': None},
                  'sharpcap': {'status': 'unknown'},
                  'adapter': {'status': 'unknown', 'backend': None}}
        try:
            health = self.health_getter(self.host, self.port, 1.0)
            body = (health.get('json') or {}) if isinstance(health, dict) else {}
            if isinstance(body, dict) and body.get('gateway') == 'up':
                result['gateway'] = {'status': 'ready', 'build': body.get('build')}
            elif self._owned_alive():
                result['gateway'] = {'status': 'starting', 'build': None}
            else:
                result['gateway'] = {'status': 'unavailable', 'build': None}
        except Exception:
            result['gateway'] = {'status': 'unknown', 'build': None}
        try:
            processes = self.process_finder(['sharpcap.exe'])
            if not self.process_probe_reliable:
                sharpcap = 'unknown'
            else:
                sharpcap = 'running' if processes else 'offline'
            result['sharpcap'] = {'status': sharpcap}
        except Exception:
            result['sharpcap'] = {'status': 'unknown'}
        try:
            token = self.token
            if not token and self.usb_token_loader is not None:
                try:
                    token = self.usb_token_loader()
                except Exception:
                    token = None
            if not token:
                token = self._load_usb_token()
            if token:
                try:
                    bridge = self.bridge_probe_fn(token, self.host,
                                                  self.bridge_port, ui_probe=False)
                except TypeError:
                    bridge = self.bridge_probe_fn(token, self.host,
                                                  self.bridge_port)
                if isinstance(bridge, dict) and bridge.get('ping_ok'):
                    result['adapter'] = {'status': 'ready',
                                         'backend': bridge.get('backend')}
                elif isinstance(bridge, dict) and bridge.get('error') == 'token_unavailable':
                    result['adapter'] = {'status': 'unknown', 'backend': None}
                else:
                    result['adapter'] = {'status': 'unavailable', 'backend': None}
        except Exception:
            result['adapter'] = {'status': 'unknown', 'backend': None}
        return result

    # -- standalone startup (Phase 12) ------------------------------------
    def standalone_settings(self):
        return headless_startup.load_standalone_settings(self.standalone_settings_path)

    def _ensure_startup_shortcut(self):
        if self.startup_shortcut is None:
            self.startup_shortcut = headless_startup.StartupShortcut(
                self.root, startup_dir=self.startup_dir,
                platform=self.startup_platform,
                installed=self.startup_installed)
        return self.startup_shortcut

    def startup_shortcut_status(self):
        try:
            return self._ensure_startup_shortcut().status()
        except Exception as error:
            return {'supported': False, 'platform': sys.platform,
                    'installed': False,
                    'name': headless_startup.SHORTCUT_FILENAME,
                    'state': 'unknown', 'exists': False, 'owned': False,
                    'target_matches': False, 'error': type(error).__name__}

    def standalone_status(self):
        settings = self.standalone_settings()
        return {'settings': settings,
                'shortcut': self.startup_shortcut_status(),
                'mode': 'standalone' if settings.get('enabled') else 'desktop'}

    def _standalone_result(self, ok, action, message, send_status=True):
        result = {'ok': bool(ok), 'action': action, 'message': message}
        if send_status:
            result['status'] = self.standalone_status()
        return result

    def set_standalone_option(self, key, enabled):
        """Persist one explicit opt-in; manage only our own Startup entry."""
        if key not in headless_startup.OPTION_KEYS:
            return self._standalone_result(
                False, 'invalid_option', self._t('无效的无屏主机设置项。'),
                send_status=False)
        enabled = bool(enabled)
        path = self.standalone_settings_path
        settings = headless_startup.load_standalone_settings(path)
        shortcut = self._ensure_startup_shortcut()
        if key == 'enabled':
            if not enabled:
                shortcut_result = shortcut.disable()
                settings['enabled'] = False
                settings['start_at_signin'] = False
                if not headless_startup.save_standalone_settings(settings, path):
                    return self._standalone_result(
                        False, 'save_failed', self._t('保存无屏主机设置失败。'),
                        send_status=False)
                if (not shortcut_result.get('ok') and
                        shortcut_result.get('action') == 'conflict'):
                    return self._standalone_result(
                        True, 'disabled_conflict',
                        self._t('无屏主机模式已关闭；同名登录启动项不属于本产品，未改动。'))
                return self._standalone_result(
                    True, 'disabled', self._t('无屏主机模式已关闭，登录启动项已移除。'))
            settings['enabled'] = True
            if not headless_startup.save_standalone_settings(settings, path):
                return self._standalone_result(
                    False, 'save_failed', self._t('保存无屏主机设置失败。'),
                    send_status=False)
            return self._standalone_result(True, 'enabled',
                                           self._t('无屏主机模式已启用。'))
        if not settings.get('enabled'):
            return self._standalone_result(
                False, 'standalone_disabled', self._t('请先开启无屏主机模式。'))
        if key == 'start_at_signin':
            messages = {
                'conflict': '同名登录启动项不属于本产品，未改动。',
                'source_manual_only': '源码版本不支持创建登录启动项；请手动启动，或使用 Windows 安装版。',
                'unsupported': '当前环境不支持 Windows 登录启动项。',
                'inspect_failed': '无法确认登录启动项状态，未做改动。',
                'error': '写入登录启动项失败。',
            }
            if enabled:
                shortcut_result = shortcut.enable()
                if shortcut_result.get('ok'):
                    settings['start_at_signin'] = True
                    if not headless_startup.save_standalone_settings(settings, path):
                        return self._standalone_result(
                            False, 'save_failed',
                            self._t('保存无屏主机设置失败。'))
                    action = str(shortcut_result.get('action') or 'created')
                    if action == 'updated':
                        message = self._t('登录启动项已更新。')
                    elif action == 'unchanged':
                        message = self._t('登录启动项已是最新。')
                    else:
                        message = self._t('登录启动项已启用。')
                    return self._standalone_result(True, action, message)
                settings['start_at_signin'] = False
                headless_startup.save_standalone_settings(settings, path)
                action = str(shortcut_result.get('action') or 'error')
                return self._standalone_result(
                    False, action, self._t(messages.get(action, '写入登录启动项失败。')))
            shortcut_result = shortcut.disable()
            settings['start_at_signin'] = False
            headless_startup.save_standalone_settings(settings, path)
            if shortcut_result.get('ok'):
                action = str(shortcut_result.get('action') or 'removed')
                if action == 'already_absent':
                    message = self._t('登录启动项已不存在。')
                elif action == 'not_supported':
                    message = self._t('当前环境不支持 Windows 登录启动项。')
                else:
                    message = self._t('登录启动项已关闭。')
                return self._standalone_result(True, action, message)
            action = str(shortcut_result.get('action') or 'error')
            return self._standalone_result(
                False, action, self._t(messages.get(action, '写入登录启动项失败。')))
        settings[key] = enabled
        if not headless_startup.save_standalone_settings(settings, path):
            return self._standalone_result(
                False, 'save_failed', self._t('保存无屏主机设置失败。'))
        return self._standalone_result(True, 'updated',
                                       self._t('无屏主机设置已更新。'))

    def cleanup_startup_shortcut(self):
        try:
            return self._ensure_startup_shortcut().cleanup()
        except Exception as error:
            return {'ok': False, 'action': 'exception',
                    'error': type(error).__name__}

    _READ_ONLY_BRIDGE_PROBES = ('camera.get', 'live_preview.status')

    def _standalone_token(self):
        token = self.token
        if not token and self.usb_token_loader is not None:
            try:
                token = self.usb_token_loader()
            except Exception:
                token = None
        if not token:
            try:
                token = self._load_usb_token()
            except Exception:
                token = None
        return token

    def bridge_read(self, command, params=None, timeout=2.0):
        """Send one read-only, existing Bridge probe; never a state-changing call."""
        if command not in self._READ_ONLY_BRIDGE_PROBES:
            return {'ok': False, 'error': 'unsupported_probe', 'result': None}
        token = self._standalone_token()
        if not token:
            return {'ok': False, 'error': 'token_unavailable', 'result': None}
        try:
            with socket.create_connection((self.host, int(self.bridge_port)),
                                          timeout=timeout) as conn:
                conn.settimeout(timeout)
                request = {'id': str(uuid.uuid4()), 'token': token,
                           'command': command, 'params': dict(params or {})}
                conn.sendall((json.dumps(request) + '\n').encode('utf-8'))
                data = conn.makefile('rb').readline(1024 * 1024)
                if not data:
                    return {'ok': False, 'error': 'closed', 'result': None}
                body = json.loads(data.decode('utf-8'))
                if not isinstance(body, dict):
                    return {'ok': False, 'error': 'invalid_response', 'result': None}
                if body.get('ok') is True:
                    result = body.get('result')
                    return {'ok': True, 'error': None,
                            'result': result if isinstance(result, dict) else {}}
                error = body.get('error') or {}
                code = error.get('code') if isinstance(error, dict) else None
                return {'ok': False, 'error': code or 'bridge_error', 'result': None}
        except socket.timeout:
            return {'ok': False, 'error': 'timeout', 'result': None}
        except (OSError, ValueError, UnicodeError) as error:
            return {'ok': False, 'error': type(error).__name__, 'result': None}

    def camera_state(self, timeout=2.0):
        if self.camera_probe_fn is not None:
            try:
                result = self.camera_probe_fn()
            except Exception:
                result = None
            if isinstance(result, dict):
                return result
            return {'status': 'unknown', 'name': None}
        response = self.bridge_read('camera.get', {}, timeout=timeout)
        if not response.get('ok'):
            return {'status': 'unknown', 'name': None}
        return headless_startup.camera_status_from_result(response.get('result'))

    def preview_state(self, timeout=2.0):
        if self.preview_probe_fn is not None:
            try:
                result = self.preview_probe_fn()
            except Exception:
                result = None
            return result if result in ('active', 'idle', 'unknown') else 'unknown'
        response = self.bridge_read('live_preview.status', {}, timeout=timeout)
        if not response.get('ok'):
            return 'unknown'
        return headless_startup.preview_status_from_result(response.get('result'))

    def usb_status(self):
        try:
            return self._ensure_usb_manager().snapshot()
        except Exception as error:
            return {'enabled': False, 'state': 'disabled',
                    'last_error': type(error).__name__, 'port': None,
                    'paired_count': 0, 'pending_count': 0}

    def start_usb_auto(self):
        try:
            return self._ensure_usb_manager().start_auto()
        except Exception as error:
            return {'enabled': False, 'state': 'disabled',
                    'last_error': type(error).__name__}

    def set_usb_enabled(self, enabled):
        try:
            snapshot = self._ensure_usb_manager().set_enabled(bool(enabled))
            return {'ok': True, 'action': 'updated', 'snapshot': snapshot}
        except Exception as error:
            return {'ok': False, 'action': 'exception',
                    'message': self._t('无法切换 USB 中继：{type}',
                                       type=type(error).__name__)}

    def open_usb_pairing(self):
        """Ensure the launcher-owned relay pairing session is active."""
        try:
            snapshot = self._ensure_usb_manager().open_pairing()
        except Exception as error:
            return {'ok': False, 'action': 'usb_pairing_unavailable',
                    'message': self._t('启动 USB 触控屏配对失败：{type}',
                                       type=type(error).__name__)}
        return {'ok': True, 'action': 'usb_pairing_opened',
                'snapshot': snapshot,
                'message': self._t('USB 触控屏配对窗口已打开。')}

    def shutdown_usb(self):
        manager = self.usb_manager
        if manager is not None:
            try:
                manager.shutdown()
            except Exception:
                pass

    def set_allow_lan(self, enabled, timeout=20.0):
        """Apply the opt-in LAN setting; restart only a Gateway we own."""
        desired = bool(enabled)
        with self._lock:
            current = self._probe_gateway()
            restart_needed = bool(current.get('health_ok') and
                                  bool(current.get('lan_enabled')) != desired)
            if restart_needed and not current.get('owned'):
                return {'ok': False, 'action': 'external_gateway',
                        'gateway': current,
                        'message': self._t('运行中的 Gateway 不是本启动器启动的；请由操作者重启它以应用局域网设置。启动器不会自动结束它。')}
            if restart_needed and current.get('owned'):
                stopped = self.stop_owned_gateway()
                if not stopped.get('ok'):
                    return stopped
            self.allow_lan = desired
            if restart_needed and current.get('owned'):
                started = self.start_gateway(timeout=timeout)
                if not started.get('ok'):
                    return started
                message = (self._t('已开启“允许同一局域网设备连接”；本启动器启动的 Gateway 已重启。')
                           if desired else
                           self._t('已关闭“允许同一局域网设备连接”；本启动器启动的 Gateway 已重启。'))
                return {'ok': True, 'action': 'restarted',
                        'gateway': started.get('gateway'), 'message': message}
            return {'ok': True, 'action': 'updated', 'gateway': current,
                    'message': self._t('局域网访问设置已更新；将在下次启动 Gateway 时生效。')}

    def create_pairing_link(self, timeout=4.0):
        """Issue a one-time pairing code and build a QR link containing only it."""
        with self._lock:
            current = self._probe_gateway()
            if not current.get('health_ok'):
                return {'ok': False, 'action': 'gateway_not_running',
                        'message': self._t('Gateway 未运行；请先启动 Gateway。')}
            if not current.get('lan_enabled'):
                return {'ok': False, 'action': 'lan_disabled',
                        'message': self._t('请先开启“允许同一局域网设备连接”，再显示配对二维码。')}
            if not self.token:
                return {'ok': False, 'action': 'token_unavailable',
                        'message': self._t('无法读取现有 token，未生成配对二维码。')}
            address = self.lan_address_finder()
            if not address:
                return {'ok': False, 'action': 'no_lan_address',
                        'message': self._t('未找到本机局域网地址；请确认电脑已连接路由器 Wi-Fi 或网线。')}
            response = self.pair_request_fn(self.host, self.port, self.token, timeout)
            body = response.get('json') or {}
            pairing_token = body.get('pairing_token')
            if (response.get('status') != 200 or body.get('ok') is not True or
                    not isinstance(pairing_token, str) or
                    not 16 <= len(pairing_token) <= 128):
                return {'ok': False, 'action': 'pair_create_failed',
                        'message': self._t('无法生成配对二维码；请确认 Gateway 已允许局域网连接，并查看运行日志。')}
            try:
                expires_in = int(body.get('expires_in') or 600)
            except (TypeError, ValueError):
                expires_in = 600
            if expires_in <= 0:
                expires_in = 600
            flow_id = body.get('flow_id')
            if not (isinstance(flow_id, str) and 8 <= len(flow_id) <= 64 and
                    not any(ch.isspace() for ch in flow_id)):
                flow_id = None
            url = 'http://%s:%d/control#pair=%s' % (address, self.port,
                                                    quote(pairing_token, safe=''))
            return {'ok': True, 'action': 'created', 'url': url,
                    'expires_in': expires_in, 'host': address,
                    'port': self.port, 'flow_id': flow_id}

    def pairing_status(self, flow_id, timeout=2.0):
        """Return only the redemption state of a launcher-issued pairing flow."""
        if not isinstance(flow_id, str) or not 8 <= len(flow_id) <= 64:
            return {'ok': False, 'state': 'unknown', 'error': 'invalid_flow_id'}
        if not self.token:
            return {'ok': False, 'state': 'unknown', 'error': 'token_unavailable'}
        response = self.pairing_status_fn(self.host, self.port, self.token,
                                          flow_id, timeout)
        body = response.get('json') if isinstance(response, dict) else None
        if (response.get('status') == 200 and isinstance(body, dict) and
                body.get('ok') is True and
                body.get('state') in ('pending', 'redeemed')):
            try:
                expires_in = max(0, int(body.get('expires_in') or 0))
            except (TypeError, ValueError):
                expires_in = 0
            return {'ok': True, 'state': body.get('state'),
                    'expires_in': expires_in}
        error = (body or {}).get('code') if isinstance(body, dict) else None
        return {'ok': False, 'state': 'unknown',
                'error': error or response.get('error') or 'pairing_status_failed'}

    def _redact(self, text):
        text = str(text or '')
        if self.token:
            text = text.replace(self.token, '[redacted]')
        try:
            from bridge.config import short_code
            if self.token:
                text = text.replace(short_code(self.token), '[redacted]')
        except Exception:
            pass
        return text

    def start_gateway(self, timeout=20.0):
        with self._lock:
            current = self._probe_gateway()
            if current['health_ok']:
                if not current.get('capability_matches', True):
                    return {'ok': False, 'action': 'capability_conflict',
                            'gateway': current,
                            'message': self._t('运行中的 Gateway 能力与当前版本不一致；请由操作者停止不匹配的服务，启动器不会自动结束它。')}
                if not current['build_matches']:
                    return {'ok': False, 'action': 'version_conflict',
                            'gateway': current,
                            'message': self._t('Gateway build {build} 与本地 {expected} 不一致；请按需更新或由操作者重启旧实例，启动器不会自动结束它。', build=current.get('build'), expected=self.expected_build)}
                message = self._t('已有可用 Gateway，复用现有实例，未启动新进程。')
                return {'ok': True, 'action': 'reused', 'gateway': current,
                        'message': message}
            if current['port_occupied']:
                return {'ok': False, 'action': 'refused', 'gateway': current,
                        'message': self._t('端口 {port} 已被其它程序占用；启动器不会结束它。', port=self.port)}
            if not self.token:
                return {'ok': False, 'action': 'refused',
                        'message': self._t('无法读取现有 token，未启动 Gateway。')}
            stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime())
            log_dir = self.root / 'artifacts' / 'launcher'
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            log_path = log_dir / ('gateway-%s-%s.log' % (stamp, uuid.uuid4().hex[:8]))
            stream = None
            try:
                stream = open(log_path, 'ab', buffering=0)
                try:
                    creationflags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                     if os.name == 'nt' else 0)
                    process = self.spawn_factory(
                        self.gateway_command(), cwd=str(self.root),
                        stdout=stream, stderr=subprocess.STDOUT,
                        creationflags=creationflags)
                finally:
                    # The child inherited its own handle; the parent must not
                    # keep the log locked for the launcher's lifetime.
                    stream.close()
            except Exception as error:
                return {'ok': False, 'action': 'spawn_failed',
                        'message': self._t('启动 Gateway 失败：{type}', type=type(error).__name__),
                        'log_path': str(log_path)}
            info = self.process_lookup(process.pid) or {}
            self._owned = {'pid': process.pid, 'process': process,
                           'create_time': info.get('create_time'),
                           'cmdline': info.get('cmdline'),
                           'log_path': str(log_path), 'started_utc': _utc()}
            deadline = self.clock() + float(timeout)
            while self.clock() < deadline:
                if process.poll() is not None:
                    tail = self._redact(_tail(log_path))
                    self._owned = None
                    return {'ok': False, 'action': 'exited',
                            'message': self._t('Gateway 进程已退出（返回码 {code}）。', code=process.returncode),
                            'returncode': process.returncode, 'log_tail': tail,
                            'log_path': str(log_path)}
                health = self._probe_gateway()
                if health['health_ok']:
                    return {'ok': True, 'action': 'started', 'gateway': health,
                            'message': self._t('Gateway 已启动（PID {pid}，build {build}）。', pid=process.pid, build=health.get('build')),
                            'log_path': str(log_path)}
                self.sleep(0.25)
            return {'ok': False, 'action': 'timeout',
                    'message': self._t('Gateway 启动超时，进程仍在运行；请查看日志或点停止。'),
                    'gateway': self._probe_gateway(), 'owned_pid': process.pid,
                    'log_path': str(log_path)}

    def stop_owned_gateway(self, timeout=6.0):
        with self._lock:
            owned = self._owned
            if not owned:
                return {'ok': False, 'action': 'not_owned',
                        'message': self._t('当前 Gateway 不是本启动器启动的，启动器不会停止它。')}
            process = owned['process']
            if process.poll() is not None:
                self._owned = None
                return {'ok': True, 'action': 'already_exited',
                        'message': self._t('本启动器启动的 Gateway 已经退出。'),
                        'pid': owned['pid'], 'returncode': process.returncode}
            if not self._owned_verified():
                return {'ok': False, 'action': 'identity_mismatch',
                        'message': self._t('无法核实该 Gateway 仍是本启动器创建的进程，拒绝停止。')}
            process.terminate()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    pass
            returncode = process.returncode
            self._owned = None
            return {'ok': True, 'action': 'stopped',
                    'message': self._t('已停止本启动器启动的 Gateway（PID {pid}）。', pid=owned['pid']),
                    'pid': owned['pid'], 'returncode': returncode}

    def sharpcap_command(self, exe=None):
        target = (Path(exe) if exe else
                  (self.sharpcap_exe or self.sharpcap_exe_finder()))
        return [str(target), '/runscript', str(self.sharpcap_script)]

    def start_sharpcap(self, timeout=None, progress=None):
        """Start SharpCap with the fixed Bridge script, or reuse a loaded Bridge.

        An already-running SharpCap without the Bridge script is never killed
        or started twice: SharpCap has no supported external way to inject a
        script into an existing instance.
        """
        timeout = SHARPCAP_RUNSCRIPT_TIMEOUT if timeout is None else float(timeout)

        def emit(stage):
            if progress is not None:
                try:
                    progress(stage)
                except Exception:
                    pass
        target = self.sharpcap_exe or self.sharpcap_exe_finder()
        if not target or not Path(target).is_file():
            return {'ok': False, 'action': 'sharpcap_not_found',
                    'message': self._t('未找到 SharpCap.exe；请确认已安装 SharpCap 4.x。')}
        if not self.sharpcap_script.is_file():
            return {'ok': False, 'action': 'script_not_found',
                    'message': self._t('未找到 Bridge 启动脚本：{path}', path=self.sharpcap_script)}
        running = self.process_finder(['sharpcap.exe'])
        if running:
            emit('bridge')
            bridge = self._probe_bridge()
            if bridge.get('ping_ok') and bridge.get('ui_ok', True):
                return {'ok': True, 'action': 'reused', 'processes': running,
                        'message': self._t('SharpCap 已在运行，Bridge 在线，复用现有实例。')}
            if bridge.get('ping_ok'):
                return {'ok': False, 'action': 'unresponsive', 'processes': running,
                        'bridge': bridge,
                        'message': self._t('SharpCap 进程存在，但界面没有响应（可能已卡住或残留后台进程）。请在任务管理器中结束 SharpCap.exe 后点“重新检查”；启动器不会自动结束它。')}
            return {'ok': False, 'action': 'already_running_no_bridge',
                    'processes': running,
                    'message': self._t('SharpCap 已在运行，但 Bridge 未加载。启动器不会向已运行的 SharpCap 注入脚本，也不会再启动第二个实例；请在 SharpCap 中运行 Scripting → Run Script → {path}，或关闭 SharpCap 后使用一键启动。', path=self.sharpcap_script)}
        command = self.sharpcap_command(target)
        emit('sharpcap')
        try:
            process = self.spawn_factory(command, cwd=str(Path(target).parent))
        except Exception as error:
            return {'ok': False, 'action': 'spawn_failed',
                    'message': self._t('启动 SharpCap 失败：{type}', type=type(error).__name__)}
        emit('bridge')
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            if process.poll() is not None:
                return {'ok': False, 'action': 'exited', 'pid': process.pid,
                        'returncode': process.returncode,
                        'message': self._t('SharpCap 已退出（返回码 {code}），未检测到 Bridge。', code=process.returncode)}
            bridge = self._probe_bridge()
            if bridge.get('ping_ok') and bridge.get('ui_ok', True):
                return {'ok': True, 'action': 'started', 'pid': process.pid,
                        'bridge': bridge,
                        'message': self._t('SharpCap 已启动并加载 Bridge 脚本（PID {pid}）。', pid=process.pid)}
            self.sleep(0.25)
        return {'ok': False, 'action': 'timeout', 'pid': process.pid,
                'message': self._t('SharpCap 已启动，但在 {timeout} 秒内未检测到 Bridge；SharpCap 可能仍在加载或弹出了提示。启动器不会自动重启或结束 SharpCap。', timeout=int(timeout))}

    def start_all(self, timeout=None, progress=None):
        """One-step start: SharpCap + /runscript, then Gateway, then caller opens page."""
        def emit(stage):
            if progress is not None:
                try:
                    progress(stage)
                except Exception:
                    pass
        if not self.token:
            return {'ok': False, 'action': 'token_unavailable',
                    'message': self._t('无法读取现有 token，未启动 SharpCap 或 Gateway。')}
        preflight = self._probe_gateway()
        if preflight['port_occupied'] and not preflight['health_ok']:
            return {'ok': False, 'action': 'gateway_refused',
                    'gateway': preflight,
                    'message': self._t('端口 {port} 被其它程序占用；未启动 SharpCap 或 Gateway。', port=self.port)}
        emit('sharpcap')
        sharpcap = self.start_sharpcap(timeout=timeout, progress=emit)
        if not sharpcap.get('ok'):
            return {'ok': False,
                    'action': 'sharpcap_' + str(sharpcap.get('action') or 'failed'),
                    'sharpcap': sharpcap,
                    'message': sharpcap.get('message', self._t('SharpCap 启动失败。'))}
        emit('gateway')
        gateway = self.start_gateway()
        if not gateway.get('ok'):
            return {'ok': False,
                    'action': 'gateway_' + str(gateway.get('action') or 'failed'),
                    'sharpcap': sharpcap, 'gateway': gateway,
                    'message': gateway.get('message', self._t('Gateway 启动失败。'))}
        emit('console')
        message = '%s %s' % (sharpcap.get('message', ''), gateway.get('message', ''))
        return {'ok': True, 'action': 'ready', 'sharpcap': sharpcap,
                'gateway': gateway, 'message': message.strip()}

    def page_url(self):
        return 'http://%s:%d/control' % (self.host, self.port)

    def local_console_url(self):
        """Return a local console URL with a one-time auto-login fragment.

        Falls back to the plain login page when the Gateway does not support
        local auto-login or the code request fails.  The long-term token is
        sent only in the loopback Authorization header and never enters URL.
        """
        base = self.page_url()
        result = {'url': base, 'auto_login': False, 'error': None}
        if not self.token or not host_is_loopback(self.host):
            result['error'] = 'unavailable'
            return result
        try:
            response = create_local_login_request(self.host, self.port, self.token)
        except Exception as error:
            result['error'] = type(error).__name__
            return result
        body = response.get('json') if isinstance(response, dict) else None
        code = body.get('login_token') if isinstance(body, dict) else None
        if (isinstance(response, dict) and response.get('status') == 200 and
                isinstance(body, dict) and body.get('ok') is True and
                isinstance(code, str) and 16 <= len(code) <= 128 and
                not any(ch.isspace() for ch in code)):
            result['url'] = base + '#local=' + code
            result['auto_login'] = True
            return result
        result['error'] = ((response or {}).get('error') if isinstance(response, dict)
                           else None) or 'local_login_unavailable'
        return result

    def observing_page_url(self):
        return 'http://%s:%d/observing' % (self.host, self.port)


def launcher_features(backend):
    """Feature flags shared by launcher UI and future release boundaries."""
    caps = getattr(backend, 'capabilities', None)
    if caps is None:
        return {'observing': True}
    return dict(caps)


def failure_is_retryable(result):
    if not result or result.get('ok'):
        return False
    action = str(result.get('action') or '')
    if action == 'exception':
        return True
    return any(token in action for token in ('spawn_failed', 'exited', 'timeout'))


def _failure_note_key(action):
    action = str(action or '')
    if 'timeout' in action:
        return '启动超时；请查看运行状态和日志，然后重试。'
    if 'exited' in action:
        return '启动的进程提前退出；请查看日志后重试。'
    if 'spawn_failed' in action:
        return '无法启动进程；请查看日志后重试。'
    if action == 'exception':
        return '操作失败；请查看日志后重试。'
    return '启动失败，请查看运行日志或点“重试”。'


def derive_launcher_view(snapshot, busy=False, busy_kind='probe', last_failure=None):
    """Pure UI state mapping for the launcher's single primary action.

    Returns a dict with state, status_key/tone, button_key, action, enabled,
    note_key/note_vars and abnormal.  It never touches Tk or the backend.
    """
    def view(state, status_key, tone, button_key, action, enabled,
             note_key=None, note_vars=None, abnormal=False):
        return {'state': state, 'status_key': status_key,
                'status_tone': tone, 'button_key': button_key,
                'action': action, 'enabled': bool(enabled),
                'note_key': note_key, 'note_vars': note_vars or {},
                'abnormal': bool(abnormal)}

    if busy:
        kind = busy_kind or 'probe'
        if kind == 'stop':
            return view('busy', '正在停止…', 'busy', '正在停止…', 'none', False,
                        '正在停止本启动器启动的 Gateway…')
        if kind == 'start_all':
            return view('busy', '正在启动…', 'busy', '启动中…', 'none', False,
                        '正在启动 SharpCap、加载 Bridge 并启动 Gateway…')
        if kind == 'start_gateway':
            return view('busy', '正在启动…', 'busy', '启动中…', 'none', False,
                        '正在启动/复用 Gateway…')
        return view('busy', '正在检查…', 'busy', '检查中…', 'none', False,
                    '正在检查 SharpCap、Bridge 和 Gateway…')

    if last_failure and last_failure.get('retry_action'):
        action = last_failure.get('retry_action') or 'start_all'
        return view('failure', '启动失败', 'error', '重试', action, True,
                    _failure_note_key(last_failure.get('action')),
                    abnormal=True)

    if not snapshot:
        return view('checking', '正在检查…', 'busy', '检查中…', 'none', False,
                    '正在检查 SharpCap、Bridge 和 Gateway…')

    sharpcap = snapshot.get('sharpcap') or {}
    bridge = snapshot.get('bridge') or {}
    gateway = snapshot.get('gateway') or {}
    running = bool(sharpcap.get('running'))
    bridge_ok = bool(bridge.get('ping_ok'))
    bridge_ui_ok = bridge.get('ui_ok', True) is not False
    gateway_ok = bool(gateway.get('health_ok'))
    build_matches = bool(gateway.get('build_matches'))
    capability_matches = bool(gateway.get('capability_matches', True))
    bridge_capability_matches = bool(bridge.get('capability_matches', True))
    token_available = bool(snapshot.get('token_available', True))

    if not token_available:
        return view('credentials_unavailable', '凭证不可用', 'error',
                    '查看处理方法', 'show_guidance', True,
                    '无法读取现有 token，请检查凭证文件后重新检查。',
                    abnormal=True)
    if gateway.get('occupied_by_other'):
        return view('port_occupied', '端口被占用', 'error',
                    '查看处理方法', 'show_guidance', True,
                    '端口 {port} 被其它程序占用；请关闭该程序或改用其它端口。启动器不会结束外部服务。',
                    abnormal=True)
    if (gateway_ok and not capability_matches) or (bridge_ok and not bridge_capability_matches):
        return view('capability_mismatch', '服务能力不匹配', 'warn',
                    '查看处理方法', 'show_guidance', True,
                    '运行中的服务能力与当前版本不一致；请由操作者停止不匹配的服务，启动器不会自动结束它。',
                    abnormal=True)
    if bridge_ok and not bridge_ui_ok:
        return view('sharpcap_unresponsive', 'SharpCap 未响应', 'warn',
                    '查看处理方法', 'show_guidance', True,
                    'SharpCap 进程存在，但界面没有响应（可能已卡住或残留后台进程）。请在任务管理器中结束 SharpCap.exe 后点“重新检查”；启动器不会自动结束它。',
                    abnormal=True)
    if gateway_ok and not build_matches:
        return view('version_mismatch', '版本不匹配', 'warn',
                    '查看处理方法', 'show_guidance', True,
                    'Gateway build {build} 与本地 {expected} 不一致；请按需更新或由操作者重启旧实例，启动器不会自动结束它。',
                    {'build': gateway.get('build') or '?',
                     'expected': gateway.get('expected_build') or '?'},
                    abnormal=True)
    if running and not bridge_ok:
        return view('sharpcap_no_bridge', 'SharpCap 已运行，Bridge 未加载', 'warn',
                    '查看处理方法', 'show_guidance', True,
                    'SharpCap 已运行，Bridge 未加载。请在 SharpCap 中运行 Scripting → Run Script → {path}，或关闭 SharpCap 后点“一键启动”。启动器不会注入脚本或强制关闭。',
                    abnormal=True)
    if running and bridge_ok and gateway_ok and build_matches:
        return view('ready', '系统已就绪', 'ok', '打开控制台', 'open_page', True,
                    '控制台已就绪。')
    if running and bridge_ok and not gateway_ok:
        return view('gateway_stopped', '控制服务未启动', 'warn',
                    '启动控制服务', 'start_gateway', True,
                    'Bridge 已就绪；启动 Gateway 后即可打开控制台。')
    return view('idle', '未启动', 'muted', '一键启动', 'start_all', True,
                '一键启动 SharpCap、加载 Bridge 并启动 Gateway。')


def classify_runtime_state(snapshot):
    """Pure runtime classification for the state-driven launcher UI."""
    if not snapshot:
        return 'checking'
    sharpcap = snapshot.get('sharpcap') or {}
    bridge = snapshot.get('bridge') or {}
    gateway = snapshot.get('gateway') or {}
    running = bool(sharpcap.get('running'))
    bridge_ok = bool(bridge.get('ping_ok'))
    bridge_ui_ok = bridge.get('ui_ok', True) is not False
    gateway_ok = bool(gateway.get('health_ok'))
    build_matches = bool(gateway.get('build_matches'))
    capability_matches = bool(gateway.get('capability_matches', True))
    bridge_capability_matches = bool(bridge.get('capability_matches', True))
    token_available = bool(snapshot.get('token_available', True))
    if not token_available:
        return 'credentials_unavailable'
    if gateway.get('occupied_by_other'):
        return 'port_occupied'
    if ((gateway_ok and not capability_matches) or
            (bridge_ok and not bridge_capability_matches)):
        return 'capability_mismatch'
    if bridge_ok and not bridge_ui_ok:
        return 'sharpcap_unresponsive'
    if gateway_ok and not build_matches:
        return 'version_mismatch'
    if running and not bridge_ok:
        return 'sharpcap_no_bridge'
    if running and bridge_ok and gateway_ok and build_matches:
        return 'ready'
    if running and bridge_ok and not gateway_ok:
        return 'gateway_stopped'
    return 'idle'


class LauncherApp(object):
    """State-driven second-generation launcher controller.

    Backend and process work stay in ``LauncherBackend``; all Tk rendering is
    delegated to ``LauncherUI``.  Only worker results queued back to
    ``_pump`` touch Tk, and every asynchronous callback is checked against its
    operation / pairing generation so late results cannot overwrite newer
    state.
    """

    ROOT_PAGES = ('checking', 'idle', 'ready', 'gateway_stopped',
                  'missing_bridge', 'standalone')
    PAIR_PAGES = ('phone_qr', 'phone_help')

    def __init__(self, root, backend, standalone_start=False):
        self.root = root
        self.backend = backend
        self.language = normalize_ui_language(
            getattr(backend, 'language', None) or load_ui_language())
        try:
            backend.language = self.language
        except Exception:
            pass
        self.local_auto_login = False
        try:
            from bridge.config import short_code
            self.short_code = short_code(backend.token) if backend.token else None
        except Exception:
            self.short_code = None
        self.busy = False
        self.busy_kind = 'probe'
        self.start_stage = 'sharpcap'
        self.snapshot = None
        self.runtime_state = 'checking'
        self.last_failure = None
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        self.paired_confirmed = False
        self._paired_gateway_pid = None
        self.pairing = None
        self._pair_generation = 0
        self._pair_tick_after = None
        self._pair_poll_after = None
        self._pair_poll_inflight = False
        self._pair_poll_failures = 0
        self._start_op = 0
        self._gateway_op = 0
        self._lan_op = 0
        self._probe_op = 0
        self._probe_from_root = True
        self._action_origin_page = None
        self.pin_visible = False
        self.pin_feedback_key = None
        self._pin_feedback_after = None
        self.pin_opening = False
        self.closed = False
        self.smoke = False
        self._log_entries = []
        self._pump_after = None
        self._language_poll_counter = 0
        self._usb_poll_counter = 0
        self._usb_op = 0
        self._usb_busy = False
        self._usb_dialog = None
        self.usb_status = {'enabled': False, 'state': 'disabled',
                           'port': None, 'paired_count': 0,
                           'pending_count': 0}
        self.language_menu_open = False
        self._language_menu_page = None
        self.page = 'checking'
        self._back_targets = {'checking': None, 'idle': None, 'ready': None,
                              'starting': None, 'phone_paired': None,
                              'error': None}
        self._initial_probe_done = False
        self.standalone_start_requested = bool(standalone_start)
        self.standalone_mode = False
        self._standalone_settings = None
        self._standalone_engine = None
        self._standalone_camera = {'status': 'unknown', 'name': None}
        self._standalone_preview = None
        self._standalone_probe_inflight = False
        self._standalone_poll_counter = 0
        self._standalone_camera_at = 0.0
        self._standalone_last_report = None
        self._standalone_settings_busy = False
        self._standalone_settings_op = 0
        self.standalone_status = None
        self.standalone_settings_note = None
        if self.standalone_start_requested:
            try:
                standalone = self.backend.standalone_settings()
            except Exception:
                standalone = None
            if isinstance(standalone, dict) and standalone.get('enabled'):
                self.standalone_mode = True
                self._standalone_settings = dict(standalone)
                self._standalone_engine = (
                    headless_startup.StandaloneStartupEngine(standalone))
                self._standalone_engine.start(time.time())
                self.page = 'standalone'
                self._back_targets['standalone'] = None
                self._initial_probe_done = True
                self._back_targets['error'] = None
        self.start_spinner = None
        self.queue = queue.Queue()
        from scripts.launcher_ui import LauncherUI
        self.ui = LauncherUI(root, self)
        self.set_language(self.language, persist=False, refresh=False)
        try:
            self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        except Exception:
            pass
        self._pump()
        try:
            initial_usb = self.backend.start_usb_auto()
            if isinstance(initial_usb, dict):
                self.usb_status = initial_usb
        except Exception:
            pass
        self.refresh()
        if self.standalone_mode:
            self.log_key('无屏主机启动：按 Standalone 设置准备本机运行环境。')
            if (self._standalone_settings or {}).get('start_minimized'):
                try:
                    self.root.after(60, self._minimize_for_standalone)
                except Exception:
                    pass

    # -- basic helpers ----------------------------------------------------
    def _t(self, key, **variables):
        return translate(self.language, key, **variables)

    def _language_name(self, code):
        return UI_LANGUAGE_NAMES.get(code, code)

    def open_language_menu(self):
        if self.closed:
            return
        self.language_menu_open = True
        self._language_menu_page = self.page
        self.ui.show_language_menu()

    def close_language_menu(self):
        if not getattr(self, 'language_menu_open', False):
            return
        self.language_menu_open = False
        self._language_menu_page = None
        if not self.closed:
            self.ui.hide_language_menu()

    def toggle_language_menu(self):
        if self.closed:
            return
        if self.language_menu_open:
            self.close_language_menu()
        else:
            self.open_language_menu()

    def choose_language(self, code):
        self.close_language_menu()
        self.set_language(code, persist=True)

    def _mirror_ui_aliases(self):
        self.primary_button = self.ui.primary_button
        self.status_label = self.ui.status_label
        self.note = self.ui.note
        self.pin_label = self.ui.pin_label
        self.pin_feedback = self.ui.pin_feedback
        self.log_box = self.ui.log_box
        self.allow_lan_toggle = self.ui.allow_lan_switch
        self.start_stage_label = self.ui.start_stage_label
        self.qr_canvas = self.ui.qr_canvas
        self.pair_countdown_label = self.ui.pair_countdown_label

    def _render(self, preserve_scroll=True):
        if self.closed:
            return
        if (getattr(self, 'language_menu_open', False) and
                self._language_menu_page != self.page):
            self.language_menu_open = False
            self._language_menu_page = None
        self.ui.render(preserve_scroll=preserve_scroll)
        self._mirror_ui_aliases()

    def has_observing(self):
        return bool(launcher_features(self.backend).get('observing'))

    def back_target(self):
        if self.closed:
            return None
        if self.page in ('starting', 'checking'):
            return None
        if self.page == 'phone_enabling':
            return (self._back_targets.get('phone_enabling')
                    if self.phone_error else None)
        return self._back_targets.get(self.page)

    def can_open_settings(self):
        if self.closed:
            return False
        if self.page in ('settings', 'standalone_settings', 'checking',
                         'starting', 'phone_enabling'):
            return False
        if self.busy and self.busy_kind in ('start_all', 'lan_enable',
                                            'lan_disable', 'pair', 'stop'):
            return False
        return True

    def masked_code_text(self):
        if not self.short_code:
            return self._t('不可用')
        if self.pin_visible:
            code = self.short_code
            return ('%s %s' % (code[:3], code[3:])) if len(code) == 6 else code
        return '••• •••'

    # -- logging ----------------------------------------------------------
    def _log_text(self, entry):
        if entry.get('key') is not None:
            return self._t(entry['key'], **entry.get('variables', {}))
        return entry.get('message', '')

    def log(self, message):
        stamp = time.strftime('%H:%M:%S')
        self._log_entries.append({'stamp': stamp, 'message': str(message)})
        if not self.closed:
            self.ui.append_log_line(stamp, str(message))

    def log_key(self, key, **variables):
        stamp = time.strftime('%H:%M:%S')
        entry = {'stamp': stamp, 'key': key, 'variables': variables}
        self._log_entries.append(entry)
        if not self.closed:
            self.ui.append_log_line(stamp, self._log_text(entry))

    # -- language ---------------------------------------------------------
    def set_language(self, code, persist=True, refresh=True):
        code = normalize_ui_language(code)
        if getattr(self, 'language_menu_open', False):
            self.close_language_menu()
        changed = (code != getattr(self, 'language', None))
        self.language = code
        try:
            self.backend.language = code
        except Exception:
            pass
        if persist and changed:
            try:
                save_ui_language(code)
            except Exception as error:
                self.log_key('保存界面语言失败：{error}', error=type(error).__name__)
        try:
            self.root.title(self._t('{product} 启动器', product=PRODUCT_NAME))
        except Exception:
            pass
        if refresh and not self.closed:
            self._render(preserve_scroll=True)

    def _poll_shared_language(self):
        self._language_poll_counter += 1
        if self._language_poll_counter < 15:
            return
        self._language_poll_counter = 0
        try:
            shared = load_ui_language()
        except Exception:
            shared = self.language
        if shared != self.language:
            self.set_language(shared, persist=False, refresh=True)

    # -- worker queue -----------------------------------------------------
    def _run(self, function, callback):
        def worker():
            try:
                result = function()
            except Exception as error:
                result = {'ok': False, 'action': 'exception',
                          'message': self._t('操作失败：{type}',
                                             type=type(error).__name__)}
            if not self.closed:
                self.queue.put((callback, result))
        threading.Thread(target=worker, daemon=True).start()

    def _queue_progress(self, stage):
        if not self.closed:
            self.queue.put((self._on_start_progress, stage))

    def _on_start_progress(self, stage):
        if self.closed or stage not in ('sharpcap', 'bridge', 'gateway',
                                        'console'):
            return
        self.start_stage = stage
        if self.page == 'starting':
            self.ui.update_start_stage()

    def _pump(self):
        while True:
            try:
                callback, result = self.queue.get_nowait()
            except queue.Empty:
                break
            if not self.closed:
                try:
                    callback(result)
                except Exception as error:
                    self.log_key('操作失败：{type}', type=type(error).__name__)
        if not self.closed:
            self._poll_shared_language()
            self._poll_usb_status()
            try:
                self._tick_standalone()
            except Exception as error:
                self.log_key('操作失败：{type}', type=type(error).__name__)
            self._pump_after = self.root.after(100, self._pump)

    def _poll_usb_status(self):
        self._usb_poll_counter += 1
        if self._usb_poll_counter < 5:
            return
        self._usb_poll_counter = 0
        try:
            status = self.backend.usb_status()
        except Exception:
            return
        if not isinstance(status, dict):
            return
        changed = status != self.usb_status
        self.usb_status = status
        if changed and not self.closed:
            try:
                self.ui.update_usb_status()
            except Exception:
                pass

    def toggle_usb_relay(self):
        if self.closed or self._usb_busy:
            return
        desired = not bool((self.usb_status or {}).get('enabled'))
        self._usb_busy = True
        self._usb_op += 1
        op = self._usb_op
        try:
            self.ui.update_usb_status()
        except Exception:
            pass
        self._run(lambda: self.backend.set_usb_enabled(desired),
                  lambda result: self._on_usb_toggled(result, op, desired))

    def _on_usb_toggled(self, result, op, desired):
        if self.closed or op != self._usb_op:
            return
        self._usb_busy = False
        if isinstance(result, dict) and result.get('ok'):
            snapshot = result.get('snapshot')
            if not isinstance(snapshot, dict):
                try:
                    snapshot = self.backend.usb_status()
                except Exception:
                    snapshot = self.usb_status
            if isinstance(snapshot, dict):
                self.usb_status = snapshot
            self.log_key('USB 中继已启用。' if desired else 'USB 中继已关闭。')
        else:
            self.log_key('无法切换 USB 中继：{type}', type='error')
        try:
            self.ui.update_usb_status()
        except Exception:
            pass

    # -- standalone startup (Phase 12) ------------------------------------
    def _minimize_for_standalone(self):
        if self.closed:
            return
        self._minimize_after = None
        self._minimize_started_at = time.time()
        self._minimize_completed = False
        self.log_key('启动器已最小化到任务栏；可从任务栏恢复。')
        self._minimize_standalone_attempt()

    def _minimize_standalone_attempt(self):
        if self.closed or getattr(self, '_minimize_completed', False):
            return
        try:
            state = str(self.root.state())
        except Exception:
            state = ''
        if state == 'iconic':
            self._minimize_completed = True
            return
        try:
            self.root.iconify()
        except Exception:
            pass
        # At Windows sign-in the window may not be mapped yet when the first
        # iconify() runs, so keep checking briefly until it is actually iconic.
        # Once observed iconic this stops, so a later user restore is kept.
        started = float(getattr(self, '_minimize_started_at', 0.0) or 0.0)
        if time.time() - started < 12.0:
            try:
                self._minimize_after = self.root.after(
                    250, self._minimize_standalone_retry)
            except Exception:
                self._minimize_after = None

    def _minimize_standalone_retry(self):
        if self.closed or not self.standalone_mode:
            return
        if getattr(self, '_minimize_completed', False):
            return
        self._minimize_standalone_attempt()

    def _standalone_state_text(self, state):
        return self._t(headless_startup.STATE_TEXT.get(state, '正在初始化'))

    def _standalone_detail_text(self, detail):
        if not detail:
            return ''
        template = headless_startup.DETAIL_TEXT.get(detail)
        if not template:
            return ''
        return self._t(template, port=getattr(self.backend, 'port', '?'))

    def _tick_standalone(self):
        engine = self._standalone_engine
        if engine is None or self.closed or not engine.started:
            return
        self._standalone_poll_counter += 1
        # The Tk pump runs every 100 ms: 2.0 s while READY, 1.0 s while
        # starting or recovering.  No fixed startup sleeps.
        interval = 20 if engine.state == 'READY' else 10
        if (self._standalone_poll_counter >= interval and
                not self._standalone_probe_inflight):
            self._standalone_poll_counter = 0
            self._start_standalone_probe()
        self._standalone_advance()

    def _start_standalone_probe(self):
        engine = self._standalone_engine
        if engine is None or self.closed:
            return
        self._standalone_probe_inflight = True
        generation = engine.generation
        now = time.time()
        check_camera = (now - float(self._standalone_camera_at or 0.0)) >= 4.0
        if check_camera:
            self._standalone_camera_at = now

        def probe():
            fn = getattr(self.backend, 'standalone_probe', None)
            if fn is None:
                fn = self.backend.probe
            snapshot = fn()
            camera = None
            preview = None
            bridge = (snapshot or {}).get('bridge') or {}
            adapter_up = (bool(bridge.get('ping_ok')) and
                          bridge.get('ui_ok', True) is not False)
            if adapter_up:
                if check_camera:
                    try:
                        camera = self.backend.camera_state()
                    except Exception:
                        camera = {'status': 'unknown', 'name': None}
                try:
                    preview = self.backend.preview_state()
                except Exception:
                    preview = 'unknown'
            return {'snapshot': snapshot, 'camera': camera,
                    'preview': preview, 'check_camera': check_camera,
                    'gen': generation}
        self._run(probe, self._on_standalone_probe)

    def _on_standalone_probe(self, result):
        self._standalone_probe_inflight = False
        engine = self._standalone_engine
        if self.closed or engine is None:
            return
        if not isinstance(result, dict) or result.get('gen') != engine.generation:
            return
        snapshot = result.get('snapshot')
        if isinstance(snapshot, dict) and snapshot.get('action') != 'exception':
            self._update_snapshot(snapshot)
        if result.get('check_camera'):
            camera = result.get('camera')
            self._standalone_camera = (dict(camera) if isinstance(camera, dict)
                                       else {'status': 'unknown', 'name': None})
        preview = result.get('preview')
        if preview is not None:
            self._standalone_preview = (preview if preview in ('active', 'idle', 'unknown')
                                        else 'unknown')
        bridge = ((snapshot or {}).get('bridge') or {}) if isinstance(snapshot, dict) else {}
        if not bridge.get('ping_ok'):
            self._standalone_camera = {'status': 'unknown', 'name': None}
            self._standalone_preview = None
            self._standalone_camera_at = 0.0
        self._standalone_advance()

    def _standalone_facts(self):
        snapshot = self.snapshot or {}
        sharpcap = snapshot.get('sharpcap') or {}
        bridge = snapshot.get('bridge') or {}
        camera = self._standalone_camera or {}
        preview = self._standalone_preview
        return {
            'gateway': snapshot.get('gateway') or {},
            'owned_alive': bool(snapshot.get('owned_alive')),
            'sharpcap_running': bool(sharpcap.get('running')),
            'sharpcap_known': bool(getattr(self.backend, 'process_probe_reliable', True)),
            'bridge': bridge,
            'camera_status': camera.get('status') or 'unknown',
            'preview_active': ((preview == 'active')
                               if preview in ('active', 'idle') else None),
            'usb': self.usb_status or {},
            'token_available': snapshot.get('token_available', True),
        }

    def _standalone_advance(self):
        engine = self._standalone_engine
        if engine is None or self.closed or not engine.started:
            return
        now = time.time()
        actions = engine.poll(now, self._standalone_facts())
        for action, generation in actions:
            self._start_standalone_action(action, generation)
        report = engine.report()
        previous = self._standalone_last_report
        self._standalone_last_report = report
        if (previous is None or previous.get('state') != report.get('state') or
                previous.get('detail') != report.get('detail')):
            state_text = self._standalone_state_text(report.get('state'))
            detail_text = self._standalone_detail_text(report.get('detail'))
            if detail_text:
                self.log_key('无屏主机启动：{state}（{detail}）',
                             state=state_text, detail=detail_text)
            else:
                self.log_key('无屏主机启动：{state}', state=state_text)
        if self.page == 'standalone':
            try:
                self.ui.update_standalone_status()
            except Exception:
                pass

    def _start_standalone_action(self, action, generation):
        def run():
            if action == 'start_gateway':
                return self.backend.start_gateway(timeout=20.0)
            if action == 'start_sharpcap':
                return self.backend.start_sharpcap(
                    timeout=SHARPCAP_RUNSCRIPT_TIMEOUT)
            if action == 'enable_usb':
                return self.backend.set_usb_enabled(True)
            return {'ok': False, 'action': 'unsupported'}
        self._run(run, lambda result, a=action, g=generation:
                  self._on_standalone_action(a, g, result))

    def _on_standalone_action(self, action, generation, result):
        engine = self._standalone_engine
        if self.closed or engine is None:
            return
        if not isinstance(result, dict):
            result = {'ok': False, 'action': 'exception'}
        if generation != engine.generation:
            return
        ok = bool(result.get('ok'))
        if action == 'enable_usb' and ok:
            snapshot = result.get('snapshot')
            if isinstance(snapshot, dict):
                self.usb_status = snapshot
        if action == 'start_sharpcap' and ok:
            # The launch action returns only after the bridge answered both
            # ping and the UI dispatcher.  Adopt that evidence for the
            # advance below; otherwise the pre-launch probe snapshot
            # (SharpCap.exe present, script still loading) would briefly log
            # "Adapter unavailable / Run Script" during a clean startup.
            bridge = result.get('bridge')
            if isinstance(bridge, dict) and bridge.get('ping_ok'):
                snapshot = dict(self.snapshot or {})
                snapshot['bridge'] = dict(bridge)
                sharpcap = dict(snapshot.get('sharpcap') or {})
                sharpcap['running'] = True
                snapshot['sharpcap'] = sharpcap
                self.snapshot = snapshot
                self._standalone_camera_at = 0.0
        code = str(result.get('action') or '')
        retryable = True
        if action == 'start_gateway' and code == 'refused':
            retryable = False
        if action == 'start_sharpcap' and code in ('sharpcap_not_found',
                                                   'script_not_found'):
            retryable = False
        engine.complete(action, ok, time.time(), generation=generation,
                        retryable=retryable)
        self._standalone_advance()

    def cancel_standalone(self):
        if self.closed:
            return
        engine = self._standalone_engine
        if engine is not None:
            engine.cancel(time.time())
        self.standalone_mode = False
        self._standalone_engine = None
        self._standalone_probe_inflight = False
        self._standalone_last_report = None
        self.log_key('无屏主机启动已取消。')
        self._show_runtime_root()

    def retry_standalone(self):
        engine = self._standalone_engine
        if self.closed or engine is None or not engine.started:
            return
        engine.retry(time.time())
        self._standalone_poll_counter = 0
        self._standalone_advance()

    def standalone_view(self):
        engine = self._standalone_engine
        if engine is None:
            report = {'state': 'INITIALIZING', 'detail': None, 'tracks': {},
                      'started': False, 'cancelled': False}
        else:
            report = engine.report()
        state = report.get('state') or 'INITIALIZING'
        tracks = report.get('tracks') or {}
        rows = []
        for key, label in (('gateway', 'Gateway'), ('sharpcap', 'SharpCap'),
                           ('adapter', 'Bridge 脚本'), ('camera', '相机'),
                           ('usb', 'USB 显示屏'), ('preview', '预览')):
            value = tracks.get(key, 'unknown')
            rows.append((
                self._t(label),
                self._t(headless_startup.TRACK_TEXT.get(value, '未知')),
                headless_startup.TRACK_TONE.get(value, 'muted')))
        return {
            'state': state,
            'state_text': self._standalone_state_text(state),
            'detail_text': self._standalone_detail_text(report.get('detail')),
            'rows': rows,
            'retry': bool(engine is not None and engine.started and
                          (state in ('ERROR', 'DEGRADED') or
                           report.get('next_attempt') or
                           report.get('detail') == 'sharpcap_exited')),
            'cancel': bool(engine is not None and engine.started),
        }

    # -- standalone settings page ----------------------------------------
    def standalone_summary_text(self):
        try:
            settings = self.backend.standalone_settings()
        except Exception:
            settings = {}
        if not isinstance(settings, dict) or not settings.get('enabled'):
            return self._t('已关闭（默认）')
        return self._t('已启用')

    def show_standalone_settings(self):
        if self.closed or self.busy:
            return
        self._back_targets['standalone_settings'] = 'settings'
        self.page = 'standalone_settings'
        self.standalone_settings_note = None
        if self.standalone_status is None:
            try:
                settings = self.backend.standalone_settings()
            except Exception:
                settings = {}
            self.standalone_status = {
                'settings': settings if isinstance(settings, dict) else {},
                'shortcut': {'state': 'unknown', 'supported': False},
                'mode': ('standalone' if (isinstance(settings, dict) and
                                          settings.get('enabled')) else 'desktop')}
        self._render()
        self._load_standalone_status()

    def _load_standalone_status(self):
        self._standalone_settings_op += 1
        op = self._standalone_settings_op
        self._run(self.backend.standalone_status,
                  lambda result: self._on_standalone_status(result, op))

    def _on_standalone_status(self, result, op):
        if self.closed or op != self._standalone_settings_op:
            return
        if isinstance(result, dict) and isinstance(result.get('settings'), dict):
            self.standalone_status = result
        if self.page == 'standalone_settings':
            self._render(preserve_scroll=True)

    def toggle_standalone(self, key):
        if (self.closed or self._standalone_settings_busy or self.busy or
                key not in headless_startup.OPTION_KEYS):
            return
        status = self.standalone_status or {}
        settings = status.get('settings') or {}
        if key == 'start_at_signin':
            shortcut = status.get('shortcut') or {}
            current = (bool(settings.get('start_at_signin')) and
                       shortcut.get('state') in ('enabled', 'stale'))
        else:
            current = bool(settings.get(key))
        desired = not current
        self._standalone_settings_busy = True
        self._standalone_settings_op += 1
        op = self._standalone_settings_op
        if self.page == 'standalone_settings':
            self._render(preserve_scroll=True)
        self._run(lambda: self.backend.set_standalone_option(key, desired),
                  lambda result: self._on_standalone_option(result, op))

    def _on_standalone_option(self, result, op):
        if self.closed or op != self._standalone_settings_op:
            return
        self._standalone_settings_busy = False
        if isinstance(result, dict):
            status = result.get('status')
            if isinstance(status, dict):
                self.standalone_status = status
            message = result.get('message')
            if message:
                self.standalone_settings_note = str(message)
                self.log(str(message))
        if self.page == 'standalone_settings':
            self._render(preserve_scroll=True)

    # -- snapshot / runtime state ----------------------------------------
    def _update_snapshot(self, snapshot):
        previous_pid = ((self.snapshot or {}).get('gateway') or {}).get('pid')
        self.snapshot = snapshot
        usb = (snapshot or {}).get('usb')
        if isinstance(usb, dict):
            self.usb_status = usb
        self.runtime_state = classify_runtime_state(snapshot)
        gateway = (snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok') or not gateway.get('lan_enabled'):
            if self.paired_confirmed:
                self.paired_confirmed = False
                self._paired_gateway_pid = None
        elif (self.paired_confirmed and self._paired_gateway_pid is not None and
              gateway.get('pid') != self._paired_gateway_pid):
            self.paired_confirmed = False
            self._paired_gateway_pid = None
        if self.pairing:
            pair_pid = self.pairing.get('gateway_pid')
            if (not gateway.get('health_ok') or
                    not gateway.get('lan_enabled') or
                    (pair_pid is not None and gateway.get('pid') != pair_pid)):
                if self.busy_kind not in ('lan_enable',):
                    self._expire_pairing()
        if previous_pid is not None and previous_pid != gateway.get('pid'):
            # A different Gateway invalidates owned state assumptions in UI.
            self._mirror_ui_aliases()

    def _log_probe_snapshot(self, snapshot):
        sharpcap = snapshot.get('sharpcap') or {}
        bridge = snapshot.get('bridge') or {}
        gateway = snapshot.get('gateway') or {}
        bridge_state = ('unresponsive' if (bridge.get('ping_ok') and
                                           bridge.get('ui_ok', True) is False)
                        else ('ok' if bridge.get('ping_ok') else 'down'))
        self.log_key('状态刷新：SharpCap={sharpcap} Bridge={bridge} Gateway={gateway}',
                     sharpcap='up' if sharpcap.get('running') else 'down',
                     bridge=bridge_state,
                     gateway=((gateway.get('build') or 'down')
                              if gateway.get('health_ok') else 'down'))

    def _enter_root(self, page):
        self.page = page
        self._back_targets[page] = None
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        self._render()

    def _set_runtime_error(self, state):
        gateway = (self.snapshot or {}).get('gateway') or {}
        if state == 'credentials_unavailable':
            err = {'title': self._t('凭证不可用'),
                   'message': self._t('无法读取现有 token，请检查凭证文件后重新检查。'),
                   'retry_label': self._t('重新检查'),
                   'retry_action': 'refresh', 'origin': 'runtime'}
        elif state == 'port_occupied':
            err = {'title': self._t('端口被占用'),
                   'message': self._t('端口 {port} 被其它程序占用；请关闭该程序或改用其它端口。启动器不会结束外部服务。',
                                      port=getattr(self.backend, 'port', '?')),
                   'retry_label': self._t('重新检查'),
                   'retry_action': 'refresh', 'origin': 'runtime'}
        elif state == 'version_mismatch':
            err = {'title': self._t('版本不匹配'),
                   'message': self._t('Gateway build {build} 与本地 {expected} 不一致；请按需更新或由操作者重启旧实例，启动器不会自动结束它。',
                                      build=gateway.get('build') or '?',
                                      expected=gateway.get('expected_build') or
                                      getattr(self.backend, 'expected_build', '?')),
                   'retry_label': self._t('重新检查'),
                   'retry_action': 'refresh', 'origin': 'runtime'}
        elif state == 'sharpcap_unresponsive':
            err = {'title': self._t('SharpCap 未响应'),
                   'message': self._t('SharpCap 进程存在，但界面没有响应（可能已卡住或残留后台进程）。请在任务管理器中结束 SharpCap.exe 后点“重新检查”；启动器不会自动结束它。'),
                   'retry_label': self._t('重新检查'),
                   'retry_action': 'refresh', 'origin': 'runtime'}
        else:
            err = {'title': self._t('服务能力不匹配'),
                   'message': self._t('运行中的服务能力与当前版本不一致；请由操作者停止不匹配的服务，启动器不会自动结束它。'),
                   'retry_label': self._t('重新检查'),
                   'retry_action': 'refresh', 'origin': 'runtime'}
        err['back_target'] = None
        self.error_state = err
        self.page = 'error'
        self._back_targets['error'] = None
        self._render()

    def _show_runtime_root(self):
        if self.standalone_mode:
            self._enter_root('standalone')
            return
        state = self.runtime_state
        if state == 'checking':
            self._enter_root('checking')
        elif state == 'ready':
            self._enter_root('ready')
        elif state == 'sharpcap_no_bridge':
            self._enter_root('missing_bridge')
        elif state == 'gateway_stopped':
            self._enter_root('gateway_stopped')
        elif state in ('credentials_unavailable', 'port_occupied',
                       'version_mismatch', 'capability_mismatch',
                       'sharpcap_unresponsive'):
            self._set_runtime_error(state)
        else:
            self._enter_root('idle')

    # -- probe / refresh --------------------------------------------------
    def refresh(self, clear_failure=False):
        if self.busy or self.closed:
            return
        if clear_failure:
            self.last_failure = None
            if self.page == 'error' and (self.error_state or {}).get('origin') == 'runtime':
                self._probe_from_root = True
        self._probe_op += 1
        op = self._probe_op
        initial = not self._initial_probe_done
        self._probe_from_root = bool(initial or self.page in self.ROOT_PAGES or
                                     (self.page == 'error' and
                                      (self.error_state or {}).get('origin') == 'runtime'))
        self.busy = True
        self.busy_kind = 'probe'
        if initial:
            self.page = 'checking'
            self._back_targets['checking'] = None
            self._render()
        elif self.page in ('settings', 'diagnostics', 'advanced', 'troubleshooting',
                           'logs'):
            self._render(preserve_scroll=True)
        elif self.page == 'ready':
            self._render()
        self._run(self.backend.probe, lambda snap: self._on_probe(snap, op))

    def _on_probe(self, snapshot, op):
        if self.closed or op != self._probe_op:
            return
        if snapshot.get('action') == 'exception':
            message = snapshot.get('message') or self._t('检查失败')
            self.log(message)
            self.busy = False
            self._initial_probe_done = True
            if self.page == 'checking':
                self.show_error(self._t('检查失败'), message,
                                retry_label=self._t('重新检查'),
                                retry_action='refresh', back_target='idle',
                                origin='runtime')
            else:
                self._render(preserve_scroll=True)
            return
        self._update_snapshot(snapshot)
        self.busy = False
        self._initial_probe_done = True
        self._log_probe_snapshot(snapshot)
        if self._probe_from_root or self.page in self.ROOT_PAGES:
            self._probe_from_root = False
            self._show_runtime_root()
        else:
            self._render(preserve_scroll=True)

    # -- navigation -------------------------------------------------------
    def go_back(self):
        if self.closed:
            return
        target = self.back_target()
        if target is None:
            return
        if target == 'phone_qr':
            if self.pairing_valid():
                self.page = 'phone_qr'
                self._back_targets['phone_qr'] = 'ready'
                self._render()
                self._start_pair_countdown()
                self._schedule_pair_poll()
            else:
                self.page = 'phone_expired'
                self._back_targets['phone_expired'] = 'ready'
                self._render()
            return
        if target in self.ROOT_PAGES:
            self._cancel_pair_work(clear_paired=False)
            self.error_state = None
            self.phone_error = None
            self.pair_error = None
        if self.page == 'error':
            self.error_state = None
        self.page = target
        self._render()
        if target in self.PAIR_PAGES and self.pairing_valid():
            self._start_pair_countdown()
            self._schedule_pair_poll()
        elif target == 'phone_qr' and not self.pairing_valid():
            self.page = 'phone_expired'
            self._render()

    def handle_escape(self):
        if self.closed:
            return
        if getattr(self, 'language_menu_open', False):
            self.close_language_menu()
            return
        if self.busy:
            return
        if self.page == 'disable_lan':
            self.cancel_disable_lan()
        elif self.page == 'phone_permission':
            self.go_back()
        elif self.back_target() is not None:
            self.go_back()

    def go_ready(self):
        self._cancel_pair_work(clear_paired=False)
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        if self.runtime_state == 'ready':
            self.page = 'ready'
            self._back_targets['ready'] = None
        else:
            self._show_runtime_root()
            return
        self._render()

    def finish_paired(self):
        self.go_ready()

    def go_idle_or_home(self):
        self._cancel_pair_work(clear_paired=False)
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        self.page = 'idle'
        self._back_targets['idle'] = None
        self._render()

    def go_ready_from_any(self):
        self.go_ready()

    def open_settings(self):
        if not self.can_open_settings():
            return
        self._back_targets['settings'] = self.page
        self.page = 'settings'
        self._render()

    def show_diagnostics(self):
        if self.closed or self.busy:
            return
        if self.page != 'diagnostics':
            self._back_targets['diagnostics'] = self.page
        self.page = 'diagnostics'
        self._render()

    def show_logs(self):
        if self.closed:
            return
        if self.page != 'logs':
            self._back_targets['logs'] = self.page
        self.page = 'logs'
        self._render()

    def show_advanced(self):
        if self.closed:
            return
        self._back_targets['advanced'] = 'settings'
        self.page = 'advanced'
        self._render()

    def show_troubleshooting(self):
        if self.closed:
            return
        self._back_targets['troubleshooting'] = 'settings'
        self.page = 'troubleshooting'
        self._render()

    def show_error(self, title, message, retry_label=None, retry_action=None,
                   back_target=None, origin='action', detail=None):
        err = {'title': title, 'message': message,
               'retry_label': retry_label or self._t('重新尝试'),
               'retry_action': retry_action, 'back_target': back_target,
               'origin': origin}
        if detail:
            err['detail'] = detail
        self.error_state = err
        self.page = 'error'
        self._back_targets['error'] = back_target
        self._render()

    def retry_from_error(self):
        if self.busy:
            return
        action = (self.error_state or {}).get('retry_action')
        if action == 'start_all':
            self.start_all()
        elif action == 'start_gateway':
            self.start_gateway()
        elif action == 'refresh':
            self.refresh(clear_failure=True)
        elif action == 'disable_lan':
            self.confirm_disable_lan()
        elif action == 'enable_lan':
            self.confirm_enable_lan()
        elif action == 'pairing':
            self.request_pairing(refresh=True)
        elif action == 'reconnect':
            self.reconnect_bridge()
        elif action == 'open_local_console':
            self.open_local_console()
        elif action == 'open_native_console':
            self.open_native_console()
        elif action == 'open_usb_pairing':
            self.open_usb_pairing()
        elif action == 'open_observing':
            self.open_observing_page()

    # -- start / gateway actions -----------------------------------------
    def _call_start_all(self):
        try:
            return self.backend.start_all(progress=self._queue_progress)
        except TypeError:
            # Test / third-party backends may expose the older signature.
            return self.backend.start_all()

    def start_all(self):
        if self.busy or self.closed:
            return
        self._start_op += 1
        op = self._start_op
        self.last_failure = None
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        self.start_stage = 'sharpcap'
        self.page = 'starting'
        self._back_targets['starting'] = None
        self.busy = True
        self.busy_kind = 'start_all'
        self.log_key('请求一键启动：SharpCap（/runscript）→ Bridge → Gateway。')
        self._render()
        self._run(self._call_start_all,
                  lambda result: self._on_start_all(result, op))

    def _on_start_all(self, result, op):
        if self.closed or op != self._start_op:
            return
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        else:
            self.log_key('一键启动完成')
        if result.get('ok'):
            self.last_failure = None
            self.start_stage = 'console'
            if self.page == 'starting':
                self.ui.update_start_stage()
            self.busy = True
            self.busy_kind = 'probe'
            self._run(self.backend.probe,
                      lambda snap: self._on_start_probe(snap, op))
            return
        self.busy = False
        if failure_is_retryable(result):
            self.last_failure = {'action': result.get('action') or '',
                                 'retry_action': 'start_all'}
        self._handle_action_failure(result, retry_action='start_all',
                                    origin='startup')

    def _on_start_probe(self, snapshot, op):
        if self.closed or op != self._start_op:
            return
        if snapshot.get('action') == 'exception':
            self.busy = False
            self.show_error(self._t('检查失败'),
                            snapshot.get('message') or self._t('检查失败'),
                            retry_label=self._t('重新尝试'),
                            retry_action='start_all', back_target='idle',
                            origin='startup')
            return
        self._update_snapshot(snapshot)
        self.busy = False
        self._log_probe_snapshot(snapshot)
        if self.runtime_state == 'ready':
            self._enter_root('ready')
        else:
            self._show_runtime_root()

    def _handle_action_failure(self, result, retry_action='start_all',
                               origin='action'):
        action = str(result.get('action') or '')
        message = result.get('message') or ''
        gateway = (self.snapshot or {}).get('gateway') or {}
        back = ('idle' if origin == 'startup' and self.runtime_state == 'idle'
                else (self._action_origin_page or 'ready'))
        if 'already_running_no_bridge' in action:
            self.page = 'missing_bridge'
            self._back_targets['missing_bridge'] = 'idle'
            self.error_state = None
            self._render()
            return
        if 'unresponsive' in action:
            title = self._t('SharpCap 未响应')
            msg = self._t('SharpCap 进程存在，但界面没有响应（可能已卡住或残留后台进程）。请在任务管理器中结束 SharpCap.exe 后点“重新检查”；启动器不会自动结束它。')
            retry = 'refresh'
            label = self._t('重新检查')
        elif action in ('sharpcap_sharpcap_not_found', 'sharpcap_not_found'):
            title = self._t('未找到 SharpCap')
            msg = self._t('请确认 SharpCap 已安装并可以正常打开。')
            retry = 'start_all'
            label = self._t('重新尝试')
        elif 'script_not_found' in action:
            title = self._t('无法加载控制脚本')
            msg = message or self._t('未找到 Bridge 启动脚本：{path}',
                                     path=getattr(self.backend, 'sharpcap_script', ''))
            retry = 'start_all'
            label = self._t('重新尝试')
        elif action.startswith('sharpcap_') and 'spawn_failed' in action:
            title = self._t('SharpCap 启动失败')
            msg = self._t('无法启动 SharpCap；请确认程序可正常运行。')
            retry = 'start_all'
            label = self._t('重新尝试')
        elif action.startswith('sharpcap_') and 'exited' in action:
            title = self._t('SharpCap 已退出')
            msg = self._t('SharpCap 启动后提前退出；请检查安装或手动打开后再试。')
            retry = 'start_all'
            label = self._t('重新尝试')
        elif action.startswith('sharpcap_') and 'timeout' in action:
            title = self._t('未能连接 SharpCap')
            msg = self._t('SharpCap 启动后未在限定时间内建立连接；请检查 SharpCap 窗口是否有提示，然后重试。')
            retry = 'start_all'
            label = self._t('重新尝试')
        elif action == 'gateway_refused' or 'port_occupied' in action:
            title = self._t('端口被占用')
            msg = message or self._t('端口 {port} 被其它程序占用；请关闭该程序或改用其它端口。启动器不会结束外部服务。',
                                     port=getattr(self.backend, 'port', '?'))
            retry = 'start_all' if origin == 'startup' else 'start_gateway'
            label = self._t('重新尝试')
        elif 'version_conflict' in action or 'version_mismatch' in action:
            title = self._t('版本不匹配')
            msg = message or self._t('Gateway build {build} 与本地 {expected} 不一致；请按需更新或由操作者重启旧实例，启动器不会自动结束它。',
                                     build=gateway.get('build') or '?',
                                     expected=gateway.get('expected_build') or
                                     getattr(self.backend, 'expected_build', '?'))
            retry = 'refresh'
            label = self._t('重新检查')
        elif 'capability_conflict' in action or 'capability_mismatch' in action:
            title = self._t('服务能力不匹配')
            msg = message or self._t('运行中的服务能力与当前版本不一致；请由操作者停止不匹配的服务，启动器不会自动结束它。')
            retry = 'refresh'
            label = self._t('重新检查')
        elif 'token_unavailable' in action:
            title = self._t('凭证不可用')
            msg = message or self._t('无法读取现有 token，请检查凭证文件后重新检查。')
            retry = 'refresh'
            label = self._t('重新检查')
        elif 'gateway_' in action:
            title = self._t('控制服务启动失败')
            msg = message or self._t('启动 Gateway 失败；请查看运行日志后重试。')
            retry = retry_action
            label = self._t('重新尝试')
        else:
            title = self._t('启动失败')
            msg = message or self._t('启动失败，请查看运行日志或点“重试”。')
            retry = retry_action
            label = self._t('重新尝试')
        self.show_error(title, msg, retry_label=label, retry_action=retry,
                        back_target=back, origin=origin,
                        detail=message if message else None)

    def start_gateway(self):
        if self.busy or self.closed:
            return
        self._gateway_op += 1
        op = self._gateway_op
        self._action_origin_page = self.page
        self.last_failure = None
        self.error_state = None
        self.phone_error = None
        self.pair_error = None
        self.busy = True
        self.busy_kind = 'start_gateway'
        self.start_stage = 'gateway'
        if self.page == 'gateway_stopped':
            self.page = 'starting'
            self._back_targets['starting'] = None
            self._render()
        else:
            self._render(preserve_scroll=True)
        self.log_key('请求启动或复用 Gateway。')
        self._run(self.backend.start_gateway,
                  lambda result: self._on_gateway_action(result, op))

    def _on_gateway_action(self, result, op):
        if self.closed or op != self._gateway_op:
            return
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        if result.get('ok'):
            self.last_failure = None
            self.busy = True
            self.busy_kind = 'probe'
            origin = self._action_origin_page
            self._run(self.backend.probe,
                      lambda snap: self._on_action_probe(snap, origin))
            return
        self.busy = False
        origin = self._action_origin_page
        self._handle_action_failure(result, retry_action='start_gateway',
                                    origin='action')
        if origin not in self.ROOT_PAGES and self.back_target() is None:
            self._back_targets['error'] = origin

    def _on_action_probe(self, snapshot, origin_page):
        if self.closed:
            return
        if snapshot.get('action') == 'exception':
            self.busy = False
            self._render(preserve_scroll=True)
            return
        self._update_snapshot(snapshot)
        self.busy = False
        self._log_probe_snapshot(snapshot)
        if origin_page in ('starting', 'gateway_stopped') or self.page == 'starting':
            self._show_runtime_root()
        elif self.page in self.ROOT_PAGES:
            self._show_runtime_root()
        else:
            self._render(preserve_scroll=True)

    def reconnect_bridge(self):
        if self.busy or self.closed:
            return
        self._probe_op += 1
        op = self._probe_op
        self.busy = True
        self.busy_kind = 'probe'
        self.log_key('重新检查连接…')
        self._render()
        self._run(self.backend.probe,
                  lambda snap: self._on_reconnect_probe(snap, op))

    def _on_reconnect_probe(self, snapshot, op):
        if self.closed or op != self._probe_op:
            return
        if snapshot.get('action') == 'exception':
            self.busy = False
            self._render()
            return
        self._update_snapshot(snapshot)
        self.busy = False
        self._log_probe_snapshot(snapshot)
        if self.runtime_state == 'sharpcap_no_bridge':
            self.page = 'missing_bridge'
            self._back_targets['missing_bridge'] = 'idle'
            self.error_state = None
            self._render()
        else:
            self._show_runtime_root()

    def stop_gateway(self):
        if self.busy or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('owned'):
            self.log_key('未停止：当前 Gateway 不是本启动器启动的。')
            return
        if not self.smoke:
            try:
                from tkinter import messagebox
                if not messagebox.askyesno(
                        self._t('停止 Gateway'),
                        self._t('停止本启动器启动的 Gateway (PID {pid})？\n不会结束 SharpCap，也不会改变相机或底座。',
                                pid=gateway.get('pid') or '?')):
                    return
            except Exception:
                pass
        self._action_origin_page = self.page
        self.busy = True
        self.busy_kind = 'stop'
        self.log_key('正在停止本启动器启动的 Gateway…')
        self._render(preserve_scroll=True)
        self._run(self.backend.stop_owned_gateway,
                  self._on_stop_result)

    def _on_stop_result(self, result):
        if self.closed:
            return
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        if result.get('action') == 'exited' and result.get('log_tail'):
            self.log_key('Gateway 日志末尾：\n{tail}', tail=result['log_tail'])
        self.busy = False
        origin = self._action_origin_page
        if not result.get('ok'):
            self.show_error(self._t('Gateway 操作失败'),
                            message or self._t('操作失败'),
                            retry_label=self._t('返回'), retry_action=None,
                            back_target=origin if origin else 'advanced')
            return
        self._probe_op += 1
        op = self._probe_op
        self.busy = True
        self.busy_kind = 'probe'
        self._run(self.backend.probe,
                  lambda snap: self._on_action_probe(snap, origin))

    def _probe_and_stay(self, op, origin):
        def callback(snapshot):
            if self.closed or op != self._probe_op:
                return
            if not isinstance(snapshot, dict) or snapshot.get('action') == 'exception':
                self.busy = False
                self._render(preserve_scroll=True)
                return
            self._update_snapshot(snapshot)
            self.busy = False
            self._log_probe_snapshot(snapshot)
            if origin in ('starting', 'gateway_stopped') or self.page in self.ROOT_PAGES:
                self._show_runtime_root()
            else:
                self._render(preserve_scroll=True)
        return callback

    # -- LAN enable / disable --------------------------------------------
    def _gateway_lan_ready(self):
        gateway = (self.snapshot or {}).get('gateway') or {}
        return bool(gateway.get('health_ok') and gateway.get('lan_enabled'))

    def on_card_local(self):
        if self.busy or self.closed:
            return
        self.open_local_page('ready')

    def open_local_page(self, back='ready'):
        self.page = 'local'
        self._back_targets['local'] = back
        self.pin_feedback_key = None
        self._render()

    def open_local_from_settings(self):
        if self.busy or self.closed:
            return
        self.open_local_page('settings')

    def open_local_from_desktop(self):
        if self.busy or self.closed:
            return
        self.open_local_page('desktop')

    def on_card_phone(self):
        if self.busy or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if gateway.get('health_ok') and gateway.get('lan_enabled'):
            self._enter_phone_qr()
        else:
            self.page = 'phone_permission'
            self._back_targets['phone_permission'] = 'ready'
            self._render()

    def _enter_phone_qr(self):
        if self.pairing_valid():
            self.pair_error = None
            self.page = 'phone_qr'
            self._back_targets['phone_qr'] = 'ready'
            self._render()
            self._start_pair_countdown()
            self._schedule_pair_poll()
        else:
            self.request_pairing(refresh=True)

    def settings_lan_action(self):
        if self.busy or self.closed:
            return
        if self.runtime_state != 'ready':
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if gateway.get('lan_enabled'):
            self.ask_disable_lan()
        else:
            self.page = 'phone_permission'
            self._back_targets['phone_permission'] = 'settings'
            self._render()

    def confirm_enable_lan(self):
        if self.busy or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            self.phone_error = {
                'title': self._t('无法开启手机连接'),
                'message': self._t('控制服务未运行，无法启用局域网访问。请先重新检查连接。')}
            self.page = 'phone_enabling'
            self._back_targets['phone_enabling'] = self._back_targets.get(
                'phone_permission') or 'ready'
            self._render()
            return
        self._lan_op += 1
        op = self._lan_op
        self.phone_error = None
        self.error_state = None
        self._back_targets['phone_enabling'] = self._back_targets.get(
            'phone_permission') or 'ready'
        self.page = 'phone_enabling'
        self.busy = True
        self.busy_kind = 'lan_enable'
        self.log_key('正在应用局域网访问设置…')
        self._render()
        self._run(self._enable_lan_task,
                  lambda result: self._on_enable_lan_result(result, op))

    def _enable_lan_task(self):
        result = self.backend.set_allow_lan(True)
        if not result or not result.get('ok'):
            return result or {'ok': False, 'action': 'lan_enable_failed',
                              'message': self._t('无法启用局域网访问，请查看运行日志。')}
        probe = self.backend.probe()
        gateway = (probe or {}).get('gateway') or {}
        if not (gateway.get('health_ok') and gateway.get('lan_enabled')):
            return {'ok': False, 'action': 'lan_not_effective',
                    'message': self._t('无法启用局域网访问，请查看运行日志后重试。'),
                    'probe': probe}
        return {'ok': True, 'action': result.get('action') or 'updated',
                'message': result.get('message') or self._t('已开启手机访问。'),
                'probe': probe}

    def _on_enable_lan_result(self, result, op):
        if self.closed or op != self._lan_op:
            return
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        probe = result.get('probe')
        if probe:
            self._update_snapshot(probe)
        self.busy = False
        if not result.get('ok'):
            self.phone_error = {
                'title': self._t('无法开启手机连接'),
                'message': message or self._t('无法启用局域网访问，请查看运行日志。')}
            self.page = 'phone_enabling'
            self._render()
            return
        self.phone_error = None
        self.paired_confirmed = False
        self._paired_gateway_pid = None
        self.request_pairing(refresh=True)

    def ask_disable_lan(self):
        if self.busy or self.closed:
            return
        self.page = 'disable_lan'
        self._back_targets['disable_lan'] = 'ready'
        self._render()

    def cancel_disable_lan(self):
        if self.busy or self.closed:
            return
        self.page = 'ready' if self.runtime_state == 'ready' else 'idle'
        self._back_targets[self.page] = None
        self._render()

    def confirm_disable_lan(self):
        if self.busy or self.closed:
            return
        self._lan_op += 1
        op = self._lan_op
        self.error_state = None
        self.page = 'disable_lan'
        self._back_targets['disable_lan'] = 'ready'
        self.busy = True
        self.busy_kind = 'lan_disable'
        self.log_key('正在关闭手机访问…')
        self._render()
        self._run(self._disable_lan_task,
                  lambda result: self._on_disable_lan_result(result, op))

    def _disable_lan_task(self):
        result = self.backend.set_allow_lan(False)
        probe = self.backend.probe()
        if not result or not result.get('ok'):
            return {'ok': False, 'action': (result or {}).get('action') or 'lan_disable_failed',
                    'message': (result or {}).get('message') or self._t('无法关闭手机访问，请查看运行日志后重试。'),
                    'probe': probe}
        gateway = (probe or {}).get('gateway') or {}
        if not (gateway.get('health_ok') and not gateway.get('lan_enabled')):
            return {'ok': False, 'action': 'lan_disable_not_effective',
                    'message': self._t('无法关闭手机访问，请查看运行日志后重试。'),
                    'probe': probe}
        return {'ok': True, 'action': result.get('action') or 'updated',
                'message': result.get('message') or self._t('已关闭手机访问。'),
                'probe': probe}

    def _on_disable_lan_result(self, result, op):
        if self.closed or op != self._lan_op:
            return
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        probe = result.get('probe')
        if probe:
            self._update_snapshot(probe)
        self.busy = False
        if result.get('ok'):
            self._cancel_pair_work(clear_paired=True)
            self.error_state = None
            self.phone_error = None
            if self.runtime_state == 'ready':
                self.page = 'ready'
                self._back_targets['ready'] = None
            else:
                self._show_runtime_root()
                return
            self._render()
            return
        self.show_error(self._t('无法关闭手机访问'),
                        message or self._t('无法关闭手机访问，请查看运行日志后重试。'),
                        retry_label=self._t('重新尝试'),
                        retry_action='disable_lan', back_target='ready',
                        origin='action')

    # -- pairing ----------------------------------------------------------
    def pairing_valid(self):
        pairing = self.pairing
        if not pairing or not pairing.get('url'):
            return False
        return pairing.get('deadline', 0) > time.monotonic()

    def pairing_remaining(self):
        pairing = self.pairing
        if not pairing:
            return 0
        return max(0.0, pairing.get('deadline', 0) - time.monotonic())

    def _cancel_countdown(self):
        if self._pair_tick_after is not None:
            try:
                self.root.after_cancel(self._pair_tick_after)
            except Exception:
                pass
            self._pair_tick_after = None

    def _cancel_pair_poll(self):
        if self._pair_poll_after is not None:
            try:
                self.root.after_cancel(self._pair_poll_after)
            except Exception:
                pass
            self._pair_poll_after = None
        self._pair_poll_inflight = False

    def _cancel_pair_timers(self):
        self._cancel_countdown()
        self._cancel_pair_poll()

    def _cancel_pair_work(self, clear_paired=False):
        self._cancel_pair_timers()
        self._pair_generation += 1
        self.pairing = None
        self.pair_error = None
        self._pair_poll_failures = 0
        if clear_paired:
            self.paired_confirmed = False
            self._paired_gateway_pid = None
        if self.busy and self.busy_kind == 'pair':
            self.busy = False

    def request_pairing(self, refresh=False):
        if self.busy or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            self.show_error(self._t('无法生成配对二维码'),
                            self._t('Gateway 未运行；请先启动 Gateway。'),
                            retry_label=self._t('返回'), retry_action=None,
                            back_target='ready', origin='action')
            return
        if not gateway.get('lan_enabled'):
            self.page = 'phone_permission'
            self._back_targets['phone_permission'] = 'ready'
            self._render()
            return
        self._cancel_pair_timers()
        self._pair_generation += 1
        gen = self._pair_generation
        self.pairing = None
        self.pair_error = None
        self._pair_poll_failures = 0
        self.page = 'phone_qr'
        self._back_targets['phone_qr'] = 'ready'
        self.busy = True
        self.busy_kind = 'pair'
        self.log_key('正在生成配对二维码…')
        self._render(preserve_scroll=False)
        self._run(self.backend.create_pairing_link,
                  lambda result: self._on_pairing_link(result, gen))

    refresh_pairing_qr = request_pairing

    def _on_pairing_link(self, result, gen):
        if self.closed or gen != self._pair_generation:
            return
        if not result or not result.get('ok'):
            self.busy = False
            message = (result or {}).get('message') or self._t(
                '无法生成配对二维码；请确认 Gateway 已允许局域网连接，并查看运行日志。')
            self.log(message)
            self.pair_error = {'message': message}
            self.pairing = None
            self.page = 'phone_qr'
            self._back_targets['phone_qr'] = 'ready'
            self._render()
            return
        url = result.get('url')
        if not url:
            self.busy = False
            message = self._t('无法生成配对二维码；请确认 Gateway 已允许局域网连接，并查看运行日志。')
            self.log(message)
            self.pair_error = {'message': message}
            self._render()
            return
        try:
            expires_in = max(1, int(result.get('expires_in') or 600))
        except (TypeError, ValueError):
            expires_in = 600
        gateway = (self.snapshot or {}).get('gateway') or {}
        self.pairing = {
            'url': url,
            'expires_in': expires_in,
            'deadline': time.monotonic() + expires_in,
            'flow_id': result.get('flow_id'),
            'generation': gen,
            'gateway_pid': gateway.get('pid'),
        }
        self.busy = False
        self.pair_error = None
        self.log_key('已生成一次性配对二维码（{minutes} 分钟内有效）；长期 token 未放入二维码。',
                     minutes=max(1, int(round(expires_in / 60.0))))
        self._render(preserve_scroll=False)
        self._start_pair_countdown()
        self._schedule_pair_poll()

    def _start_pair_countdown(self):
        self._cancel_countdown()
        if self.closed or not self.pairing:
            return
        self._pair_tick_after = self.root.after(200, self._pair_tick)

    def _pair_tick(self):
        self._pair_tick_after = None
        if self.closed or not self.pairing:
            return
        remaining = self.pairing_remaining()
        if remaining <= 0:
            self._expire_pairing()
            return
        if self.page in self.PAIR_PAGES or self.page == 'phone_qr':
            self.ui.update_countdown(remaining)
        self._pair_tick_after = self.root.after(250, self._pair_tick)

    def _expire_pairing(self):
        self._cancel_pair_timers()
        self.pairing = None
        self.pair_error = None
        self._pair_poll_failures = 0
        if self.closed:
            return
        if self.page in ('phone_qr', 'phone_help'):
            self.page = 'phone_expired'
            self._back_targets['phone_expired'] = 'ready'
            self._render()

    def _schedule_pair_poll(self, delay=900):
        if self.closed or self._pair_poll_after is not None:
            return
        pairing = self.pairing
        if not pairing or not pairing.get('flow_id'):
            return
        if self.page not in self.PAIR_PAGES:
            return
        self._pair_poll_after = self.root.after(delay, self._pair_poll_tick)

    def _pair_poll_tick(self):
        self._pair_poll_after = None
        if self.closed or not self.pairing or not self.pairing_valid():
            if self.pairing and not self.pairing_valid():
                self._expire_pairing()
            return
        if self.page not in self.PAIR_PAGES:
            return
        if self._pair_poll_inflight:
            self._schedule_pair_poll(250)
            return
        pairing = self.pairing
        flow_id = pairing.get('flow_id')
        if not flow_id:
            return
        gen = pairing.get('generation')
        self._pair_poll_inflight = True
        self._pair_poll_failures = 0
        self._run(lambda: self.backend.pairing_status(flow_id),
                  lambda result: self._on_pair_status(result, flow_id, gen))

    def _on_pair_status(self, result, flow_id, gen):
        self._pair_poll_inflight = False
        if self.closed:
            return
        pairing = self.pairing
        if (not pairing or pairing.get('generation') != gen or
                pairing.get('flow_id') != flow_id):
            return
        if self.page not in self.PAIR_PAGES:
            return
        if not self.pairing_valid():
            self._expire_pairing()
            return
        if isinstance(result, dict) and result.get('ok') and result.get('state') == 'redeemed':
            self._cancel_pair_timers()
            gateway = (self.snapshot or {}).get('gateway') or {}
            self.paired_confirmed = True
            self._paired_gateway_pid = gateway.get('pid') or pairing.get('gateway_pid')
            self.pairing = None
            self.pair_error = None
            self.page = 'phone_paired'
            self._back_targets['phone_paired'] = None
            self.log_key('手机配对成功（已由控制服务确认）。')
            self._render()
            return
        if isinstance(result, dict) and result.get('ok') and result.get('state') == 'pending':
            self._schedule_pair_poll(900)
            return
        error = (result or {}).get('error') if isinstance(result, dict) else 'pairing_status_failed'
        if error in ('pairing_unknown', 'HTTP 404', 'invalid_flow_id',
                     'token_unavailable', 'lan_disabled'):
            self.log_key('配对请求已失效，请刷新二维码。')
            self._expire_pairing()
            return
        self._pair_poll_failures += 1
        if self._pair_poll_failures >= 3:
            self.log_key('无法确认配对状态，请刷新二维码。')
            self._expire_pairing()
        else:
            self._schedule_pair_poll(900)

    def show_phone_help(self):
        if self.busy or self.closed:
            return
        self.page = 'phone_help'
        self._back_targets['phone_help'] = 'phone_qr'
        self._render()
        self._schedule_pair_poll()

    def return_to_qr(self):
        if self.busy or self.closed:
            return
        if self.pairing_valid():
            self.page = 'phone_qr'
            self._back_targets['phone_qr'] = 'ready'
            self._render()
            self._start_pair_countdown()
            self._schedule_pair_poll()
        else:
            self.page = 'phone_expired'
            self._back_targets['phone_expired'] = 'ready'
            self._render()

    def use_local_instead(self):
        if self.busy or self.closed:
            return
        self.open_local_page('ready')

    # -- local code / browser --------------------------------------------
    def toggle_pin(self):
        if not self.short_code:
            return
        self.pin_visible = not self.pin_visible
        self._render(preserve_scroll=False)

    def copy_short_code(self):
        if not self.short_code:
            self.log_key('页面短码不可用（token 未读取）。')
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.short_code)
            self.pin_feedback_key = '已复制'
            self.log_key('已复制')
            if self.pin_feedback is not None:
                try:
                    self.pin_feedback.configure(text=self._t('已复制'))
                except Exception:
                    pass
            self._clear_pin_feedback_schedule()
        except Exception:
            self.log_key('复制页面短码失败。')

    def _clear_pin_feedback_schedule(self):
        if self._pin_feedback_after is not None:
            try:
                self.root.after_cancel(self._pin_feedback_after)
            except Exception:
                pass
        try:
            self._pin_feedback_after = self.root.after(2000, self._clear_pin_feedback)
        except Exception:
            self._pin_feedback_after = None

    def _clear_pin_feedback(self):
        self._pin_feedback_after = None
        self.pin_feedback_key = None
        if not self.closed and self.pin_feedback is not None:
            try:
                self.pin_feedback.configure(text='')
            except Exception:
                pass

    def open_local_console(self):
        if self.busy or self.pin_opening or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            self.show_error(self._t('控制页不可用'),
                            self._t('Gateway 未运行或健康检查失败。'),
                            retry_label=self._t('重新检查'),
                            retry_action='refresh', back_target='local',
                            origin='action')
            return
        base_url = self.backend.page_url()
        url = base_url
        auto_login = False
        try:
            login_info = self.backend.local_console_url()
        except Exception:
            login_info = None
        if isinstance(login_info, dict):
            candidate = login_info.get('url')
            if (isinstance(candidate, str) and
                    candidate.startswith(base_url + '#local=')):
                url = candidate
                auto_login = bool(login_info.get('auto_login'))
        self.local_auto_login = auto_login
        self.log_key('打开控制页：{url}（本机自动登录）' if auto_login else
                     '打开控制页：{url}（短码/token 仍在页面内手动输入）',
                     url=base_url)
        self.pin_opening = True
        try:
            ok = webbrowser.open(url)
        except Exception:
            ok = False
        self.pin_opening = False
        if ok:
            self.page = 'desktop'
            self._back_targets['desktop'] = 'ready'
            self._render()
        else:
            self.log_key('无法自动打开浏览器。')
            self.show_error(self._t('无法打开浏览器'),
                            self._t('无法自动打开浏览器。请手动打开浏览器并访问本机控制台。'),
                            retry_label=self._t('重试打开'),
                            retry_action='open_local_console',
                            back_target='local', origin='action')

    def open_native_console(self):
        if self.busy or self.pin_opening or self.closed:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            self.show_error(self._t('原生控制台不可用'),
                            self._t('Gateway 未运行或健康检查失败。'),
                            retry_label=self._t('重新检查'),
                            retry_action='refresh', back_target='local',
                            origin='action')
            return
        try:
            result = self.backend.open_native_console()
        except Exception as error:
            result = {'ok': False,
                      'message': self._t('启动原生控制台失败：{type}',
                                         type=type(error).__name__)}
        if isinstance(result, dict) and result.get('ok'):
            self.pin_feedback_key = '原生控制台已打开；关闭本启动器不会自动关闭它。'
            self.log_key('原生控制台已启动（PID {pid}）。', pid=result.get('pid') or '—')
            self._clear_pin_feedback_schedule()
            was_error = self.page == 'error'
            if was_error:
                back = self._back_targets.get('error') or 'local'
                self.error_state = None
                self.page = back if back in ('local', 'desktop', 'ready') else 'local'
                self._render()
            else:
                if self.pin_feedback is not None:
                    try:
                        self.pin_feedback.configure(
                            text=self._t(self.pin_feedback_key), fg=self.ui.color('success'))
                    except Exception:
                        pass
            return
        message = (result.get('message') if isinstance(result, dict) else None) or \
            self._t('启动原生控制台失败。')
        self.log_key('启动原生控制台失败。')
        self.show_error(self._t('无法打开原生控制台'), message,
                        retry_label=self._t('重试打开'),
                        retry_action='open_native_console',
                        back_target='local', origin='action')

    def open_usb_pairing(self):
        if self.closed or self.busy:
            return
        if self._usb_dialog is not None:
            try:
                window = self._usb_dialog.root
                if window.winfo_exists():
                    window.deiconify()
                    window.lift()
                    try:
                        window.focus_force()
                    except Exception:
                        pass
                    return
            except Exception:
                pass
            self._usb_dialog = None
        try:
            result = self.backend.open_usb_pairing()
        except Exception as error:
            result = {'ok': False,
                      'message': self._t('启动 USB 触控屏配对失败：{type}',
                                         type=type(error).__name__)}
        if isinstance(result, dict) and result.get('ok'):
            snapshot = result.get('snapshot')
            if isinstance(snapshot, dict):
                self.usb_status = snapshot
            try:
                import tkinter as tk
                from scripts.usb_pairing_dialog import UsbPairingDialog
                manager = getattr(self.backend, 'usb_manager', None)
                if manager is None:
                    raise RuntimeError('usb manager unavailable')
                top = tk.Toplevel(self.root)
                try:
                    top.transient(self.root)
                except Exception:
                    pass
                self._usb_dialog = UsbPairingDialog(
                    top, session=manager,
                    on_close=self._on_usb_dialog_closed,
                    language=self.language)
            except Exception as error:
                self._usb_dialog = None
                self.log_key('启动 USB 触控屏配对失败：{type}',
                             type=type(error).__name__)
                self.show_error(self._t('无法打开 USB 触控屏配对'),
                                self._t('启动 USB 触控屏配对失败。'),
                                retry_label=self._t('重试打开'),
                                retry_action='open_usb_pairing',
                                back_target='local', origin='action')
                return
            self.pin_feedback_key = 'USB 触控屏配对窗口已打开。'
            self.log_key('USB 触控屏配对窗口已打开。')
            if self.page == 'error':
                back = self._back_targets.get('error') or 'local'
                self.error_state = None
                self.page = back if back in ('local', 'desktop', 'ready') else 'local'
                self._render()
            elif self.pin_feedback is not None:
                try:
                    self.pin_feedback.configure(
                        text=self._t(self.pin_feedback_key), fg=self.ui.color('success'))
                except Exception:
                    pass
            try:
                self.ui.update_usb_status()
            except Exception:
                pass
            return
        message = (result.get('message') if isinstance(result, dict) else None) or \
            self._t('启动 USB 触控屏配对失败。')
        self.log_key('启动 USB 触控屏配对失败。')
        self.show_error(self._t('无法打开 USB 触控屏配对'), message,
                        retry_label=self._t('重试打开'),
                        retry_action='open_usb_pairing',
                        back_target='local', origin='action')

    def _on_usb_dialog_closed(self):
        self._usb_dialog = None

    def _close_usb_dialog(self):
        dialog = self._usb_dialog
        self._usb_dialog = None
        if dialog is not None:
            try:
                dialog.close()
            except Exception:
                pass

    def open_observing_page(self):
        if self.busy or self.closed:
            return
        if not self.has_observing():
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            self.show_error(self._t('观测页不可用'),
                            self._t('Gateway 未运行或健康检查失败。'),
                            retry_label=self._t('重新检查'),
                            retry_action='refresh', back_target='advanced',
                            origin='action')
            return
        url = self.backend.observing_page_url()
        self.log_key('打开观测页：{url}（token 仍在页面内手动输入）', url=url)
        try:
            ok = webbrowser.open(url)
        except Exception:
            ok = False
        if not ok:
            self.show_error(self._t('无法打开浏览器'),
                            self._t('无法自动打开浏览器。请手动打开浏览器并访问本机控制台。'),
                            retry_label=self._t('重试打开'),
                            retry_action='open_observing',
                            back_target='advanced', origin='action')

    def open_logs(self):
        directory = self.backend.root / 'artifacts'
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.log_key('打开日志目录：{path}', path=directory)
        try:
            if os.name == 'nt':
                os.startfile(str(directory))
            else:
                webbrowser.open(directory.as_uri())
        except Exception:
            self.log_key('无法打开日志目录：{type}', type='OSError')

    def open_script_folder(self):
        directory = Path(getattr(self.backend, 'sharpcap_script')).parent
        self.log_key('打开脚本所在文件夹：{path}', path=directory)
        try:
            if os.name == 'nt':
                os.startfile(str(directory))
            else:
                webbrowser.open(directory.as_uri())
        except Exception:
            self.log_key('无法打开脚本文件夹：{type}', type='OSError')

    def diagnostics_lines(self):
        snapshot = self.snapshot or {}
        sharpcap = snapshot.get('sharpcap') or {}
        bridge = snapshot.get('bridge') or {}
        gateway = snapshot.get('gateway') or {}
        lines = []
        if sharpcap.get('running'):
            pids = ', '.join(str(p.get('pid')) for p in (sharpcap.get('processes') or []))
            value = (self._t('运行中（PID {pids}）', pids=pids) if pids
                     else self._t('运行中'))
            lines.append((self._t('SharpCap'), value, 'ok'))
        else:
            lines.append((self._t('SharpCap'), self._t('未运行'), 'warn'))
        if bridge.get('ping_ok') and bridge.get('ui_ok', True) is False:
            value = self._t('ping 正常，但 SharpCap 界面无响应（{error}）',
                            error=bridge.get('ui_error') or 'unknown')
            lines.append(('Bridge', value, 'warn'))
        elif bridge.get('ping_ok'):
            value = self._t('在线 · ping 正常（protocol {protocol}）',
                            protocol=bridge.get('protocol') or '?')
            lines.append(('Bridge', value, 'ok'))
        elif bridge.get('reachable'):
            value = self._t('端口已监听，但 ping 失败（{error}）',
                            error=bridge.get('error') or 'unknown')
            lines.append(('Bridge', value, 'warn'))
        else:
            value = self._t('未连接（{error}）',
                            error=bridge.get('error') or self._t('端口未监听'))
            lines.append(('Bridge', value, 'warn'))
        if gateway.get('health_ok'):
            value = self._t('运行中 · PID {pid} · build {build}',
                            pid=gateway.get('pid') or '?',
                            build=gateway.get('build') or '?')
            if not gateway.get('build_matches'):
                value += self._t(' · 版本不匹配（期望 {expected}）',
                                 expected=gateway.get('expected_build') or '?')
            if gateway.get('owned'):
                value += self._t(' · 由本启动器启动')
            tone = 'ok' if gateway.get('build_matches') else 'warn'
            lines.append(('Gateway', value, tone))
        elif gateway.get('occupied_by_other'):
            lines.append(('Gateway', self._t('端口 {port} 被其它程序占用',
                                             port=getattr(self.backend, 'port', '?')),
                          'error'))
        else:
            lines.append(('Gateway', self._t('未运行'), 'warn'))
        if gateway.get('lan_enabled'):
            lines.append((self._t('局域网访问'), self._t('已开启'), 'ok'))
        else:
            lines.append((self._t('局域网访问'), self._t('仅本机'), 'muted'))
        expected = gateway.get('expected_build') or getattr(self.backend, 'expected_build', None) or '—'
        current = gateway.get('build') or '—'
        lines.append((self._t('版本'), self._t('期望 {expected} · 当前 {current}',
                                               expected=expected, current=current), 'muted'))
        if gateway.get('owned'):
            owner = self._t('由本启动器启动')
        elif gateway.get('health_ok'):
            owner = self._t('外部进程（启动器不会停止它）')
        else:
            owner = '—'
        lines.append((self._t('所有权'), owner, 'muted'))
        if snapshot.get('token_available'):
            lines.append((self._t('凭证'), self._t('可用'), 'ok'))
        else:
            lines.append((self._t('凭证'), snapshot.get('token_error') or
                          self._t('不可用'), 'warn'))
        lines.append((self._t('SharpCap 脚本'),
                      str(getattr(self.backend, 'sharpcap_script', '')), 'muted'))
        lines.append((self._t('日志目录'),
                      str(Path(getattr(self.backend, 'root', '.')) / 'artifacts'),
                      'muted'))
        return lines

    # -- close ------------------------------------------------------------
    def _cancel_callbacks(self):
        for attr in ('_pump_after', '_pin_feedback_after', '_pair_tick_after',
                     '_pair_poll_after', '_minimize_after'):
            handle = getattr(self, attr, None)
            if handle:
                try:
                    self.root.after_cancel(handle)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            self.ui.destroy()
        except Exception:
            pass

    def on_close(self):
        if self.closed:
            return
        # Stop the standalone state machine before any shutdown notice dialog:
        # Tk message boxes pump the event loop, which must not spawn a new
        # Gateway after stop_owned_gateway() already stopped the old one.
        if self._standalone_engine is not None:
            try:
                self._standalone_engine.cancel(time.time())
            except Exception:
                pass
            self._standalone_engine = None
        from tkinter import messagebox
        gateway = (self.snapshot or {}).get('gateway') or {}
        lan_active = bool(gateway.get('lan_enabled') or
                          self.pairing_valid() or self.paired_confirmed)
        confirmed = True
        if lan_active and not self.smoke:
            try:
                confirmed = bool(messagebox.askyesno(
                    self._t('退出启动器'),
                    self._t('关闭启动器可能导致手机连接中断。\n最小化启动器可以继续使用；SharpCap 会继续运行。\n\n确定关闭？')))
            except Exception:
                confirmed = True
        if not confirmed:
            return
        self._close_usb_dialog()
        usb_was_enabled = bool((self.usb_status or {}).get('enabled'))
        try:
            self.backend.shutdown_usb()
        except Exception:
            pass
        if usb_was_enabled:
            self.log_key('USB 中继已停止并释放串口。')
        stop_result = None
        if gateway.get('owned'):
            try:
                stop_result = self.backend.stop_owned_gateway()
            except Exception as error:
                stop_result = {'ok': False, 'action': 'exception',
                               'message': self._t('操作失败：{type}',
                                                  type=type(error).__name__)}
        if stop_result is not None:
            stop_message = stop_result.get('message') or stop_result.get('action') or ''
            if stop_result.get('ok'):
                notice = stop_message or self._t(
                    '已停止本启动器启动的 Gateway（PID {pid}）。',
                    pid=gateway.get('pid') or '?')
            else:
                notice = self.backend.shutdown_notice(self.snapshot)
                if stop_message:
                    notice = '%s\n%s' % (notice, stop_message)
        else:
            notice = self.backend.shutdown_notice(self.snapshot)
        if not self.smoke:
            try:
                if stop_result is not None and not stop_result.get('ok'):
                    messagebox.showwarning(self._t('退出启动器'), notice)
                elif not (lan_active and confirmed):
                    messagebox.showinfo(self._t('退出启动器'), notice)
            except Exception:
                pass
        self.log(notice)
        self.closed = True
        self._cancel_callbacks()
        try:
            self.root.destroy()
        except Exception:
            pass

def run_self_test(backend, out_path):
    """Exercise the launcher model without a GUI or device-changing command."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading as _threading

    report = {'started_utc': _utc(), 'scenarios': [], 'token_leaked': False}
    token = backend.token or ''

    def record(name, ok, detail):
        report['scenarios'].append({'name': name, 'ok': bool(ok), 'detail': detail})

    def fake_server(body, status=200):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = json.dumps(body).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        _threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, server.server_address[1]

    # Baseline live status, read-only.
    baseline = backend.probe()
    record('baseline', True, {'sharpcap': baseline['sharpcap']['running'],
                              'bridge_ping': baseline['bridge']['ping_ok'],
                              'gateway_health': baseline['gateway']['health_ok'],
                              'build': baseline['gateway']['build']})

    # Unreachable Bridge on a closed high port.
    closed = LauncherBackend(root=backend.root, port=backend.port,
                             bridge_port=9, token=token,
                             expected_build=backend.expected_build,
                             health_getter=lambda h, p, t: {'connected': False,
                                                            'json': None, 'error': 'refused'},
                             bridge_probe_fn=lambda *a: {'reachable': False,
                                                         'ping_ok': False,
                                                         'error': 'ConnectionRefusedError'},
                             process_finder=lambda names: [],
                             process_lookup=lambda pid: None,
                             listener_lookup=lambda port: None)
    probe = closed.probe()
    record('bridge_unreachable', not probe['bridge']['reachable'],
           probe['bridge'])

    # Port occupied by a non-gateway HTTP service.
    occupied_server, occupied_port = fake_server({'error': 'Not found'}, status=404)
    occupied = LauncherBackend(root=backend.root, port=occupied_port, token=token,
                               expected_build=backend.expected_build,
                               process_finder=lambda names: [],
                               process_lookup=lambda pid: None,
                               listener_lookup=lambda port: None)
    probe = occupied.probe()
    started = occupied.start_gateway()
    record('port_occupied', probe['gateway']['occupied_by_other'] and
           started['action'] == 'refused', {'probe': probe['gateway'],
                                            'start': started})
    occupied_server.shutdown()
    occupied_server.server_close()

    # Gateway with a different build is reported, not killed or duplicated.
    old_server, old_port = fake_server({'gateway': 'up', 'build': 'round-old',
                                        'features': []})
    old = LauncherBackend(root=backend.root, port=old_port, token=token,
                          expected_build=backend.expected_build,
                          process_finder=lambda names: [],
                          process_lookup=lambda pid: None,
                          listener_lookup=lambda port: None)
    probe = old.probe()
    reused = old.start_gateway()
    record('build_mismatch', probe['gateway']['health_ok'] and
           (not probe['gateway']['build_matches'] or
            not probe['gateway'].get('capability_matches', True)) and
           reused['action'] in ('version_conflict', 'capability_conflict'),
           {'probe': probe['gateway'], 'start': reused})
    old_server.shutdown()
    old_server.server_close()

    # Real Gateway on a spare port: start, duplicate click, stop.
    real = LauncherBackend(root=backend.root, port=18081, token=token,
                           expected_build=backend.expected_build)
    started = real.start_gateway(timeout=20)
    probe = real.probe()
    record('real_start', started.get('ok') and probe['gateway']['health_ok'] and
           probe['gateway']['build_matches'],
           {'start': started.get('action'), 'gateway': probe['gateway']})
    duplicate = real.start_gateway(timeout=5)
    record('duplicate_start_reuses', duplicate.get('action') == 'reused',
           {'action': duplicate.get('action')})
    stopped = real.stop_owned_gateway()
    record('stop_owned', stopped.get('ok') and
           not tcp_open('127.0.0.1', 18081, 0.5), stopped)

    # Spawn failure and early child exit.
    def failing_spawn(*args, **kwargs):
        raise OSError('simulated spawn failure')
    failed = LauncherBackend(root=backend.root, port=18085, token=token,
                             expected_build=backend.expected_build,
                             process_finder=lambda names: [],
                             process_lookup=lambda pid: None,
                             listener_lookup=lambda port: None,
                             spawn_factory=failing_spawn,
                             health_getter=lambda h, p, t: {'connected': False,
                                                            'json': None, 'error': 'refused'})
    result = failed.start_gateway(timeout=2)
    record('spawn_failure', result.get('action') == 'spawn_failed', result)

    class ExitingProcess(object):
        pid = 999999
        returncode = 7
        def poll(self):
            return 7
        def terminate(self):
            pass
        def kill(self):
            pass
        def wait(self, timeout=None):
            return 7

    exited = LauncherBackend(root=backend.root, port=18086, token=token,
                             expected_build=backend.expected_build,
                             process_finder=lambda names: [],
                             process_lookup=lambda pid: None,
                             listener_lookup=lambda port: None,
                             spawn_factory=lambda *a, **k: ExitingProcess(),
                             health_getter=lambda h, p, t: {'connected': False,
                                                            'json': None, 'error': 'refused'})
    result = exited.start_gateway(timeout=2)
    record('child_exit', result.get('action') == 'exited' and
           result.get('returncode') == 7, result)

    # Token must not appear in any captured result text.
    blob = json.dumps(report, ensure_ascii=False, default=str)
    report['token_leaked'] = bool(token and token in blob)
    report['finished_utc'] = _utc()
    report['ok'] = all(item['ok'] for item in report['scenarios']) and not report['token_leaked']
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'ok': report['ok'], 'scenarios': report['scenarios'],
                      'token_leaked': report['token_leaked']}, ensure_ascii=False, indent=1))
    return 0 if report['ok'] else 1


def run_ui_smoke(backend, out_path):
    """Drive the real V2 Tk window on this host; no device commands."""
    from scripts.launcher_theme import enable_dpi_awareness
    enable_dpi_awareness()
    import tkinter as tk
    results = {'started_utc': _utc(), 'steps': [], 'responsive_timer': False,
               'screenshots': []}
    slow = {'first': True}

    class SlowOnceBackend(object):
        def __getattr__(self, name):
            return getattr(backend, name)

        def probe(self):
            if slow['first']:
                slow['first'] = False
                time.sleep(1.5)
            return backend.probe()

    root = tk.Tk()
    app = LauncherApp(root, SlowOnceBackend())
    app.smoke = True

    def snapshot(name):
        if app.closed:
            return
        try:
            root.update_idletasks()
        except Exception:
            pass
        primary = app.primary_button
        step = {
            'step': name, 'page': app.page, 'runtime_state': app.runtime_state,
            'busy': app.busy, 'busy_kind': app.busy_kind,
            'start_stage': app.start_stage,
            'primary': ({'text': primary.cget('text'),
                         'state': primary.cget('state')}
                        if primary is not None else None),
            'pairing_valid': app.pairing_valid(),
            'paired_confirmed': app.paired_confirmed,
            'gateway': (app.snapshot or {}).get('gateway'),
            'log_lines': len(app._log_entries),
        }
        results['steps'].append(step)
        try:
            from PIL import ImageGrab
            image = ImageGrab.grab()
            path = Path(out_path).with_name('launcher-ui-%s.png' % name)
            image.save(str(path))
            results['screenshots'].append(str(path))
        except Exception as error:
            results.setdefault('screenshot_errors', []).append(type(error).__name__)

    def finish(ok=True):
        if app.closed:
            return
        results['ok'] = bool(ok)
        results['finished_utc'] = _utc()
        snapshot('final')
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(results, indent=1,
                                             ensure_ascii=False, default=str),
                                  encoding='utf-8')
        app.closed = True
        try:
            app._cancel_callbacks()
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass

    def wait_idle(then, tries=100):
        if app.closed:
            return
        if not app.busy:
            then()
        elif tries <= 0:
            results['timeout_step'] = 'wait_idle'
            finish(False)
        else:
            root.after(200, lambda: wait_idle(then, tries - 1))

    def after_stop():
        snapshot('after_stop')
        gateway = (app.snapshot or {}).get('gateway') or {}
        finish(not gateway.get('health_ok'))

    def after_start():
        snapshot('after_start')
        gateway = (app.snapshot or {}).get('gateway') or {}
        if gateway.get('owned'):
            app.stop_gateway()
            wait_idle(after_stop)
        else:
            results['stop_skipped'] = 'gateway_not_owned_by_this_launcher'
            finish(True)

    def after_initial():
        snapshot('initial')
        app.start_gateway()
        wait_idle(after_start)

    root.after(300, lambda: results.__setitem__('responsive_timer', True))
    root.after(2300, lambda: wait_idle(after_initial))
    root.mainloop()
    return 0 if results.get('ok') else 1


def main(argv=None):
    from scripts.launcher_theme import enable_dpi_awareness
    enable_dpi_awareness()
    parser = argparse.ArgumentParser(description='%s Windows launcher' % PRODUCT_NAME)
    parser.add_argument('--host', default=DEFAULT_HOST)
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    parser.add_argument('--self-test', action='store_true',
                        help='run headless launcher checks; does not touch devices')
    parser.add_argument('--json-out', default=str(PROJECT_ROOT / 'artifacts' /
                                                  'round16' / 'launcher-self-test.json'))
    parser.add_argument('--ui-smoke', action='store_true',
                        help='drive the real Tk window; start/stop only a launcher-owned Gateway')
    parser.add_argument('--ui-smoke-out', default=str(PROJECT_ROOT / 'artifacts' /
                                                      'round16' / 'launcher-ui-smoke.json'))
    parser.add_argument('--start-all', action='store_true',
                        help='auto-run the one-step SharpCap+Bridge+Gateway start')
    parser.add_argument('--standalone-startup', action='store_true',
                        help='login/startup entry: run the opt-in standalone '
                             'startup workflow when standalone mode is enabled')
    parser.add_argument('--uninstall-cleanup', action='store_true',
                        help='remove only the Startup entry created by this '
                             'product; never touches settings or tokens')
    args = parser.parse_args(argv)
    language = load_ui_language()
    token, token_error = read_token(PROJECT_ROOT, language)
    backend = LauncherBackend(root=PROJECT_ROOT, host=args.host, port=args.port,
                              token=token, token_error=token_error, language=language)
    if args.uninstall_cleanup:
        result = backend.cleanup_startup_shortcut()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    if args.self_test:
        return run_self_test(backend, args.json_out)
    if args.ui_smoke:
        return run_ui_smoke(backend, args.ui_smoke_out)
    import tkinter as tk
    root = tk.Tk()
    app = LauncherApp(root, backend, standalone_start=args.standalone_startup)
    if args.start_all and not args.standalone_startup:
        def auto_start():
            if app.closed:
                return
            if app.busy:
                root.after(150, auto_start)
                return
            app.start_all()
        root.after(300, auto_start)
    root.mainloop()
    return 0


if __name__ == '__main__':
    try:
        _exit_code = main()
    except Exception:
        import traceback
        _log = PROJECT_ROOT / 'artifacts' / 'launcher' / 'launcher-error.log'
        try:
            _log.parent.mkdir(parents=True, exist_ok=True)
            _log.write_text(traceback.format_exc(), encoding='utf-8')
        except OSError:
            pass
        try:
            import tkinter.messagebox as _messagebox
            _language = load_ui_language()
            _messagebox.showerror(
                translate(_language, '{product} 启动器', product=PRODUCT_NAME),
                translate(_language, '启动器发生未处理错误。详情已写入 artifacts/launcher/launcher-error.log。'))
        except Exception:
            pass
        _exit_code = 1
    sys.exit(_exit_code)
