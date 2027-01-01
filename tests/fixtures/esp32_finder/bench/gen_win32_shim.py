"""Generate the Windows (MSYS/MinGW) bench DLL export list from bench_api.h.

15R4B-7: Windows has no dlopen/LM_ID_NEWLM namespace trick (p15_ns.c).  The
bench harness is therefore linked as a PE DLL (compile.sh: MinGW
`gcc -shared -Wl,exports.def`) that exports the bench entry points declared
in bench_api.h, and bench.py loads a private per-boot copy of that DLL with
ctypes.WinDLL, so every boot still starts from fresh firmware static state.
This script turns the `void p15_x(args);` prototypes and `extern` globals of
bench_api.h into a GNU ld .def EXPORTS list (x86-64 PE names are undecorated).
Test fixture only; never product code.
usage: gen_win32_shim.py <bench_api.h> <out.def>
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
seen, out = set(), []
for n in names:
    if n not in seen:
        seen.add(n)
        out.append(n)
with open(sys.argv[2], mode, encoding='utf-8') as fh:
    for n in out:
        fh.write('  %s\n' % n)
sys.stderr.write('win32 shim: %d exports\n' % len(out))
