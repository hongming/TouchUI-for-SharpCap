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
from bridge.config import load_ui_language, normalize_ui_language, save_ui_language
from bridge.edition import (DATA_DIR_NAME, EDITION, OBSERVING, PRODUCT_NAME,
                            TOKEN_ENV_VAR, GATEWAY_MODULE as EDITION_GATEWAY_MODULE,
                            GATEWAY_SOURCE as EDITION_GATEWAY_SOURCE)
try:
    from scripts.launcher_i18n import (UI_LANGUAGE_NAMES, has_key as has_ui_key,
                                       translate)
except ImportError:
    from launcher_i18n import (UI_LANGUAGE_NAMES, has_key as has_ui_key, translate)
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


def read_token(root=PROJECT_ROOT, language='zh-CN'):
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


def listener_pid(port):
    psutil = _psutil_module()
    if psutil is None:
        return None
    try:
        for conn in psutil.net_connections(kind='inet'):
            if (conn.status == psutil.CONN_LISTEN and conn.laddr and
                    conn.laddr.port == int(port) and conn.pid):
                return conn.pid
    except Exception:
        return None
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


def bridge_ping(token, host=DEFAULT_HOST, port=BRIDGE_PORT, timeout=1.5):
    """Probe the Bridge protocol, not just a TCP listener."""
    result = {'reachable': False, 'ping_ok': False, 'protocol': None,
              'backend': None, 'adapter_commands': None, 'error': None}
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
                 pair_request_fn=create_pair_request):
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

    def _probe_bridge(self):
        if self.token:
            return self.bridge_probe_fn(self.token, self.host, self.bridge_port)
        return {'reachable': self.tcp_probe(self.host, self.bridge_port, 0.7),
                'ping_ok': False, 'protocol': None, 'backend': None,
                'error': self.token_error or 'token_unavailable'}

    def probe(self):
        sharpcap = self.process_finder(['sharpcap.exe'])
        bridge = self._probe_bridge()
        bridge['capability_matches'] = self._bridge_capability_matches(bridge)
        gateway = self._probe_gateway()
        return {'checked_utc': _utc(),
                'sharpcap': {'running': bool(sharpcap), 'processes': sharpcap},
                'bridge': bridge,
                'gateway': gateway,
                'token_available': bool(self.token),
                'token_error': self.token_error,
                'owned_alive': self._owned_alive()}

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
            url = 'http://%s:%d/control#pair=%s' % (address, self.port,
                                                    quote(pairing_token, safe=''))
            return {'ok': True, 'action': 'created', 'url': url,
                    'expires_in': expires_in, 'host': address,
                    'port': self.port}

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

    def start_sharpcap(self, timeout=None):
        """Start SharpCap with the fixed Bridge script, or reuse a loaded Bridge.

        An already-running SharpCap without the Bridge script is never killed
        or started twice: SharpCap has no supported external way to inject a
        script into an existing instance.
        """
        timeout = SHARPCAP_RUNSCRIPT_TIMEOUT if timeout is None else float(timeout)
        target = self.sharpcap_exe or self.sharpcap_exe_finder()
        if not target or not Path(target).is_file():
            return {'ok': False, 'action': 'sharpcap_not_found',
                    'message': self._t('未找到 SharpCap.exe；请确认已安装 SharpCap 4.x。')}
        if not self.sharpcap_script.is_file():
            return {'ok': False, 'action': 'script_not_found',
                    'message': self._t('未找到 Bridge 启动脚本：{path}', path=self.sharpcap_script)}
        running = self.process_finder(['sharpcap.exe'])
        if running:
            bridge = self._probe_bridge()
            if bridge.get('ping_ok'):
                return {'ok': True, 'action': 'reused', 'processes': running,
                        'message': self._t('SharpCap 已在运行，Bridge 在线，复用现有实例。')}
            return {'ok': False, 'action': 'already_running_no_bridge',
                    'processes': running,
                    'message': self._t('SharpCap 已在运行，但 Bridge 未加载。启动器不会向已运行的 SharpCap 注入脚本，也不会再启动第二个实例；请在 SharpCap 中运行 Scripting → Run Script → {path}，或关闭 SharpCap 后使用一键启动。', path=self.sharpcap_script)}
        command = self.sharpcap_command(target)
        try:
            process = self.spawn_factory(command, cwd=str(Path(target).parent))
        except Exception as error:
            return {'ok': False, 'action': 'spawn_failed',
                    'message': self._t('启动 SharpCap 失败：{type}', type=type(error).__name__)}
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            if process.poll() is not None:
                return {'ok': False, 'action': 'exited', 'pid': process.pid,
                        'returncode': process.returncode,
                        'message': self._t('SharpCap 已退出（返回码 {code}），未检测到 Bridge。', code=process.returncode)}
            bridge = self._probe_bridge()
            if bridge.get('ping_ok'):
                return {'ok': True, 'action': 'started', 'pid': process.pid,
                        'bridge': bridge,
                        'message': self._t('SharpCap 已启动并加载 Bridge 脚本（PID {pid}）。', pid=process.pid)}
            self.sleep(0.25)
        return {'ok': False, 'action': 'timeout', 'pid': process.pid,
                'message': self._t('SharpCap 已启动，但在 {timeout} 秒内未检测到 Bridge；SharpCap 可能仍在加载或弹出了提示。启动器不会自动重启或结束 SharpCap。', timeout=int(timeout))}

    def start_all(self, timeout=None):
        """One-step start: SharpCap + /runscript, then Gateway, then caller opens page."""
        if not self.token:
            return {'ok': False, 'action': 'token_unavailable',
                    'message': self._t('无法读取现有 token，未启动 SharpCap 或 Gateway。')}
        preflight = self._probe_gateway()
        if preflight['port_occupied'] and not preflight['health_ok']:
            return {'ok': False, 'action': 'gateway_refused',
                    'gateway': preflight,
                    'message': self._t('端口 {port} 被其它程序占用；未启动 SharpCap 或 Gateway。', port=self.port)}
        sharpcap = self.start_sharpcap(timeout=timeout)
        if not sharpcap.get('ok'):
            return {'ok': False,
                    'action': 'sharpcap_' + str(sharpcap.get('action') or 'failed'),
                    'sharpcap': sharpcap,
                    'message': sharpcap.get('message', self._t('SharpCap 启动失败。'))}
        gateway = self.start_gateway()
        if not gateway.get('ok'):
            return {'ok': False,
                    'action': 'gateway_' + str(gateway.get('action') or 'failed'),
                    'sharpcap': sharpcap, 'gateway': gateway,
                    'message': gateway.get('message', self._t('Gateway 启动失败。'))}
        message = '%s %s' % (sharpcap.get('message', ''), gateway.get('message', ''))
        return {'ok': True, 'action': 'ready', 'sharpcap': sharpcap,
                'gateway': gateway, 'message': message.strip()}

    def page_url(self):
        return 'http://%s:%d/control' % (self.host, self.port)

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


class LauncherApp(object):
    """Compact Tkinter launcher; slow work runs in worker threads only."""

    SECTION_TITLES = {'lan': '手机扫码配对', 'status': '运行状态',
                      'advanced': '高级选项', 'log': '运行日志'}

    def __init__(self, root, backend):
        self.root = root
        self.backend = backend
        self.language = normalize_ui_language(
            getattr(backend, 'language', None) or load_ui_language())
        try:
            backend.language = self.language
        except Exception:
            pass
        self._static_originals = {}
        self._language_poll_counter = 0
        self._log_entries = []
        try:
            from bridge.config import short_code
            self.short_code = short_code(backend.token) if backend.token else None
        except Exception:
            self.short_code = None
        self.busy = False
        self.busy_kind = 'probe'
        self.last_failure = None
        self.closed = False
        self.smoke = False
        self.snapshot = None
        self._view = derive_launcher_view(None)
        self._pending_auto_open = False
        self._auto_expanded_abnormal = False
        self._pin_feedback_key = None
        self._pin_feedback_after = None
        self._pair_expiry_after = None
        self.pairing_window = None
        self._pair_canvas = None
        self._pair_expiry_label = None
        self._pair_qr_size = 0
        self._pump_after = None
        self._section_expanded = {'lan': True, 'status': False,
                                  'advanced': False, 'log': False}
        self._wrap_labels = []
        self._scale = 1.0
        self._pad = 22
        self.queue = queue.Queue()
        self._build()
        self.set_language(self.language, persist=False, refresh=False)
        self._pump()
        self.refresh()

    # -- layout -----------------------------------------------------------
    def _build(self):
        import tkinter as tk
        from tkinter import ttk
        import tkinter.font as tkfont
        self.tk = tk
        root = self.root
        root.title(self._t('{product} 启动器', product=PRODUCT_NAME))
        icon_path = PROJECT_ROOT.joinpath(*APP_ICON_PARTS)
        if icon_path.is_file():
            try:
                root.iconbitmap(str(icon_path))
            except Exception:
                pass
        try:
            scaling = float(root.tk.call('tk', 'scaling'))
        except Exception:
            scaling = 1.333333
        scale = max(1.0, scaling / 1.333333)
        self._scale = scale
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        width = max(int(round(480 * scale)), min(int(round(560 * scale)),
                                                    int(round(520 * scale))))
        height = max(int(round(400 * scale)), min(int(round(500 * scale)),
                                                   int(round(450 * scale))))
        width = min(width, max(int(round(360 * scale)), screen_w - int(round(40 * scale))))
        height = min(height, max(int(round(320 * scale)), screen_h - int(round(80 * scale))))
        root.geometry('%dx%d' % (width, height))
        min_w = min(int(round(480 * scale)),
                    max(int(round(360 * scale)), screen_w - int(round(40 * scale))))
        min_h = min(int(round(400 * scale)),
                    max(int(round(300 * scale)), screen_h - int(round(100 * scale))))
        root.minsize(min_w, min_h)
        root.resizable(True, True)
        self._pad = max(16, int(round(22 * scale)))
        self._initial_width = width

        style = ttk.Style(root)
        try:
            style.theme_use('clam')
        except Exception:
            pass
        background = '#11161d'
        panel = '#18212b'
        text = '#e7edf4'
        muted = '#95a3b4'
        root.configure(bg=background)
        primary_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=14, weight='bold')
        secondary_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=10)
        section_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=10, weight='bold')
        title_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=16, weight='bold')
        status_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=12, weight='bold')
        body_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=10)
        muted_font = tkfont.Font(root=root, family='Microsoft YaHei UI', size=9)
        primary_pad_y = max(8, int(round((64 * scale - primary_font.metrics('linespace') - 4) / 2)))
        secondary_pad_y = max(7, int(round((48 * scale - secondary_font.metrics('linespace') - 4) / 2)))
        section_pad_y = max(7, int(round((48 * scale - section_font.metrics('linespace') - 4) / 2)))
        pad_x_primary = max(14, int(round(18 * scale)))
        pad_x_secondary = max(10, int(round(14 * scale)))
        pad_x_section = max(8, int(round(12 * scale)))

        style.configure('TFrame', background=background)
        style.configure('Panel.TFrame', background=panel)
        style.configure('TLabel', background=background, foreground=text, font=body_font)
        style.configure('Panel.TLabel', background=panel, foreground=text, font=body_font)
        style.configure('Title.TLabel', background=background, foreground=text, font=title_font)
        style.configure('Status.TLabel', background=background, foreground=text, font=status_font)
        style.configure('Muted.TLabel', background=background, foreground=muted, font=muted_font)
        style.configure('PanelMuted.TLabel', background=panel, foreground=muted, font=muted_font)
        style.configure('Panel.TCheckbutton', background=panel, foreground=text, font=muted_font)
        style.configure('Primary.TButton', font=primary_font,
                        padding=(pad_x_primary, primary_pad_y),
                        background='#2563eb', foreground='#ffffff', borderwidth=0)
        style.map('Primary.TButton',
                  background=[('disabled', '#334155'), ('active', '#1d4ed8')],
                  foreground=[('disabled', '#94a3b8')])
        style.configure('Secondary.TButton', font=secondary_font,
                        padding=(pad_x_secondary, secondary_pad_y),
                        background=panel, foreground=text)
        style.map('Secondary.TButton',
                  background=[('disabled', '#141b23'), ('active', '#243342')],
                  foreground=[('disabled', '#64748b')])
        style.configure('Section.TButton', font=section_font,
                        padding=(pad_x_section, section_pad_y),
                        anchor='w', background=panel, foreground=text)
        style.map('Section.TButton',
                  background=[('active', '#22303f')],
                  foreground=[('disabled', '#64748b')])

        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(5, weight=1)

        header = ttk.Frame(root, padding=(self._pad, self._pad, self._pad, int(round(4 * scale))))
        header.grid(row=0, column=0, sticky='ew')
        ttk.Label(header, text=PRODUCT_NAME, style='Title.TLabel').pack(side='left')
        self.language_var = tk.StringVar(value=UI_LANGUAGE_NAMES[self.language])
        self.language_combo = ttk.Combobox(
            header, textvariable=self.language_var,
            values=tuple(UI_LANGUAGE_NAMES[code] for code in ('zh-CN', 'zh-TW', 'en')),
            state='readonly', width=9)
        self.language_combo.pack(side='right')
        self.language_combo.bind('<<ComboboxSelected>>', self._on_language_selected)

        self.status_label = ttk.Label(root, text='● 正在检查…', style='Status.TLabel')
        self.status_label.grid(row=1, column=0, sticky='w', padx=self._pad,
                               pady=(int(round(4 * scale)), int(round(8 * scale))))

        self.primary_button = ttk.Button(root, text='', style='Primary.TButton',
                                         command=self._on_primary)
        self.primary_button.grid(row=2, column=0, sticky='ew', padx=self._pad)

        self.note = ttk.Label(root, text='', style='Muted.TLabel', justify='left')
        self.note.grid(row=3, column=0, sticky='ew', padx=self._pad,
                       pady=(int(round(8 * scale)), int(round(8 * scale))))
        self._wrap_labels.append((self.note, 2 * self._pad))

        pin_frame = ttk.Frame(root, padding=(self._pad, 0, self._pad, int(round(8 * scale))))
        pin_frame.grid(row=4, column=0, sticky='ew')
        ttk.Label(pin_frame, text='连接短码', style='Muted.TLabel').grid(row=0, column=0, sticky='w')
        self.pin_visible = tk.BooleanVar(value=False)
        self.pin_label = ttk.Label(pin_frame, text='••••••', style='TLabel', width=8)
        self.pin_label.grid(row=0, column=1, sticky='w', padx=(int(round(10 * scale)), int(round(6 * scale))))
        self.pin_toggle = ttk.Checkbutton(
            pin_frame, text='显示', variable=self.pin_visible,
            command=self.render_pin, style='Panel.TCheckbutton')
        self.pin_toggle.grid(row=0, column=2, sticky='w', padx=(0, int(round(6 * scale))))
        self.pin_copy = ttk.Button(pin_frame, text='复制短码',
                                   command=self.copy_short_code, style='Secondary.TButton')
        self.pin_copy.grid(row=0, column=3, sticky='w')
        self.pin_feedback = ttk.Label(pin_frame, text='', style='TLabel', foreground='#74d68b')
        self.pin_feedback.grid(row=0, column=4, sticky='w', padx=(int(round(8 * scale)), 0))

        scroll_wrap = ttk.Frame(root, padding=(0, 0, 0, self._pad))
        scroll_wrap.grid(row=5, column=0, sticky='nsew')
        scroll_wrap.grid_rowconfigure(0, weight=1)
        scroll_wrap.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(scroll_wrap, bg=background, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(scroll_wrap, orient='vertical',
                                       command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.scrollbar.grid(row=0, column=1, sticky='ns')
        self.folds_frame = ttk.Frame(self.canvas, style='TFrame')
        self._folds_window = self.canvas.create_window((0, 0), window=self.folds_frame, anchor='nw')
        self.folds_frame.bind('<Configure>', self._on_folds_configure)
        self.canvas.bind('<Configure>', self._on_canvas_configure)

        self.section_headers = {}
        self.section_contents = {}

        self.section_wraps = {}

        def make_section(name):
            wrap = ttk.Frame(self.folds_frame, style='TFrame')
            wrap.pack(fill='x', padx=self._pad, pady=(int(round(4 * scale)), 0))
            button = ttk.Button(wrap, text='', style='Section.TButton',
                                command=lambda n=name: self._toggle_section(n))
            button.pack(fill='x')
            content = ttk.Frame(wrap, style='Panel.TFrame',
                                padding=(int(round(12 * scale)), int(round(8 * scale)),
                                         int(round(12 * scale)), int(round(10 * scale))))
            self.section_wraps[name] = wrap
            self.section_headers[name] = button
            self.section_contents[name] = content
            if self._section_expanded.get(name):
                content.pack(fill='x', pady=(0, int(round(4 * scale))))
            return content

        lan_content = make_section('lan')
        self.allow_lan_var = tk.BooleanVar(
            value=bool(getattr(self.backend, 'allow_lan', False)))
        self.allow_lan_toggle = ttk.Checkbutton(
            lan_content, text='允许同一局域网设备连接',
            variable=self.allow_lan_var, command=self._on_lan_toggled,
            style='Panel.TCheckbutton')
        self.allow_lan_toggle.pack(anchor='w')
        self.pair_button = ttk.Button(lan_content, text='显示手机配对二维码',
                                      command=self.show_pairing_qr,
                                      style='Secondary.TButton')
        self.pair_button.pack(anchor='w', pady=(int(round(6 * scale)), 0))
        self.lan_hint = ttk.Label(
            lan_content,
            text='默认仅本机访问（127.0.0.1）。开启后，同一局域网内的手机可通过一次性二维码临时连接；Windows 防火墙需由用户另行允许，启动器不会自动修改防火墙。',
            style='PanelMuted.TLabel', justify='left')
        self.lan_hint.pack(fill='x', pady=(int(round(6 * scale)), 0))
        self._wrap_labels.append((self.lan_hint, 2 * self._pad + int(round(48 * scale))))

        status_content = make_section('status')
        self.status_labels = {}
        details_rows = (('sharpcap', 'SharpCap'), ('bridge', 'Bridge'), ('gateway', 'Gateway'))
        status_content.grid_columnconfigure(1, weight=1)
        for row, (key, label) in enumerate(details_rows):
            ttk.Label(status_content, text=label + ':', style='Panel.TLabel',
                      width=9).grid(row=row, column=0, sticky='nw', pady=2)
            value = ttk.Label(status_content, text='正在检查…', style='Panel.TLabel',
                              justify='left')
            value.grid(row=row, column=1, sticky='w', pady=2)
            self.status_labels[key] = value
            self._wrap_labels.append((value, 2 * self._pad + int(round(150 * scale))))
        self.details_label = ttk.Label(status_content, text='', style='PanelMuted.TLabel',
                                       justify='left')
        self.details_label.grid(row=len(details_rows), column=0, columnspan=2,
                                sticky='w', pady=(int(round(6 * scale)), 0))
        self._wrap_labels.append((self.details_label, 2 * self._pad + int(round(52 * scale))))
        self.refresh_button = ttk.Button(status_content, text='刷新状态',
                                         command=self._on_refresh_clicked, style='Secondary.TButton')
        self.refresh_button.grid(row=len(details_rows) + 1, column=0, columnspan=2,
                                 sticky='w', pady=(int(round(8 * scale)), 0))

        advanced_content = make_section('advanced')
        self.start_gateway_button = ttk.Button(advanced_content, text='启动 Gateway',
                                               command=self.start_gateway,
                                               style='Secondary.TButton')
        self.start_gateway_button.pack(anchor='w')
        self.observing_button = None
        if launcher_features(self.backend).get('observing'):
            self.observing_button = ttk.Button(advanced_content, text='打开观测页',
                                               command=self.open_observing_page,
                                               style='Secondary.TButton')
            self.observing_button.pack(anchor='w', pady=(int(round(8 * scale)), 0))
        ttk.Separator(advanced_content, orient='horizontal').pack(
            fill='x', pady=(int(round(12 * scale)), int(round(8 * scale))))
        self.stop_hint = ttk.Label(
            advanced_content,
            text='启动器关闭时会自动停止本启动器启动的 Gateway，也可手动停止；不会停止 SharpCap、相机或底座。底座停止请在控制页操作。',
            style='PanelMuted.TLabel', justify='left')
        self.stop_hint.pack(fill='x')
        self._wrap_labels.append((self.stop_hint, 2 * self._pad + int(round(48 * scale))))
        self.stop_button = ttk.Button(advanced_content,
                                      text='停止本启动器启动的 Gateway',
                                      command=self.stop_gateway, style='Secondary.TButton')
        self.stop_button.pack(anchor='w', pady=(int(round(6 * scale)), 0))

        log_content = make_section('log')
        self.log_box = tk.Text(log_content, height=8, bg='#0f141a', fg=text,
                               insertbackground=text, relief='flat',
                               font=('Consolas', 9), wrap='word')
        self.log_box.pack(fill='both', expand=True)
        self.log_box.configure(state='disabled')
        log_tools = ttk.Frame(log_content, style='Panel.TFrame')
        log_tools.pack(fill='x', pady=(int(round(8 * scale)), 0))
        self.logs_button = ttk.Button(log_tools, text='打开日志目录',
                                      command=self.open_logs, style='Secondary.TButton')
        self.logs_button.pack(side='left')

        root.bind('<Configure>', self._on_root_configure, add='+')
        root.bind_all('<MouseWheel>', self._on_mousewheel, add='+')
        root.protocol('WM_DELETE_WINDOW', self.on_close)

    def _on_canvas_configure(self, event=None):
        width = event.width if event is not None else self.canvas.winfo_width()
        try:
            self.canvas.itemconfigure(self._folds_window, width=max(1, width))
        except Exception:
            pass

    def _on_folds_configure(self, event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        except Exception:
            pass

    def _on_mousewheel(self, event):
        try:
            delta = event.delta
            if abs(delta) >= 120:
                units = -int(delta / 120)
            else:
                units = -1 if delta > 0 else 1
            self.canvas.yview_scroll(units, 'units')
        except Exception:
            pass

    def _on_root_configure(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        width = event.width if event is not None else self.root.winfo_width()
        if width <= 1:
            width = self._initial_width
        for label, margin in self._wrap_labels:
            try:
                label.configure(wraplength=max(160, int(width - margin)))
            except Exception:
                pass

    def _toggle_section(self, name, force=None):
        content = self.section_contents.get(name)
        if content is None:
            return
        expanded = (not self._section_expanded[name]) if force is None else bool(force)
        if expanded == self._section_expanded[name]:
            self._update_section_headers()
            return
        try:
            current_size = (self.root.winfo_width(), self.root.winfo_height())
        except Exception:
            current_size = (0, 0)
        self._section_expanded[name] = expanded
        if expanded:
            content.pack(fill='x', pady=(0, int(round(4 * self._scale))))
        else:
            content.pack_forget()
        self._update_section_headers()
        try:
            self.root.update_idletasks()
            if current_size[0] > 100 and current_size[1] > 100:
                self.root.geometry('%dx%d' % current_size)
        except Exception:
            pass
        self._on_folds_configure()

    def _update_section_headers(self):
        for name, key in self.SECTION_TITLES.items():
            button = self.section_headers.get(name)
            if button is None:
                continue
            arrow = '▾' if self._section_expanded.get(name) else '▸'
            button.configure(text='%s %s' % (arrow, self._t(key)))

    # -- language and pin -------------------------------------------------
    def _t(self, key, **variables):
        return translate(self.language, key, **variables)

    def _on_language_selected(self, event=None):
        selected = self.language_var.get()
        for code, name in UI_LANGUAGE_NAMES.items():
            if name == selected:
                self.set_language(code, persist=True)
                return

    def _translate_static(self):
        def visit(widget):
            try:
                current = widget.cget('text')
            except Exception:
                current = None
            if widget not in self._static_originals:
                if current and has_ui_key(current):
                    self._static_originals[widget] = current
            if widget in self._static_originals:
                try:
                    widget.configure(text=self._t(self._static_originals[widget]))
                except Exception:
                    pass
            try:
                children = widget.winfo_children()
            except Exception:
                children = []
            for child in children:
                visit(child)
        visit(self.root)
        try:
            self.root.title(self._t('{product} 启动器', product=PRODUCT_NAME))
        except Exception:
            pass

    def set_language(self, code, persist=True, refresh=True):
        code = normalize_ui_language(code)
        self.language = code
        try:
            self.backend.language = code
        except Exception:
            pass
        if persist:
            try:
                save_ui_language(code)
            except Exception as error:
                self.log_key('保存界面语言失败：{error}', error=type(error).__name__)
        try:
            self.language_var.set(UI_LANGUAGE_NAMES[code])
        except Exception:
            pass
        self._translate_static()
        self._update_section_headers()
        if self._pin_feedback_key:
            try:
                self.pin_feedback.configure(text=self._t(self._pin_feedback_key))
            except Exception:
                pass
        self.render_pin()
        self._redraw_log()
        if refresh and self.snapshot is not None:
            self._render_probe(self.snapshot, log=False, settle=False)
            self._apply_view()
        else:
            self._apply_view()

    def render_pin(self):
        if not getattr(self, 'pin_label', None):
            return
        if not self.short_code:
            self.pin_label.configure(text=self._t('不可用'))
        else:
            self.pin_label.configure(text=self.short_code if self.pin_visible.get() else '••••••')
        self._update_pin_states()

    def _update_pin_states(self):
        state = 'normal' if self.short_code else 'disabled'
        for widget in (getattr(self, 'pin_toggle', None), getattr(self, 'pin_copy', None)):
            if widget is None:
                continue
            try:
                widget.configure(state=state)
            except Exception:
                pass

    def _clear_pin_feedback(self):
        self._pin_feedback_after = None
        self._pin_feedback_key = None
        if not self.closed and getattr(self, 'pin_feedback', None):
            try:
                self.pin_feedback.configure(text='')
            except Exception:
                pass

    def _show_pin_feedback(self, key):
        self._pin_feedback_key = key
        try:
            self.pin_feedback.configure(text=self._t(key))
        except Exception:
            pass
        if self._pin_feedback_after is not None:
            try:
                self.root.after_cancel(self._pin_feedback_after)
            except Exception:
                pass
        try:
            self._pin_feedback_after = self.root.after(2000, self._clear_pin_feedback)
        except Exception:
            self._pin_feedback_after = None

    def copy_short_code(self):
        if not self.short_code:
            self.log_key('页面短码不可用（token 未读取）。')
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.short_code)
            self._show_pin_feedback('已复制')
            self.log_key('已复制')
        except Exception:
            self.log_key('复制页面短码失败。')

    # -- log --------------------------------------------------------------
    def _log_text(self, entry):
        if entry.get('key') is not None:
            return self._t(entry['key'], **entry.get('variables', {}))
        return entry.get('message', '')

    def _insert_log_line(self, stamp, text):
        self.log_box.configure(state='normal')
        self.log_box.insert('end', '[%s] %s\n' % (stamp, text))
        self.log_box.see('end')
        self.log_box.configure(state='disabled')

    def _redraw_log(self):
        if not getattr(self, 'log_box', None):
            return
        self.log_box.configure(state='normal')
        self.log_box.delete('1.0', 'end')
        for entry in self._log_entries:
            self.log_box.insert('end', '[%s] %s\n' % (
                entry.get('stamp', ''), self._log_text(entry)))
        self.log_box.see('end')
        self.log_box.configure(state='disabled')

    def log(self, message):
        stamp = time.strftime('%H:%M:%S')
        self._log_entries.append({'stamp': stamp, 'message': message})
        self._insert_log_line(stamp, message)

    def log_key(self, key, **variables):
        stamp = time.strftime('%H:%M:%S')
        entry = {'stamp': stamp, 'key': key, 'variables': variables}
        self._log_entries.append(entry)
        self._insert_log_line(stamp, self._log_text(entry))

    # -- state rendering --------------------------------------------------
    TONE_COLORS = {'ok': '#74d68b', 'warn': '#f0b45a', 'error': '#ef7b7b',
                   'muted': '#95a3b4', 'busy': '#93c5fd'}

    def _apply_view(self):
        view = derive_launcher_view(self.snapshot, busy=self.busy,
                                    busy_kind=self.busy_kind,
                                    last_failure=self.last_failure)
        self._view = view
        status_key = view.get('status_key') or '正在检查…'
        tone = view.get('status_tone') or 'muted'
        try:
            self.status_label.configure(
                text='● ' + self._t(status_key),
                foreground=self.TONE_COLORS.get(tone, '#e7edf4'))
        except Exception:
            pass
        try:
            self.primary_button.configure(text=self._t(view.get('button_key') or '检查中…'))
        except Exception:
            pass
        note = ''
        key = view.get('note_key')
        if key:
            variables = dict(view.get('note_vars') or {})
            if '{path}' in key:
                variables.setdefault('path', str(getattr(self.backend, 'sharpcap_script', '')))
            if '{port}' in key:
                variables.setdefault('port', getattr(self.backend, 'port', '?'))
            note = self._t(key, **variables)
        try:
            self.note.configure(text=note)
        except Exception:
            pass
        if view.get('abnormal') and not self.busy and not self._auto_expanded_abnormal:
            self._auto_expanded_abnormal = True
            if not self._section_expanded.get('status'):
                self._toggle_section('status', force=True)
        self._update_control_states()

    def _update_control_states(self):
        busy = self.busy
        try:
            self.primary_button.configure(
                state='normal' if (self._view.get('enabled') and not busy) else 'disabled')
        except Exception:
            pass
        snapshot = self.snapshot or {}
        gateway = snapshot.get('gateway') or {}
        if getattr(self, 'refresh_button', None) is not None:
            self.refresh_button.configure(state='disabled' if busy else 'normal')
        if getattr(self, 'start_gateway_button', None) is not None:
            can_start = (not busy and bool(snapshot.get('token_available')) and
                         not gateway.get('occupied_by_other') and
                         not gateway.get('health_ok'))
            self.start_gateway_button.configure(state='normal' if can_start else 'disabled')
        if getattr(self, 'allow_lan_toggle', None) is not None:
            self.allow_lan_toggle.configure(state='disabled' if busy else 'normal')
        if getattr(self, 'pair_button', None) is not None:
            self.pair_button.configure(
                state='normal' if (not busy and gateway.get('health_ok') and
                                   gateway.get('lan_enabled')) else 'disabled')
        if getattr(self, 'observing_button', None) is not None:
            self.observing_button.configure(
                state='normal' if (not busy and gateway.get('health_ok')) else 'disabled')
        if getattr(self, 'stop_button', None) is not None:
            self.stop_button.configure(
                state='normal' if (not busy and gateway.get('owned')) else 'disabled')
        if getattr(self, 'logs_button', None) is not None:
            self.logs_button.configure(state='normal')
        self._update_pin_states()

    def set_busy(self, busy, message='', kind=None):
        self.busy = bool(busy)
        if busy and kind:
            self.busy_kind = kind
        self._apply_view()

    def _run(self, function, callback):
        def worker():
            try:
                result = function()
            except Exception as error:
                result = {'ok': False, 'action': 'exception',
                          'message': self._t('操作失败：{type}', type=type(error).__name__)}
            if not self.closed:
                self.queue.put((callback, result))
        threading.Thread(target=worker, daemon=True).start()

    def _pump(self):
        while True:
            try:
                callback, result = self.queue.get_nowait()
            except queue.Empty:
                break
            if not self.closed:
                callback(result)
        if not self.closed:
            self._language_poll_counter += 1
            if self._language_poll_counter >= 15:
                self._language_poll_counter = 0
                try:
                    shared = load_ui_language()
                except Exception:
                    shared = self.language
                if shared != self.language:
                    self.set_language(shared, persist=False)
            self._pump_after = self.root.after(100, self._pump)

    def _on_refresh_clicked(self):
        self.refresh(clear_failure=True)

    def refresh(self, clear_failure=False):
        if self.busy:
            return
        if clear_failure:
            self.last_failure = None
        self.set_busy(True, '正在检查 SharpCap、Bridge 和 Gateway…', kind='probe')
        self._run(self.backend.probe, self._on_probe)

    def _on_probe(self, snapshot):
        if snapshot.get('action') == 'exception':
            message = snapshot.get('message', self._t('检查失败'))
            self.log(message)
            self.last_failure = {'action': 'exception', 'retry_action': 'refresh'}
            self.snapshot = None
            self.set_busy(False)
            return
        self.snapshot = snapshot
        self._render_probe(snapshot)

    def _render_probe(self, snapshot, log=True, settle=True):
        sharpcap = snapshot.get('sharpcap') or {}
        bridge = snapshot.get('bridge') or {}
        gateway = snapshot.get('gateway') or {}
        if sharpcap.get('running'):
            pids = ', '.join(str(p['pid']) for p in sharpcap.get('processes') or [])
            self.status_labels['sharpcap'].configure(
                text=self._t('运行中（PID {pids}）', pids=pids), foreground='#74d68b')
        else:
            self.status_labels['sharpcap'].configure(
                text=self._t('未检测到 SharpCap 进程'), foreground='#f0b45a')
        if bridge.get('ping_ok'):
            text = self._t('在线 · ping 正常（protocol {protocol}）',
                           protocol=bridge.get('protocol') or '?')
            color = '#74d68b'
        elif bridge.get('reachable'):
            text = self._t('端口已监听，但 ping 失败（{error}）',
                           error=bridge.get('error') or 'unknown')
            color = '#f0b45a'
        else:
            text = self._t('未连接（{error}）',
                           error=bridge.get('error') or self._t('端口未监听'))
            color = '#ef7b7b'
        self.status_labels['bridge'].configure(text=text, foreground=color)

        if gateway.get('health_ok'):
            text = self._t('运行中 · PID {pid} · build {build}',
                           pid=gateway.get('pid') or '?', build=gateway.get('build') or '?')
            if not gateway.get('build_matches'):
                text += self._t(' · 版本不匹配（期望 {expected}）',
                                expected=gateway.get('expected_build') or '?')
            if gateway.get('owned'):
                text += self._t(' · 由本启动器启动')
            color = '#74d68b' if gateway.get('build_matches') else '#f0b45a'
        elif gateway.get('occupied_by_other'):
            text = self._t('端口 {port} 被其它程序占用', port=self.backend.port)
            color = '#ef7b7b'
        else:
            text = self._t('未运行')
            color = '#95a3b4'
        if gateway.get('health_ok') and gateway.get('lan_enabled'):
            text += self._t(' · 局域网已开启')
        self.status_labels['gateway'].configure(text=text, foreground=color)
        if getattr(self, 'allow_lan_var', None) is not None:
            if gateway.get('health_ok'):
                self.allow_lan_var.set(bool(gateway.get('lan_enabled')))
            else:
                self.allow_lan_var.set(bool(getattr(self.backend, 'allow_lan', False)))
        try:
            expected = gateway.get('expected_build') or getattr(self.backend, 'expected_build', '?') or '?'
            current = gateway.get('build') or '—'
            self.details_label.configure(text=self._t(
                '版本：Gateway 期望 {expected} · 当前 {build}\n路径：{root}\nSharpCap 脚本：{script}',
                expected=expected, build=current,
                root=str(getattr(self.backend, 'root', '')),
                script=str(getattr(self.backend, 'sharpcap_script', ''))))
        except Exception:
            pass
        if log:
            self.log_key('状态刷新：SharpCap={sharpcap} Bridge={bridge} Gateway={gateway}',
                         sharpcap='up' if sharpcap.get('running') else 'down',
                         bridge='ok' if bridge.get('ping_ok') else 'down',
                         gateway=(gateway.get('build') or 'down') if gateway.get('health_ok') else 'down')
        if settle:
            self.set_busy(False)

    def _on_primary(self):
        action = (self._view or {}).get('action')
        if action == 'start_all':
            self.start_all()
        elif action == 'start_gateway':
            self.start_gateway()
        elif action == 'open_page':
            self.open_page()
        elif action == 'show_guidance':
            self._toggle_section('status', force=True)
        elif action == 'refresh':
            self.refresh(clear_failure=True)

    def start_all(self):
        if self.busy:
            return
        self.last_failure = None
        self._pending_auto_open = True
        self.set_busy(True, '正在启动 SharpCap、加载 Bridge 并启动 Gateway…', kind='start_all')
        self.log_key('请求一键启动：SharpCap（/runscript）→ Bridge → Gateway。')
        self._run(self.backend.start_all, self._on_start_all)

    def _on_start_all(self, result):
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        else:
            self.log_key('一键启动完成')
        if result.get('ok'):
            self.last_failure = None
            self.set_busy(False, result.get('message', ''))
            self.refresh()
            if self._pending_auto_open:
                self._pending_auto_open = False
                url = self.backend.page_url()
                self.log_key('打开控制页：{url}（短码/token 仍在页面内手动输入）', url=url)
                webbrowser.open(url)
            return
        if not self.smoke:
            from tkinter import messagebox
            messagebox.showwarning(self._t('一键启动未完成'),
                                   result.get('message', self._t('一键启动失败')))
        self._pending_auto_open = False
        if failure_is_retryable(result):
            self.last_failure = {'action': result.get('action') or '',
                                 'retry_action': 'start_all'}
        else:
            self.last_failure = None
        self.set_busy(False, result.get('message', ''))
        self.refresh()

    def start_gateway(self):
        if self.busy:
            return
        self.last_failure = None
        self.set_busy(True, '正在启动/复用 Gateway…', kind='start_gateway')
        self.log_key('请求启动或复用 Gateway。')
        self._run(self.backend.start_gateway,
                  lambda result: self._on_action(result, retry_action='start_gateway'))

    def stop_gateway(self):
        if self.busy:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('owned'):
            self.log_key('未停止：当前 Gateway 不是本启动器启动的。')
            return
        if not self.smoke:
            from tkinter import messagebox
            if not messagebox.askyesno(
                    self._t('停止 Gateway'),
                    self._t('停止本启动器启动的 Gateway (PID {pid})？\n不会结束 SharpCap，也不会改变相机或底座。',
                            pid=gateway.get('pid') or '?')):
                return
        self.set_busy(True, '正在停止本启动器启动的 Gateway…', kind='stop')
        self._run(self.backend.stop_owned_gateway,
                  lambda result: self._on_action(result, retry_action=None))

    def _on_action(self, result, retry_action=None):
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        else:
            self.log_key('操作完成')
        if result.get('action') == 'exited' and result.get('log_tail'):
            self.log_key('Gateway 日志末尾：\n{tail}', tail=result['log_tail'])
        if (not self.smoke and result.get('action') in
                ('spawn_failed', 'exited', 'identity_mismatch')):
            from tkinter import messagebox
            messagebox.showerror(self._t('Gateway 操作失败'),
                                 result.get('message', self._t('操作失败')))
        if result.get('ok'):
            self.last_failure = None
        elif retry_action and failure_is_retryable(result):
            self.last_failure = {'action': result.get('action') or '',
                                 'retry_action': retry_action}
        self.set_busy(False, result.get('message', ''))
        self.refresh()

    def _on_lan_toggled(self):
        if self.busy:
            self.allow_lan_var.set(bool(getattr(self.backend, 'allow_lan', False)))
            return
        desired = bool(self.allow_lan_var.get())
        self.set_busy(True, '正在应用局域网访问设置…', kind='lan')
        self.log_key('正在应用局域网访问设置…')
        self._run(lambda: self.backend.set_allow_lan(desired), self._on_lan_result)

    def _on_lan_result(self, result):
        message = result.get('message') or result.get('action')
        if message:
            self.log(message)
        if not result.get('ok') and not self.smoke:
            from tkinter import messagebox
            messagebox.showwarning(self._t('局域网访问设置'),
                                   message or self._t('操作失败'))
        self.set_busy(False, result.get('message', ''))
        self.refresh()

    def show_pairing_qr(self):
        if self.busy:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            if not self.smoke:
                from tkinter import messagebox
                messagebox.showwarning(self._t('配对二维码'),
                                       self._t('Gateway 未运行；请先启动 Gateway。'))
            return
        if not gateway.get('lan_enabled'):
            if not self.smoke:
                from tkinter import messagebox
                messagebox.showwarning(self._t('配对二维码'),
                                       self._t('请先开启“允许同一局域网设备连接”，再显示配对二维码。'))
            return
        self.set_busy(True, '正在生成配对二维码…', kind='pair')
        self.log_key('正在生成配对二维码…')
        self._run(self.backend.create_pairing_link, self._on_pairing_link)

    def refresh_pairing_qr(self):
        if self.busy:
            return
        self.set_busy(True, '正在生成配对二维码…', kind='pair')
        self.log_key('正在生成配对二维码…')
        self._run(self.backend.create_pairing_link, self._on_pairing_link)

    def _on_pairing_link(self, result):
        message = result.get('message') or result.get('action')
        if message and not result.get('ok'):
            self.log(message)
        self.set_busy(False, result.get('message', ''))
        if not result.get('ok'):
            if not self.smoke:
                from tkinter import messagebox
                messagebox.showwarning(self._t('配对二维码'),
                                       result.get('message') or self._t('操作失败'))
            return
        try:
            expires_in = max(1, int(result.get('expires_in') or 600))
        except (TypeError, ValueError):
            expires_in = 600
        self.log_key('已生成一次性配对二维码（{minutes} 分钟内有效）；长期 token 未放入二维码。',
                     minutes=max(1, int(round(expires_in / 60.0))))
        self._open_pairing_dialog(result.get('url'), expires_in)

    def _cancel_pair_timer(self):
        handle = getattr(self, '_pair_expiry_after', None)
        if handle:
            try:
                self.root.after_cancel(handle)
            except Exception:
                pass
        self._pair_expiry_after = None

    def _close_pairing_dialog(self):
        self._cancel_pair_timer()
        win = getattr(self, 'pairing_window', None)
        self.pairing_window = None
        self._pair_canvas = None
        self._pair_expiry_label = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _mark_pairing_expired(self):
        self._pair_expiry_after = None
        if getattr(self, 'pairing_window', None) is None:
            return
        try:
            if not self.pairing_window.winfo_exists():
                return
            if self._pair_canvas is not None:
                self._pair_canvas.delete('all')
                size = self._pair_qr_size or 240
                self._pair_canvas.create_text(
                    size / 2.0, size / 2.0, text=self._t('已过期'),
                    fill='#11161d', font=('Microsoft YaHei UI', 14, 'bold'))
            if self._pair_expiry_label is not None:
                self._pair_expiry_label.configure(
                    text=self._t('二维码已过期，请点击“刷新二维码”。'))
        except Exception:
            pass

    def _build_pairing_dialog(self):
        import tkinter as tk
        from tkinter import ttk
        win = tk.Toplevel(self.root)
        win.title(self._t('手机扫码配对'))
        win.transient(self.root)
        win.configure(bg='#11161d')
        win.resizable(False, False)
        frame = ttk.Frame(win, padding=int(round(18 * self._scale)))
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text=self._t('用手机相机扫描二维码'),
                  style='Title.TLabel').pack(anchor='w')
        canvas = tk.Canvas(frame, bg='#ffffff', highlightthickness=0, bd=0)
        canvas.pack(pady=(int(round(12 * self._scale)), int(round(12 * self._scale))))
        ttk.Label(
            frame,
            text=self._t('1. 手机与这台电脑连接同一个 Wi-Fi 或局域网。\n2. 用手机相机扫描二维码并打开链接，页面会自动完成临时配对。\n3. 配对码只能使用一次，过期后请点“刷新二维码”。'),
            style='Muted.TLabel', justify='left').pack(anchor='w')
        expiry_label = ttk.Label(frame, text='', style='Status.TLabel')
        expiry_label.pack(anchor='w', pady=(int(round(8 * self._scale)), 0))
        ttk.Label(
            frame,
            text=self._t('如果手机打不开页面：请确认手机和电脑在同一局域网，并在 Windows 防火墙中允许 Python / TouchUI 在专用网络访问该端口；启动器不会自动修改防火墙。'),
            style='Muted.TLabel', justify='left',
            wraplength=int(round(340 * self._scale))).pack(
                anchor='w', pady=(int(round(8 * self._scale)), 0))
        buttons = ttk.Frame(frame, style='TFrame')
        buttons.pack(fill='x', pady=(int(round(14 * self._scale)), 0))
        ttk.Button(buttons, text=self._t('刷新二维码'),
                   command=self.refresh_pairing_qr,
                   style='Secondary.TButton').pack(side='left')
        ttk.Button(buttons, text=self._t('关闭'),
                   command=self._close_pairing_dialog,
                   style='Secondary.TButton').pack(side='right')
        win.protocol('WM_DELETE_WINDOW', self._close_pairing_dialog)
        self.pairing_window = win
        self._pair_canvas = canvas
        self._pair_expiry_label = expiry_label

    def _draw_pairing_qr(self, url):
        from bridge.qr_code import qr_matrix
        matrix = qr_matrix(url)
        canvas = self._pair_canvas
        canvas.delete('all')
        count = len(matrix)
        quiet = 4
        total = count + quiet * 2
        cell = max(2, int(280 // total))
        size = cell * total
        self._pair_qr_size = size
        canvas.configure(width=size, height=size)
        for y, row in enumerate(matrix):
            for x, value in enumerate(row):
                if value:
                    x0 = (quiet + x) * cell
                    y0 = (quiet + y) * cell
                    canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                            fill='#000000', outline='')

    def _open_pairing_dialog(self, url, expires_in, allow_refresh=True):
        if not url:
            return
        try:
            if self.pairing_window is not None and not self.pairing_window.winfo_exists():
                self._close_pairing_dialog()
            if self.pairing_window is None:
                self._build_pairing_dialog()
            self._cancel_pair_timer()
            self._draw_pairing_qr(url)
            minutes = max(1, int(round(expires_in / 60.0)))
            self._pair_expiry_label.configure(
                text=self._t('二维码 {minutes} 分钟内有效（一次性临时配对，不是长期 token）',
                             minutes=minutes))
            self.pairing_window.update_idletasks()
            self.pairing_window.lift()
            if allow_refresh:
                self._pair_expiry_after = self.root.after(
                    int(expires_in * 1000), self._mark_pairing_expired)
        except Exception as error:
            self.log_key('无法显示配对二维码：{type}', type=type(error).__name__)

    def open_page(self):
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            from tkinter import messagebox
            messagebox.showwarning(self._t('控制页不可用'),
                                   self._t('Gateway 未运行或健康检查失败。'))
            return
        url = self.backend.page_url()
        self.log_key('打开控制页：{url}（token 仍在页面内手动输入）', url=url)
        webbrowser.open(url)

    def open_observing_page(self):
        if not launcher_features(self.backend).get('observing'):
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            from tkinter import messagebox
            messagebox.showwarning(self._t('观测页不可用'),
                                   self._t('Gateway 未运行或健康检查失败。'))
            return
        url = self.backend.observing_page_url()
        self.log_key('打开观测页：{url}（token 仍在页面内手动输入）', url=url)
        webbrowser.open(url)

    def open_logs(self):
        directory = self.backend.root / 'artifacts'
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.log_key('打开日志目录：{path}', path=directory)
        if os.name == 'nt':
            os.startfile(str(directory))
        else:
            webbrowser.open(directory.as_uri())

    def _cancel_callbacks(self):
        for attr in ('_pump_after', '_pin_feedback_after', '_pair_expiry_after'):
            handle = getattr(self, attr, None)
            if handle:
                try:
                    self.root.after_cancel(handle)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            self.root.unbind_all('<MouseWheel>')
        except Exception:
            pass

    def on_close(self):
        from tkinter import messagebox
        gateway = (self.snapshot or {}).get('gateway') or {}
        stop_result = None
        if gateway.get('owned'):
            try:
                stop_result = self.backend.stop_owned_gateway()
            except Exception as error:
                stop_result = {'ok': False, 'action': 'exception',
                               'message': self._t('操作失败：{type}', type=type(error).__name__)}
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
                else:
                    messagebox.showinfo(self._t('退出启动器'), notice)
            except Exception:
                pass
        self.log(notice)
        self.closed = True
        self._cancel_callbacks()
        self.root.destroy()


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
    """Drive the real Tk window on this host; no device commands."""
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
        step = {'step': name, 'busy': app.busy,
                'labels': {key: value.cget('text')
                           for key, value in app.status_labels.items()},
                'status': app.status_label.cget('text'),
                'note': app.note.cget('text'),
                'primary': {'text': app.primary_button.cget('text'),
                            'state': app.primary_button.cget('state'),
                            'action': (app._view or {}).get('action')},
                'buttons': {'start_gateway': app.start_gateway_button.cget('state'),
                            'stop': app.stop_button.cget('state'),
                            'observing': (app.observing_button.cget('state')
                                          if app.observing_button is not None else 'absent')},
                'sections': dict(app._section_expanded),
                'gateway': (app.snapshot or {}).get('gateway')}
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
            root.destroy()
        except Exception:
            pass

    def wait_idle(then, tries=80):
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
    root.after(2200, lambda: wait_idle(after_initial))
    root.mainloop()
    return 0 if results.get('ok') else 1


def main(argv=None):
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
    args = parser.parse_args(argv)
    language = load_ui_language()
    token, token_error = read_token(PROJECT_ROOT, language)
    backend = LauncherBackend(root=PROJECT_ROOT, host=args.host, port=args.port,
                              token=token, token_error=token_error, language=language)
    if args.self_test:
        return run_self_test(backend, args.json_out)
    if args.ui_smoke:
        return run_ui_smoke(backend, args.ui_smoke_out)
    import tkinter as tk
    root = tk.Tk()
    app = LauncherApp(root, backend)
    if args.start_all:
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
