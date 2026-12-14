#!/usr/bin/env python3
"""Lightweight Windows launcher for the SharpCap Bridge control and observing pages.

The launcher starts/reuses/stops the Gateway process, reports process, Bridge
and Gateway status, and can start SharpCap with the fixed Bridge script via
SharpCap's documented /runscript option for a one-click startup.  It does not
display video, control the camera or mount, embed a browser, change firewall
settings, or stop a process it did not create (including SharpCap).  The
default page is the no-image /control panel; the existing live-view /observing
page remains available unchanged.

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
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8080
BRIDGE_PORT = 8765
PREVIEW_FPS = 12.0
GATEWAY_MODULE = 'bridge.gateway'
TOKEN_PATH_PARTS = ('SharpCapBridge', 'token')
SHARPCAP_SCRIPT_PARTS = ('scripts', 'sharpcap_start.py')
SHARPCAP_RUNSCRIPT_TIMEOUT = 45.0


def _utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def read_expected_build(root=PROJECT_ROOT):
    """Read the build marker from the local source, never from a running process."""
    try:
        text = (Path(root) / 'bridge' / 'gateway.py').read_text(encoding='utf-8')
    except OSError:
        return None
    match = re.search(r"^GATEWAY_BUILD\s*=\s*'([^']+)'", text, re.MULTILINE)
    return match.group(1) if match else None


def read_token(root=PROJECT_ROOT):
    """Load the existing token without returning it in any user-facing text."""
    token = os.environ.get('SHARPCAP_BRIDGE_TOKEN')
    if not token:
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            return None, '未找到 LOCALAPPDATA，无法读取现有 token'
        path = Path(local).joinpath(*TOKEN_PATH_PARTS)
        try:
            token = path.read_text(encoding='utf-8').strip()
        except OSError:
            return None, '无法读取现有 token 文件（不显示路径内容）'
    if not token or len(token) < 16:
        return None, '现有 token 长度不足，未用于启动或探测'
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
              'backend': None, 'error': None}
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
                              backend=info.get('backend'))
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
                 sharpcap_script=None):
        self.root = Path(root)
        self.host = host
        self.port = int(port)
        self.bridge_port = int(bridge_port)
        self.token = token
        self.token_error = token_error
        self.expected_build = (expected_build if expected_build is not None
                               else read_expected_build(self.root))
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
        self._lock = threading.RLock()
        self._owned = None

    # -- status -----------------------------------------------------------
    def _probe_gateway(self):
        result = {'running': False, 'health_ok': False, 'port_occupied': False,
                  'occupied_by_other': False, 'build': None,
                  'expected_build': self.expected_build,
                  'build_matches': False, 'pid': None, 'owned': False,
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
                          build_matches=(body.get('build') == self.expected_build))
        else:
            result.update(occupied_by_other=True,
                          error=health.get('error') or 'health 响应不是 SharpCap Bridge Gateway')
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
                if GATEWAY_MODULE not in joined or '--port' not in joined:
                    return False
        return True

    def shutdown_notice(self, snapshot=None):
        owned = self._owned
        if owned and owned['process'].poll() is None:
            return ('Gateway (PID %d) 将继续运行；退出启动器不会停止它。'
                    '如需停止，请先点“停止本启动器启动的 Gateway”。' % owned['pid'])
        gateway = ((snapshot or {}).get('gateway') or {})
        if not gateway and self._probe_gateway().get('running'):
            gateway = {'running': True, 'owned': False}
        if gateway.get('running'):
            return ('当前 Gateway 不是本启动器启动的，退出启动器不会影响它。'
                    '启动器也不会停止它。')
        return '当前没有运行中的 Gateway；退出启动器不会停止 SharpCap 或改变设备。'

    # -- actions ----------------------------------------------------------
    def gateway_command(self):
        return [sys.executable, '-u', '-m', GATEWAY_MODULE,
                '--host', self.host, '--port', str(self.port),
                '--preview-fps', '%g' % PREVIEW_FPS]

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
                message = '已有可用 Gateway，复用现有实例，未启动新进程。'
                if not current['build_matches']:
                    message += (' 运行 build %s 与本地 %s 不一致；启动器不会自动结束它。'
                                % (current.get('build'), self.expected_build))
                return {'ok': True, 'action': 'reused', 'gateway': current,
                        'message': message}
            if current['port_occupied']:
                return {'ok': False, 'action': 'refused', 'gateway': current,
                        'message': ('端口 %d 已被其它程序占用；启动器不会结束它。'
                                    % self.port)}
            if not self.token:
                return {'ok': False, 'action': 'refused',
                        'message': '无法读取现有 token，未启动 Gateway。'}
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
                        'message': '启动 Gateway 失败：%s' % type(error).__name__,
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
                            'message': 'Gateway 进程已退出（返回码 %s）。' % process.returncode,
                            'returncode': process.returncode, 'log_tail': tail,
                            'log_path': str(log_path)}
                health = self._probe_gateway()
                if health['health_ok']:
                    return {'ok': True, 'action': 'started', 'gateway': health,
                            'message': 'Gateway 已启动（PID %s，build %s）。'
                                       % (process.pid, health.get('build')),
                            'log_path': str(log_path)}
                self.sleep(0.25)
            return {'ok': False, 'action': 'timeout',
                    'message': 'Gateway 启动超时，进程仍在运行；请查看日志或点停止。',
                    'gateway': self._probe_gateway(), 'owned_pid': process.pid,
                    'log_path': str(log_path)}

    def stop_owned_gateway(self, timeout=6.0):
        with self._lock:
            owned = self._owned
            if not owned:
                return {'ok': False, 'action': 'not_owned',
                        'message': '当前 Gateway 不是本启动器启动的，启动器不会停止它。'}
            process = owned['process']
            if process.poll() is not None:
                self._owned = None
                return {'ok': True, 'action': 'already_exited',
                        'message': '本启动器启动的 Gateway 已经退出。',
                        'pid': owned['pid'], 'returncode': process.returncode}
            if not self._owned_verified():
                return {'ok': False, 'action': 'identity_mismatch',
                        'message': '无法核实该 Gateway 仍是本启动器创建的进程，拒绝停止。'}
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
                    'message': '已停止本启动器启动的 Gateway（PID %s）。'
                               % owned['pid'],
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
                    'message': '未找到 SharpCap.exe；请确认已安装 SharpCap 4.x。'}
        if not self.sharpcap_script.is_file():
            return {'ok': False, 'action': 'script_not_found',
                    'message': '未找到 Bridge 启动脚本：%s' % self.sharpcap_script}
        running = self.process_finder(['sharpcap.exe'])
        if running:
            bridge = self._probe_bridge()
            if bridge.get('ping_ok'):
                return {'ok': True, 'action': 'reused', 'processes': running,
                        'message': 'SharpCap 已在运行，Bridge 在线，复用现有实例。'}
            return {'ok': False, 'action': 'already_running_no_bridge',
                    'processes': running,
                    'message': ('SharpCap 已在运行，但 Bridge 未加载。启动器不会向已运行的 '
                                'SharpCap 注入脚本，也不会再启动第二个实例；请在 SharpCap '
                                '中运行 Scripting → Run Script → %s，或关闭 SharpCap 后'
                                '使用一键启动。' % self.sharpcap_script)}
        command = self.sharpcap_command(target)
        try:
            process = self.spawn_factory(command, cwd=str(Path(target).parent))
        except Exception as error:
            return {'ok': False, 'action': 'spawn_failed',
                    'message': '启动 SharpCap 失败：%s' % type(error).__name__}
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            if process.poll() is not None:
                return {'ok': False, 'action': 'exited', 'pid': process.pid,
                        'returncode': process.returncode,
                        'message': ('SharpCap 已退出（返回码 %s），未检测到 Bridge。'
                                    % process.returncode)}
            bridge = self._probe_bridge()
            if bridge.get('ping_ok'):
                return {'ok': True, 'action': 'started', 'pid': process.pid,
                        'bridge': bridge,
                        'message': ('SharpCap 已启动并加载 Bridge 脚本（PID %s）。'
                                    % process.pid)}
            self.sleep(0.25)
        return {'ok': False, 'action': 'timeout', 'pid': process.pid,
                'message': ('SharpCap 已启动，但在 %d 秒内未检测到 Bridge；SharpCap 可能'
                            '仍在加载或弹出了提示。启动器不会自动重启或结束 SharpCap。'
                            % int(timeout))}

    def start_all(self, timeout=None):
        """One-step start: SharpCap + /runscript, then Gateway, then caller opens page."""
        if not self.token:
            return {'ok': False, 'action': 'token_unavailable',
                    'message': '无法读取现有 token，未启动 SharpCap 或 Gateway。'}
        preflight = self._probe_gateway()
        if preflight['port_occupied'] and not preflight['health_ok']:
            return {'ok': False, 'action': 'gateway_refused',
                    'gateway': preflight,
                    'message': ('端口 %d 被其它程序占用；未启动 SharpCap 或 Gateway。'
                                % self.port)}
        sharpcap = self.start_sharpcap(timeout=timeout)
        if not sharpcap.get('ok'):
            return {'ok': False,
                    'action': 'sharpcap_' + str(sharpcap.get('action') or 'failed'),
                    'sharpcap': sharpcap,
                    'message': sharpcap.get('message', 'SharpCap 启动失败。')}
        gateway = self.start_gateway()
        if not gateway.get('ok'):
            return {'ok': False,
                    'action': 'gateway_' + str(gateway.get('action') or 'failed'),
                    'sharpcap': sharpcap, 'gateway': gateway,
                    'message': gateway.get('message', 'Gateway 启动失败。')}
        message = '%s %s' % (sharpcap.get('message', ''), gateway.get('message', ''))
        return {'ok': True, 'action': 'ready', 'sharpcap': sharpcap,
                'gateway': gateway, 'message': message.strip()}

    def page_url(self):
        return 'http://%s:%d/control' % (self.host, self.port)

    def observing_page_url(self):
        return 'http://%s:%d/observing' % (self.host, self.port)


class LauncherApp(object):
    """Small tkinter window; all slow work runs in worker threads."""

    def __init__(self, root, backend):
        self.root = root
        self.backend = backend
        try:
            from bridge.config import short_code
            self.short_code = short_code(backend.token) if backend.token else None
        except Exception:
            self.short_code = None
        self.busy = False
        self.closed = False
        self.smoke = False
        self.snapshot = None
        self.queue = queue.Queue()
        self._build()
        self._pump()
        self.refresh()

    def _build(self):
        import tkinter as tk
        from tkinter import ttk
        self.tk = tk
        root = self.root
        root.title('SharpCap Bridge 启动器')
        root.geometry('760x600')
        root.minsize(680, 540)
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
        style.configure('TFrame', background=background)
        style.configure('Panel.TFrame', background=panel)
        style.configure('TLabel', background=background, foreground=text,
                        font=('Microsoft YaHei UI', 10))
        style.configure('Panel.TLabel', background=panel, foreground=text,
                        font=('Microsoft YaHei UI', 10))
        style.configure('Title.TLabel', background=background, foreground=text,
                        font=('Microsoft YaHei UI', 16, 'bold'))
        style.configure('Muted.TLabel', background=background, foreground=muted,
                        font=('Microsoft YaHei UI', 9))
        style.configure('Panel.TCheckbutton', background=panel, foreground=text,
                        font=('Microsoft YaHei UI', 9))
        style.configure('PanelMuted.TLabel', background=panel, foreground=muted,
                        font=('Microsoft YaHei UI', 9))
        style.configure('TButton', font=('Microsoft YaHei UI', 10), padding=(12, 8))

        header = ttk.Frame(root, padding=(18, 14, 18, 8))
        header.pack(fill='x')
        ttk.Label(header, text='SharpCap Bridge 启动器', style='Title.TLabel').pack(side='left')
        self.refresh_button = ttk.Button(header, text='刷新状态', command=self.refresh)
        self.refresh_button.pack(side='right')

        self.status_frame = ttk.Frame(root, style='Panel.TFrame', padding=(16, 12))
        self.status_frame.pack(fill='x', padx=18, pady=(0, 10))
        self.status_labels = {}
        rows = (('sharpcap', 'SharpCap'), ('bridge', 'Bridge'),
                ('gateway', 'Gateway'))
        for row, (key, label) in enumerate(rows):
            ttk.Label(self.status_frame, text=label + ':', style='Panel.TLabel',
                      width=9).grid(row=row, column=0, sticky='w', pady=3)
            value = ttk.Label(self.status_frame, text='正在检查…', style='Panel.TLabel',
                              wraplength=590, justify='left')
            value.grid(row=row, column=1, sticky='w', pady=3)
            self.status_labels[key] = value
        ttk.Label(self.status_frame, text='页面短码:', style='Panel.TLabel',
                  width=9).grid(row=len(rows), column=0, sticky='w', pady=3)
        pin_row = ttk.Frame(self.status_frame, style='Panel.TFrame')
        pin_row.grid(row=len(rows), column=1, sticky='w', pady=3)
        self.pin_visible = tk.BooleanVar(value=False)
        self.pin_label = ttk.Label(pin_row, text='••••••', style='Panel.TLabel', width=8)
        self.pin_label.pack(side='left')
        ttk.Checkbutton(pin_row, text='显示', variable=self.pin_visible,
                        command=self.render_pin, style='Panel.TCheckbutton').pack(side='left', padx=(8, 0))
        self.pin_copy = ttk.Button(pin_row, text='复制短码', command=self.copy_short_code)
        self.pin_copy.pack(side='left', padx=(8, 0))
        self.pin_hint = ttk.Label(self.status_frame, text='6 位数字，仅用于本机页面；完整 token 不变。',
                                  style='PanelMuted.TLabel')
        self.pin_hint.grid(row=len(rows)+1, column=1, sticky='w', pady=(0, 3))
        self.render_pin()

        self.note = ttk.Label(root, text='', style='Muted.TLabel',
                              wraplength=720, justify='left')
        self.note.pack(fill='x', padx=20, pady=(0, 8))

        primary_buttons = ttk.Frame(root, padding=(18, 0, 18, 4))
        primary_buttons.pack(fill='x')
        self.start_all_button = ttk.Button(primary_buttons, text='一键启动',
                                           command=self.start_all)
        self.start_all_button.pack(side='left')
        self.stop_button = ttk.Button(primary_buttons, text='停止本启动器启动的 Gateway',
                                      command=self.stop_gateway)
        self.stop_button.pack(side='left', padx=(8, 0))

        buttons = ttk.Frame(root, padding=(18, 0, 18, 8))
        buttons.pack(fill='x')
        self.start_button = ttk.Button(buttons, text='启动 Gateway',
                                       command=self.start_gateway)
        self.start_button.pack(side='left')
        self.page_button = ttk.Button(buttons, text='打开控制页',
                                      command=self.open_page)
        self.page_button.pack(side='left', padx=(8, 0))
        self.observing_button = ttk.Button(buttons, text='打开观测页',
                                           command=self.open_observing_page)
        self.observing_button.pack(side='left', padx=(8, 0))
        self.logs_button = ttk.Button(buttons, text='打开日志目录',
                                      command=self.open_logs)
        self.logs_button.pack(side='left', padx=(8, 0))

        ttk.Label(root, text='日志', style='Muted.TLabel').pack(anchor='w', padx=20)
        self.log_box = tk.Text(root, height=10, bg=panel, fg=text,
                               insertbackground=text, relief='flat',
                               font=('Consolas', 9), wrap='word')
        self.log_box.pack(fill='both', expand=True, padx=18, pady=(2, 14))
        self.log_box.configure(state='disabled')

        root.protocol('WM_DELETE_WINDOW', self.on_close)

    def render_pin(self):
        if not getattr(self, 'pin_label', None):
            return
        if not self.short_code:
            self.pin_label.configure(text='不可用')
        else:
            self.pin_label.configure(text=self.short_code if self.pin_visible.get() else '••••••')

    def copy_short_code(self):
        if not self.short_code:
            self.log('页面短码不可用（token 未读取）。')
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.short_code)
            self.log('已复制页面短码；完整 token 未变。')
        except Exception:
            self.log('复制页面短码失败。')

    def log(self, message):
        stamp = time.strftime('%H:%M:%S')
        self.log_box.configure(state='normal')
        self.log_box.insert('end', '[%s] %s\n' % (stamp, message))
        self.log_box.see('end')
        self.log_box.configure(state='disabled')

    def set_busy(self, busy, message=''):
        self.busy = busy
        state = 'disabled' if busy else 'normal'
        for widget in (self.refresh_button, self.start_all_button,
                       self.start_button, self.stop_button,
                       self.page_button, self.observing_button):
            try:
                widget.configure(state=state)
            except Exception:
                pass
        if message:
            self.note.configure(text=message)
        if not busy and self.snapshot:
            gateway = (self.snapshot.get('gateway') or {})
            self.stop_button.configure(state='normal' if gateway.get('owned') else 'disabled')
            page_state = 'normal' if gateway.get('health_ok') else 'disabled'
            self.page_button.configure(state=page_state)
            self.observing_button.configure(state=page_state)
            can_start = (not gateway.get('occupied_by_other') and
                         self.snapshot.get('token_available'))
            self.start_button.configure(state='normal' if can_start else 'disabled')
            self.start_all_button.configure(state='normal' if can_start else 'disabled')

    def _run(self, function, callback):
        def worker():
            try:
                result = function()
            except Exception as error:
                result = {'ok': False, 'action': 'exception',
                          'message': '操作失败：%s' % type(error).__name__}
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
            self.root.after(100, self._pump)

    def refresh(self):
        if self.busy:
            return
        self.set_busy(True, '正在检查 SharpCap、Bridge 和 Gateway…')
        self._run(self.backend.probe, self._on_probe)

    def _on_probe(self, snapshot):
        if snapshot.get('action') == 'exception':
            self.note.configure(text=snapshot.get('message', '检查失败'))
            self.set_busy(False)
            return
        self.snapshot = snapshot
        sharpcap = snapshot.get('sharpcap') or {}
        bridge = snapshot.get('bridge') or {}
        gateway = snapshot.get('gateway') or {}
        if sharpcap.get('running'):
            pids = ', '.join(str(p['pid']) for p in sharpcap.get('processes') or [])
            self.status_labels['sharpcap'].configure(text='运行中（PID %s）' % pids,
                                                     foreground='#74d68b')
        else:
            self.status_labels['sharpcap'].configure(text='未检测到 SharpCap 进程',
                                                     foreground='#f0b45a')
        if bridge.get('ping_ok'):
            text = '在线 · ping 正常（protocol %s）' % (bridge.get('protocol') or '?')
            color = '#74d68b'
        elif bridge.get('reachable'):
            text = '端口已监听，但 ping 失败（%s）' % (bridge.get('error') or 'unknown')
            color = '#f0b45a'
        else:
            text = '未连接（%s）' % (bridge.get('error') or '端口未监听')
            color = '#ef7b7b'
        self.status_labels['bridge'].configure(text=text, foreground=color)

        if gateway.get('health_ok'):
            text = '运行中 · PID %s · build %s' % (gateway.get('pid') or '?',
                                                   gateway.get('build') or '?')
            if not gateway.get('build_matches'):
                text += ' · 版本不匹配（期望 %s）' % (gateway.get('expected_build') or '?')
            if gateway.get('owned'):
                text += ' · 由本启动器启动'
            color = '#74d68b' if gateway.get('build_matches') else '#f0b45a'
        elif gateway.get('occupied_by_other'):
            text = '端口 %d 被其它程序占用' % self.backend.port
            color = '#ef7b7b'
        else:
            text = '未运行'
            color = '#95a3b4'
        self.status_labels['gateway'].configure(text=text, foreground=color)

        note = ''
        if sharpcap.get('running') and not bridge.get('ping_ok'):
            note = ('SharpCap 已启动，但 Bridge 未加载；启动器不会向已运行实例注入脚本。'
                    '请手动运行 Scripting → Run Script，或关闭 SharpCap 后点“一键启动”。')
        elif not sharpcap.get('running'):
            note = ('未检测到 SharpCap。点“一键启动”会用 /runscript 启动 SharpCap、'
                    '加载 Bridge 并启动 Gateway；也可先手动打开 SharpCap。')
        elif gateway.get('health_ok') and not gateway.get('build_matches'):
            note = ('当前 Gateway build %s 与本地 %s 不一致；启动器不会自动结束它。'
                    % (gateway.get('build'), gateway.get('expected_build')))
        elif gateway.get('occupied_by_other'):
            note = ('端口 %d 被其它程序占用；启动器不会结束它。请关闭该程序或改用其它端口。'
                    % self.backend.port)
        elif not gateway.get('health_ok'):
            note = 'Bridge 已就绪；可以启动 Gateway。'
        else:
            note = 'Gateway 可用。打开控制页使用大按钮/滑块（不传输图像）；观测页仍保留。'
        self.note.configure(text=note)
        self.set_busy(False)
        self.log('状态刷新：SharpCap=%s Bridge=%s Gateway=%s' % (
            'up' if sharpcap.get('running') else 'down',
            'ok' if bridge.get('ping_ok') else 'down',
            (gateway.get('build') or 'down') if gateway.get('health_ok') else 'down'))

    def start_all(self):
        if self.busy:
            return
        self.set_busy(True, '正在启动 SharpCap、加载 Bridge 并启动 Gateway…')
        self.log('请求一键启动：SharpCap（/runscript）→ Bridge → Gateway。')
        self._run(self.backend.start_all, self._on_start_all)

    def _on_start_all(self, result):
        self.log(result.get('message') or result.get('action') or '一键启动完成')
        if result.get('ok'):
            self.set_busy(False, result.get('message', ''))
            self.refresh()
            url = self.backend.page_url()
            self.log('打开控制页：%s（短码/token 仍在页面内手动输入）' % url)
            webbrowser.open(url)
            return
        if not self.smoke:
            from tkinter import messagebox
            messagebox.showwarning('一键启动未完成', result.get('message', '一键启动失败'))
        self.set_busy(False, result.get('message', ''))
        self.refresh()

    def start_gateway(self):
        if self.busy:
            return
        self.set_busy(True, '正在启动/复用 Gateway…')
        self.log('请求启动或复用 Gateway。')
        self._run(self.backend.start_gateway, self._on_action)

    def stop_gateway(self):
        if self.busy:
            return
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('owned'):
            self.log('未停止：当前 Gateway 不是本启动器启动的。')
            return
        if not self.smoke:
            from tkinter import messagebox
            if not messagebox.askyesno('停止 Gateway',
                                       '停止本启动器启动的 Gateway (PID %s)？\n'
                                       '不会结束 SharpCap，也不会改变相机或底座。'
                                       % (gateway.get('pid') or '?')):
                return
        self.set_busy(True, '正在停止本启动器启动的 Gateway…')
        self._run(self.backend.stop_owned_gateway, self._on_action)

    def _on_action(self, result):
        self.log(result.get('message') or result.get('action') or '操作完成')
        if result.get('action') == 'exited' and result.get('log_tail'):
            self.log('Gateway 日志末尾：\n' + result['log_tail'])
        if (not self.smoke and result.get('action') in
                ('spawn_failed', 'exited', 'identity_mismatch')):
            from tkinter import messagebox
            messagebox.showerror('Gateway 操作失败', result.get('message', '操作失败'))
        self.set_busy(False, result.get('message', ''))
        self.refresh()

    def open_page(self):
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            from tkinter import messagebox
            messagebox.showwarning('控制页不可用', 'Gateway 未运行或健康检查失败。')
            return
        url = self.backend.page_url()
        self.log('打开控制页：%s（token 仍在页面内手动输入）' % url)
        webbrowser.open(url)

    def open_observing_page(self):
        gateway = (self.snapshot or {}).get('gateway') or {}
        if not gateway.get('health_ok'):
            from tkinter import messagebox
            messagebox.showwarning('观测页不可用', 'Gateway 未运行或健康检查失败。')
            return
        url = self.backend.observing_page_url()
        self.log('打开观测页：%s（token 仍在页面内手动输入）' % url)
        webbrowser.open(url)

    def open_logs(self):
        directory = self.backend.root / 'artifacts'
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.log('打开日志目录：%s' % directory)
        if os.name == 'nt':
            os.startfile(str(directory))
        else:
            webbrowser.open(directory.as_uri())

    def on_close(self):
        from tkinter import messagebox
        notice = self.backend.shutdown_notice(self.snapshot)
        if not self.smoke:
            try:
                messagebox.showinfo('退出启动器', notice)
            except Exception:
                pass
        self.log(notice)
        self.closed = True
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
           not probe['gateway']['build_matches'] and
           reused['action'] == 'reused' and not reused['gateway']['build_matches'],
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
                'note': app.note.cget('text'),
                'buttons': {'start_all': app.start_all_button.cget('state'),
                            'start': app.start_button.cget('state'),
                            'stop': app.stop_button.cget('state'),
                            'page': app.page_button.cget('state')},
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
    parser = argparse.ArgumentParser(description='SharpCap Bridge Windows launcher')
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
    token, token_error = read_token(PROJECT_ROOT)
    backend = LauncherBackend(root=PROJECT_ROOT, host=args.host, port=args.port,
                              token=token, token_error=token_error)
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
            _messagebox.showerror(
                'SharpCap Bridge 启动器',
                '启动器发生未处理错误。详情已写入 artifacts/launcher/launcher-error.log。')
        except Exception:
            pass
        _exit_code = 1
    sys.exit(_exit_code)
