#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dev-only synthetic visual scene renderer for the V2 Windows launcher.

This tool is intentionally separate from the production launcher entry point:
it uses only synthetic credentials, a synthetic one-time pairing URL and a
fake backend, never opens a browser, never touches SharpCap/Gateway/network
state and never writes real pairing codes.  It is used to review Tk layout in
all three languages and multiple DPI scale factors on a development machine.

macOS Tk screenshots are NOT Windows-native screenshots; see the delivery
report for the environment distinction.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import windows_launcher as launcher
from scripts.launcher_theme import enable_dpi_awareness

SYNTHETIC_TOKEN = 'synthetic-demo-token-0123456789'
SYNTHETIC_PAIR_URL = (
    'http://192.168.1.50:8080/control#pair=SYNTHETIC-DEMO-PAIRCODE-0123456789')
SYNTHETIC_FLOW = 'synthetic_flow_0123456789'


def base_snapshot(sharpcap=False, bridge=False, gateway=False, lan=False,
                  owned=False, pid=4321):
    return {
        'sharpcap': {'running': bool(sharpcap),
                     'processes': ([{'pid': 2222, 'name': 'sharpcap.exe'}]
                                   if sharpcap else [])},
        'bridge': {'ping_ok': bool(bridge), 'reachable': bool(bridge),
                   'protocol': '0.2' if bridge else None,
                   'error': None if bridge else 'refused',
                   'capability_matches': True},
        'gateway': {'health_ok': bool(gateway), 'build_matches': True,
                    'build': 'synthetic-build', 'expected_build': 'synthetic-build',
                    'occupied_by_other': False, 'owned': bool(owned),
                    'lan_enabled': bool(lan), 'pid': pid if gateway else None,
                    'port_occupied': bool(gateway), 'capability_matches': True},
        'token_available': True,
    }


class SyntheticBackend(object):
    def __init__(self, root, snapshot, language='zh-CN'):
        self.language = language
        self.token = SYNTHETIC_TOKEN
        self.root = Path(root)
        self.host = '127.0.0.1'
        self.port = 8080
        self.expected_build = 'synthetic-build'
        self.sharpcap_script = self.root / 'scripts' / 'sharpcap_start.py'
        self.capabilities = {'observing': True}
        self.snapshot = copy.deepcopy(snapshot)
        self.allow_lan = bool((snapshot.get('gateway') or {}).get('lan_enabled'))
        self.calls = []

    def probe(self):
        self.calls.append('probe')
        return copy.deepcopy(self.snapshot)

    def start_all(self, progress=None):
        if progress:
            for stage in ('sharpcap', 'bridge', 'gateway', 'console'):
                progress(stage)
        self.snapshot = base_snapshot(True, True, True, owned=True)
        return {'ok': True, 'action': 'ready', 'message': 'synthetic ready'}

    def start_gateway(self):
        self.calls.append('start_gateway')
        self.snapshot['gateway'].update(health_ok=True, owned=True, pid=4321)
        return {'ok': True, 'action': 'started', 'message': 'synthetic gateway'}

    def stop_owned_gateway(self):
        self.calls.append('stop_owned_gateway')
        return {'ok': True, 'action': 'stopped', 'message': 'synthetic stopped'}

    def set_allow_lan(self, enabled):
        self.calls.append(('set_allow_lan', bool(enabled)))
        gw = self.snapshot.setdefault('gateway', {})
        gw['lan_enabled'] = bool(enabled)
        self.allow_lan = bool(enabled)
        return {'ok': True, 'action': 'updated', 'message': 'synthetic LAN'}

    def create_pairing_link(self):
        self.calls.append('create_pairing_link')
        return {'ok': True, 'action': 'created', 'url': SYNTHETIC_PAIR_URL,
                'expires_in': 600, 'host': '192.168.1.50', 'port': 8080,
                'flow_id': SYNTHETIC_FLOW}

    def pairing_status(self, flow_id):
        self.calls.append(('pairing_status', flow_id))
        return {'ok': True, 'state': 'pending', 'expires_in': 500}

    def page_url(self):
        return 'http://127.0.0.1:8080/control'

    def observing_page_url(self):
        return 'http://127.0.0.1:8080/observing'

    def shutdown_notice(self, snapshot=None):
        return 'synthetic shutdown notice'


SCENES = (
    'idle', 'starting', 'ready', 'local', 'phone_permission',
    'phone_enabling', 'phone_qr', 'phone_paired', 'phone_expired',
    'phone_help', 'missing_bridge', 'startup_failed', 'settings',
    'diagnostics', 'advanced', 'logs', 'disable_lan', 'troubleshooting',
    'language_menu')


def wait_idle(root, app, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        root.update()
        if not app.busy:
            root.update()
            return
        time.sleep(0.01)
    root.update()


def setup_scene(root, language, scene):
    snapshot = base_snapshot()
    if scene in ('ready', 'local', 'settings', 'diagnostics', 'advanced',
                 'logs', 'troubleshooting', 'language_menu'):
        snapshot = base_snapshot(True, True, True, lan=False, owned=False)
    elif scene in ('phone_permission',):
        snapshot = base_snapshot(True, True, True, lan=False, owned=False)
    elif scene in ('phone_enabling', 'phone_qr', 'phone_paired',
                   'phone_expired', 'phone_help', 'disable_lan'):
        snapshot = base_snapshot(True, True, True, lan=True, owned=True)
    elif scene == 'missing_bridge':
        snapshot = base_snapshot(sharpcap=True, bridge=False)
    backend = SyntheticBackend(root=Path(tempfile.gettempdir()), snapshot=snapshot,
                               language=language)
    app = launcher.LauncherApp(root, backend)
    app.smoke = True
    wait_idle(root, app)
    if scene == 'starting':
        app.page = 'starting'
        app._back_targets['starting'] = None
        app.start_stage = 'gateway'
        app.busy = True
        app.busy_kind = 'start_all'
        app._render()
    elif scene == 'local':
        app.on_card_local()
    elif scene == 'phone_permission':
        app.on_card_phone()
    elif scene == 'phone_enabling':
        app.page = 'phone_enabling'
        app._back_targets['phone_enabling'] = 'ready'
        app.busy = True
        app.busy_kind = 'lan_enable'
        app._render()
    elif scene == 'phone_qr':
        app.on_card_phone()
        wait_idle(root, app)
    elif scene == 'phone_paired':
        app.paired_confirmed = True
        app.page = 'phone_paired'
        app._back_targets['phone_paired'] = None
        app._render()
    elif scene == 'phone_expired':
        app.page = 'phone_expired'
        app._back_targets['phone_expired'] = 'ready'
        app._render()
    elif scene == 'phone_help':
        app.on_card_phone()
        wait_idle(root, app)
        app.show_phone_help()
    elif scene == 'startup_failed':
        app.show_error(
            app._t('未能连接 SharpCap'),
            app._t('SharpCap 启动后未在限定时间内建立连接；请检查 SharpCap 窗口是否有提示，然后重试。'),
            retry_label=app._t('重新尝试'), retry_action='start_all',
            back_target='idle', origin='startup')
    elif scene == 'settings':
        app.open_settings()
    elif scene == 'diagnostics':
        app.show_diagnostics()
    elif scene == 'advanced':
        app.open_settings()
        app.show_advanced()
    elif scene == 'logs':
        app.log('synthetic event: launcher ready')
        app.log('synthetic event: gateway owned by this launcher')
        app.show_logs()
    elif scene == 'disable_lan':
        app.ask_disable_lan()
    elif scene == 'troubleshooting':
        app.open_settings()
        app.show_troubleshooting()
    elif scene == 'language_menu':
        app.toggle_language_menu()
        root.update()
    return app, backend


def capture(root, path):
    from PIL import ImageGrab
    root.deiconify()
    try:
        root.attributes('-topmost', True)
    except Exception:
        pass
    try:
        root.lift()
    except Exception:
        pass
    root.update_idletasks()
    root.update()
    time.sleep(0.08)
    root.update()
    x = root.winfo_rootx()
    y = root.winfo_rooty()
    w = root.winfo_width()
    h = root.winfo_height()
    image = ImageGrab.grab(bbox=(x, y, x + w, y + h))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(path))
    return path


def make_overview(paths, out_path, columns=3):
    from PIL import Image, ImageDraw
    images = []
    for path, label in paths:
        try:
            im = Image.open(str(path)).convert('RGB')
            images.append((im, label))
        except Exception:
            continue
    if not images:
        return None
    cell_w = max(im.width for im, _ in images)
    cell_h = max(im.height for im, _ in images) + 26
    rows = (len(images) + columns - 1) // columns
    sheet = Image.new('RGB', (cell_w * columns, cell_h * rows), (8, 13, 21))
    draw = ImageDraw.Draw(sheet)
    for i, (im, label) in enumerate(images):
        c = i % columns
        r = i // columns
        x = c * cell_w
        y = r * cell_h
        sheet.paste(im, (x, y + 24))
        draw.text((x + 8, y + 5), label, fill=(235, 241, 250))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_path))
    return out_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default=str(ROOT / 'artifacts' / 'launcher-v2-review'))
    parser.add_argument('--languages', default='zh-CN,zh-TW,en')
    parser.add_argument('--scales', default='1.0')
    parser.add_argument('--pages', default=','.join(SCENES))
    args = parser.parse_args(argv)
    enable_dpi_awareness()
    import tkinter as tk
    languages = [x.strip() for x in args.languages.split(',') if x.strip()]
    scales = [float(x) for x in args.scales.split(',') if x.strip()]
    pages = [x.strip() for x in args.pages.split(',') if x.strip()]
    out_root = Path(args.out)
    generated = []
    overview_pages = ('idle', 'ready', 'phone_qr', 'phone_paired',
                      'settings', 'startup_failed')
    manifest = {'generated': [], 'synthetic_only': True,
                'note': 'macOS Tk render unless run on Windows; synthetic data only'}
    root = tk.Tk()
    root.withdraw()
    try:
        for language in languages:
            for scale in scales:
                root.withdraw()
                try:
                    root.tk.call('tk', 'scaling', 1.333333 * max(1.0, scale))
                except Exception:
                    pass
                overview_items = []
                with mock.patch.object(launcher, 'load_ui_language',
                                       return_value=language), \
                        mock.patch.object(launcher, 'save_ui_language'):
                    for scene in pages:
                        app = None
                        try:
                            app, backend = setup_scene(root, language, scene)
                            root.deiconify()
                            root.update()
                            path = (out_root / language /
                                    ('scale-%s' % ('%g' % scale)) /
                                    (scene + '.png'))
                            capture(root, path)
                            manifest['generated'].append({
                                'language': language, 'scale': scale,
                                'scene': scene, 'path': str(path)})
                            generated.append(path)
                            if scene in overview_pages:
                                overview_items.append(
                                    (path, '%s / %s' % (language, scene)))
                        finally:
                            if app is not None:
                                app.closed = True
                                try:
                                    app._cancel_callbacks()
                                except Exception:
                                    pass
                            try:
                                for child in list(root.winfo_children()):
                                    child.destroy()
                                root.unbind_all('<MouseWheel>')
                            except Exception:
                                pass
                if len(scales) == 1 and overview_items:
                    try:
                        overview = make_overview(
                            overview_items,
                            out_root / language / 'overview.png')
                        if overview:
                            manifest.setdefault('overviews', []).append(str(overview))
                    except Exception as error:
                        manifest.setdefault('overview_errors', []).append(
                            type(error).__name__)
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    (out_root / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({'ok': True, 'count': len(generated),
                      'out': str(out_root)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
