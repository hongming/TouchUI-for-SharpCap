"""ctypes driver for the 15R4A-4 host harness (real firmware main.c compiled
against the header-level LVGL stand-in).  Nothing in this module renders
pixels: it inspects the stand-in object tree, the firmware's own UI state and
the recorded commands.  Not product code."""
import ctypes, time, os
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# 15R4B-7: Windows/MSYS builds.  Tests started from the Git Bash shell on the
# GitHub Windows runners find cc/gcc on PATH (MSYS2 UCRT64 MinGW-w64); a test
# started from a cmd/PowerShell that has not added it keeps its own PATH, so
# the candidate directories are appended when no compiler is found.
# 15R4B-7: the native Windows directory spellings are listed too: a host
# build (usb_r0, the bench DLL) run from a Python launched outside the MSYS
# bash (no MSYSTEM_PREFIX) loads its runtime DLLs (libgcc_s_seh-1.dll,
# libwinpthread-1.dll) from PATH.
WINDOWS_CC_DIRS = ('/ucrt64/bin', '/mingw64/bin', '/clang64/bin', '/usr/bin',
                   '/c/msys64/ucrt64/bin', '/c/msys64/mingw64/bin',
                   '/c/msys64/clang64/bin', '/c/msys64/usr/bin',
                   'C:/msys64/ucrt64/bin', 'C:/msys64/mingw64/bin',
                   'C:/msys64/clang64/bin', 'C:/msys64/usr/bin')
WINDOWS_CC_NAMES = ('x86_64-w64-mingw32-gcc', 'gcc', 'cc')


def win_cc_dirs():
    out = []
    for d in WINDOWS_CC_DIRS:
        if os.path.isdir(d) and d not in out:
            out.append(d)
    for root in (os.environ.get('MSYSTEM_PREFIX'),):
        if root and os.path.isdir(os.path.join(root, 'bin')):
            b = root.replace('\\', '/') + '/bin'
            if b not in out:
                out.insert(0, b)
    return out


def _msystem_prefixes():
    """MSYS2 prefix candidates of this Windows host (from MSYSTEM, else the
    default install locations)."""
    m = (os.environ.get('MSYSTEM') or '').upper()
    table = {'UCRT64': 'ucrt64', 'MINGW64': 'mingw64', 'CLANG64': 'clang64',
             'CLANGARM64': 'clangarm64'}
    subs = []
    if m in table:
        subs.append(table[m])
    for sub in ('ucrt64', 'mingw64', 'clang64'):
        if sub not in subs:
            subs.append(sub)
    out = []
    for sub in subs:
        for drive in 'CD':
            p = drive + ':/msys64/' + sub + '/bin'
            if os.path.isdir(p) and p not in out:
                out.append(p)
    return out


def env_with_windows_cc(env):
    """Add the MinGW/cc directories to PATH for the child compiler.

    15R4B-7: on Windows the compiler's runtime DLL directory (MSYS2
    <prefix>/bin) is put FIRST on PATH so it wins over any MSYS usr/bin copy
    of the same DLL names (libgcc_s, libwinpthread) that the Git Bash PATH
    may carry."""
    env = dict(env)
    if sys.platform == 'win32':
        path = env.get('PATH') or env.get('Path') or ''
        parts = path.split(os.pathsep) if path else []
        if path and 'Path' in env and 'PATH' not in env:
            env.pop('Path', None)
        want = _msystem_prefixes() + win_cc_dirs()
        for d in reversed(want):
            parts = [p for p in parts if p.rstrip('/\\').lower() != d.rstrip('/\\').lower()]
            parts.insert(0, d)
        env['PATH'] = os.pathsep.join(parts)
    return env


def find_compiler():
    """argv prefix list for the host C compiler, or None.

    15R4B-7: $CC may carry space separated arguments (kept as separate argv
    items, no shell quoting).  Windows: MSYS2 UCRT64 MinGW-w64 gcc first.
    """
    import shutil
    cands = [os.environ.get('CC')]
    if sys.platform == 'win32':
        cands += list(WINDOWS_CC_NAMES)
    else:
        cands += ['cc', 'clang', 'gcc']
    for cand in cands:
        if not cand:
            continue
        parts = cand.split()
        if shutil.which(parts[0]):
            return parts
    if sys.platform == 'win32':
        for d in win_cc_dirs():
            for name in ('gcc', 'cc'):
                for ext in ('.exe', ''):
                    full = d + '/' + name + ext
                    if os.path.isfile(full):
                        return [full]
    return None


class ObjInfo(ctypes.Structure):
    _fields_ = [
        ('id', ctypes.c_int), ('kind', ctypes.c_int), ('parent_id', ctypes.c_int),
        ('x', ctypes.c_int), ('y', ctypes.c_int), ('w', ctypes.c_int), ('h', ctypes.c_int),
        ('lx', ctypes.c_int), ('ly', ctypes.c_int),
        ('flags', ctypes.c_uint32), ('bg_opa', ctypes.c_uint8), ('opa', ctypes.c_uint8),
        ('bg_color', ctypes.c_uint32), ('has_bg_color', ctypes.c_int),
        ('visible', ctypes.c_int), ('clickable', ctypes.c_int),
        ('child_index', ctypes.c_int), ('nchild', ctypes.c_int),
        ('clipped_by_parent', ctypes.c_int), ('text', ctypes.c_char * 128),
        ('root', ctypes.c_int),
    ]


class UiCmd(ctypes.Structure):
    _fields_ = [('kind', ctypes.c_uint8), ('index', ctypes.c_uint8), ('gen', ctypes.c_uint16)]


class OpticsRequest(ctypes.Structure):
    """Mirror of the firmware's optics_request_t (main.c) for the harness trace."""
    _fields_ = [('inflight', ctypes.c_bool), ('op', ctypes.c_int), ('seq', ctypes.c_uint32),
                ('profile_id', ctypes.c_char * 48), ('x', ctypes.c_float), ('y', ctypes.c_float),
                ('geometry_key', ctypes.c_char * 48)]


def _lib_ext():
    """Library suffix of the host build: Mach-O .dylib on macOS, ELF .so on
    Linux (compile.sh links the same path), PE .dll on Windows/MSYS (15R4B-7:
    the bench harness linked as a DLL exporting bench_api.h symbols)."""
    if sys.platform == 'darwin':
        return 'dylib'
    if sys.platform == 'win32':
        return 'dll'
    return 'so'


def build(out_dir, variant='sim'):
    env = env_with_windows_cc(os.environ)
    subprocess.run(['sh', os.path.join(HERE, 'compile.sh'), out_dir, variant], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                   encoding='utf-8', errors='replace', env=env)
    # 15R4B-7: the file name follows the library compile.sh actually built on
    # THIS host (uname), not sys.platform: the name is kept independent of
    # which library loader the caller will pick.
    try:
        u = subprocess.run(['uname', '-s'], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', env=env).stdout.strip()
    except OSError:
        u = ''
    if u.startswith('Darwin'):
        ext = 'dylib'
    elif u.startswith(('MINGW', 'MSYS', 'CYGWIN')) or u == 'Windows_NT':
        ext = 'dll'
    elif not u and sys.platform == 'win32':
        ext = 'dll'
    else:
        ext = 'so'
    return os.path.join(out_dir, variant, 'bench.' + ext)


class Bench(object):
    def __init__(self, path):
        # 15R4B-7: Windows/MSYS builds a PE DLL exporting the bench symbols
        # (compile.sh).  Windows loads a DLL per full path, so every boot gets
        # its own private copy (own directory) and fresh firmware static state;
        # there is no dlopen / P15_BENCH_LIB handshake.
        if sys.platform == 'win32' and _lib_ext() == 'dll':
            import tempfile, shutil
            d = tempfile.mkdtemp(prefix='p15boot-')
            p = os.path.join(d, 'bench.dll')
            shutil.copyfile(path, p)
            self._build_copy = None
            self._copy_dir = d
            self.lib = ctypes.WinDLL(p)
            self._init_lib(self.lib)
            return
        # 15R4A-4: dyld keys loaded images by (vol, inode, mtime): loading the
        # same file twice in one Python process would return the first image
        # (and its firmware static state).  Each boot therefore gets its own
        # private copy (own inode) of the path-namespaced shim; the shim then
        # dlopen()s the unique bench library under a fresh link-map namespace.
        import tempfile, shutil, subprocess
        d = tempfile.mkdtemp(prefix='p15boot-')
        p = os.path.join(d, 'bench.' + _lib_ext())
        shutil.copyfile(path, p)
        # dyld folds images that share an install name / LC_UUID / vnode, so
        # every boot gets its own copy of BOTH the build library (unique
        # install name) and the shim; the shim is pointed at that copy via
        # P15_BENCH_LIB (read in its constructor).
        build_lib = None
        gen = os.path.join(os.path.dirname(path), 'p15_ns_gen.c')
        if os.path.isfile(gen):
            import re as _re
            # 15R4B-3: close the file explicitly (ResourceWarning /
            # PytestUnraisableExceptionWarning from an unclosed file)
            with open(gen, encoding='utf-8') as fh:
                m = _re.search(r': "([^"]+\.(?:dylib|so))"', fh.read())
            build_lib = m.group(1) if m else None
        if build_lib and os.path.isfile(build_lib):
            dst = os.path.join(d, os.path.basename(build_lib))
            shutil.copyfile(build_lib, dst)
            if sys.platform == 'darwin':
                subprocess.run(['install_name_tool', '-id', dst, dst], check=True, timeout=20,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.environ['P15_BENCH_LIB'] = dst
        if sys.platform == 'darwin':
            subprocess.run(['install_name_tool', '-id', p, p], check=True, timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._build_copy = dst if build_lib and os.path.isfile(build_lib) else None
        self._copy_dir = d
        self.lib = ctypes.CDLL(p)
        self._init_lib(self.lib)

    def _init_lib(self, L):
        L.p15_now_us.restype = ctypes.c_int64
        L.p15_run_timers.restype = ctypes.c_int
        L.p15_queue_depth.restype = ctypes.c_int
        L.p15_obj_count.restype = ctypes.c_int
        L.p15_hit_test.restype = ctypes.c_int
        L.p15_preview_point_allowed.restype = ctypes.c_int
        for n in ('p15_usb_link_last_path', 'p15_usb_link_last_body', 'p15_usb_log_get'):
            getattr(L, n).restype = ctypes.c_char_p
        L.p15_set_sim_stop.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_int]
        L.p15_build_view.argtypes = [ctypes.POINTER(ctypes.c_float)]
        L.p15_cal_status.argtypes = [ctypes.POINTER(ctypes.c_float)]
        L.p15_get_pan.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float)]
        L.p15_get_zoom.argtypes = [ctypes.POINTER(ctypes.c_float)]
        L.p15_get_view_h.argtypes = [ctypes.POINTER(ctypes.c_int)]
        L.p15_set_pan.argtypes = [ctypes.c_float, ctypes.c_float]
        L.p15_apply_zoom.argtypes = [ctypes.c_float]
        L.p15_obj_get.argtypes = [ctypes.c_int, ctypes.POINTER(ObjInfo)]
        L.p15_queue_pop.argtypes = [ctypes.POINTER(UiCmd)]
        L.p15_optics_pending_request.argtypes = [ctypes.POINTER(OpticsRequest)] if hasattr(L, 'p15_optics_pending_request') else None
        L.p15_state_dump.argtypes = [ctypes.c_char_p, ctypes.c_int]
        L.p15_ui_state_dump.argtypes = [ctypes.c_char_p, ctypes.c_int]
        L.p15_usb_push_response.argtypes = [ctypes.c_int, ctypes.c_char_p]
        L.p15_q_add.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p]

    def now_us(self):
        return int(self.lib.p15_now_us())

    def advance(self, us):
        self.lib.p15_advance_us(ctypes.c_int64(int(us)))

    def q(self, match, status, body):
        self.lib.p15_q_add(match.encode(), status, body.encode())

    def tick(self):
        self.lib.p15_run_timers()

    def touch(self, pts):
        n = len(pts)
        xs = (ctypes.c_int * max(1, n))(*[p[0] for p in pts]) if n else (ctypes.c_int * 1)(0)
        ys = (ctypes.c_int * max(1, n))(*[p[1] for p in pts]) if n else (ctypes.c_int * 1)(0)
        self.lib.p15_set_touch(n, xs, ys)

    def state(self):
        buf = ctypes.create_string_buffer(4096)
        self.lib.p15_state_dump(buf, 4096)
        return buf.value.decode()

    def ui_state(self):
        buf = ctypes.create_string_buffer(4096)
        self.lib.p15_ui_state_dump(buf, 4096)
        return buf.value.decode()

    def usb_log(self):
        """Every usb_link_request the firmware's own code made (path + body),
        in order (the stub stringifies path and body only, no headers)."""
        n = self.lib.p15_usb_log_count()
        return [self.lib.p15_usb_log_get(i).decode('utf-8', 'replace') for i in range(n)]

    def usb_last(self):
        return (self.lib.p15_usb_link_last_path().decode('utf-8', 'replace'),
                self.lib.p15_usb_link_last_body().decode('utf-8', 'replace'))

    def view(self):
        arr = (ctypes.c_float * 16)()
        ok = self.lib.p15_build_view(arr)
        keys = ('view_x', 'view_y', 'view_w', 'view_h', 'zoom', 'pan_x', 'pan_y', 'img_w', 'img_h',
                'frame_w', 'frame_h', 'scale', 'img_left', 'img_top', 'valid', 'axis_set')
        return ok, dict(zip(keys, list(arr)))


if __name__ == '__main__':  # pragma: no cover - manual harness build helper
    if len(sys.argv) >= 3:
        print(build(sys.argv[1], sys.argv[2]))
