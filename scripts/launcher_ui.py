# -*- coding: utf-8 -*-
"""Page rendering and layout for the second-generation launcher.

The UI layer only renders state owned by ``LauncherApp`` and forwards user
intent through callbacks on that controller.  It never calls the network,
spawns processes, reads credentials or decides Gateway ownership itself.
"""
from __future__ import annotations

import math
import os
import time
import tkinter as tk

from scripts.launcher_widgets import (Spinner, StarryArt, TouchButton,
                                      draw_icon, draw_logo, rounded_rect)
from scripts.launcher_theme import (CORNER, HEADER_HEIGHT, PAGE_PAD_X,
                                    PAGE_PAD_Y, PRIMARY_HEIGHT, ROW_HEIGHT,
                                    TILE_HEIGHT, WINDOW_HEIGHT,
                                    WINDOW_MIN_HEIGHT, WINDOW_MIN_WIDTH,
                                    WINDOW_WIDTH, Theme)


def normalize_minimized_placement(flags, show_cmd):
    """Clear a pending "restore to maximized" from a minimized placement.

    A launch path may start the app with a maximized show state and
    ``start_minimized`` iconifies it before the startup guard runs; Windows
    then remembers WPF_RESTORETOMAXIMIZED and a later taskbar restore fills
    the screen instead of returning to the compact portrait window.  Keep
    the window minimized but make the next restore use its normal geometry.
    """
    flags = int(flags or 0)
    show_cmd = int(show_cmd or 0)
    if show_cmd in (2, 6, 7) and (flags & 0x0002):
        return flags & ~0x0002, 7
    return flags, show_cmd


class ScrollArea(tk.Frame):
    """Vertical-only scroll area used by settings, diagnostics and logs."""

    def __init__(self, master, theme):
        self.theme = theme
        super(ScrollArea, self).__init__(master, bg=theme.color('window'))
        self.canvas = tk.Canvas(self, bg=theme.color('window'),
                                highlightthickness=0, bd=0)
        self.scrollbar = tk.Canvas(self, width=theme.px(12),
                                   bg=theme.color('window'),
                                   highlightthickness=0, bd=0)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.scrollbar.grid(row=0, column=1, sticky='ns')
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.inner = tk.Frame(self.canvas, bg=theme.color('window'))
        self._window = self.canvas.create_window((0, 0), window=self.inner,
                                                 anchor='nw')
        self.inner.bind('<Configure>', self._on_inner)
        self.canvas.bind('<Configure>', self._on_canvas)
        self.scrollbar.bind('<Configure>', lambda e: self._draw_scrollbar())
        self.scrollbar.bind('<Button-1>', self._on_scroll_click)
        self.scrollbar.bind('<B1-Motion>', self._on_scroll_drag)
        self._scroll_first = 0.0
        self._scroll_last = 1.0
        self._scroll_drag = False

    def _on_inner(self, event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        except Exception:
            pass

    def _on_canvas(self, event=None):
        try:
            width = event.width if event is not None else self.canvas.winfo_width()
            self.canvas.itemconfigure(self._window, width=max(1, width))
        except Exception:
            pass
        self._draw_scrollbar()

    def _on_scroll(self, first, last):
        try:
            self._scroll_first = float(first)
            self._scroll_last = float(last)
        except Exception:
            self._scroll_first, self._scroll_last = 0.0, 1.0
        self._draw_scrollbar()

    def _draw_scrollbar(self):
        try:
            if not self.scrollbar.winfo_exists():
                return
        except Exception:
            return
        self.scrollbar.delete('all')
        h = self.scrollbar.winfo_height()
        w = self.scrollbar.winfo_width()
        if h <= 1 or w <= 1 or self._scroll_last >= 0.999:
            return
        pad = self.theme.px(2)
        thumb_w = max(self.theme.px(5), w - pad * 2)
        x0 = (w - thumb_w) / 2.0
        y0 = max(pad, int(h * self._scroll_first))
        y1 = min(h - pad, max(y0 + self.theme.px(28), int(h * self._scroll_last)))
        rounded_rect(self.scrollbar, x0, y0, x0 + thumb_w, y1,
                     thumb_w / 2.0, fill=self.theme.color('line'), outline='')
        if self._scroll_drag:
            rounded_rect(self.scrollbar, x0, y0, x0 + thumb_w, y1,
                         thumb_w / 2.0, fill=self.theme.color('blue'), outline='')

    def _on_scroll_click(self, event=None):
        self._scroll_drag = True
        self._on_scroll_drag(event)

    def _on_scroll_drag(self, event=None):
        try:
            h = max(1, self.scrollbar.winfo_height())
            y = event.y if event is not None else 0
            self.canvas.yview_moveto(max(0.0, min(1.0, y / float(h))))
            self._draw_scrollbar()
        except Exception:
            pass
        return 'break'

    def yview_fraction(self):
        try:
            return self.canvas.yview()[0]
        except Exception:
            return 0.0

    def set_yview(self, fraction):
        try:
            self.canvas.yview_moveto(fraction)
        except Exception:
            pass


class LauncherUI(object):
    def __init__(self, root, app):
        self.root = root
        self.app = app
        self.theme = Theme(root)
        self.header = None
        self.host = None
        self.page_frame = None
        self.scroll = None
        self.wrap_labels = []
        self.cleanup = []
        self.back_button = None
        self.settings_button = None
        self.language_button = None
        self.header_title_label = None
        self.language_menu = None
        self.language_menu_buttons = {}
        self.language_menu_heading = None
        self.primary_button = None
        self.secondary_button = None
        self.status_label = None
        self.note = None
        self.start_stage_label = None
        self.start_spinner = None
        self.pair_countdown_label = None
        self.qr_canvas = None
        self.log_box = None
        self.pin_label = None
        self.pin_toggle = None
        self.pin_copy = None
        self.pin_feedback = None
        self.allow_lan_switch = None
        self.usb_status_label = None
        self.usb_toggle_button = None
        self._startup_guard_after = None
        self._startup_guard_after_late = None
        self._startup_guard_after_late2 = None
        self._startup_guard_after_map = None
        self._startup_guard_after_idle = None
        self._setup_window()
        self._build_shell()

    # -- shell ------------------------------------------------------------
    def _setup_window(self):
        t = self.theme
        root = self.root
        root.configure(bg=t.color('window'))
        scale = t.scale
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        width = t.px(WINDOW_WIDTH)
        height = t.px(WINDOW_HEIGHT)
        avail_w = max(t.px(320), screen_w - t.px(40))
        avail_h = max(t.px(360), screen_h - t.px(110))
        width = min(width, avail_w)
        height = min(height, avail_h)
        try:
            # Never inherit a maximized/zoomed state from the window manager.
            # Leave withdrawn/iconic roots alone so background tests and
            # --start-all launches keep their current visibility.
            if str(root.state()) not in ('withdrawn', 'iconic', 'normal'):
                root.state('normal')
        except Exception:
            pass
        root.geometry('%dx%d' % (width, height))
        root.minsize(min(t.px(WINDOW_MIN_WIDTH), avail_w),
                     min(t.px(WINDOW_MIN_HEIGHT), avail_h))
        root.resizable(True, True)
        self._initial_width = width
        self._initial_height = height
        # Some Windows launch paths (for example a shortcut/.cmd wrapper that
        # passes a maximized show state) apply the maximize after Tk is
        # constructed and mapped.  Re-check on idle and shortly afterwards so
        # the compact startup size wins.  On Windows, also consult Win32
        # IsZoomed/ShowWindow directly: a window maximized by the startup show
        # state can still report Tk state "normal", in which case wm geometry
        # alone would not restore it.
        try:
            self._startup_guard_after_idle = self.root.after_idle(
                self._apply_compact_startup_window)
            self._startup_guard_after = self.root.after(
                80, self._apply_compact_startup_window)
            self._startup_guard_after_late = self.root.after(
                400, self._apply_compact_startup_window)
            # The OS can apply a maximized launch show state slightly later
            # (after start_minimized already iconified the window); check once
            # more while minimized so the restore-to-maximized flag is cleared.
            self._startup_guard_after_late2 = self.root.after(
                1000, self._apply_compact_startup_window)
        except Exception:
            self._startup_guard_after_idle = None
            self._startup_guard_after = None
            self._startup_guard_after_late = None
            self._startup_guard_after_late2 = None
        # Taskbar restore / deiconify: re-check so a launch path that made the
        # window remember "restore to maximized" still lands on the compact
        # portrait size when the user brings the launcher back.
        try:
            self.root.bind('<Map>', self._on_root_map, add='+')
        except Exception:
            pass

    def _win32_window_frame(self):
        if os.name != 'nt':
            return 0
        try:
            frame = self.root.wm_frame()
            if not frame:
                return 0
            return int(str(frame), 16)
        except Exception:
            return 0

    def _apply_compact_startup_window(self):
        if getattr(self.app, 'closed', False):
            return
        try:
            state = str(self.root.state())
            user32 = None
            hwnd = 0
            if os.name == 'nt':
                try:
                    import ctypes
                    user32 = ctypes.windll.user32
                    hwnd = self._win32_window_frame()
                except Exception:
                    user32 = None
                    hwnd = 0
            zoomed_os = bool(user32 and hwnd and user32.IsZoomed(hwnd))
            if state in ('iconic', 'withdrawn') and not zoomed_os:
                if os.name == 'nt' and hwnd:
                    self._clear_restore_to_maximized(user32, hwnd)
                return
            restored = False
            if state in ('zoomed', 'maximized'):
                self.root.state('normal')
                restored = True
            if zoomed_os:
                try:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    restored = True
                except Exception:
                    pass
            width = self.root.winfo_width()
            height = self.root.winfo_height()
            if (restored or width > self._initial_width or
                    height > self._initial_height):
                self.root.geometry('%dx%d' % (self._initial_width,
                                              self._initial_height))
        except Exception:
            pass

    def _on_root_map(self, event=None):
        if getattr(self.app, 'closed', False):
            return
        try:
            handle = self._startup_guard_after_map
            if handle:
                try:
                    self.root.after_cancel(handle)
                except Exception:
                    pass
            self._startup_guard_after_map = self.root.after(
                30, self._apply_compact_startup_window)
        except Exception:
            pass

    def _clear_restore_to_maximized(self, user32, hwnd):
        """Keep a minimized window minimized but clear WPF_RESTORETOMAXIMIZED."""
        try:
            import ctypes
            from ctypes import wintypes

            class POINT(ctypes.Structure):
                _fields_ = [('x', wintypes.LONG), ('y', wintypes.LONG)]

            class RECT(ctypes.Structure):
                _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG),
                            ('right', wintypes.LONG), ('bottom', wintypes.LONG)]

            class WINDOWPLACEMENT(ctypes.Structure):
                _fields_ = [('length', wintypes.UINT), ('flags', wintypes.UINT),
                            ('showCmd', wintypes.UINT),
                            ('ptMinPosition', POINT),
                            ('ptMaxPosition', POINT),
                            ('rcNormalPosition', RECT)]

            user32.GetWindowPlacement.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(WINDOWPLACEMENT)]
            user32.GetWindowPlacement.restype = wintypes.BOOL
            user32.SetWindowPlacement.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(WINDOWPLACEMENT)]
            user32.SetWindowPlacement.restype = wintypes.BOOL
            placement = WINDOWPLACEMENT()
            placement.length = ctypes.sizeof(WINDOWPLACEMENT)
            if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
                return
            flags, show_cmd = normalize_minimized_placement(
                placement.flags, placement.showCmd)
            if (flags == placement.flags and show_cmd == placement.showCmd):
                return
            placement.flags = flags
            placement.showCmd = show_cmd
            user32.SetWindowPlacement(hwnd, ctypes.byref(placement))
        except Exception:
            pass

    def _build_shell(self):
        t = self.theme
        self.header = tk.Frame(self.root, bg=t.color('header'),
                               height=t.px(HEADER_HEIGHT))
        self.header.pack(fill='x', side='top')
        self.header.pack_propagate(False)
        line = tk.Frame(self.root, bg=t.color('line_soft'),
                        height=max(1, t.px(1)))
        line.pack(fill='x', side='top')
        self.host = tk.Frame(self.root, bg=t.color('window'))
        self.host.pack(fill='both', expand=True, side='top')
        self.host.bind('<Configure>', self._on_host_configure, add='+')
        self.root.bind('<Escape>', self._on_escape, add='+')
        try:
            self.root.bind_all('<MouseWheel>', self._on_mousewheel, add='+')
        except Exception:
            pass

    def destroy(self):
        for attr in ('_startup_guard_after', '_startup_guard_after_late',
                     '_startup_guard_after_late2',
                     '_startup_guard_after_map',
                     '_startup_guard_after_idle'):
            handle = getattr(self, attr, None)
            if handle:
                try:
                    self.root.after_cancel(handle)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._destroy_language_menu()
        self._run_cleanup()
        try:
            self.root.unbind_all('<MouseWheel>')
        except Exception:
            pass

    def _run_cleanup(self):
        for fn in list(self.cleanup):
            try:
                fn()
            except Exception:
                pass
        self.cleanup = []

    def _on_host_configure(self, event=None):
        try:
            width = event.width if event is not None else self.host.winfo_width()
            if width > 1:
                self._update_wraps(width)
                self._sync_header_title(width)
        except Exception:
            pass

    def _update_wraps(self, width=None):
        try:
            root_w = width if width else max(self.root.winfo_width(),
                                             self._initial_width)
        except Exception:
            root_w = self._initial_width
        for label, margin in list(self.wrap_labels):
            try:
                if label.winfo_exists():
                    label.configure(wraplength=max(self.theme.px(120),
                                                   int(root_w - margin)))
            except Exception:
                pass

    def _on_mousewheel(self, event):
        if self.scroll is None:
            return None
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
        except Exception:
            widget = None
        if widget is None:
            return None
        # Let Text widgets scroll themselves.
        if isinstance(widget, tk.Text):
            return None
        parent = widget
        inside = False
        while parent is not None:
            if parent is self.scroll.canvas:
                inside = True
                break
            try:
                parent = parent.master
            except Exception:
                parent = None
        if not inside:
            return None
        delta = getattr(event, 'delta', 0)
        if abs(delta) >= 120:
            units = -int(delta / 120) * 2
        else:
            units = -1 if delta > 0 else 1
        try:
            self.scroll.canvas.yview_scroll(units, 'units')
        except Exception:
            pass
        return 'break'

    def _on_escape(self, event=None):
        if self.app.closed:
            return None
        self.app.handle_escape()
        return 'break'

    # -- small layout helpers --------------------------------------------
    def s(self, logical):
        return self.theme.px(logical)

    def color(self, name):
        return self.theme.color(name)

    def make_label(self, parent, text, style='body', fg=None, anchor='center',
                   justify=None, wrap=True, margin=0, bg=None):
        if fg is None:
            fg = self.color('text')
        if bg is None:
            bg = parent.cget('bg')
        if justify is None:
            justify = {'w': 'left', 'e': 'right'}.get(anchor, 'center')
        lbl = tk.Label(parent, text=text, bg=bg, fg=fg,
                       font=self.theme.fonts.get(style, self.theme.fonts['body']),
                       anchor=anchor, justify=justify)
        if wrap:
            self.wrap_labels.append(
                (lbl, 2 * self.s(PAGE_PAD_X) + self.s(margin)))
        return lbl

    def centered(self, parent, max_logical=350):
        try:
            root_w = max(self.root.winfo_width(), self._initial_width)
            content_logical = max(220, root_w / self.theme.scale - 2 * PAGE_PAD_X)
        except Exception:
            content_logical = 400
        pad = max(0, (content_logical - max_logical) / 2.0)
        wrap = tk.Frame(parent, bg=self.color('window'))
        wrap.pack(fill='x', padx=self.s(pad))
        return wrap

    def add_primary(self, parent, text, command, icon=None, max_logical=350,
                    state='normal', text_color=None, wrapper=None):
        host = wrapper if wrapper is not None else self.centered(parent, max_logical)
        btn = TouchButton(host, self.theme, text=text, command=command,
                          kind='primary', icon=icon, height=62,
                          state=state, text_color=text_color)
        btn.pack(fill='x')
        self.primary_button = btn
        return btn

    def add_button(self, parent, text, command, icon=None, kind='secondary',
                   height=52, state='normal', width=None, **kwargs):
        btn = TouchButton(parent, self.theme, text=text, command=command,
                          kind=kind, icon=icon, height=height, state=state,
                          width=width, **kwargs)
        return btn

    def add_row(self, parent, text, command, icon=None, subtitle=None,
                state='normal', height=58, gap=4, **kwargs):
        budgeted = callable(height)
        if budgeted:
            # 15R4B-7: a Settings row keeps its nominal height until the
            # whole page exists; _finalize_settings_rows() then fits every
            # row into the 360x720 window budget (see _settings_row_height).
            height = height()
        btn = TouchButton(parent, self.theme, text=text, command=command,
                          kind='row', icon=icon, subtitle=subtitle,
                          height=height, state=state, **kwargs)
        if budgeted:
            self._settings_rows.append((btn, height))
        btn.pack(fill='x', pady=(0, self.s(gap)))
        return btn

    def add_link(self, parent, text, command, icon=None, state='normal',
                 fg=None):
        btn = TouchButton(parent, self.theme, text=text, command=command,
                          kind='link', icon=icon, height=44, state=state,
                          text_color=fg or self.color('blue'))
        btn.pack(pady=(self.s(4), self.s(2)))
        return btn

    def add_card(self, parent, bg='card', padx=18, pady=14, border=True):
        frame = tk.Frame(parent, bg=self.color(bg),
                         highlightbackground=self.color('line'),
                         highlightthickness=1 if border else 0,
                         padx=self.s(padx), pady=self.s(pady), bd=0)
        return frame

    def spot(self, parent, icon, tone='gold'):
        t = self.theme
        size = t.px(84)
        canvas = tk.Canvas(parent, width=size, height=size,
                           bg=parent.cget('bg'), highlightthickness=0, bd=0)
        fills = {'gold': '#2B2A24', 'ok': '#17362F', 'warn': '#3B2C1F',
                 'blue': '#172D40'}
        colors = {'gold': t.color('warn'), 'ok': t.color('success'),
                  'warn': t.color('warn'), 'blue': t.color('blue')}
        pad = t.px(3)
        canvas.create_oval(pad, pad, size - pad, size - pad,
                           fill=fills.get(tone, fills['gold']), outline='')
        draw_icon(canvas, icon, size / 2.0, size / 2.0, t.px(42),
                  colors.get(tone, t.color('warn')), width=1.6)
        canvas.pack(pady=(0, self.s(8)))
        return canvas

    def page_title(self, parent, text, subtitle=None, style='title'):
        lbl = self.make_label(parent, text, style=style)
        lbl.pack(pady=(self.s(4), self.s(4)))
        if subtitle:
            sub = self.make_label(parent, subtitle, style='body',
                                  fg=self.color('muted'), margin=8)
            sub.pack(pady=(0, self.s(12)))
        return lbl

    def note_box(self, parent, text):
        card = self.add_card(parent, bg='scrim', padx=18, pady=14, border=True)
        card.pack(fill='x', pady=(self.s(6), self.s(14)))
        lbl = self.make_label(card, text, style='body', anchor='w',
                              justify='left', margin=40)
        lbl.pack(fill='x')
        return card

    # -- USB relay compact status ----------------------------------------
    def _usb_status_key(self):
        state = ((self.app.usb_status or {}).get('state') or 'disabled')
        return {
            'disabled': 'USB 中继已关闭',
            'stopped': 'USB 中继已关闭',
            'waiting_device': '等待 USB 触控屏',
            'connecting': '正在连接 USB 触控屏',
            'unpaired': 'USB 触控屏等待确认',
            'paired': 'USB 触控屏已配对',
            'connected': 'USB 触控屏已连接',
            'port_busy': 'USB 串口被占用',
            'probe_failed': '等待 USB 触控屏',
        }.get(state, 'USB 中继已关闭')

    def usb_status_text(self):
        key = self._usb_status_key()
        state = ((self.app.usb_status or {}).get('state') or 'disabled')
        gateway = (self.app.snapshot or {}).get('gateway') or {}
        if state == 'connected' and self.app.snapshot and not gateway.get('health_ok'):
            key = 'USB 触控屏已连接（等待控制服务）'
        return self.app._t('USB 触控屏：{status}', status=self.app._t(key))

    def usb_status_color(self):
        state = ((self.app.usb_status or {}).get('state') or 'disabled')
        if state == 'connected':
            return self.color('success')
        if state in ('port_busy', 'probe_failed'):
            return self.color('warn')
        if state in ('paired', 'connecting', 'unpaired'):
            return self.color('blue')
        return self.color('muted')

    def _add_usb_status_row(self, body, pady=(0, 0)):
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=pady)
        label = self.make_label(row, self.usb_status_text(), style='small',
                                fg=self.usb_status_color())
        label.pack(side='left')
        enabled = bool((self.app.usb_status or {}).get('enabled'))
        busy = bool(getattr(self.app, '_usb_busy', False) or self.app.busy)
        button = TouchButton(
            row, self.theme,
            text=self.app._t('关闭 USB 中继' if enabled else '启用 USB 中继'),
            command=self.app.toggle_usb_relay, kind='link', height=36,
            state='disabled' if busy else 'normal',
            text_color=self.color('blue'))
        button.pack(side='left', padx=(self.s(8), 0))
        self.usb_status_label = label
        self.usb_toggle_button = button

    def update_usb_status(self):
        if getattr(self.app, 'closed', False):
            return
        label = getattr(self, 'usb_status_label', None)
        if label is not None:
            try:
                if label.winfo_exists():
                    label.configure(text=self.usb_status_text(),
                                    fg=self.usb_status_color())
            except Exception:
                pass
        button = getattr(self, 'usb_toggle_button', None)
        if button is not None:
            try:
                if button.winfo_exists():
                    enabled = bool((self.app.usb_status or {}).get('enabled'))
                    busy = bool(getattr(self.app, '_usb_busy', False) or self.app.busy)
                    button.configure(
                        text=self.app._t('关闭 USB 中继' if enabled else '启用 USB 中继'),
                        state='disabled' if busy else 'normal')
            except Exception:
                pass

    # -- rendering --------------------------------------------------------
    def render(self, preserve_scroll=True):
        if self.app.closed:
            return
        scroll_pos = self.scroll.yview_fraction() if self.scroll else 0.0
        had_scroll = self.scroll is not None
        self._run_cleanup()
        self._destroy_language_menu()
        self.wrap_labels = []
        self.primary_button = None
        self.secondary_button = None
        self.status_label = None
        self.note = None
        self.start_stage_label = None
        self.start_spinner = None
        self.pair_countdown_label = None
        self.qr_canvas = None
        self.log_box = None
        self.pin_label = None
        self.pin_toggle = None
        self.pin_copy = None
        self.pin_feedback = None
        self.allow_lan_switch = None
        self.usb_status_label = None
        self.usb_toggle_button = None
        self.standalone_state_label = None
        self.standalone_detail_label = None
        self.standalone_track_labels = []
        self.standalone_retry_button = None
        self.standalone_cancel_button = None
        self.standalone_master_row = None
        self.standalone_rows = {}
        self._mirror_aliases()
        if self.page_frame is not None:
            try:
                self.page_frame.destroy()
            except Exception:
                pass
        self.page_frame = tk.Frame(self.host, bg=self.color('window'))
        self.page_frame.pack(fill='both', expand=True)
        self.scroll = None
        self._render_header()
        page = self.app.page
        method = getattr(self, '_render_' + page, None)
        if method is None:
            method = self._render_error
        method()
        if getattr(self.app, 'language_menu_open', False):
            self._build_language_menu()
        self._mirror_aliases()
        self.root.update_idletasks()
        self._update_wraps()
        if preserve_scroll and had_scroll and self.scroll is not None:
            try:
                self.root.after_idle(lambda frac=scroll_pos: self._restore_scroll(frac))
            except Exception:
                self._restore_scroll(scroll_pos)

    def _restore_scroll(self, frac):
        if not self.app.closed and self.scroll is not None:
            self.scroll.set_yview(frac)

    def _mirror_aliases(self):
        app = self.app
        app.primary_button = self.primary_button
        app.status_label = self.status_label
        app.note = self.note
        app.pin_label = self.pin_label
        app.pin_feedback = self.pin_feedback
        app.log_box = self.log_box
        app.allow_lan_toggle = self.allow_lan_switch
        app.start_stage_label = self.start_stage_label
        app.qr_canvas = self.qr_canvas
        app.pair_countdown_label = self.pair_countdown_label

    def _header_title_text(self, width=None):
        try:
            if width is None:
                width = self.root.winfo_width()
            if not width or width <= 1:
                width = self._initial_width
        except Exception:
            width = self._initial_width
        if width < self.s(356):
            return 'TouchUI'
        return 'TouchUI for SharpCap'

    def _sync_header_title(self, width=None):
        label = getattr(self, 'header_title_label', None)
        if label is None:
            return
        try:
            if label.winfo_exists():
                text = self._header_title_text(width)
                if label.cget('text') != text:
                    label.configure(text=text)
        except Exception:
            pass

    def _render_header(self):
        t = self.theme
        for child in list(self.header.winfo_children()):
            child.destroy()
        self.back_button = None
        self.settings_button = None
        self.language_button = None
        self.header_title_label = None
        pad = t.px(10)
        target = self.app.back_target()
        show_back = target is not None and self.app.page not in (
            'starting', 'phone_enabling')
        if self.app.page == 'phone_enabling' and self.app.phone_error:
            show_back = True
        left = tk.Frame(self.header, bg=t.color('header'))
        left.pack(side='left', fill='y', padx=(pad, 0))
        if show_back:
            self.back_button = TouchButton(
                left, t, text='', command=self.app.go_back, kind='icon',
                icon='back', width=44, height=44, bg=t.color('header'),
                text_color=t.color('muted'), icon_color=t.color('text'))
            self.back_button.pack(side='left')
        else:
            size = t.px(34)
            logo = tk.Canvas(left, width=size, height=size,
                             bg=t.color('header'), highlightthickness=0, bd=0)
            logo.pack(pady=t.px(11))
            draw_logo(logo, 0, 0, size)
        title = tk.Label(self.header, text=self._header_title_text(),
                         bg=t.color('header'), fg=t.color('text'),
                         font=t.fonts['body_bold'])
        title.pack(side='left', padx=(t.px(8), 0))
        self.header_title_label = title
        if self.app.can_open_settings():
            self.settings_button = TouchButton(
                self.header, t, text='', command=self.app.open_settings,
                kind='icon', icon='gear', width=44, height=44,
                bg=t.color('header'), text_color=t.color('muted'),
                icon_color=t.color('muted'))
            self.settings_button.pack(side='right', padx=(0, t.px(8)))
        self.language_button = TouchButton(
            self.header, t, text=self.app._language_name(self.app.language),
            command=self.app.toggle_language_menu, kind='secondary',
            icon='globe', height=44, font=t.fonts['button_small'],
            radius=12)
        self.language_button.pack(
            side='right',
            padx=(0, t.px(6) if self.settings_button is not None else t.px(10)))

    # -- language menu ----------------------------------------------------
    def show_language_menu(self):
        if self.app.closed:
            return
        self._build_language_menu()

    def hide_language_menu(self):
        self._destroy_language_menu()

    def _destroy_language_menu(self):
        if self.language_menu is not None:
            try:
                self.language_menu.destroy()
            except Exception:
                pass
        self.language_menu = None
        self.language_menu_buttons = {}
        self.language_menu_heading = None

    def _focus_language_menu_button(self, button):
        if self.language_menu is None or self.app.closed:
            return
        try:
            if button is not None and button.winfo_exists():
                button.focus_set()
        except Exception:
            pass

    def _build_language_menu(self):
        if self.app.closed or not getattr(self.app, 'language_menu_open', False):
            return
        self._destroy_language_menu()
        t = self.theme
        menu = tk.Frame(self.root, bg=t.color('card'),
                        highlightbackground=t.color('line'),
                        highlightthickness=max(1, t.px(1)), bd=0)
        heading = tk.Label(menu, text=self.app._t('界面语言'),
                           bg=t.color('card'), fg=t.color('muted'),
                           font=t.fonts['small_bold'], anchor='w')
        heading.pack(fill='x', padx=t.px(14), pady=(t.px(10), t.px(6)))
        for code in ('zh-CN', 'zh-TW', 'en'):
            selected = (code == self.app.language)
            btn = TouchButton(
                menu, t, text=self.app._language_name(code),
                command=lambda c=code: self.app.choose_language(c),
                kind='primary' if selected else 'secondary',
                height=48, font=t.fonts['button_small'])
            btn.pack(fill='x', padx=t.px(10),
                     pady=(0, t.px(10) if code == 'en' else t.px(6)))
            self.language_menu_buttons[code] = btn
        menu.place(relx=1.0, x=-t.px(12),
                   y=t.px(HEADER_HEIGHT) + t.px(6),
                   anchor='ne', width=t.px(236))
        menu.lift()
        self.language_menu = menu
        self.language_menu_heading = heading
        focus = self.language_menu_buttons.get(self.app.language) or \
            self.language_menu_buttons.get('en')
        try:
            self.root.after_idle(
                lambda w=focus: self._focus_language_menu_button(w))
        except Exception:
            self._focus_language_menu_button(focus)

    def _prepare(self, scroll=False, pad_x=PAGE_PAD_X, pad_y=PAGE_PAD_Y):
        if scroll:
            self.scroll = ScrollArea(self.page_frame, self.theme)
            self.scroll.pack(fill='both', expand=True)
            parent = self.scroll.inner
        else:
            parent = tk.Frame(self.page_frame, bg=self.color('window'))
            parent.pack(fill='both', expand=True)
        body = tk.Frame(parent, bg=self.color('window'))
        body.pack(fill='both', expand=True, padx=self.s(pad_x),
                  pady=self.s(pad_y))
        return body

    def _center_body(self, pad_y=0):
        outer = tk.Frame(self.page_frame, bg=self.color('window'))
        outer.pack(fill='both', expand=True)
        outer.grid_rowconfigure(0, weight=1)
        outer.grid_rowconfigure(2, weight=1)
        outer.grid_columnconfigure(0, weight=1)
        body = tk.Frame(outer, bg=self.color('window'))
        body.grid(row=1, column=0, sticky='ew', padx=self.s(PAGE_PAD_X),
                  pady=self.s(pad_y))
        return body

    # -- pages ------------------------------------------------------------
    def _render_checking(self):
        body = self._center_body()
        sp = Spinner(body, self.theme, size=64)
        sp.pack(pady=(0, self.s(12)))
        sp.start()
        self.start_spinner = sp
        self.cleanup.append(sp.stop)
        self.page_title(body, self.app._t('正在检查…'),
                        self.app._t('正在检查 SharpCap、Bridge 和 Gateway…'))

    def _render_idle(self):
        t = self.theme
        try:
            root_h = max(self.root.winfo_height(), self._initial_height)
            art_logical = max(150, min(280, int(root_h / t.scale) - 360))
        except Exception:
            art_logical = 280
        art = StarryArt(self.page_frame, t, height=art_logical)
        art.pack(fill='x', pady=(0, self.s(2)))
        outer = tk.Frame(self.page_frame, bg=t.color('window'))
        outer.pack(fill='both', expand=True)
        outer.grid_rowconfigure(0, weight=1)
        outer.grid_rowconfigure(2, weight=1)
        outer.grid_columnconfigure(0, weight=1)
        body = tk.Frame(outer, bg=t.color('window'))
        body.grid(row=1, column=0, sticky='ew', padx=self.s(PAGE_PAD_X),
                  pady=(self.s(2), self.s(14)))
        self.page_title(body, self.app._t('准备开始观测'),
                        self.app._t('启动后，可在这台电脑或手机上控制 SharpCap。'))
        self.add_primary(body, self.app._t('一键启动'), self.app.start_all,
                         icon='play')

    def _render_starting(self):
        body = self._center_body()
        sp = Spinner(body, self.theme, size=64)
        sp.pack(pady=(0, self.s(10)))
        sp.start()
        self.start_spinner = sp
        self.cleanup.append(sp.stop)
        self.page_title(body, self.app._t('正在准备观测'))
        stage = self.start_stage_text()
        lbl = self.make_label(body, stage, style='body',
                              fg=self.color('muted'))
        lbl.pack(pady=(self.s(4), 0))
        self.start_stage_label = lbl

    def start_stage_text(self):
        mapping = {
            'sharpcap': '正在启动 SharpCap',
            'bridge': '正在建立连接',
            'gateway': '正在启动控制服务',
            'console': '正在准备控制台',
        }
        key = mapping.get(self.app.start_stage, '正在准备启动')
        return self.app._t(key)

    def update_start_stage(self):
        if self.start_stage_label is not None:
            try:
                self.start_stage_label.configure(text=self.start_stage_text())
            except Exception:
                pass

    def _render_ready(self):
        body = self._center_body(pad_y=0)
        status = self.make_label(body, '●  ' + self.app._t('SharpCap 已连接'),
                                 style='status', fg=self.color('success'))
        status.pack(pady=(self.s(2), self.s(2)))
        self.status_label = status
        self.page_title(body, self.app._t('在哪里控制？'))
        grid = tk.Frame(body, bg=self.color('window'))
        grid.pack(fill='x', pady=(self.s(8), self.s(10)))
        grid.grid_columnconfigure(0, weight=1, uniform='tiles')
        grid.grid_columnconfigure(1, weight=1, uniform='tiles')
        gap = self.s(12)
        state = 'disabled' if self.app.busy else 'normal'
        local_card = TouchButton(
            grid, self.theme, text=self.app._t('本机控制'),
            subtitle=self.app._t('打开控制台'), icon='pc', kind='tile',
            height=min(TILE_HEIGHT, max(142, int(self._content_logical_h() * 0.32))),
            command=self.app.on_card_local, state=state)
        local_card.grid(row=0, column=0, sticky='nsew', padx=(0, gap // 2))
        phone_sub = (self.app._t('配对另一台设备')
                     if self.app.paired_confirmed else self.app._t('扫码连接'))
        phone_card = TouchButton(
            grid, self.theme, text=self.app._t('手机控制'),
            subtitle=phone_sub, icon='phone', kind='tile',
            height=min(TILE_HEIGHT, max(142, int(self._content_logical_h() * 0.32))),
            icon_color=self.color('warn'),
            command=self.app.on_card_phone, state=state)
        phone_card.grid(row=0, column=1, sticky='nsew', padx=(gap // 2, 0))
        self.local_card = local_card
        self.phone_card = phone_card
        gateway = (self.app.snapshot or {}).get('gateway') or {}
        if gateway.get('lan_enabled'):
            if self.app.paired_confirmed:
                text = self.app._t('已完成手机配对　·　关闭访问')
            else:
                text = self.app._t('局域网访问已开启　·　关闭访问')
            close_link = TouchButton(
                body, self.theme, text=text, icon='wifi',
                command=self.app.ask_disable_lan, kind='link', height=44,
                text_color=self.color('muted'),
                icon_color=self.color('success'),
                state='disabled' if self.app.busy else 'normal')
            close_link.pack(pady=(self.s(4), 0))
            self.allow_lan_switch = close_link
        else:
            footer = self.make_label(body, self.app._t('当前仅允许本机访问'),
                                     style='small', fg=self.color('muted'))
            footer.pack(pady=(self.s(8), 0))
            self.allow_lan_switch = None
        self.note = footer if not gateway.get('lan_enabled') else None
        self._add_usb_status_row(body, pady=(self.s(4), 0))
        self._mirror_aliases()

    def _content_logical_h(self):
        try:
            return max(380, int(self.root.winfo_height() / self.theme.scale) - HEADER_HEIGHT)
        except Exception:
            return 480

    def _render_gateway_stopped(self):
        body = self._center_body()
        self.spot(body, 'warn', 'warn')
        self.page_title(body, self.app._t('控制服务尚未启动'),
                        self.app._t('SharpCap 连接正常，但本机控制服务尚未运行。启动后即可在本机或手机上控制。'))
        self.add_primary(body, self.app._t('启动控制服务'),
                         self.app.start_gateway, icon='play')
        self.add_link(body, self.app._t('连接诊断'), self.app.show_diagnostics)

    def _render_local(self):
        body = self._center_body()
        self.spot(body, 'pc', 'blue')
        self.page_title(body, self.app._t('本机登录'),
                        self.app._t('在这台电脑的浏览器中输入六位连接码。'))
        code_text = self.app.masked_code_text()
        code = self.make_label(body, code_text, style='code')
        code.pack(pady=(self.s(2), self.s(4)))
        self.pin_label = code
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=(self.s(2), self.s(6)))
        no_code = not self.app.short_code
        toggle_text = (self.app._t('隐藏连接码') if self.app.pin_visible
                       else self.app._t('显示连接码'))
        self.pin_toggle = TouchButton(
            row, self.theme, text=toggle_text, command=self.app.toggle_pin,
            kind='link', height=44, state='disabled' if (no_code or self.app.busy)
            else 'normal', text_color=self.color('blue'))
        self.pin_toggle.pack(side='left', padx=(0, self.s(8)))
        self.pin_copy = TouchButton(
            row, self.theme, text=self.app._t('复制连接码'),
            icon='copy', command=self.app.copy_short_code,
            kind='secondary', height=46,
            state='disabled' if (no_code or self.app.busy) else 'normal')
        self.pin_copy.pack(side='left')
        if self.app.pin_feedback_key:
            feedback = self.make_label(
                body, self.app._t(self.app.pin_feedback_key),
                style='small_bold', fg=self.color('success'))
        else:
            feedback = self.make_label(body, '', style='small_bold',
                                       fg=self.color('success'))
        feedback.pack(pady=(0, self.s(4)))
        self.pin_feedback = feedback
        self.add_primary(
            body, self.app._t('打开本机控制台'),
            self.app.open_local_console,
            state='disabled' if (self.app.busy or self.app.pin_opening) else 'normal')
        self.native_console_button = TouchButton(
            body, self.theme, text=self.app._t('打开原生控制台（深色）'),
            command=self.app.open_native_console, kind='secondary', height=48,
            state='disabled' if (self.app.busy or self.app.pin_opening) else 'normal')
        self.native_console_button.pack(pady=(self.s(8), 0))
        self.usb_pairing_button = TouchButton(
            body, self.theme, text=self.app._t('USB 触控屏配对…'),
            command=self.app.open_usb_pairing, kind='secondary', height=48,
            state='disabled' if (self.app.busy or self.app.pin_opening) else 'normal')
        self.usb_pairing_button.pack(pady=(self.s(8), 0))
        self._add_usb_status_row(body, pady=(self.s(4), 0))
        note = self.make_label(body, self.app._t('此连接码仅用于本机，手机请扫码连接。'),
                               style='small', fg=self.color('muted'))
        note.pack(pady=(self.s(8), 0))
        self._mirror_aliases()

    def _render_desktop(self):
        body = self._center_body()
        self.spot(body, 'check', 'ok')
        self.page_title(
            body, self.app._t('已请求打开本机控制台'),
            self.app._t('本机控制台已自动登录，无需输入连接码。')
            if getattr(self.app, 'local_auto_login', False)
            else self.app._t('请在浏览器中输入连接码，完成登录。'))
        self.add_primary(body, self.app._t('查看本机连接码'),
                         self.app.open_local_from_desktop, icon=None,
                         state='disabled' if self.app.busy else 'normal')
        self.native_console_button = TouchButton(
            body, self.theme, text=self.app._t('打开原生控制台（深色）'),
            command=self.app.open_native_console, kind='secondary', height=48,
            state='disabled' if (self.app.busy or self.app.pin_opening) else 'normal')
        self.native_console_button.pack(pady=(self.s(8), 0))
        self.usb_pairing_button = TouchButton(
            body, self.theme, text=self.app._t('USB 触控屏配对…'),
            command=self.app.open_usb_pairing, kind='secondary', height=48,
            state='disabled' if (self.app.busy or self.app.pin_opening) else 'normal')
        self.usb_pairing_button.pack(pady=(self.s(8), 0))
        self._add_usb_status_row(body, pady=(self.s(4), 0))
        if self.app.pin_feedback_key:
            feedback_text = self.app._t(self.app.pin_feedback_key)
        else:
            feedback_text = ''
        self.pin_feedback = self.make_label(
            body, feedback_text, style='small_bold', fg=self.color('success'))
        self.pin_feedback.pack(pady=(self.s(6), 0))
        self.add_link(body, self.app._t('返回控制中心'), self.app.go_ready)

    def _render_phone_permission(self):
        body = self._prepare(scroll=True, pad_y=16)
        self.spot(body, 'wifi', 'gold')
        self.page_title(body, self.app._t('允许手机连接？'),
                        self.app._t('手机和电脑需连接同一个可信的私人网络。'))
        self.note_box(body, self.app._t(
            '开启后，同一局域网内的设备可以访问登录页面。\n控制服务可能需要重启，现有连接可能中断。\n请先确认底座已停止移动。'))
        self.add_primary(body, self.app._t('允许连接并显示二维码'),
                         self.app.confirm_enable_lan,
                         state='disabled' if self.app.busy else 'normal')
        self.add_link(body, self.app._t('取消'), self.app.go_ready,
                      fg=self.color('muted'))

    def _render_phone_enabling(self):
        if self.app.phone_error:
            body = self._center_body()
            self.spot(body, 'warn', 'warn')
            self.page_title(body, self.app.phone_error.get('title') or self.app._t('无法开启手机连接'),
                            self.app.phone_error.get('message') or self.app._t('无法启用局域网访问，请查看运行日志。'))
            self.add_primary(body, self.app._t('重新尝试'),
                             self.app.confirm_enable_lan,
                             state='disabled' if self.app.busy else 'normal')
            row = tk.Frame(body, bg=self.color('window'))
            row.pack(pady=(self.s(2), 0))
            self.add_button(row, self.app._t('返回'), self.app.go_ready,
                            kind='secondary', height=48).pack(side='left', padx=self.s(6))
            self.add_button(row, self.app._t('连接诊断'),
                            self.app.show_diagnostics,
                            kind='secondary', height=48).pack(side='left', padx=self.s(6))
            return
        body = self._center_body()
        sp = Spinner(body, self.theme, size=64)
        sp.pack(pady=(0, self.s(10)))
        sp.start()
        self.start_spinner = sp
        self.cleanup.append(sp.stop)
        self.page_title(body, self.app._t('正在开启手机连接'),
                        self.app._t('正在重新启动控制服务…'))

    def _render_phone_qr(self):
        body = self._center_body(pad_y=0)
        if self.app.pair_error:
            self.spot(body, 'warn', 'warn')
            self.page_title(body, self.app._t('无法生成配对二维码'),
                            self.app.pair_error.get('message') or
                            self.app._t('无法生成配对二维码；请确认 Gateway 已允许局域网连接，并查看运行日志。'))
            self.add_primary(body, self.app._t('重新尝试'),
                             lambda: self.app.request_pairing(refresh=True),
                             state='disabled' if self.app.busy else 'normal')
            row = tk.Frame(body, bg=self.color('window'))
            row.pack(pady=(self.s(2), 0))
            self.add_button(row, self.app._t('返回'), self.app.go_ready,
                            kind='secondary', height=48).pack(side='left', padx=self.s(6))
            self.add_button(row, self.app._t('连接诊断'), self.app.show_diagnostics,
                            kind='secondary', height=48).pack(side='left', padx=self.s(6))
            return
        pairing = self.app.pairing
        has_url = bool(pairing and pairing.get('url') and self.app.pairing_valid())
        heading = self.make_label(body, self.app._t('用手机相机扫码连接'),
                                  style='heading')
        heading.pack(pady=(0, self.s(1)))
        sub = self.make_label(body, self.app._t('手机和电脑需在同一局域网'),
                              style='small', fg=self.color('small'))
        sub.pack(pady=(0, self.s(4)))
        if has_url:
            # Reserve the fixed heading/countdown/button height and let the
            # code use whatever remains of the tall narrow window (5px modules
            # at the default 360x720 size, still enlarging on bigger windows).
            try:
                available = (int(self.root.winfo_height())
                             - self.s(HEADER_HEIGHT) - self.s(4))
            except Exception:
                available = self.s(360)
            max_size = min(self.s(238),
                           max(self.s(150), available - self.s(132)))
            qr_canvas, drawn = self._draw_qr(pairing.get('url'), max_size, body)
            qr_canvas.pack(pady=(self.s(2), self.s(3)))
            self.qr_canvas = qr_canvas
            remain = self.app.pairing_remaining()
            label_text = self.app._t('一次有效 · {remaining} 后过期',
                                     remaining=self._format_remaining(remain))
            remain_lbl = self.make_label(body, label_text, style='body_bold',
                                         fg=self.color('text'))
            remain_lbl.pack(pady=(0, self.s(1)))
            self.pair_countdown_label = remain_lbl
            if not pairing.get('flow_id'):
                hint = self.make_label(
                    body, self.app._t('扫码后，请在手机上确认已进入控制台。'),
                    style='tiny', fg=self.color('muted'))
                hint.pack(pady=(0, self.s(2)))
        else:
            sp = Spinner(body, self.theme, size=64)
            sp.pack(pady=(self.s(22), self.s(8)))
            sp.start()
            self.start_spinner = sp
            self.cleanup.append(sp.stop)
            loading = self.make_label(
                body, self.app._t('正在生成配对二维码…'),
                style='body', fg=self.color('muted'))
            loading.pack(pady=(0, self.s(8)))
            self.pair_countdown_label = None
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=(self.s(1), 0))
        self.add_button(row, self.app._t('无法连接？'),
                        self.app.show_phone_help, kind='link', height=44,
                        text_color=self.color('blue')).pack(
                            side='left', padx=self.s(6))
        self.add_button(row, self.app._t('刷新二维码'),
                        lambda: self.app.request_pairing(refresh=True),
                        icon='refresh', kind='secondary', height=48,
                        state='disabled' if self.app.busy else 'normal').pack(
                            side='left', padx=self.s(6))

    def _format_remaining(self, seconds):
        seconds = max(0, int(math.ceil(seconds)))
        return '%02d:%02d' % (seconds // 60, seconds % 60)

    def _draw_qr(self, url, max_size, parent):
        from bridge.qr_code import qr_matrix
        matrix = qr_matrix(url)
        count = len(matrix)
        quiet = 4
        total = count + quiet * 2
        cell = max(2, int(max_size) // total)
        size = cell * total
        canvas = tk.Canvas(parent, width=size, height=size,
                           bg=self.color('qr_bg'), highlightthickness=0, bd=0)
        for y, row in enumerate(matrix):
            for x, value in enumerate(row):
                if value:
                    x0 = (quiet + x) * cell
                    y0 = (quiet + y) * cell
                    canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                            fill=self.color('qr_fg'),
                                            outline='')
        return canvas, size

    def _render_phone_expired(self):
        body = self._center_body()
        self.spot(body, 'warn', 'warn')
        self.page_title(body, self.app._t('二维码已过期'),
                        self.app._t('重新生成后，请在 10 分钟内扫码。'))
        self.add_primary(body, self.app._t('刷新二维码'),
                         lambda: self.app.request_pairing(refresh=True),
                         icon='refresh',
                         state='disabled' if self.app.busy else 'normal')
        self.add_link(body, self.app._t('返回连接中心'), self.app.go_ready,
                      fg=self.color('muted'))

    def _render_phone_paired(self):
        body = self._center_body()
        self.spot(body, 'check', 'ok')
        self.page_title(body, self.app._t('手机配对成功'),
                        self.app._t('请在手机上继续操作。\n电脑端可最小化，请保持启动器运行。'))
        self.add_primary(body, self.app._t('完成'), self.app.finish_paired)
        self.add_link(body, self.app._t('配对另一台设备'),
                      lambda: self.app.request_pairing(refresh=True))

    def _render_phone_help(self):
        body = self._prepare(scroll=True, pad_y=16)
        self.page_title(body, self.app._t('手机打不开页面？'))
        text = '\n'.join([
            self.app._t('1. 确认手机和电脑连接同一个局域网（同一 Wi-Fi 或路由器）。'),
            self.app._t('2. 避免使用访客 Wi-Fi，检查 VPN 是否隔离了设备。'),
            self.app._t('3. 检查 Windows 防火墙是否允许 TouchUI 在专用网络中访问该端口。'),
            self.app._t('4. 若仍无法连接，可在电脑上暂时使用本机控制。'),
        ])
        self.note_box(body, text)
        self.add_primary(body, self.app._t('返回扫码'), self.app.return_to_qr)
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=(self.s(2), 0))
        self.add_button(row, self.app._t('暂时使用本机'),
                        self.app.use_local_instead, kind='secondary',
                        height=48).pack(side='left', padx=self.s(6))
        self.add_button(row, self.app._t('连接诊断'), self.app.show_diagnostics,
                        kind='secondary', height=48).pack(side='left', padx=self.s(6))

    def _render_missing_bridge(self):
        body = self._prepare(scroll=True, pad_y=14)
        self.spot(body, 'warn', 'warn')
        self.page_title(body, self.app._t('SharpCap 已经在运行'),
                        self.app._t('还需要加载 TouchUI 控制脚本。'))
        text = self.app._t(
            '1. 在 SharpCap 中打开 Scripting。\n'
            '2. 选择 Run Script。\n'
            '3. 选择 sharpcap_start.py。')
        self.note_box(body, text)
        self.add_button(body, self.app._t('打开脚本所在文件夹'),
                        self.app.open_script_folder, icon='folder',
                        kind='secondary', height=50).pack(fill='x', pady=(0, self.s(8)))
        self.add_primary(body, self.app._t('已完成，重新连接'),
                         self.app.reconnect_bridge, icon='refresh',
                         state='disabled' if self.app.busy else 'normal')
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=(self.s(2), 0))
        self.add_button(row, self.app._t('返回'), self.app.go_idle_or_home,
                        kind='link', height=42, text_color=self.color('muted')).pack(
                            side='left', padx=self.s(6))
        self.add_button(row, self.app._t('查看技术详情'),
                        self.app.show_diagnostics, kind='link', height=42).pack(
                            side='left', padx=self.s(6))
        small = self.make_label(
            body, self.app._t('也可以正常关闭 SharpCap 后重新启动 TouchUI。'),
            style='tiny', fg=self.color('muted'))
        small.pack(pady=(self.s(6), 0))

    def _render_error(self):
        err = self.app.error_state or {}
        body = self._center_body()
        self.spot(body, 'warn', 'warn')
        title = err.get('title') or self.app._t('启动失败')
        message = err.get('message') or self.app._t('请查看运行日志或点“重试”。')
        self.page_title(body, title, message)
        retry_label = err.get('retry_label') or self.app._t('重新尝试')
        retry_action = err.get('retry_action')
        if retry_action:
            self.add_primary(body, retry_label, self.app.retry_from_error,
                             state='disabled' if self.app.busy else 'normal')
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(pady=(self.s(4), 0))
        self.add_button(row, self.app._t('连接诊断'),
                        self.app.show_diagnostics, kind='secondary',
                        height=48).pack(side='left', padx=self.s(6))
        self.add_button(row, self.app._t('运行日志'), self.app.show_logs,
                        kind='secondary', height=48).pack(side='left', padx=self.s(6))
        if err.get('back_target'):
            self.add_link(body, self.app._t('返回'), self.app.go_back,
                          fg=self.color('muted'))

    def _group_heading(self, parent, text, top=3, bottom=1):
        lbl = self.make_label(parent, text, style='small_bold',
                              fg=self.color('small'), anchor='w')
        lbl.pack(fill='x', pady=(self.s(top), self.s(bottom)))
        return lbl

    def _render_settings(self):
        body = self._prepare(scroll=True, pad_y=4)
        self._settings_body = body
        self._settings_rows = []
        title = self.make_label(body, self.app._t('设置'), style='heading',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(1)))
        self._group_heading(body, self.app._t('连接'), top=2)
        gateway = (self.app.snapshot or {}).get('gateway') or {}
        ready = self.app.runtime_state == 'ready'
        lan_on = bool(gateway.get('lan_enabled'))
        if not ready and not lan_on:
            lan_sub = self.app._t('启动后可开启手机访问')
            lan_state = 'disabled'
        else:
            lan_sub = self.app._t('已开启') if lan_on else self.app._t('仅本机')
            lan_state = 'disabled' if self.app.busy else 'normal'
        lan_row = self.add_row(
            body, self.app._t('局域网访问'),
            self.app.settings_lan_action, icon='wifi', subtitle=lan_sub,
            state=lan_state, gap=3, height=self._settings_row_height)
        self.allow_lan_switch = lan_row
        code_sub = self.app._t('显示、隐藏或复制六位连接码')
        if not self.app.short_code:
            code_sub = self.app._t('不可用')
        self.add_row(
            body, self.app._t('本机连接码'),
            self.app.open_local_from_settings, icon='pc',
            subtitle=code_sub,
            state='disabled' if (not self.app.short_code or self.app.busy) else 'normal',
            gap=3, height=self._settings_row_height)
        self.add_row(
            body, self.app._t('无屏主机启动'),
            self.app.show_standalone_settings, icon='play',
            subtitle=self.app.standalone_summary_text(),
            height=lambda: self._settings_row_height(50),
            state='disabled' if self.app.busy else 'normal', gap=3)

        self._group_heading(body, self.app._t('帮助与诊断'), top=2)
        self.add_row(
            body, self.app._t('连接诊断'), self.app.show_diagnostics, icon='info',
            subtitle=self.app._t('查看 SharpCap、Bridge 与 Gateway 状态'),
            gap=3, height=self._settings_row_height)
        self.add_row(
            body, self.app._t('故障排除'), self.app.show_troubleshooting,
            icon='warn',
            subtitle=self.app._t('无法启动、无法扫码或连接失败时的步骤'),
            gap=3, height=self._settings_row_height)
        self.add_row(
            body, self.app._t('运行日志'), self.app.show_logs,
            icon='folder', subtitle=self.app._t('查看本次运行的记录'),
            gap=3, height=self._settings_row_height)
        self.add_row(
            body, self.app._t('高级选项'), self.app.show_advanced,
            icon='gear', subtitle=self.app._t('刷新状态、启动或停止控制服务等'),
            gap=3, height=self._settings_row_height)

        self._group_heading(body, self.app._t('关于'), top=2)
        # 15R4B-7: the About card is a full-width card (fill='x', no
        # horizontal border) with single-line labels: the product name, the
        # build marker and the note each take exactly one text line on every
        # Tk font stack, and the note is fitted to the card by width (never
        # wrapped), so the card height depends on the host line height only.
        about = tk.Frame(body, bg=self.color('card'), padx=0, pady=0, bd=0,
                         highlightthickness=0)
        about.pack(fill='x', pady=(0, self.s(3)))
        name = self.make_label(about, 'TouchUI for SharpCap', style='body_bold',
                               anchor='w', wrap=False)
        name.pack(fill='x', padx=self.s(14))
        build = (getattr(self.app.backend, 'expected_build', None) or '—')
        ver = self.make_label(
            about, self.app._t('构建：{build}', build=build),
            style='small', fg=self.color('muted'), anchor='w', wrap=False)
        ver.pack(fill='x', padx=self.s(14))
        note_text = self.app._t('独立、非官方的本地优先 SharpCap 触控伴随应用。')
        note = tk.Label(about, text=note_text, bg=about.cget('bg'),
                        fg=self.color('muted'),
                        font=self.theme.fonts.get('small', self.theme.fonts['body']),
                        anchor='w', justify='left', wrap=False)
        self._settings_note = (note, note_text, about)
        try:
            self._ellipsize_settings_note(note, note_text)
        except Exception:
            pass
        note.pack(fill='x', padx=self.s(14), pady=(self.s(2), 0))
        back = self.add_button(body, self.app._t('返回启动器'),
                               self.app.go_back, kind='link', height=44)
        back.pack(pady=(self.s(2), self.s(0)))
        self._finalize_settings_rows()

    @staticmethod
    def _pack_vertical_pad(widget):
        """Vertical pack/grid padding (pixels) a widget adds to its parent."""
        try:
            m = widget.winfo_manager()
            if m == 'pack':
                pady = widget.pack_info().get('pady') or 0
            elif m == 'grid':
                pady = widget.grid_info().get('pady') or 0
            else:
                return 0
            if isinstance(pady, (tuple, list)):
                return int(pady[0]) + int(pady[1])
            return 2 * int(pady)
        except Exception:
            return 0

    def _settings_row_height(self, nominal=58):
        """Row height choice for one Settings row (nominal logical px).

        15R4B-7: the Settings page must fit the 360x720 window on every Tk
        font stack (Windows Microsoft YaHei UI renders title, group headings
        and the About card several pixels taller than macOS/Linux Tk).  The
        rows keep their nominal touch height while the whole page fits the
        window budget; otherwise _finalize_settings_rows() applies the same
        height to every row so the page scrolls only as a last resort."""
        return nominal

    def _finalize_settings_rows(self):
        """15R4B-7: fit the Settings rows into the 360x720 window budget.

        Called once at the end of _render_settings(), after every child of
        the page exists.  Rows keep their nominal touch height while the
        page fits the compact window; otherwise every row is reduced with
        the same common height, found by stepping one pixel at a time and
        re-measuring the whole page as Tk lays it out (the scrollbar appears
        or disappears with the height, which changes the viewport width and
        the wrapped subtitle heights).  The common height never goes below a
        readable floor; the page then scrolls instead."""
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        budget = self._settings_height_budget()
        rows = list(getattr(self, '_settings_rows', []))
        if budget is None or not rows:
            return
        body = self._settings_body
        try:
            inner = self.scroll.inner
        except Exception:
            inner = None

        def page_height():
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            try:
                if inner is not None:
                    return int(inner.winfo_reqheight())
            except Exception:
                pass
            return int(body.winfo_reqheight())

        if page_height() <= budget:
            return
        floor_px = self.s(40)
        nominal = self.s(max(n for _r, n in rows))
        chosen = nominal
        for px in range(nominal, floor_px - 1, -1):
            chosen = px
            for row, nominal_i in rows:
                new_h = min(self.s(nominal_i), px)
                if abs(new_h - row._fixed_height) <= 0.5:
                    continue
                try:
                    self._set_row_height(row, new_h)
                except Exception:
                    continue
            if page_height() <= budget:
                break

    def _set_row_height(self, row, px):
        row._fixed_height = int(px)
        tk.Canvas.configure(row, height=int(px))
        row._redraw()

    def _settings_height_budget(self):
        """Pixels available to the Settings page body in the compact window
        (same budget the launcher tests assert: window minus header)."""
        try:
            from scripts.launcher_theme import WINDOW_HEIGHT, HEADER_HEIGHT
            return self.s(WINDOW_HEIGHT - HEADER_HEIGHT - 1)
        except Exception:
            return None

    def _ellipsize_settings_note(self, label, full_text):
        try:
            label.bind('<Configure>', lambda _e, lbl=label, text=full_text:
                       self._fit_settings_note(lbl, text), add='+')
        except Exception:
            pass
        self._fit_settings_note(label, full_text)

    def _fit_settings_note(self, label, full_text):
        """15R4B-7: fit the About note on one line, never shrink it.

        The note is shown in full whenever the Label's own requested width
        (Tk's text metrics for the face the Label really renders with) fits
        the About card inner width.  Only when the full line does not fit
        (CI X11 Tk substitutes a wider face; or a wide Windows fallback)
        the note is cut with an ellipsis so it stays one line and never
        grows the card.  The Label is measured directly after each candidate
        text is set (the packer uses that same request); a Label that is not
        laid out yet (requested width 0) uses Tk's font measure instead."""
        try:
            if not label.winfo_exists():
                return
            full_text = str(full_text).strip()
            avail = self._settings_note_avail()

            def req_width(cand):
                if label.cget('text') != cand:
                    label.configure(text=cand)
                req = int(label.winfo_reqwidth())
                if req > 0:
                    return req
                try:
                    import tkinter.font as tkfont
                    return int(tkfont.Font(root=self.root,
                                           font=label.cget('font')).measure(cand))
                except Exception:
                    return 0
            # a wide host may measure the full note wider than the card at
            # construction time; try the full text only if it actually fits,
            # otherwise start the ellipsis search (the Label keeps the last
            # candidate measured).
            full_req = req_width(full_text)
            if avail > 0 and 0 < full_req <= avail:
                return
            lo, hi = 0, len(full_text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                cand = full_text[:mid].rstrip() + '…' if mid > 0 else '…'
                if req_width(cand) <= avail:
                    lo = mid
                else:
                    hi = mid - 1
            text = full_text[:lo].rstrip() + '…' if lo > 0 else '…'
            if label.cget('text') != text:
                label.configure(text=text)
        except Exception:
            pass

    def _settings_note_avail(self):
        """Width available to the About note text (pixels)."""
        try:
            info = getattr(self, '_settings_note', None)
            avail = 0
            if info:
                about = info[2]
                if about.winfo_exists():
                    w = about.winfo_width()
                    if w > 1:
                        # 15R4B-7: the card is full-width; its content is
                        # inset by the label padx (s(14)) on both sides plus
                        # the Label's own border (2 px each side).
                        avail = w - 2 * self.s(14) - 6
            if avail <= 0:
                # The card was not laid out yet (withdrawn window): use the
                # geometry the Settings page gets on a 360 px wide window.
                try:
                    root_w = max(self.root.winfo_width(),
                                 int(self._initial_width))
                except Exception:
                    root_w = self.s(360)
                avail = int(root_w) - 2 * self.s(PAGE_PAD_X) - 2 * self.s(14) - 6
                # before the first layout the packer can clamp the About
                # card to its requested width: never measure against more
                # than the smallest text width that must fit at any scale
                try:
                    avail = min(avail, 320 - 2 * self.s(14) - 6)
                except Exception:
                    pass
            return max(40, avail)
        except Exception:
            return 0

    def _standalone_startup_subtitle(self, settings, shortcut):
        state = (shortcut or {}).get('state') or 'unknown'
        if state == 'enabled':
            return self.app._t('已启用 · 登录 Windows 后自动启动')
        if state == 'stale':
            return self.app._t('启动项指向旧位置，可重新启用以更新')
        if state == 'conflict':
            return self.app._t('同名启动项不属于本产品，未改动')
        if state == 'source_manual_only':
            return self.app._t('源码版本仅支持手动启动')
        if state == 'unsupported':
            return self.app._t('仅 Windows 安装版可用')
        if state == 'disabled':
            return self.app._t('未启用')
        return self.app._t('无法确认启动项状态')

    def _render_standalone_settings(self):
        body = self._prepare(scroll=True, pad_y=14)
        title = self.make_label(body, self.app._t('无屏主机启动'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(2)))
        intro = self.make_label(
            body,
            self.app._t('登录 Windows 后按需准备本机运行环境；默认全部关闭，必须由用户明确开启。'),
            style='small', fg=self.color('muted'), anchor='w', justify='left',
            margin=40)
        intro.pack(fill='x', pady=(0, self.s(8)))
        status = self.app.standalone_status
        if not isinstance(status, dict):
            self.make_label(body, self.app._t('正在检查…'), style='small',
                            fg=self.color('muted'), anchor='w').pack(
                                fill='x', pady=(0, self.s(8)))
            status = {}
        settings = status.get('settings') or {}
        shortcut = status.get('shortcut') or {}
        enabled = bool(settings.get('enabled'))
        busy = bool(getattr(self.app, '_standalone_settings_busy', False) or
                    self.app.busy)
        master_state = 'disabled' if busy else 'normal'
        master = self.add_row(
            body, self.app._t('无屏主机模式'),
            lambda: self.app.toggle_standalone('enabled'), icon='play',
            subtitle=(self.app._t('已启用') if enabled else
                      self.app._t('已关闭（默认）')),
            state=master_state, gap=3)
        self.standalone_master_row = master
        self.standalone_rows = {'enabled': master}
        entries = (
            ('start_at_signin', '登录 Windows 后启动'),
            ('start_minimized', '启动后最小化'),
            ('start_gateway', '自动启动本机 Gateway'),
            ('usb_display', '恢复已配对的 USB 显示屏'),
            ('start_sharpcap', 'SharpCap 未运行时启动'),
        )
        for key, label in entries:
            if key == 'start_at_signin':
                subtitle = self._standalone_startup_subtitle(settings, shortcut)
            elif not enabled:
                subtitle = self.app._t('未启用（先开启无屏主机模式）')
            else:
                subtitle = (self.app._t('已启用') if settings.get(key) else
                            self.app._t('未启用'))
            state = 'normal' if (enabled and not busy) else 'disabled'
            row = self.add_row(
                body, self.app._t(label),
                lambda k=key: self.app.toggle_standalone(k), icon='check',
                subtitle=subtitle, state=state, gap=2)
            self.standalone_rows[key] = row
        if getattr(self.app, 'standalone_settings_note', None):
            note = self.add_card(body, bg='scrim', padx=14, pady=8)
            note.pack(fill='x', pady=(self.s(4), self.s(6)))
            self.make_label(note, self.app.standalone_settings_note,
                            style='small', fg=self.color('warn'), anchor='w',
                            justify='left', margin=40).pack(fill='x')
        self.note_box(
            body,
            self.app._t('仅 Level 1：Windows 登录后按下方设置准备本机运行环境。不绕过登录或锁屏，不安装服务，不修改防火墙、局域网或自动登录设置，不自动连接相机或移动望远镜。源码版本不会创建登录启动项。'))
        if busy:
            self.make_label(body, self.app._t('正在保存…'), style='small',
                            fg=self.color('muted'), anchor='w').pack(
                                fill='x', pady=(0, self.s(4)))
        back = self.add_button(body, self.app._t('返回设置'), self.app.go_back,
                               kind='link', height=44)
        back.pack(pady=(self.s(2), self.s(0)))

    def _standalone_tone_color(self, tone):
        return {'ok': self.color('success'),
                'warn': self.color('warn'),
                'error': self.color('danger')}.get(tone, self.color('muted'))

    def _standalone_state_color(self, state):
        if state == 'READY':
            return self.color('success')
        if state == 'ERROR':
            return self.color('danger')
        if state == 'DEGRADED':
            return self.color('warn')
        return self.color('muted')

    def _render_standalone(self):
        body = self._prepare(scroll=True, pad_y=14)
        view = self.app.standalone_view()
        title = self.make_label(body, self.app._t('无屏主机启动'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(4)))
        state = self.make_label(
            body, '●  ' + view['state_text'], style='status',
            fg=self._standalone_state_color(view['state']), anchor='w')
        state.pack(fill='x', pady=(self.s(2), self.s(4)))
        self.standalone_state_label = state
        detail_text = view.get('detail_text') or self.app._t('正在等待启动状态…')
        detail = self.make_label(body, detail_text, style='body',
                                 fg=self.color('text'), anchor='w',
                                 justify='left', margin=40)
        detail.pack(fill='x', pady=(0, self.s(8)))
        self.standalone_detail_label = detail
        card = self.add_card(body, bg='card', padx=14, pady=8)
        card.pack(fill='x', pady=(0, self.s(8)))
        self.standalone_track_labels = []
        for label_text, value_text, tone in view['rows']:
            row = tk.Frame(card, bg=self.color('card'))
            row.pack(fill='x', pady=self.s(2))
            self.make_label(row, label_text, style='small_bold',
                            fg=self.color('muted'), anchor='w',
                            wrap=False).pack(side='left', padx=(0, self.s(12)))
            value = self.make_label(row, value_text, style='small',
                                    fg=self._standalone_tone_color(tone),
                                    anchor='e')
            value.pack(side='right')
            self.standalone_track_labels.append(value)
        self.note_box(
            body,
            self.app._t('关闭窗口会停止本启动器启动的 Gateway 与 USB 中继，不会停止 SharpCap、相机或底座；可在启动器设置中关闭无屏主机模式。'))
        retry = self.add_button(
            body, self.app._t('重试'), self.app.retry_standalone,
            icon='refresh', kind='secondary', height=48,
            state='normal' if view.get('retry') else 'disabled')
        retry.pack(fill='x', pady=(0, self.s(6)))
        self.standalone_retry_button = retry
        cancel = self.add_button(
            body, self.app._t('取消启动'), self.app.cancel_standalone,
            kind='secondary', height=48,
            state='normal' if view.get('cancel') else 'disabled')
        cancel.pack(fill='x', pady=(0, self.s(6)))
        self.standalone_cancel_button = cancel
        self._mirror_aliases()

    def update_standalone_status(self):
        if getattr(self.app, 'closed', False) or self.app.page != 'standalone':
            return
        view = self.app.standalone_view()
        try:
            if self.standalone_state_label is not None:
                self.standalone_state_label.configure(
                    text='●  ' + view['state_text'],
                    fg=self._standalone_state_color(view['state']))
            if self.standalone_detail_label is not None:
                self.standalone_detail_label.configure(
                    text=view.get('detail_text') or
                    self.app._t('正在等待启动状态…'))
            for widget, row in zip(self.standalone_track_labels, view['rows']):
                widget.configure(text=row[1],
                                 fg=self._standalone_tone_color(row[2]))
            if self.standalone_retry_button is not None:
                self.standalone_retry_button.configure(
                    state='normal' if view.get('retry') else 'disabled')
            if self.standalone_cancel_button is not None:
                self.standalone_cancel_button.configure(
                    state='normal' if view.get('cancel') else 'disabled')
        except Exception:
            pass

    def _render_diagnostics(self):
        body = self._prepare(scroll=True, pad_y=14)
        title = self.make_label(body, self.app._t('连接诊断'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(6)))
        lines = self.app.diagnostics_lines()
        card = self.add_card(body, bg='card', padx=16, pady=10)
        card.pack(fill='x', pady=(0, self.s(8)))
        for label_text, value_text, tone in lines:
            row = tk.Frame(card, bg=self.color('card'))
            row.pack(fill='x', pady=self.s(2))
            name = self.make_label(row, label_text, style='small_bold',
                                   fg=self.color('muted'), anchor='nw', wrap=False)
            name.pack(side='left', anchor='n', padx=(0, self.s(12)))
            color = {'ok': self.color('success'), 'warn': self.color('warn'),
                     'error': self.color('danger')}.get(tone, self.color('text'))
            value = self.make_label(row, value_text, style='small', fg=color,
                                    anchor='w', justify='left', margin=160)
            value.pack(side='left', fill='x', expand=True)
        if self.app.busy:
            status = self.make_label(body, self.app._t('正在刷新状态…'),
                                     style='small', fg=self.color('muted'),
                                     anchor='w')
            status.pack(fill='x', pady=(0, self.s(4)))
        self.add_button(body, self.app._t('刷新状态'),
                        lambda: self.app.refresh(clear_failure=True),
                        icon='refresh', kind='secondary', height=46,
                        state='disabled' if self.app.busy else 'normal').pack(
                            fill='x', pady=(0, self.s(7)))
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(fill='x', pady=(0, self.s(4)))
        self.add_button(row, self.app._t('查看运行日志'), self.app.show_logs,
                        kind='secondary', height=46).pack(side='left', expand=True,
                                                         fill='x', padx=(0, self.s(6)))
        self.add_button(row, self.app._t('打开日志目录'), self.app.open_logs,
                        kind='secondary', height=46).pack(side='left', expand=True,
                                                         fill='x', padx=(self.s(6), 0))
        back = self.add_button(body, self.app._t('返回'), self.app.go_back,
                               kind='link', height=42)
        back.pack(pady=(self.s(2), self.s(4)))

    def _render_troubleshooting(self):
        body = self._prepare(scroll=True)
        title = self.make_label(body, self.app._t('故障排除'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(6)))
        text = '\n'.join([
            self.app._t('1. 确认手机和电脑连接同一个局域网，并避免访客 Wi-Fi 或 VPN 隔离。'),
            self.app._t('2. 检查 Windows 防火墙是否允许 TouchUI 在专用网络中访问。'),
            self.app._t('3. 确认 SharpCap 已在运行，并且在 SharpCap 中运行了 sharpcap_start.py。'),
            self.app._t('4. 如果服务无法启动，请在“连接诊断”中查看实际状态和错误。'),
        ])
        self.note_box(body, text)
        self.add_button(body, self.app._t('连接诊断'), self.app.show_diagnostics,
                        icon='info', kind='secondary', height=50).pack(
                            fill='x', pady=(0, self.s(8)))
        self.add_button(body, self.app._t('运行日志'), self.app.show_logs,
                        icon='folder', kind='secondary', height=50).pack(
                            fill='x', pady=(0, self.s(8)))
        back = self.add_button(body, self.app._t('返回设置'), self.app.go_back,
                               kind='link', height=46)
        back.pack(pady=(self.s(4), self.s(8)))

    def _render_logs(self):
        body = self._prepare(scroll=True)
        title = self.make_label(body, self.app._t('运行日志'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(6)))
        box = tk.Text(body, height=16, bg=self.color('log_bg'),
                      fg=self.color('text'), insertbackground=self.color('text'),
                      relief='flat', font=self.theme.fonts['log'], wrap='word',
                      bd=0, padx=self.s(10), pady=self.s(8),
                      highlightthickness=0, highlightbackground=self.color('log_bg'),
                      highlightcolor=self.color('log_bg'))
        box.pack(fill='both', expand=True)
        try:
            entries = self.app._log_entries
            for entry in entries:
                box.insert('end', '[%s] %s\n' % (
                    entry.get('stamp', ''), self.app._log_text(entry)))
            box.see('end')
        except Exception:
            pass
        box.configure(state='disabled')
        self.log_box = box
        row = tk.Frame(body, bg=self.color('window'))
        row.pack(fill='x', pady=(self.s(8), self.s(4)))
        self.add_button(row, self.app._t('打开日志目录'), self.app.open_logs,
                        icon='folder', kind='secondary', height=48).pack(
                            side='left', expand=True, fill='x', padx=(0, self.s(6)))
        self.add_button(row, self.app._t('返回'), self.app.go_back,
                        kind='secondary', height=48).pack(
                            side='left', expand=True, fill='x', padx=(self.s(6), 0))
        self._mirror_aliases()

    def _render_advanced(self):
        body = self._prepare(scroll=True)
        title = self.make_label(body, self.app._t('高级选项'), style='title',
                                anchor='w')
        title.pack(fill='x', pady=(0, self.s(4)))
        snapshot = self.app.snapshot or {}
        gateway = snapshot.get('gateway') or {}
        bridge = snapshot.get('bridge') or {}
        sharpcap = snapshot.get('sharpcap') or {}
        summary = self.make_label(
            body,
            self.app._t('SharpCap：{sharpcap} · Bridge：{bridge} · Gateway：{gateway}',
                        sharpcap=self.app._t('运行中') if sharpcap.get('running') else self.app._t('未运行'),
                        bridge=self.app._t('在线') if bridge.get('ping_ok') else self.app._t('未连接'),
                        gateway=self.app._t('运行中') if gateway.get('health_ok') else self.app._t('未运行')),
            style='small', fg=self.color('muted'), anchor='w', justify='left')
        summary.pack(fill='x', pady=(0, self.s(8)))
        self.add_button(body, self.app._t('刷新状态'),
                        lambda: self.app.refresh(clear_failure=True),
                        icon='refresh', kind='secondary', height=50,
                        state='disabled' if self.app.busy else 'normal').pack(
                            fill='x', pady=(0, self.s(8)))
        can_start = (not self.app.busy and
                     bool(snapshot.get('token_available', True)) and
                     not gateway.get('occupied_by_other') and
                     not gateway.get('health_ok'))
        self.start_gateway_button = self.add_button(
            body, self.app._t('启动 Gateway'), self.app.start_gateway,
            icon='play', kind='secondary', height=50,
            state='normal' if can_start else 'disabled')
        self.start_gateway_button.pack(fill='x', pady=(0, self.s(8)))
        self.observing_button = None
        if self.app.has_observing():
            self.observing_button = self.add_button(
                body, self.app._t('打开观测页'), self.app.open_observing_page,
                kind='secondary', height=50,
                state='normal' if (not self.app.busy and gateway.get('health_ok')) else 'disabled')
            self.observing_button.pack(fill='x', pady=(0, self.s(8)))
        self.add_button(body, self.app._t('打开日志目录'), self.app.open_logs,
                        icon='folder', kind='secondary', height=50).pack(
                            fill='x', pady=(0, self.s(8)))
        separator = tk.Frame(body, bg=self.color('line_soft'),
                             height=max(1, self.s(1)))
        separator.pack(fill='x', pady=self.s(8))
        self.stop_hint = self.make_label(
            body, self.app._t('启动器关闭时会自动停止本启动器启动的 Gateway，也可手动停止；不会停止 SharpCap、相机或底座。底座停止请在控制页操作。'),
            style='small', fg=self.color('muted'), anchor='w', justify='left')
        self.stop_hint.pack(fill='x', pady=(0, self.s(8)))
        self.stop_button = TouchButton(
            body, self.theme, text=self.app._t('停止本启动器启动的 Gateway'),
            command=self.app.stop_gateway, kind='danger', height=50,
            state='normal' if (not self.app.busy and gateway.get('owned')) else 'disabled')
        self.stop_button.pack(fill='x', pady=(0, self.s(8)))
        back = self.add_button(body, self.app._t('返回设置'), self.app.go_back,
                               kind='link', height=46)
        back.pack(pady=(self.s(4), self.s(8)))

    def _render_disable_lan(self):
        body = self._center_body()
        if self.app.busy and self.app.busy_kind == 'lan_disable':
            sp = Spinner(body, self.theme, size=64)
            sp.pack(pady=(0, self.s(10)))
            sp.start()
            self.start_spinner = sp
            self.cleanup.append(sp.stop)
            self.page_title(body, self.app._t('正在关闭手机访问…'))
            return
        self.spot(body, 'wifi', 'gold')
        self.page_title(body, self.app._t('关闭手机访问？'),
                        self.app._t('手机和平板将断开连接。\n控制服务可能需要重新启动。\n请先确认底座已停止移动。'))
        self.add_primary(body, self.app._t('关闭并返回本机模式'),
                         self.app.confirm_disable_lan, wrapper=None)
        self.add_link(body, self.app._t('取消'), self.app.cancel_disable_lan,
                      fg=self.color('muted'))

    # -- live widget updates ---------------------------------------------
    def update_countdown(self, seconds):
        if self.pair_countdown_label is None:
            return
        try:
            if self.pair_countdown_label.winfo_exists():
                self.pair_countdown_label.configure(
                    text=self.app._t('一次有效 · {remaining} 后过期',
                                     remaining=self._format_remaining(seconds)))
        except Exception:
            pass

    def append_log_line(self, stamp, text):
        if self.log_box is None:
            return
        try:
            if not self.log_box.winfo_exists():
                return
            self.log_box.configure(state='normal')
            self.log_box.insert('end', '[%s] %s\n' % (stamp, text))
            self.log_box.see('end')
            self.log_box.configure(state='disabled')
        except Exception:
            pass

    def redraw_log(self):
        if self.log_box is None:
            return
        try:
            if not self.log_box.winfo_exists():
                return
            self.log_box.configure(state='normal')
            self.log_box.delete('1.0', 'end')
            for entry in self.app._log_entries:
                self.log_box.insert('end', '[%s] %s\n' % (
                    entry.get('stamp', ''), self.app._log_text(entry)))
            self.log_box.see('end')
            self.log_box.configure(state='disabled')
        except Exception:
            pass
