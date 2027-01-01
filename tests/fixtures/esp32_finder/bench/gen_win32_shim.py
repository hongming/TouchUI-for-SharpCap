"""Generate the Windows (MSYS/MinGW) bench DLL export list from bench_api.h.

15R4B-7: Windows has no dlopen/LM_ID_NEWLM namespace trick (p15_ns.c).  The
bench harness is therefore linked as a PE DLL (compile.sh: MinGW
`gcc -shared -Wl,exports.def`) that exports the bench entry points declared
in bench_api.h, and bench.py loads a private per-boot copy of that DLL with
ctypes.WinDLL, so every boot still starts from fresh firmware static state.
This script turns the `void p15_x(args);` prototypes and `extern` globals of
bench_api.h into a GNU ld .def EXPORTS list (x86-64 PE names are undecorated).
Test fixture only; never product code.
usage: gen_win32_shim.py <bench_api.h> <out.def> [object files...]  (env CC_NM: nm command)
"""
import os
import re
import sys

src = open(sys.argv[1], encoding='utf-8', errors='replace').read()
# a .def already opened by the caller (compile.sh writes LIBRARY/EXPORTS first)
mode = 'a' if os.path.exists(sys.argv[2]) and os.path.getsize(sys.argv[2]) > 0 else 'w'
# strip comments so prototypes inside /* ... */ never leak into the list
src = re.sub(r'/\*.*?\*/', ' ', src, flags=re.S)
names = []
for m in re.finditer(r'(?m)^\s*(?:[A-Za-z_][A-Za-z0-9_ ]*?\**\s*)?\b(p15_[A-Za-z0-9_]+)\s*\(', src):
    names.append(m.group(1))
for m in re.finditer(r'\bextern\s+[^;]*?\b(g_p15_[A-Za-z0-9_]+)\b', src):
    names.append(m.group(1))
# 15R4B-7: bench_glue.c also defines harness entry points that bench_api.h
# never declared (and the macOS shim therefore never forwarded), but the
# tests call them on the library: p15_refresh_optics_profiles,
# p15_set_sync_ctx_for_test.  Every `p15_*` function defined in bench_glue.c
# is part of the bench API of the PE DLL.
_glue = os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), 'bench_glue.c')
if os.path.isfile(_glue):
    _gsrc = open(_glue, encoding='utf-8', errors='replace').read()
    _gsrc = re.sub(r'/\*.*?\*/', ' ', _gsrc, flags=re.S)
    for m in re.finditer(r'(?m)^[A-Za-z_][A-Za-z0-9_ \t\*]*?\b(p15_[A-Za-z0-9_]+)\s*\([^;{]*\)\s*\{', _gsrc):
        names.append(m.group(1))
seen, out = set(), []
for n in names:
    if n not in seen:
        seen.add(n)
        out.append(n)
# 15R4B-7: GNU ld refuses a .def export of a symbol the linked objects do
# not define ("cannot export p15_tick: symbol not defined"), and bench_api.h
# also declares entry points that only p15_ns.c (the macOS dlopen shim)
# forwards -- there is no such forwarder in the PE DLL.  When the object
# files are given (compile.sh passes the link objects and the compiler),
# keep only the symbols those objects define (nm -g --defined-only), so the
# export list always matches the bench actually built.
objects = sys.argv[3:]
if objects:
    import subprocess
    cc = os.environ.get('CC_NM') or 'nm'
    defined = None
    err = ''
    # GNU nm (MinGW-w64, ELF): -g --defined-only; Darwin ld64 nm / LLVM nm:
    # -gU (global, defined only).  nm prints leading '_' for Mach-O only.
    targets = set(out) | set(['app_main'])
    for flags in (['-g', '--defined-only'], ['-gU']):
        try:
            proc = subprocess.run([cc] + flags + objects, capture_output=True,
                                  text=True, encoding='utf-8', errors='replace')
        except OSError as exc:
            err = str(exc)
            break
        if proc.returncode != 0 or not proc.stdout.strip():
            # Darwin nm is silent on an unknown option: require output too
            err = ((proc.stderr or '') or 'no output')[-300:]
            continue
        # "<addr> <type> <name>": a defined symbol has a one-letter type
        # upper-case or lower-case (T/D/B/R/S/C/G/I/V/...; 'U' = undefined,
        # 'w' = weak undefined, 'v' = weak object).  Mach-O names carry a
        # leading '_'.
        defined = set()
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            t, name = parts[1], parts[-1]
            # only the defined-symbol type letters; anything else (U, w, v,
            # a header line such as "file.o:", an unrecognised format) is
            # skipped.  Mach-O names carry one leading '_' (not '__').
            if t not in ('T', 't', 'D', 'd', 'B', 'b', 'R', 'r', 'S', 's',
                         'C', 'G', 'g', 'I', 'i', 'V', 'A', 'N', 'E'):
                continue
            if name.startswith('_') and name[1:] in targets:
                name = name[1:]
            defined.add(name)
        break
    if defined is None or not any(n in defined for n in out):
        # 15R4B-7: a working nm always lists harness symbols (bench_glue.c
        # and standin_rt.c define them on every host).  No overlap means the
        # symbol listing failed or uses a format this filter does not read:
        # a filtered export list would be empty and the DLL would load
        # without any bench entry point, so every header name is exported
        # instead (no regression, never an empty DLL).
        sys.stderr.write('win32 shim: nm listing unusable (%s), exporting every header name\n'
                         % (err or 'no listed harness symbol'))
    else:
        dropped = [n for n in out if n not in defined]
        out = [n for n in out if n in defined]
        if dropped:
            sys.stderr.write('win32 shim: %d header-only names not defined by the objects: %s\n'
                             % (len(dropped), ' '.join(dropped)))
with open(sys.argv[2], mode, encoding='utf-8') as fh:
    for n in out:
        fh.write('  %s\n' % n)
sys.stderr.write('win32 shim: %d exports\n' % len(out))
