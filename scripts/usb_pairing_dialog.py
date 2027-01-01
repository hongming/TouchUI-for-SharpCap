"""TouchUI USB 触控屏 pairing window (standard-library Tk).

The Windows launcher opens this as an in-process window backed by its
launcher-owned USB relay manager; closing the window only closes the UI and
does not stop an authorized display's relay.  The script can still be run
standalone for manual pairing, in which case it owns and stops its session.
"""
import os
import sys
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bridge.config import normalize_ui_language  # noqa: E402
from bridge.usb_session import UsbTouchDisplaySession  # noqa: E402
from scripts.launcher_i18n import translate  # noqa: E402

BG, PANEL, TEXT, DIM = '#0b0d12', '#161b26', '#f2f4f8', '#8a93a6'
ACCENT, OK, BAD, BTN = '#ffd166', '#7ee787', '#ff8a8a', '#1f2838'

STATE_KEYS = {
    'disabled': 'USB 中继已关闭',
    'waiting_device': '等待 USB 触控屏',
    'connecting': '正在连接 USB 触控屏',
    'unpaired': 'USB 触控屏等待确认',
    'paired': 'USB 触控屏已配对',
    'connected': 'USB 触控屏已连接',
    'port_busy': 'USB 串口被占用',
    'probe_failed': '等待 USB 触控屏',
    'stopped': 'USB 中继已关闭',
}


class UsbPairingDialog(object):
    def __init__(self, root, session=None, on_close=None, language='zh-CN'):
        self.root = root
        self._owns_session = session is None
        self.session = session if session is not None else UsbTouchDisplaySession()
        self._on_close = on_close
        self.language = normalize_ui_language(language)
        self._closed = False
        self._after_id = None
        self._paired_sig = None
        root.title(self._t('USB 触控屏配对'))
        root.configure(bg=BG)
        root.geometry('420x440')
        root.minsize(380, 380)
        try:
            root.protocol('WM_DELETE_WINDOW', self.close)
        except Exception:
            pass
        self._build()
        self.refresh()

    def _t(self, key, **variables):
        return translate(self.language, key, **variables)

    def _build(self):
        tk.Label(self.root, text=self._t('USB 触控屏配对'), bg=BG, fg=TEXT,
                 font=('Helvetica', 18, 'bold')).pack(pady=(16, 4))
        status_row = tk.Frame(self.root, bg=BG)
        status_row.pack(fill='x', padx=16, pady=(0, 10))
        self.status = tk.Label(status_row, text=self._t('正在查找串口…'), bg=BG,
                               fg=DIM, font=('Helvetica', 12))
        self.status.pack(side='left', fill='x', expand=True)
        self.enable_btn = tk.Button(
            status_row, text=self._t('启用 USB 中继'), bg=BTN, fg=TEXT,
            activebackground=OK, command=self._enable)
        self.pending_frame = tk.Frame(self.root, bg=PANEL, padx=14, pady=10)
        self.pending_frame.pack(fill='x', padx=16)
        tk.Label(self.pending_frame, text=self._t('核对屏幕上显示的配对码'),
                 bg=PANEL, fg=DIM, font=('Helvetica', 11)).pack()
        self.code = tk.Label(self.pending_frame, text='------', bg=PANEL,
                             fg=ACCENT, font=('Helvetica', 34, 'bold'))
        self.code.pack(pady=(4, 6))
        row = tk.Frame(self.pending_frame, bg=PANEL)
        row.pack()
        self.label_entry = tk.Entry(row, width=16)
        self.label_entry.insert(0, 'Scope screen')
        self.label_entry.pack(side='left', padx=(0, 8))
        self.confirm_btn = tk.Button(row, text=self._t('确认配对'), bg=BTN,
                                     fg=TEXT, activebackground=OK,
                                     command=self._confirm)
        self.confirm_btn.pack(side='left')
        tk.Label(self.root, text=self._t('已配对设备'), bg=BG, fg=DIM,
                 font=('Helvetica', 11)).pack(anchor='w', padx=18, pady=(14, 4))
        self.paired_frame = tk.Frame(self.root, bg=BG)
        self.paired_frame.pack(fill='both', expand=True, padx=16)
        self.message = tk.Label(self.root, text='', bg=BG, fg=OK,
                                font=('Helvetica', 11))
        self.message.pack(pady=8)

    def _status_snapshot(self):
        if hasattr(self.session, 'status'):
            try:
                return self.session.status()
            except Exception:
                pass
        running = bool(getattr(self.session, 'running', False))
        port = getattr(self.session, 'port', None)
        error = getattr(self.session, 'last_error', None)
        return {'running': running, 'alive': running, 'port': port,
                'last_error': error,
                'state': 'connected' if running else (
                    'port_busy' if error else 'disabled')}

    def _status_text(self, status):
        state = status.get('state') or 'disabled'
        text = self._t(STATE_KEYS.get(state, 'USB 中继已关闭'))
        port = status.get('port')
        if state in ('connected', 'paired') and port:
            text = '%s · %s' % (text, port)
        elif state == 'waiting_device' and status.get('last_error') == 'incompatible_device':
            text = self._t('等待 USB 触控屏')
        elif state == 'port_busy' and status.get('port'):
            text = '%s · %s' % (text, status.get('port'))
        return text

    def _confirm(self):
        pending = self.session.pending()
        if not pending:
            return
        device_id = pending[0]['device_id']
        label = self.label_entry.get().strip() or device_id
        if self.session.confirm(device_id, label):
            self.message.config(
                text=self._t('已确认配对，请查看屏幕是否显示已连接。'), fg=OK)
        self.refresh()

    def _revoke(self, device_id):
        if self.session.revoke(device_id):
            self.message.config(
                text=self._t('已移除设备；屏幕将需要重新配对。'), fg=ACCENT)
        self.refresh()

    def _enable(self):
        if hasattr(self.session, 'set_enabled'):
            try:
                self.session.set_enabled(True)
            except Exception:
                pass
        self.refresh()

    def _rebuild_paired(self, paired):
        sig = tuple(sorted(
            (device_id, record.get('label'), record.get('paired_at'))
            for device_id, record in paired.items()))
        if sig == self._paired_sig:
            return
        self._paired_sig = sig
        for child in self.paired_frame.winfo_children():
            child.destroy()
        if not paired:
            tk.Label(self.paired_frame, text=self._t('（无）'),
                     bg=BG, fg=DIM).pack(anchor='w')
        for device_id, record in paired.items():
            row = tk.Frame(self.paired_frame, bg=BG)
            row.pack(fill='x', pady=2)
            tk.Label(row, text=record['label'], bg=BG, fg=TEXT).pack(side='left')
            tk.Button(row, text=self._t('移除'), bg=BTN, fg=BAD,
                      command=lambda d=device_id: self._revoke(d)).pack(side='right')

    def refresh(self):
        if self._closed:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        # Standalone/manual mode owns and starts its relay here.  In the
        # launcher the manager is already owned by the launcher and opening
        # this window never creates a second relay.
        if self._owns_session and not getattr(self.session, 'running', False):
            try:
                self.session.start()
            except Exception:
                pass
        status = self._status_snapshot()
        state = status.get('state') or 'disabled'
        self.status.config(text=self._status_text(status),
                           fg=BAD if state in ('port_busy', 'probe_failed') else DIM)
        if state == 'disabled' and hasattr(self.session, 'set_enabled'):
            self.enable_btn.pack(side='right')
        else:
            self.enable_btn.pack_forget()
        pending = self.session.pending() if state != 'disabled' else []
        if pending:
            self.code.config(text=pending[0]['code'])
            self.confirm_btn.config(state='normal')
        else:
            self.code.config(text='------')
            self.confirm_btn.config(state='disabled')
        self._rebuild_paired(self.session.paired())
        if not self._closed:
            try:
                self._after_id = self.root.after(500, self.refresh)
            except Exception:
                self._after_id = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._owns_session:
            try:
                self.session.stop()
            except Exception:
                pass
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass


def main():
    root = tk.Tk()
    dialog = UsbPairingDialog(root)
    root.protocol('WM_DELETE_WINDOW', dialog.close)
    root.mainloop()


if __name__ == '__main__':
    main()
