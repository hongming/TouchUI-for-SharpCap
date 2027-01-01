# -*- coding: utf-8 -*-
"""Small standard-library Tkinter widgets for the launcher design.

The custom controls draw rounded, touch-sized surfaces on a Canvas and keep
keyboard focus, Enter/Space activation and a visible focus ring.  They do not
own backend state or run background work.
"""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont

from scripts.launcher_theme import COLORS


def rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    """Draw a rounded rectangle and return its canvas item id."""
    r = max(0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


def _line(canvas, x1, y1, x2, y2, color, width):
    canvas.create_line(x1, y1, x2, y2, fill=color, width=width,
                       capstyle='round', joinstyle='round')


def _rounded_box(canvas, x1, y1, x2, y2, r, color, width):
    rounded_rect(canvas, x1, y1, x2, y2, r, outline=color, fill='', width=width)


def draw_icon(canvas, name, cx, cy, size, color, width=None):
    """Draw one of the prototype line icons in a 24-unit viewbox."""
    k = float(size) / 24.0
    width = max(1.5, (width if width is not None else 1.8) * k)

    def X(v):
        return cx + (v - 12.0) * k

    def Y(v):
        return cy + (v - 12.0) * k

    def P(x, y):
        return (X(x), Y(y))

    if name == 'back':
        canvas.create_line(*P(15, 5), *P(8, 12), *P(15, 19), fill=color,
                           width=width, capstyle='round', joinstyle='round')
    elif name == 'play':
        canvas.create_polygon(*P(7, 4), *P(20, 12), *P(7, 20),
                              fill=color, outline='')
    elif name == 'pc':
        _rounded_box(canvas, X(3), Y(4), X(21), Y(17), 2 * k, color, width)
        _line(canvas, *P(12, 17), *P(12, 21), color, width)
        _line(canvas, *P(7, 21), *P(17, 21), color, width)
    elif name == 'phone':
        _rounded_box(canvas, X(6), Y(2), X(18), Y(22), 2.5 * k, color, width)
        _line(canvas, *P(10, 18), *P(14, 18), color, width)
        _line(canvas, *P(10, 5), *P(14, 5), color, width)
    elif name == 'check':
        canvas.create_line(*P(4, 13), *P(9, 18), *P(20, 6), fill=color,
                           width=width, capstyle='round', joinstyle='round')
    elif name == 'warn':
        canvas.create_polygon(*P(12, 3), *P(2, 21), *P(22, 21), fill='',
                              outline=color, width=width, joinstyle='round')
        _line(canvas, *P(12, 9.5), *P(12, 14.5), color, width)
        canvas.create_oval(X(11.1), Y(17.0), X(12.9), Y(18.8),
                           fill=color, outline='')
    elif name == 'wifi':
        for r, y in ((9.5, 8.5), (6.2, 12.2), (2.9, 15.8)):
            canvas.create_arc(X(12 - r), Y(y - r * 0.9),
                              X(12 + r), Y(y + r * 1.1),
                              start=35, extent=110, style='arc',
                              outline=color, width=width)
        canvas.create_oval(X(11.1), Y(18.6), X(12.9), Y(20.4),
                           fill=color, outline='')
    elif name == 'gear':
        pts = []
        for i in range(32):
            angle = i * 2.0 * math.pi / 32.0
            radius = 9.3 if (i % 4) in (0, 1) else 7.0
            pts.extend([X(12 + radius * math.cos(angle)),
                        Y(12 + radius * math.sin(angle))])
        canvas.create_polygon(*pts, fill='', outline=color, width=width,
                              joinstyle='round')
        canvas.create_oval(X(8.4), Y(8.4), X(15.6), Y(15.6),
                           outline=color, width=width)
    elif name == 'refresh':
        canvas.create_arc(X(4), Y(4), X(20), Y(20), start=35, extent=285,
                          style='arc', outline=color, width=width)
        _line(canvas, *P(17.5, 3.8), *P(18.1, 8.0), color, width)
        _line(canvas, *P(18.1, 8.0), *P(13.8, 7.6), color, width)
    elif name == 'globe':
        canvas.create_oval(X(3), Y(3), X(21), Y(21), outline=color, width=width)
        canvas.create_oval(X(8), Y(3), X(16), Y(21), outline=color, width=width)
        _line(canvas, *P(3, 12), *P(21, 12), color, width)
    elif name == 'arrow_right':
        canvas.create_line(*P(9, 5), *P(16, 12), *P(9, 19), fill=color,
                           width=width, capstyle='round', joinstyle='round')
    elif name == 'folder':
        canvas.create_line(*P(3, 7), *P(3, 19), *P(21, 19), *P(21, 8),
                           *P(12, 8), *P(10, 5), *P(3, 5), *P(3, 7),
                           fill=color, width=width, joinstyle='round')
    elif name == 'copy':
        _rounded_box(canvas, X(8), Y(8), X(20), Y(21), 2 * k, color, width)
        canvas.create_line(*P(5, 16), *P(5, 4), *P(15, 4), fill=color,
                           width=width, joinstyle='round')
    elif name == 'stop':
        canvas.create_rectangle(X(6), Y(6), X(18), Y(18), fill=color, outline='')
    elif name == 'info':
        canvas.create_oval(X(3), Y(3), X(21), Y(21), outline=color, width=width)
        _line(canvas, *P(12, 11), *P(12, 17), color, width)
        canvas.create_oval(X(11.1), Y(6.8), X(12.9), Y(8.6), fill=color, outline='')


def draw_logo(canvas, x, y, size):
    """Draw a compact version of the product logo (from assets/pockethc.svg)."""
    k = float(size) / 512.0
    def S(v):
        return x + v * k
    def T(v):
        return y + v * k
    rounded_rect(canvas, x, y, x + size, y + size, 112 * k, fill='#0D1B2A',
                 outline='#233954', width=max(1, int(round(2 * k))))
    rounded_rect(canvas, S(190), T(66), S(452), T(256), 34 * k,
                 fill='#0D1B2A', outline='#F5F0E6', width=max(2, 22 * k))
    # sparkle
    canvas.create_polygon(S(370), T(88), S(377), T(123), S(411), T(130),
                          S(377), T(137), S(370), T(172), S(363), T(137),
                          S(329), T(130), S(363), T(123), fill='#F6B94A',
                          outline='')
    for cx, cy, r in ((252, 112, 8), (272, 208, 6), (420, 204, 5)):
        canvas.create_oval(S(cx - r), T(cy - r), S(cx + r), T(cy + r),
                           fill='#F5F0E6', outline='')
    # tapping arm and person
    canvas.create_line(S(214), T(436), S(286), T(316), S(330), T(214),
                       fill='#0D1B2A', width=max(2, 48 * k),
                       capstyle='round', joinstyle='round')
    canvas.create_line(S(214), T(436), S(286), T(316), S(330), T(214),
                       fill='#F5F0E6', width=max(2, 32 * k),
                       capstyle='round', joinstyle='round')
    canvas.create_oval(S(118), T(296), S(202), T(380), fill='#F5F0E6', outline='')
    canvas.create_polygon(S(80), T(486), S(88), T(410), S(148), T(398),
                          S(184), T(398), S(240), T(406), S(250), T(486),
                          fill='#F5E9D6', outline='')


class TouchButton(tk.Canvas):
    """Canvas button/card with touch sizing, keyboard focus and state."""

    def __init__(self, master, theme, text='', command=None, kind='secondary',
                 icon=None, height=None, font=None, subtitle=None,
                 align='center', width=None, bg=None, text_color=None,
                 icon_color=None, radius=None, state='normal', **kwargs):
        self.theme = theme
        if bg is None:
            try:
                bg = master.cget('bg')
            except Exception:
                bg = theme.color('window')
        if height is None:
            height = {'primary': 62, 'secondary': 52, 'row': 58,
                      'tile': 168, 'link': 44, 'icon': 48}.get(kind, 52)
        self._fixed_height = theme.px(height)
        self._fixed_width = theme.px(width) if width else None
        default_font = {
            'primary': theme.fonts['button_primary'],
            'secondary': theme.fonts['button'],
            'row': theme.fonts['body_bold'],
            'tile': theme.fonts['tile_title'],
            'link': theme.fonts['button_small'],
            'icon': theme.fonts['button'],
        }.get(kind, theme.fonts['button'])
        self.font = font or default_font
        self.text = text
        self.command = command
        self.kind = kind
        self.icon = icon
        self.subtitle = subtitle
        self.align = align
        self._bg = bg
        self._state = str(state)
        self._hover = False
        self._pressed = False
        self._focused = False
        self.radius = radius
        self._text_color = text_color
        self._icon_color = icon_color
        # Give unfixed buttons a sensible requested width so buttons placed
        # with pack(side='left') or grid(anchor='center') are never clipped
        # to the Canvas default of one pixel.
        if self._fixed_width:
            self._req_width = self._fixed_width
        elif kind == 'icon':
            self._req_width = self._fixed_height
        elif kind in ('row', 'tile'):
            self._req_width = theme.px(190)
        else:
            text_w = default_font.measure(str(text or ''))
            sub_w = (theme.fonts['tile_sub'].measure(str(subtitle or ''))
                     if subtitle else 0)
            icon_w = theme.px(27) if icon else 0
            self._req_width = theme.px(32) + icon_w + max(text_w, sub_w)
            if kind == 'primary':
                self._req_width = max(self._req_width, theme.px(240))
        super(TouchButton, self).__init__(
            master, bg=bg, highlightthickness=0, bd=0,
            height=self._fixed_height,
            width=self._req_width,
            takefocus=1, cursor='hand2')
        self._last_size = (0, 0)
        self.bind('<Configure>', self._on_configure)
        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)
        self.bind('<ButtonPress-1>', self._on_press)
        self.bind('<ButtonRelease-1>', self._on_release)
        self.bind('<KeyPress-Return>', self._on_key)
        self.bind('<KeyPress-space>', self._on_key)
        self.bind('<FocusIn>', self._on_focus_in)
        self.bind('<FocusOut>', self._on_focus_out)
        self.bind('<Destroy>', self._on_destroy)
        self._redraw()

    # Tk-compatible option access used by tests and callers.
    def cget(self, key):
        if key == 'text':
            return self.text
        if key == 'state':
            return self._state
        if key == 'command':
            return self.command
        if key == 'font':
            return self.font
        return super(TouchButton, self).cget(key)

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = dict(cnf, **kwargs)
            cnf = None
        changed = False
        if 'text' in kwargs:
            self.text = kwargs.pop('text')
            changed = True
        if 'state' in kwargs:
            self._state = str(kwargs.pop('state'))
            changed = True
        if 'command' in kwargs:
            self.command = kwargs.pop('command')
        if 'subtitle' in kwargs:
            self.subtitle = kwargs.pop('subtitle')
            changed = True
        if 'icon' in kwargs:
            self.icon = kwargs.pop('icon')
            changed = True
        if cnf is not None:
            return super(TouchButton, self).configure(cnf)
        if kwargs:
            result = super(TouchButton, self).configure(**kwargs)
        else:
            result = None
        if changed:
            self._redraw()
        return result

    config = configure

    def set_state(self, state):
        self.configure(state=state)

    def set_text(self, text):
        self.configure(text=text)

    def invoke(self):
        if self._state == 'disabled':
            return None
        if callable(self.command):
            return self.command()
        return None

    def _on_configure(self, event=None):
        size = (self.winfo_width(), self.winfo_height())
        if size != self._last_size:
            self._redraw()

    def _on_enter(self, event=None):
        if self._state != 'disabled' and not self._hover:
            self._hover = True
            self._redraw()

    def _on_leave(self, event=None):
        if self._hover or self._pressed:
            self._hover = False
            self._pressed = False
            self._redraw()

    def _on_press(self, event=None):
        if self._state == 'disabled':
            return
        try:
            self.focus_set()
        except Exception:
            pass
        self._pressed = True
        self._redraw()

    def _on_release(self, event=None):
        if self._state == 'disabled':
            return
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and event is not None:
            inside = (0 <= event.x <= self.winfo_width() and
                      0 <= event.y <= self.winfo_height())
            if inside:
                self.invoke()

    def _on_key(self, event=None):
        if self._state != 'disabled':
            self._pressed = True
            self._redraw()
            try:
                self.after(60, self._release_key)
            except Exception:
                self._release_key()
        return 'break'

    def _release_key(self):
        if self._state == 'disabled':
            return
        self._pressed = False
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        self._redraw()
        self.invoke()

    def _on_focus_in(self, event=None):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, event=None):
        self._focused = False
        self._pressed = False
        self._redraw()

    def _on_destroy(self, event=None):
        if event is not None and event.widget is not self:
            return

    def _palette(self):
        c = self.theme.color
        disabled = self._state == 'disabled'
        if self.kind == 'primary':
            fill = (c('disabled_bg') if disabled else
                    c('primary_active') if self._pressed else
                    c('primary_hover') if self._hover else c('primary'))
            fg = c('disabled_fg') if disabled else c('primary_text')
            return fill, fg, fg, c('primary')
        if self.kind == 'danger':
            fill = (c('disabled_bg') if disabled else
                    c('danger_hover') if (self._hover or self._pressed) else
                    c('danger_bg'))
            return fill, c('disabled_fg') if disabled else c('danger'), c('danger'), c('danger')
        if self.kind in ('link', 'icon'):
            fill = (self._bg if disabled else
                    self._pressed and c('card_active') or
                    self._hover and c('control') or self._bg)
            fg = (c('disabled_fg') if disabled else
                  self._text_color or c('muted'))
            icon_fg = (c('disabled_fg') if disabled else
                       self._icon_color or fg)
            return fill, fg, icon_fg, c('control_hover')
        if self.kind in ('row', 'tile'):
            fill = (c('disabled_bg') if disabled else
                    c('control_active') if self._pressed else
                    c('card_active') if self._hover else c('card'))
            if self._text_color:
                fg = c('disabled_fg') if disabled else self._text_color
            else:
                fg = c('disabled_fg') if disabled else c('text')
            icon_fg = (c('disabled_fg') if disabled else
                       self._icon_color or c('blue'))
            border = c('line') if not (self._hover or self._focused) else c('blue')
            return fill, fg, icon_fg, border
        fill = (c('disabled_bg') if disabled else
                c('control_active') if self._pressed else
                c('control_hover') if self._hover else c('control'))
        return fill, c('disabled_fg') if disabled else (
            self._text_color or c('text')), c('disabled_fg') if disabled else (
            self._icon_color or c('text')), c('line')

    def _redraw(self):
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        self.delete('all')
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 1:
            w = self._fixed_width or self._req_width
        if h <= 1:
            h = self._fixed_height
        self._last_size = (w, h)
        fill, fg, icon_fg, accent = self._palette()
        c = self.theme.color
        s = self.theme.px
        r = s(self.radius if self.radius is not None else
              (16 if self.kind in ('row', 'tile') else 13))
        # Clear background tint (rounded controls on parent-coloured canvas).
        self.configure(bg=self._bg)
        if self.kind in ('link',):
            if fill != self._bg:
                rounded_rect(self, 1, 1, w - 1, h - 1, s(11), fill=fill,
                             outline='')
        elif self.kind == 'icon':
            if fill != self._bg:
                rounded_rect(self, 1, 1, w - 1, h - 1, s(13), fill=fill,
                             outline='')
        else:
            outline = accent if self.kind in ('row', 'tile') else fill
            rounded_rect(self, 1, 1, w - 1, h - 1, r, fill=fill,
                         outline=outline, width=1)
        if self._focused:
            rounded_rect(self, 2, 2, w - 2, h - 2, max(2, r - 2),
                         outline=c('focus'), fill='', width=max(2, s(2)))
        if self.kind == 'tile':
            self._draw_tile(w, h, fg, icon_fg)
        elif self.kind == 'row':
            self._draw_row(w, h, fg, icon_fg)
        else:
            self._draw_standard(w, h, fg, icon_fg)
        if self._pressed and self.kind in ('primary', 'secondary', 'danger'):
            pass

    def _draw_standard(self, w, h, fg, icon_fg):
        s = self.theme.px
        font = self.font
        text = self.text or ''
        if not text and self.icon:
            icon_size = min(w, h) * 0.48
            draw_icon(self, self.icon, w / 2.0, h / 2.0, icon_size,
                      icon_fg, width=1.8)
            return
        pad = s(14)
        max_w = max(10, w - pad * 2)
        icon_size = s(24 if self.kind == 'primary' else 21)
        gap = s(9) if self.icon and text else 0
        cy = h / 2.0
        # Measure single-line width to place icon+label as one centered group.
        if text and font.measure(text) + icon_size + gap <= max_w:
            text_w = font.measure(text)
            group_w = text_w + gap + (icon_size if self.icon else 0)
            start = (w - group_w) / 2.0
            if self.icon:
                draw_icon(self, self.icon, start + icon_size / 2.0, cy,
                          icon_size, icon_fg)
            self.create_text(start + (icon_size + gap if self.icon else 0),
                             cy, text=text, fill=fg, font=font, anchor='w')
            return
        # Wrapped or long label: center text block and place icon above/left.
        width = max_w - (icon_size + gap if self.icon and self.kind != 'link' else 0)
        tx = w / 2.0 + (icon_size + gap) / 2.0 if self.icon and self.kind != 'link' else w / 2.0
        item = self.create_text(tx, cy, text=text, fill=fg, font=font,
                                anchor='center', width=max(10, max_w),
                                justify='center')
        if self.icon and self.kind != 'link':
            bbox = self.bbox(item)
            if bbox:
                item_w = bbox[2] - bbox[0]
                start = (w - (item_w + gap + icon_size)) / 2.0
                self.coords(item, start + icon_size + gap + item_w / 2.0, cy)
                draw_icon(self, self.icon, start + icon_size / 2.0, cy,
                          icon_size, icon_fg)

    def _draw_tile(self, w, h, fg, icon_fg):
        s = self.theme.px
        cx = w / 2.0
        icon_size = s(42)
        icon_cy = max(icon_size / 2.0 + s(18), h * 0.31)
        draw_icon(self, self.icon or 'pc', cx, icon_cy, icon_size, icon_fg)
        title_y = icon_cy + icon_size / 2.0 + s(20)
        self.create_text(cx, title_y, text=self.text or '', fill=fg,
                         font=self.font, width=max(10, w - s(24)),
                         justify='center', anchor='center')
        if self.subtitle:
            self.create_text(cx, min(h - s(22), title_y + s(29)),
                             text=self.subtitle,
                             fill=self.theme.color('disabled_fg') if self._state == 'disabled' else self.theme.color('muted'),
                             font=self.theme.fonts['tile_sub'],
                             width=max(10, w - s(24)), justify='center')

    def _draw_row(self, w, h, fg, icon_fg):
        s = self.theme.px
        left = s(14)
        right = s(14)
        if self.icon:
            icon_size = s(22)
            draw_icon(self, self.icon, left + icon_size / 2.0, h / 2.0,
                      icon_size, icon_fg)
            left += icon_size + s(10)
        text_w = max(10, w - left - right - s(6))
        sub_font = self.theme.fonts['small']
        if self.subtitle and sub_font.measure(self.subtitle) > text_w - s(2):
            sub_font = self.theme.fonts['tiny']
        has_sub = bool(self.subtitle)
        if has_sub:
            # Lay out title + subtitle from measured bounding boxes instead of
            # fixed fractions of the row height.  At 150% Windows DPI a wrapped
            # subtitle is taller than a single line and fixed positions made it
            # overlap the title.
            title_id = self.create_text(
                left, 0, text=self.text or '', fill=fg, font=self.font,
                anchor='nw', width=text_w)
            title_box = self.bbox(title_id)
            title_h = max(1, (title_box[3] - title_box[1]) if title_box else 1)
            gap = s(2)
            sub_id = self.create_text(
                left, 0, text=self.subtitle,
                fill=self.theme.color('muted'),
                font=sub_font, anchor='nw', width=text_w)
            sub_box = self.bbox(sub_id)
            sub_h = max(1, (sub_box[3] - sub_box[1]) if sub_box else 1)
            total = title_h + gap + sub_h
            if total > h - s(2):
                gap = max(1, s(1))
                total = title_h + gap + sub_h
            # Some font stacks (Windows Microsoft YaHei UI) reserve more
            # height than the measured ink of the two text lines.  The row
            # keeps its fixed touch-height box: tighten the gap toward zero
            # first, and when the pair is still taller than the box set the
            # subtitle with the smaller 'tiny' font, never squeeze the lines
            # into each other and never grow the row (7 Settings rows + About
            # must fit the 360x720 window on Windows too).
            if total + 2 * s(1) > h:
                if total <= h:
                    gap = max(0, gap - (total - h + s(2)) // 2)
                    total = title_h + gap + sub_h
            if total > h and sub_font is not self.theme.fonts['tiny']:
                sub_font = self.theme.fonts['tiny']
                self.itemconfigure(sub_id, font=sub_font)
                sub_box = self.bbox(sub_id)
                sub_h = max(1, (sub_box[3] - sub_box[1]) if sub_box else 1)
                total = title_h + gap + sub_h
            if total > h:
                # Last resort: a row box smaller than the font pair (a
                # window resized below the design height) keeps the title
                # visible at the top of the box and never overlaps.
                gap = max(0, h - title_h - sub_h)
                total = title_h + gap + sub_h
            top = max(float(s(1)), (h - total) / 2.0)
            if top + total > h - s(1) and top > s(1):
                top = max(s(1), h - total)
            self.move(title_id, 0, top)
            self.move(sub_id, 0, top + title_h + gap)
        else:
            self.create_text(left, h / 2.0, text=self.text or '', fill=fg,
                             font=self.font, anchor='w', width=text_w)
        # trailing chevron
        ax = w - right
        ay = h / 2.0
        arrow_size = s(16)
        draw_icon(self, 'arrow_right', ax - arrow_size / 2.0, ay,
                  arrow_size, self.theme.color('muted') if self._state != 'disabled'
                  else self.theme.color('disabled_fg'))


class StarryArt(tk.Canvas):
    """Offline vector night-sky / mountain / telescope illustration."""

    def __init__(self, master, theme, height=196):
        self.theme = theme
        super(StarryArt, self).__init__(
            master, bg=theme.color('window'), highlightthickness=0, bd=0,
            height=theme.px(height))
        self._art_height = theme.px(height)
        self.bind('<Configure>', self._on_configure)
        self._last = (0, 0)

    def _on_configure(self, event=None):
        size = (self.winfo_width(), self.winfo_height())
        if size != self._last:
            self.redraw()

    def redraw(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 1:
            w = max(1, self.winfo_reqwidth())
        if h <= 1:
            h = self._art_height
        self._last = (w, h)
        self.delete('all')
        c = self.theme.color

        # Vertical gradient bands (deep night blue to warm horizon).
        stops = [(0.0, (14, 25, 41)), (0.62, (37, 68, 103)),
                 (1.0, (219, 150, 100))]
        bands = 32
        for i in range(bands):
            t = i / float(bands - 1)
            color = self._gradient_color(stops, t)
            y0 = h * i / float(bands)
            y1 = h * (i + 1) / float(bands) + 1
            self.create_rectangle(0, y0, w, y1, fill=color, outline='')

        sx = w / 548.0
        sy = h / 204.0

        def P(x, y):
            return (x * sx, y * sy)

        # Deterministic stars from the prototype formula.
        for i in range(1, 110):
            x = (i * 179) % 548
            y = (i * i * 31) % 157
            r = max(0.55, (i % 5 * 0.22 + 0.42) * max(sx, sy))
            opacity = 0.25 + (i % 7) * 0.10
            shade = int(140 + opacity * 115)
            shade = min(255, shade)
            fill = '#%02X%02X%02X' % (shade - 10 if shade > 20 else 0,
                                       shade - 4 if shade > 12 else 0,
                                       min(255, shade + 6))
            cx, cy = P(x, y)
            self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=fill,
                             outline='')
        # Warm sparkle.
        self.create_polygon(*P(383, 22), *P(385, 31), *P(394, 33),
                            *P(385, 35), *P(383, 44), *P(381, 35),
                            *P(372, 33), *P(381, 31), fill='#FFE1A3',
                            outline='')
        # Mountain layers.
        self.create_polygon(*P(0, 128), *P(48, 113), *P(106, 139),
                            *P(154, 126), *P(221, 160), *P(304, 140),
                            *P(347, 152), *P(439, 106), *P(468, 116),
                            *P(509, 98), *P(548, 120), *P(548, 205),
                            *P(0, 205), fill='#263951', outline='')
        self.create_polygon(*P(0, 116), *P(55, 144), *P(83, 138),
                            *P(163, 175), *P(237, 157), *P(285, 167),
                            *P(354, 162), *P(393, 142), *P(431, 153),
                            *P(498, 125), *P(548, 142), *P(548, 205),
                            *P(0, 205), fill='#16273C', outline='')
        self.create_polygon(*P(0, 154), *P(83, 171), *P(125, 164),
                            *P(200, 181), *P(291, 175), *P(346, 180),
                            *P(400, 169), *P(438, 175), *P(548, 152),
                            *P(548, 206), *P(0, 206), fill='#101A28',
                            outline='')
        # Telescope: rotated silhouette around (269, 100).
        angle = math.radians(-24.0)
        cos_a, sin_a = math.cos(angle), math.sin(angle)

        def R(x, y):
            dx, dy = x - 269.0, y - 100.0
            rx = 269.0 + dx * cos_a - dy * sin_a
            ry = 100.0 + dx * sin_a + dy * cos_a
            return P(rx, ry)

        def rect(x, y, rw, rh, fill, radius=0):
            cxp, cyp = R(x + rw / 2.0, y + rh / 2.0)
            # approximate rotated rectangle with polygon for crispness
            pts = [R(x, y), R(x + rw, y), R(x + rw, y + rh), R(x, y + rh)]
            flat = [v for pt in pts for v in pt]
            self.create_polygon(*flat, fill=fill, outline='')
            if radius:
                self.create_polygon(*flat, fill=fill, outline='')

        rect(215, 85, 116, 31, '#101A28')
        rect(321, 80, 15, 41, '#101A28')
        rect(194, 94, 24, 13, '#101A28')
        rect(191, 90, 7, 20, '#101A28')
        rect(234, 71, 36, 8, '#101A28')
        rect(244, 76, 6, 12, '#101A28')
        rect(309, 85, 4, 31, '#E7AE65')
        # mount circle
        mx, my = R(269, 119)
        mr = 13.0 * max(sx, sy)
        self.create_oval(mx - mr, my - mr, mx + mr, my + mr,
                         fill='#101A28', outline='')
        # tripod
        tripod = [(260, 124), (277, 124), (309, 184), (300, 184),
                  (272, 133), (272, 182), (265, 182), (265, 133),
                  (237, 184), (228, 184)]
        self.create_polygon(*[v for x, y in tripod for v in P(x, y)],
                            fill='#101A28', outline='')

    @staticmethod
    def _gradient_color(stops, t):
        for i in range(len(stops) - 1):
            t0, c0 = stops[i]
            t1, c1 = stops[i + 1]
            if t <= t1:
                f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
                rgb = [int(round(c0[j] + (c1[j] - c0[j]) * f)) for j in range(3)]
                return '#%02X%02X%02X' % tuple(rgb)
        rgb = stops[-1][1]
        return '#%02X%02X%02X' % tuple(rgb)


class Spinner(tk.Canvas):
    """Indeterminate waiting indicator (no fake percentage)."""

    def __init__(self, master, theme, size=64):
        self.theme = theme
        self.size = theme.px(size)
        super(Spinner, self).__init__(
            master, width=self.size, height=self.size,
            bg=theme.color('window'), highlightthickness=0, bd=0)
        self._angle = 0
        self._after = None
        self._running = False
        self.bind('<Destroy>', self._on_destroy)
        self._draw()

    def start(self):
        if self._running:
            return
        self._running = True
        self._tick()

    def stop(self):
        self._running = False
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except Exception:
                pass
            self._after = None

    def _on_destroy(self, event=None):
        if event is not None and event.widget is not self:
            return
        self.stop()

    def _tick(self):
        if not self._running:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        self._angle = (self._angle + 28) % 360
        self._draw()
        try:
            self._after = self.after(70, self._tick)
        except Exception:
            self._after = None

    def _draw(self):
        self.delete('all')
        s = self.theme.px(9)
        pad = s
        self.create_oval(pad, pad, self.size - pad, self.size - pad,
                         outline=self.theme.color('line'), width=max(3, s // 2))
        self.create_arc(pad, pad, self.size - pad, self.size - pad,
                        start=self._angle, extent=85, style='arc',
                        outline=self.theme.color('primary'),
                        width=max(3, s // 2))
