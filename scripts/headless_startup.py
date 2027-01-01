"""Standalone (headless) host startup for the Windows launcher (V0.4 Phase 12).

Standard library only.  The module provides three pieces that the launcher
reuses without starting any hidden service:

* persistent, opt-in standalone settings stored in the existing
  ``settings.json`` under the ``standalone`` key (everything defaults off);
* management of one per-user Windows Startup shortcut that belongs to this
  product (created only for an installed copy, never for a source tree);
* a bounded, cancellable startup workflow engine that turns observed host
  evidence into actions (start our Gateway, enable the paired USB relay,
  launch SharpCap with its documented ``/runscript`` option) and visible
  states.

It never injects scripts into a running SharpCap, never kills processes,
never connects cameras or mounts, never changes LAN/firewall/Windows
security settings and never stores credentials.  All awaits are bounded by
explicit state detection and backoff; there are no fixed startup sleeps.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

STANDALONE_KEY = 'standalone'
OPTION_KEYS = ('enabled', 'start_at_signin', 'start_minimized',
               'start_gateway', 'usb_display', 'start_sharpcap')
DEFAULT_SETTINGS = {key: False for key in OPTION_KEYS}

SHORTCUT_FILENAME = 'TouchUI for SharpCap Standalone.lnk'
SHORTCUT_MARKER = 'TouchUI-for-SharpCap managed startup entry'
SHORTCUT_DESCRIPTION = SHORTCUT_MARKER + ' (standalone)'
STARTUP_ARGUMENT = '--standalone-startup'

# Workflow states (the Phase 12 task list plus the explicit cancelled state).
STATE_INITIALIZING = 'INITIALIZING'
STATE_CHECKING_CONFIGURATION = 'CHECKING_CONFIGURATION'
STATE_STARTING_GATEWAY = 'STARTING_GATEWAY'
STATE_WAITING_FOR_GATEWAY = 'WAITING_FOR_GATEWAY'
STATE_STARTING_USB_RELAY = 'STARTING_USB_RELAY'
STATE_WAITING_FOR_SHARPCAP = 'WAITING_FOR_SHARPCAP'
STATE_WAITING_FOR_ADAPTER = 'WAITING_FOR_ADAPTER'
STATE_WAITING_FOR_CAMERA = 'WAITING_FOR_CAMERA'
STATE_STARTING_PREVIEW = 'STARTING_PREVIEW'
STATE_READY = 'READY'
STATE_DEGRADED = 'DEGRADED'
STATE_ERROR = 'ERROR'
STATE_CANCELLED = 'CANCELLED'

# Chinese source strings; launcher_i18n carries EN/TW translations.
STATE_TEXT = {
    STATE_INITIALIZING: '正在初始化',
    STATE_CHECKING_CONFIGURATION: '正在检查配置',
    STATE_STARTING_GATEWAY: '正在启动 Gateway',
    STATE_WAITING_FOR_GATEWAY: '等待 Gateway',
    STATE_STARTING_USB_RELAY: '正在启动 USB 中继',
    STATE_WAITING_FOR_SHARPCAP: '等待 SharpCap',
    STATE_WAITING_FOR_ADAPTER: '等待 Bridge 脚本',
    STATE_WAITING_FOR_CAMERA: '等待相机',
    STATE_STARTING_PREVIEW: '正在启动预览',
    STATE_READY: '已就绪',
    STATE_DEGRADED: '部分可用',
    STATE_ERROR: '启动失败',
    STATE_CANCELLED: '已取消',
}

DETAIL_TEXT = {
    'token_unavailable': '无法读取现有 token，未自动启动。',
    'gateway_manual': '未启用自动启动 Gateway；请手动启动 Gateway。',
    'gateway_starting': '正在启动 Gateway…',
    'gateway_waiting': '等待 Gateway 就绪…',
    'gateway_backoff': 'Gateway 启动失败，正在等待重试…',
    'gateway_port_occupied': '端口 {port} 被其它程序占用；启动器不会结束它。',
    'gateway_conflict': '运行中的 Gateway 与本版本不兼容；启动器不会自动结束它。',
    'gateway_start_failed': 'Gateway 多次启动失败；请查看日志后手动重试。',
    'sharpcap_manual': '未启用自动启动 SharpCap；请手动打开 SharpCap 并加载脚本。',
    'sharpcap_starting': '正在通过 /runscript 启动 SharpCap…',
    'sharpcap_backoff': 'SharpCap 启动失败，正在等待重试…',
    'sharpcap_start_failed': 'SharpCap 多次启动失败；启动器不会自动结束或重启已运行的 SharpCap。',
    'sharpcap_exited': 'SharpCap 已退出；启动器不会自动重启它。请手动重新打开并加载脚本，或在启动器页面点“重试”。',
    'sharpcap_unknown': '无法确认 SharpCap 是否正在运行（进程探测不可用）。',
    'adapter_not_loaded': 'Adapter unavailable：SharpCap 正在运行但未加载 Bridge 脚本。请在 SharpCap 中运行 Scripting → Run Script → sharpcap_start.py；启动器不会向已运行的 SharpCap 注入脚本。',
    'adapter_unresponsive': 'SharpCap 界面未响应；启动器不会自动结束或重启它。',
    'adapter_version_mismatch': 'Bridge 脚本版本与当前启动器不一致。',
    'camera_checking': '正在检查相机状态…',
    'camera_no_camera': 'SharpCap 当前没有选择相机。请在 SharpCap 中选择并连接相机（启动器不会自动连接）。',
    'camera_disconnected': '相机未打开或已断开。请在 SharpCap 中连接相机（启动器不会自动连接）。',
    'usb_starting': '正在启动 USB 中继…',
    'usb_waiting_device': '等待已配对的 USB 显示屏…',
    'usb_no_paired_device': '没有已配对的 USB 显示屏；请在启动器中手动完成配对。',
    'usb_unpaired': '检测到未配对的 USB 设备；需要手动确认配对。',
    'usb_port_busy': 'USB 串口被其它程序占用；启动器不会抢占或结束它。',
    'usb_authenticating': '正在等待 USB 设备认证…',
    'usb_connecting': '正在连接 USB 设备…',
    'usb_enable_failed': '多次尝试启用 USB 中继失败；请查看日志后手动重试。',
    'preview_idle': '等待显示端启动预览…',
    'preview_checking': '正在检查预览会话…',
}

TRACK_TEXT = {
    'ready': '就绪',
    'starting': '启动中',
    'waiting': '等待中',
    'manual': '需手动',
    'unavailable': '不可用',
    'conflict': '冲突',
    'port_occupied': '端口被占用',
    'failed': '失败',
    'blocked': '暂停',
    'unknown': '未知',
    'skipped': '已跳过',
    'degraded': '降级',
    'missing': '未加载脚本',
    'unresponsive': '未响应',
    'version_mismatch': '版本不一致',
    'no_camera': '无相机',
    'disconnected': '未连接',
    'running_no_adapter': '未加载脚本',
    'idle': '空闲',
    'active': '活动',
}

TRACK_TONE = {
    'ready': 'ok', 'active': 'ok',
    'starting': 'muted', 'waiting': 'muted', 'manual': 'warn',
    'unknown': 'muted', 'skipped': 'muted', 'idle': 'muted',
    'degraded': 'warn', 'failed': 'error', 'conflict': 'error',
    'port_occupied': 'error', 'blocked': 'warn',
}


def default_settings_path():
    try:
        from bridge.config import settings_path
        return settings_path()
    except Exception:
        return None


def normalize_settings(values):
    """Return a complete settings dict; unknown keys/types fall back to False."""
    result = dict(DEFAULT_SETTINGS)
    if isinstance(values, dict):
        for key in OPTION_KEYS:
            value = values.get(key)
            if isinstance(value, bool):
                result[key] = value
    return result


def load_standalone_settings(path=None):
    """Read opt-in standalone settings; missing/corrupt values fall back safely."""
    path = path if path is not None else default_settings_path()
    if not path:
        return dict(DEFAULT_SETTINGS)
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            data = json.load(stream)
    except Exception:
        return dict(DEFAULT_SETTINGS)
    if not isinstance(data, dict):
        return dict(DEFAULT_SETTINGS)
    return normalize_settings(data.get(STANDALONE_KEY))


def save_standalone_settings(values, path=None):
    """Atomically persist standalone settings, preserving every other key."""
    path = path if path is not None else default_settings_path()
    if not path:
        return False
    try:
        data = {}
        try:
            with open(path, 'r', encoding='utf-8') as stream:
                loaded = json.load(stream)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
        data[STANDALONE_KEY] = normalize_settings(values)
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        temporary = path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
        return True
    except Exception:
        return False


# -- camera / preview read-only result normalizers -------------------------

def camera_status_from_result(result):
    """Map a read-only ``camera.get`` result to a small status dict."""
    if not isinstance(result, dict):
        return {'status': 'unknown', 'name': None}
    name = result.get('camera') if isinstance(result.get('camera'), str) else None
    name = name.strip()[:64] if name and name.strip() else None
    if result.get('connected') is True:
        return {'status': 'ready', 'name': name}
    device_state = result.get('device_state')
    if device_state == 'missing' or not name:
        return {'status': 'no_camera', 'name': None}
    if device_state == 'not_open':
        return {'status': 'disconnected', 'name': name}
    return {'status': 'disconnected', 'name': name}


def preview_status_from_result(result):
    if not isinstance(result, dict):
        return 'unknown'
    return 'active' if result.get('state') == 'active' else 'idle'


# -- per-user Windows Startup shortcut -------------------------------------

def installed_root(root):
    """Only a packaged/installed copy with the bundled runtime may register."""
    base = Path(root)
    return ((base / 'runtime' / 'python' / 'pythonw.exe').is_file() and
            not (base / '.git').exists())


def _normalized_path(value):
    if not value:
        return ''
    text = os.path.normpath(str(value))
    if os.name == 'nt':
        text = text.lower()
    return text.replace('\\', '/').rstrip('/')


class WindowsShortcutBackend(object):
    """Create/inspect/remove one ``.lnk`` via PowerShell + WScript.Shell.

    Values travel through environment variables so spaces and non-ASCII user
    directories are not re-parsed by a command line.  ``-ExecutionPolicy
    Bypass`` applies to this single process only; no system policy changes.
    """

    def __init__(self, root):
        self.root = Path(root)
        self.script = self.root / 'scripts' / 'windows_startup_shortcut.ps1'
        self.powershell = self._find_powershell()

    @staticmethod
    def _find_powershell():
        system_root = (os.environ.get('SystemRoot') or
                       os.environ.get('WINDIR') or r'C:\Windows')
        candidate = (Path(system_root) / 'System32' / 'WindowsPowerShell' /
                     'v1.0' / 'powershell.exe')
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            pass
        return shutil.which('powershell.exe') or shutil.which('powershell')

    def available(self):
        try:
            return bool(self.powershell and self.script.is_file())
        except OSError:
            return False

    def _run(self, action, values=None):
        if not self.available():
            return None
        env = dict(os.environ)
        for key, value in (values or {}).items():
            env[key] = str(value)
        command = [self.powershell, '-NoProfile', '-NonInteractive',
                   '-ExecutionPolicy', 'Bypass', '-File', str(self.script),
                   '-Action', action]
        try:
            completed = subprocess.run(
                command, env=env, capture_output=True, text=True,
                timeout=20, encoding='utf-8', errors='replace')
        except Exception:
            return None
        if completed.returncode != 0:
            return None
        output = (completed.stdout or '').strip()
        if not output:
            return {}
        for line in reversed(output.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            return parsed if isinstance(parsed, dict) else None
        return None

    def inspect(self, path):
        result = self._run('inspect', {'TUI_STARTUP_SHORTCUT_PATH': path})
        if result is None:
            return {'exists': False, 'error': 'inspect_failed'}
        return result

    def create(self, path, target, arguments, working_dir, description,
               icon=None):
        result = self._run('create', {
            'TUI_STARTUP_SHORTCUT_PATH': path,
            'TUI_STARTUP_SHORTCUT_TARGET': target,
            'TUI_STARTUP_SHORTCUT_ARGUMENTS': arguments,
            'TUI_STARTUP_SHORTCUT_WORKDIR': working_dir,
            'TUI_STARTUP_SHORTCUT_DESCRIPTION': description,
            'TUI_STARTUP_SHORTCUT_ICON': icon or '',
        })
        return result if result is not None else {'saved': False}

    def remove(self, path):
        result = self._run('remove', {'TUI_STARTUP_SHORTCUT_PATH': path})
        return result if result is not None else {'removed': False}


class StartupShortcut(object):
    """Manage only the startup entry created by this product.

    A same-name entry without our marker is reported as ``conflict`` and is
    never overwritten or removed.  Source checkouts (no bundled runtime) are
    reported as ``source_manual_only`` and never register a login entry.
    """

    def __init__(self, root, startup_dir=None, backend=None, platform=None,
                 appdata=None, installed=None):
        self.root = Path(root)
        self.platform = sys.platform if platform is None else platform
        if startup_dir is not None:
            self.startup_dir = Path(startup_dir)
        else:
            base = appdata if appdata is not None else os.environ.get('APPDATA')
            self.startup_dir = ((Path(base) / 'Microsoft' / 'Windows' /
                                 'Start Menu' / 'Programs' / 'Startup')
                                if base else None)
        self.installed = (installed_root(self.root) if installed is None
                          else bool(installed))
        if backend is not None:
            self.backend = backend
        elif self.platform == 'win32' and self.installed:
            self.backend = WindowsShortcutBackend(self.root)
        else:
            self.backend = None
        self.path = ((self.startup_dir / SHORTCUT_FILENAME)
                     if self.startup_dir is not None else None)

    def _expected(self):
        python = self.root / 'runtime' / 'python' / 'pythonw.exe'
        script = self.root / 'scripts' / 'windows_launcher.py'
        return {
            'target': str(python),
            'arguments': '"%s" %s' % (script, STARTUP_ARGUMENT),
            'working_dir': str(self.root),
            'description': SHORTCUT_DESCRIPTION,
            'icon': str(self.root / 'assets' / 'pockethc.ico'),
        }

    def _supported(self):
        if self.platform != 'win32' or not self.installed:
            return False
        if self.path is None or self.backend is None:
            return False
        try:
            return bool(self.backend.available())
        except Exception:
            return False

    def _inspect(self):
        try:
            info = self.backend.inspect(str(self.path))
        except Exception:
            return None
        if not isinstance(info, dict) or info.get('error'):
            return None
        return info

    def _matches(self, info):
        expected = self._expected()
        if _normalized_path(info.get('target')) != _normalized_path(expected['target']):
            return False
        arguments = str(info.get('arguments') or '')
        if STARTUP_ARGUMENT not in arguments.split():
            return False
        script = _normalized_path(self.root / 'scripts' / 'windows_launcher.py')
        if script and script not in _normalized_path(arguments):
            return False
        return True

    def status(self):
        result = {'supported': False, 'platform': self.platform,
                  'installed': self.installed, 'name': SHORTCUT_FILENAME,
                  'state': 'unsupported', 'exists': False, 'owned': False,
                  'target_matches': False}
        if self.platform != 'win32':
            return result
        if not self.installed:
            result['state'] = 'source_manual_only'
            return result
        if not self._supported():
            return result
        result['supported'] = True
        info = self._inspect()
        if info is None:
            result['state'] = 'unknown'
            return result
        exists = bool(info.get('exists'))
        owned = bool(exists and SHORTCUT_MARKER in
                     str(info.get('description') or ''))
        matches = bool(owned and self._matches(info))
        result.update(exists=exists, owned=owned, target_matches=matches)
        if not exists:
            result['state'] = 'disabled'
        elif not owned:
            result['state'] = 'conflict'
        elif matches:
            result['state'] = 'enabled'
        else:
            result['state'] = 'stale'
        return result

    def enable(self):
        status = self.status()
        if not status['supported']:
            return {'ok': False, 'action': status['state']}
        if status['state'] == 'unknown':
            return {'ok': False, 'action': 'inspect_failed'}
        if status['state'] == 'conflict':
            return {'ok': False, 'action': 'conflict'}
        if status['state'] == 'enabled':
            return {'ok': True, 'action': 'unchanged'}
        expected = self._expected()
        try:
            result = self.backend.create(
                str(self.path), expected['target'], expected['arguments'],
                expected['working_dir'], expected['description'],
                expected['icon'])
        except Exception:
            result = None
        if not isinstance(result, dict) or not result.get('saved'):
            return {'ok': False, 'action': 'error'}
        return {'ok': True,
                'action': 'updated' if status['exists'] else 'created'}

    def disable(self):
        status = self.status()
        if not status['supported']:
            if status['state'] == 'unknown':
                return {'ok': False, 'action': 'inspect_failed'}
            return {'ok': True, 'action': 'not_supported'}
        if status['state'] == 'unknown':
            return {'ok': False, 'action': 'inspect_failed'}
        if status['state'] == 'disabled':
            return {'ok': True, 'action': 'already_absent'}
        if status['state'] == 'conflict':
            return {'ok': False, 'action': 'conflict'}
        try:
            result = self.backend.remove(str(self.path))
        except Exception:
            result = None
        if not isinstance(result, dict) or not result.get('removed'):
            return {'ok': False, 'action': 'error'}
        return {'ok': True, 'action': 'removed'}

    def cleanup(self):
        """Uninstall hook: remove only our own entry; never touch a foreign one."""
        try:
            return self.disable()
        except Exception:
            return {'ok': False, 'action': 'error'}


# -- startup workflow engine -----------------------------------------------

def normalize_facts(facts):
    facts = facts if isinstance(facts, dict) else {}
    gateway = facts.get('gateway') if isinstance(facts.get('gateway'), dict) else {}
    bridge = facts.get('bridge') if isinstance(facts.get('bridge'), dict) else {}
    usb = facts.get('usb') if isinstance(facts.get('usb'), dict) else {}
    camera = facts.get('camera_status')
    if camera not in ('ready', 'no_camera', 'disconnected'):
        camera = 'unknown'
    preview = facts.get('preview_active')
    if preview is not None:
        preview = bool(preview)
    return {
        'gateway_healthy': bool(gateway.get('health_ok')),
        'build_matches': gateway.get('build_matches', True) is not False,
        'capability_matches': gateway.get('capability_matches', True) is not False,
        'port_occupied': bool(gateway.get('port_occupied') or
                              gateway.get('occupied_by_other')),
        'owned_alive': bool(facts.get('owned_alive')),
        'bridge_ping': bool(bridge.get('ping_ok')),
        'bridge_ui': bridge.get('ui_ok', True) is not False,
        'bridge_capability_matches': bridge.get('capability_matches', True) is not False,
        'sharpcap_running': bool(facts.get('sharpcap_running')),
        'sharpcap_known': facts.get('sharpcap_known', True) is not False,
        'camera_status': camera,
        'preview_active': preview,
        'usb_enabled': bool(usb.get('enabled')),
        'usb_state': str(usb.get('state') or 'disabled'),
        'usb_paired_count': int(usb.get('paired_count') or 0),
        'token_available': facts.get('token_available', True) is not False,
    }


class StandaloneStartupEngine(object):
    """Pure workflow state machine: observed facts in, bounded actions out.

    The engine never sleeps or spawns processes itself.  ``poll`` is called
    with a fresh evidence snapshot (or the previous one while a bounded probe
    is in flight), returns actions that the launcher executes on worker
    threads, and receives their results through ``complete``.  Attempts are
    bounded and backed off; ``cancel`` invalidates in-flight generations so
    late results cannot issue further actions or overwrite a newer session.
    """

    def __init__(self, settings, clock=None, retry_min=2.0, retry_max=30.0,
                 max_attempts=3):
        self.settings = normalize_settings(settings)
        self._clock = clock
        self.retry_min = max(0.1, float(retry_min))
        self.retry_max = max(self.retry_min, float(retry_max))
        self.max_attempts = max(1, int(max_attempts))
        self.started = False
        self.cancelled = False
        self.generation = 0
        self.state = STATE_INITIALIZING
        self.detail = None
        self.tracks = {}
        self.inflight = {}
        self.attempts = {}
        self.next_attempt = {}
        self.exhausted = set()
        self.started_at = None
        self.state_since = None
        self.updated_at = None
        self.last_facts = None
        self.sharpcap_seen = False

    def _now(self, now):
        if now is not None:
            return float(now)
        if self._clock is not None:
            return float(self._clock())
        import time
        return time.time()

    def start(self, now=None):
        now = self._now(now)
        self.started = True
        self.cancelled = False
        self.generation += 1
        self.inflight.clear()
        self.attempts.clear()
        self.next_attempt.clear()
        self.exhausted.clear()
        self.state = STATE_INITIALIZING
        self.detail = None
        self.tracks = {}
        self.started_at = now
        self.state_since = now
        self.updated_at = now
        self.last_facts = None
        self.sharpcap_seen = False
        return self.generation

    def cancel(self, now=None):
        now = self._now(now)
        self.cancelled = True
        self.started = False
        self.generation += 1
        self.inflight.clear()
        self.state = STATE_CANCELLED
        self.detail = None
        self.updated_at = now
        self.state_since = now
        return self.generation

    def retry(self, now=None):
        now = self._now(now)
        if self.cancelled or not self.started:
            return False
        self.attempts.clear()
        self.next_attempt.clear()
        self.exhausted.clear()
        # Explicit manual retry is the only way to launch SharpCap again after
        # it was observed running and later exited/crashed.
        self.sharpcap_seen = False
        self.updated_at = now
        return True

    def _set_state(self, state, detail, now):
        if state != self.state:
            self.state = state
            self.state_since = now
        self.detail = detail
        self.updated_at = now

    def _is_inflight(self, action):
        return action in self.inflight

    def _can_issue(self, action, now):
        if action in self.inflight or action in self.exhausted:
            return False
        return now >= float(self.next_attempt.get(action, 0.0))

    def _begin(self, action, now):
        self.inflight[action] = self.generation
        self.attempts[action] = int(self.attempts.get(action, 0)) + 1
        return self.generation

    def complete(self, action, ok, now=None, generation=None, retryable=True):
        now = self._now(now)
        if not self.started or self.cancelled:
            return False
        if generation is not None and generation != self.generation:
            return False
        if action not in self.inflight:
            return False
        self.inflight.pop(action, None)
        if ok:
            self.attempts.pop(action, None)
            self.next_attempt.pop(action, None)
            return True
        attempts = int(self.attempts.get(action, 1))
        if not retryable or attempts >= self.max_attempts:
            self.exhausted.add(action)
        delay = min(self.retry_min * (2 ** max(0, attempts - 1)), self.retry_max)
        self.next_attempt[action] = now + delay
        return True

    def report(self):
        return {'state': self.state, 'detail': self.detail,
                'started': self.started, 'cancelled': self.cancelled,
                'generation': self.generation, 'tracks': dict(self.tracks),
                'attempts': dict(self.attempts),
                'next_attempt': dict(self.next_attempt),
                'exhausted': sorted(self.exhausted),
                'state_since': self.state_since, 'updated_at': self.updated_at}

    def _gateway(self, now, facts, actions):
        if facts['gateway_healthy']:
            if not facts['build_matches'] or not facts['capability_matches']:
                return 'conflict'
            return 'ready'
        if facts['owned_alive']:
            return 'starting'
        if facts['port_occupied']:
            return 'port_occupied'
        if not self.settings.get('start_gateway'):
            return 'manual'
        if 'start_gateway' in self.exhausted:
            return 'failed'
        if self._can_issue('start_gateway', now):
            actions.append(('start_gateway', self._begin('start_gateway', now)))
        return 'starting'

    def _sharpcap(self, now, facts, gateway, actions):
        # While our own bounded /runscript launch is in flight, SharpCap.exe
        # appears before the script starts listening, and the UI dispatcher
        # can still be loading.  That is "starting", never "adapter missing"
        # or "unresponsive" during the normal (sometimes slow) cold start;
        # an already-running SharpCap that was not launched here still
        # reports adapter_missing immediately.
        if self._is_inflight('start_sharpcap'):
            return 'starting'
        if facts['bridge_ping'] and facts['bridge_ui']:
            if not facts['bridge_capability_matches']:
                return 'version_mismatch'
            return 'ready'
        if facts['bridge_ping'] and not facts['bridge_ui']:
            return 'unresponsive'
        if not facts['sharpcap_known']:
            return 'unknown'
        if facts['sharpcap_running']:
            return 'adapter_missing'
        if self.sharpcap_seen:
            # SharpCap was observed running earlier in this session and has
            # exited: never restart it without an explicit manual retry.
            return 'exited'
        if gateway in ('conflict', 'port_occupied', 'failed'):
            return 'blocked'
        if not self.settings.get('start_sharpcap'):
            return 'manual'
        if 'start_sharpcap' in self.exhausted:
            return 'failed'
        if self._can_issue('start_sharpcap', now):
            actions.append(('start_sharpcap', self._begin('start_sharpcap', now)))
        return 'starting'

    def _usb(self, now, facts, actions):
        if not self.settings.get('usb_display'):
            return 'skipped', None
        if not facts['usb_enabled']:
            if 'enable_usb' in self.exhausted:
                return 'failed', 'usb_enable_failed'
            if self._can_issue('enable_usb', now):
                actions.append(('enable_usb', self._begin('enable_usb', now)))
            return 'starting', 'usb_starting'
        state = facts['usb_state']
        if state == 'connected':
            return 'ready', None
        if state in ('disabled', 'stopped'):
            return 'starting', 'usb_starting'
        if state == 'port_busy':
            return 'degraded', 'usb_port_busy'
        if state == 'unpaired':
            return 'degraded', 'usb_unpaired'
        if state == 'waiting_device':
            if facts['usb_paired_count'] <= 0:
                return 'degraded', 'usb_no_paired_device'
            return 'starting', 'usb_waiting_device'
        if state == 'paired':
            return 'starting', 'usb_authenticating'
        if state == 'connecting':
            return 'starting', 'usb_connecting'
        return 'starting', 'usb_starting'

    def poll(self, now=None, facts=None):
        now = self._now(now)
        if not self.started or self.cancelled:
            return []
        if self.state == STATE_INITIALIZING:
            self._set_state(STATE_CHECKING_CONFIGURATION, None, now)
        f = normalize_facts(facts)
        self.last_facts = f
        actions = []
        if f['sharpcap_running'] or (f['bridge_ping'] and f['bridge_ui']):
            self.sharpcap_seen = True
        if not f['token_available']:
            self.tracks = {'gateway': 'unavailable', 'sharpcap': 'unknown',
                           'adapter': 'unknown', 'camera': 'unknown',
                           'usb': 'unknown', 'preview': 'unknown'}
            self._set_state(STATE_ERROR, 'token_unavailable', now)
            return actions
        gateway = self._gateway(now, f, actions)
        sharpcap = self._sharpcap(now, f, gateway, actions)
        usb, usb_detail = self._usb(now, f, actions)
        camera = f['camera_status']
        preview = ('active' if f['preview_active'] is True else
                   'idle' if f['preview_active'] is False else 'unknown')
        if sharpcap == 'ready':
            sharpcap_track = 'ready'
        elif sharpcap == 'adapter_missing':
            sharpcap_track = 'running_no_adapter'
        elif sharpcap in ('manual', 'unknown'):
            sharpcap_track = 'waiting'
        elif sharpcap == 'starting':
            sharpcap_track = 'starting'
        elif sharpcap == 'blocked':
            sharpcap_track = 'blocked'
        else:
            sharpcap_track = 'failed'
        adapter_track = {
            'ready': 'ready', 'adapter_missing': 'missing',
            'unresponsive': 'unresponsive',
            'version_mismatch': 'version_mismatch',
        }.get(sharpcap, 'unknown')
        self.tracks = {'gateway': gateway, 'sharpcap': sharpcap_track,
                       'adapter': adapter_track, 'camera': camera,
                       'usb': usb, 'preview': preview}
        self.updated_at = now

        if gateway in ('conflict', 'port_occupied', 'failed'):
            detail = {'conflict': 'gateway_conflict',
                      'port_occupied': 'gateway_port_occupied',
                      'failed': 'gateway_start_failed'}[gateway]
            self._set_state(STATE_ERROR, detail, now)
            return actions
        if gateway == 'manual':
            self._set_state(STATE_WAITING_FOR_GATEWAY, 'gateway_manual', now)
            return actions
        if gateway == 'starting':
            if self._is_inflight('start_gateway'):
                self._set_state(STATE_STARTING_GATEWAY, 'gateway_starting', now)
            elif self.attempts.get('start_gateway'):
                self._set_state(STATE_WAITING_FOR_GATEWAY, 'gateway_backoff', now)
            else:
                self._set_state(STATE_WAITING_FOR_GATEWAY, 'gateway_waiting', now)
            return actions

        if sharpcap == 'version_mismatch':
            self._set_state(STATE_DEGRADED, 'adapter_version_mismatch', now)
            return actions
        if sharpcap == 'unresponsive':
            self._set_state(STATE_DEGRADED, 'adapter_unresponsive', now)
            return actions
        if sharpcap == 'blocked':
            self._set_state(STATE_ERROR, 'gateway_conflict', now)
            return actions
        if sharpcap == 'manual':
            self._set_state(STATE_WAITING_FOR_SHARPCAP, 'sharpcap_manual', now)
            return actions
        if sharpcap == 'unknown':
            self._set_state(STATE_WAITING_FOR_SHARPCAP, 'sharpcap_unknown', now)
            return actions
        if sharpcap == 'exited':
            self._set_state(STATE_WAITING_FOR_SHARPCAP, 'sharpcap_exited', now)
            return actions
        if sharpcap == 'failed':
            self._set_state(STATE_DEGRADED, 'sharpcap_start_failed', now)
            return actions
        if sharpcap == 'starting':
            if self._is_inflight('start_sharpcap'):
                detail = 'sharpcap_starting'
            elif self.attempts.get('start_sharpcap'):
                detail = 'sharpcap_backoff'
            else:
                detail = 'sharpcap_starting'
            self._set_state(STATE_WAITING_FOR_SHARPCAP, detail, now)
            return actions
        if sharpcap == 'adapter_missing':
            self._set_state(STATE_WAITING_FOR_ADAPTER, 'adapter_not_loaded', now)
            return actions

        if camera == 'unknown':
            self._set_state(STATE_WAITING_FOR_CAMERA, 'camera_checking', now)
            return actions
        if camera == 'no_camera':
            self._set_state(STATE_WAITING_FOR_CAMERA, 'camera_no_camera', now)
            return actions
        if camera == 'disconnected':
            self._set_state(STATE_WAITING_FOR_CAMERA, 'camera_disconnected', now)
            return actions

        if usb == 'skipped':
            self._set_state(STATE_READY, None, now)
            return actions
        if usb == 'failed':
            self._set_state(STATE_DEGRADED, usb_detail or 'usb_enable_failed', now)
            return actions
        if usb == 'degraded':
            self._set_state(STATE_DEGRADED, usb_detail or 'usb_waiting_device', now)
            return actions
        if usb == 'starting':
            self._set_state(STATE_STARTING_USB_RELAY, usb_detail or 'usb_starting', now)
            return actions
        if preview == 'active':
            self._set_state(STATE_READY, None, now)
        elif preview == 'idle':
            self._set_state(STATE_STARTING_PREVIEW, 'preview_idle', now)
        else:
            self._set_state(STATE_STARTING_PREVIEW, 'preview_checking', now)
        return actions
