"""15R4A-4: shared object-tree accessors for the stand-in + an independent
layout reference.  The reference does NOT read the firmware's view code: it
takes the layout constants of the specification (default/SIM, normal/
immersive), computes image fit/placement from the raw frame/JPEG/zoom/pan/
rotation/mirror inputs with plain Python math, and is compared against the
firmware's own snapshot and pick results."""
import ctypes, os, sys
import bench as B

SCREEN = 720
FIT = {  # spec section 一: [status, preview, dock] rects (x, y, w, h); None = not shown
    ('default', 'normal'):    ((0, 0, 720, 52), (0, 52, 720, 540), (0, 592, 720, 128)),
    ('default', 'immersive'): (None, (0, 0, 720, 720), None),
    ('sim', 'normal'):        ((0, 84, 720, 52), (0, 136, 720, 456), (0, 592, 720, 128)),
    ('sim', 'immersive'):     ((0, 84, 720, 52), (0, 84, 720, 636), None),
}
STOP_RECT = (510, 2, 180, 80)


def _L(b):
    return b.lib if isinstance(b, B.Bench) else b


def objs(b):
    L = _L(b)
    n = L.p15_obj_count()
    out = []
    for i in range(n):
        o = B.ObjInfo()
        L.p15_obj_get(i, ctypes.byref(o))
        out.append(dict(id=o.id, kind=o.kind, parent=o.parent_id, x=o.x, y=o.y, w=o.w, h=o.h,
                        lx=o.lx, ly=o.ly, vis=bool(o.visible), clk=bool(o.clickable),
                        bg_opa=o.bg_opa, opa=o.opa, bg=o.bg_color, z=o.child_index,
                        nchild=o.nchild, clip=bool(o.clipped_by_parent), text=o.text.decode('utf-8', 'replace'),
                        root=o.root, flags=o.flags))
    return out


def rect(o):
    return (o['x'], o['y'], o['w'], o['h'])


def contains(r, x, y):
    return r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]


class Tree(object):
    def __init__(self, all_objs):
        self.all = all_objs
        self.by_id = {o['id']: o for o in all_objs}
        self.kids = {}
        for o in all_objs:
            self.kids.setdefault(o['parent'], []).append(o)
        for k in self.kids:
            self.kids[k].sort(key=lambda o: o['z'])

    def visible(self, o):
        p = o
        while p is not None:
            if not p['vis']:
                return False
            p = self.by_id.get(p['parent'])
        return True

    def top_hit(self, x, y):
        """LVGL 9 hit order stand-in (lv_indev_search_obj): layer_sys, layer_top,
        screen; children newest-first; a clickable object whose coords contain
        the point is returned; hidden subtrees are skipped."""
        def search(o):
            if not o['vis']:
                return None
            inside = contains(rect(o), x, y)
            for k in reversed(self.kids.get(o['id'], [])):
                r = search(k)
                if r is not None:
                    return r
            if inside and o['clk']:
                return o
            return None
        for root in (3, 2, 1):
            r = search(self.by_id[root])
            if r is not None:
                return r
        return None

    def top_opaque(self, x, y):
        """Topmost object whose own background is opaque at (x, y), in LVGL
        draw order (screen children ascending, then layer_top children)."""
        best = None
        def walk(o):
            nonlocal best
            if not o['vis']:
                return
            for k in self.kids.get(o['id'], []):
                walk(k)
            if contains(rect(o), x, y) and o['opa'] == 255 and o['bg_opa'] >= 250:
                best = o
        walk(self.by_id[1])
        walk(self.by_id[2])
        return best

    def role(self, oid):
        return self.by_id[oid]

    def path(self, o):
        parts = []
        while o is not None and o['parent'] != 0:
            parts.append(o['id'])
            o = self.by_id.get(o['parent'])
        return parts


def layout_objs(b):
    t = Tree(objs(b))
    scr = t.kids.get(1, [])
    def has(o, pred):
        stack = list(t.kids.get(o['id'], []))
        while stack:
            k = stack.pop()
            if pred(k):
                return True
            stack.extend(t.kids.get(k['id'], []))
        return False
    status = next((o for o in scr if has(o, lambda k: k['text'].startswith('linking') or k['text'].startswith('EXP'))), None)
    if status is None:
        status = next((o for o in scr if has(o, lambda k: k['text'].startswith('EXP'))), None)
    preview = next((o for o in scr if any(k['kind'] == 5 for k in t.kids.get(o['id'], []))), None)
    docks = [o for o in scr if has(o, lambda k: k['text'] == 'SOLVE') or has(o, lambda k: k['text'] == 'To center')]
    docks.sort(key=lambda o: -o['z'])
    dock = docks[0] if docks else None
    stop_btn = None
    for o in sorted(t.kids.get(2, []), key=lambda o: -o['z']):
        if o['kind'] == 3 and any(k['text'] == 'STOP' for k in t.kids.get(o['id'], [])):
            stop_btn = o
            break
    synth = next((o for o in scr if has(o, lambda k: k['text'] == 'Solve & Sync') and o['kind'] == 3), None)
    return t, {'status': status, 'preview': preview, 'dock': dock, 'stop': stop_btn, 'sync_entry': synth}


def independent_place(sim, mode, jpeg_w, jpeg_h, frame_w, frame_h, zoom, pan_x, pan_y,
                      rot, flip_h, flip_v, axis=None):
    """Screen placement of the JPEG as the operator sees it, from the spec:
    viewport = preview rect; fit = min(vw/Jw, vh/Jh); scale = fit*zoom;
    image centred in viewport shifted by the clamped pan."""
    pv = FIT[(sim, mode)][1]
    vx, vy, vw, vh = pv
    fit = min(vw / jpeg_w, vh / jpeg_h)
    scale = fit * zoom
    iw, ih = jpeg_w * scale, jpeg_h * scale
    max_px = max(0.0, (iw - vw) / 2.0)
    max_py = max(0.0, (ih - vh) / 2.0)
    px = max(-max_px, min(max_px, pan_x))
    py = max(-max_py, min(max_py, pan_y))
    left = vx + vw / 2.0 + px - iw / 2.0
    top = vy + vh / 2.0 + py - ih / 2.0
    return dict(vx=vx, vy=vy, vw=vw, vh=vh, fit=fit, scale=scale, iw=iw, ih=ih,
                left=left, top=top, pan_x=px, pan_y=py, max_px=max_px, max_py=max_py)
