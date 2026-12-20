# -*- coding: utf-8 -*-
"""Visual tokens for the second-generation Windows launcher.

Colours and spacing follow the confirmed offline HTML prototype; all values
are plain Tkinter-compatible constants so the launcher keeps zero new runtime
dependencies.  Logical pixel sizes are converted with ``Theme.px`` so Windows
DPI scaling is applied once for geometry while font point sizes scale through
Tk itself.
"""
from __future__ import annotations

COLORS = {
    'window': '#101A28',
    'header': '#111B29',
    'card': '#19293E',
    'card_active': '#20344E',
    'control': '#1A293C',
    'control_hover': '#253951',
    'control_active': '#2D4663',
    'line': '#324258',
    'line_soft': '#24364C',
    'primary': '#FFBF62',
    'primary_hover': '#FFCB83',
    'primary_active': '#F2B04F',
    'primary_text': '#21190C',
    'text': '#EBF1FA',
    'muted': '#A7B9CD',
    'small': '#99AEC5',
    'blue': '#8ACBFF',
    'success': '#72DBB7',
    'warn': '#FFC270',
    'danger': '#FFAB9E',
    'danger_bg': '#3A2429',
    'danger_hover': '#4A2D33',
    'disabled_bg': '#263548',
    'disabled_fg': '#6E8097',
    'focus': '#78D6FF',
    'qr_bg': '#FFFFFF',
    'qr_fg': '#000000',
    'log_bg': '#0D1622',
    'scrim': '#172538',
}

# Tall narrow launcher window (logical pixels at 100% DPI): the launcher only
# starts SharpCap and offers local/QR entry, so it must not open large or
# maximized.  The portrait strip keeps settings and diagnostics comfortable
# without a wide window covering SharpCap.  Operators can still resize it.
WINDOW_WIDTH = 360
WINDOW_HEIGHT = 720
WINDOW_MIN_WIDTH = 340
WINDOW_MIN_HEIGHT = 600
HEADER_HEIGHT = 56
PAGE_PAD_X = 18
PAGE_PAD_Y = 18
PRIMARY_HEIGHT = 62
BUTTON_HEIGHT = 52
ROW_HEIGHT = 58
TILE_HEIGHT = 168
ICON_BUTTON = 48
CORNER = 14
CARD_CORNER = 16


def _pick_family(root, candidates, fallback):
    try:
        available = set(tk_families(root))
    except Exception:
        available = set()
    for name in candidates:
        if name in available:
            return name
    return fallback or (candidates[-1] if candidates else 'TkDefaultFont')


def tk_families(root):
    import tkinter.font as tkfont
    return tkfont.families(root)


class Theme(object):
    def __init__(self, root):
        import tkinter.font as tkfont
        self.root = root
        try:
            scaling = float(root.tk.call('tk', 'scaling'))
        except Exception:
            scaling = 1.333333
        # Tk scaling is pixels-per-point; 96 DPI is 1.3333.  Never shrink
        # below 1.0 on macOS where Tk reports point-like scaling.
        self.scale = max(1.0, scaling / 1.333333)
        try:
            default_family = tkfont.nametofont('TkDefaultFont').actual('family')
        except Exception:
            default_family = 'TkDefaultFont'
        self.family = _pick_family(
            root,
            ('Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC',
             'Hiragino Sans GB', 'Noto Sans CJK SC', 'Segoe UI', 'Arial',
             default_family),
            default_family)
        self.mono_family = _pick_family(
            root, ('Consolas', 'Cascadia Mono', 'Menlo', 'Courier New',
                   'Courier', default_family), default_family)
        self.colors = dict(COLORS)
        # Reuse named Tk fonts per root and never let Python's Font.__del__
        # call back into Tcl from a worker thread when a UI is collected.
        cache = getattr(root, '_launcher_theme_fonts', None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                setattr(root, '_launcher_theme_fonts', cache)
            except Exception:
                pass
        specs = {
            'title': (self.family, 20, 'bold'),
            'heading': (self.family, 17, 'bold'),
            'body': (self.family, 12, 'normal'),
            'body_bold': (self.family, 12, 'bold'),
            'small': (self.family, 10, 'normal'),
            'small_bold': (self.family, 10, 'bold'),
            'tiny': (self.family, 9, 'normal'),
            'button_primary': (self.family, 14, 'bold'),
            'button': (self.family, 12, 'bold'),
            'button_small': (self.family, 11, 'normal'),
            'tile_title': (self.family, 14, 'bold'),
            'tile_sub': (self.family, 10, 'normal'),
            'code': (self.mono_family, 24, 'bold'),
            'log': (self.mono_family, 9, 'normal'),
            'status': (self.family, 11, 'bold'),
        }
        self.fonts = {}
        for key, (family, size, weight) in specs.items():
            font = cache.get((family, size, weight))
            if font is None:
                font = tkfont.Font(root=root, family=family, size=size,
                                   weight=weight)
                try:
                    font.delete_font = False
                except Exception:
                    pass
                cache[(family, size, weight)] = font
            self.fonts[key] = font

    def px(self, logical):
        return max(1, int(round(float(logical) * self.scale)))

    def color(self, name):
        return self.colors.get(name, name)


def enable_dpi_awareness():
    """Ask Windows for per-monitor DPI awareness before creating Tk."""
    if os_name() != 'nt':
        return False
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            return True
        except Exception:
            pass
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            return True
        except Exception:
            return False
    except Exception:
        return False


def os_name():
    import os
    return os.name
