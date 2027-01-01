"""Generate a Windows-x64 DLL shim exporting the bench harness symbols.

Linux/Windows fix for the r4a4 LVGL stand-in shared library: on x86-64 Linux
ld.bfd cannot link the non-PIC stand-in objects into a shared object, and
Windows/MSYS has no dlopen/.dylib.  The test binary is still built with the
same compile.sh (real main.c + stand-ins); only the final shared-library link
is replaced by a PE DLL with one forwarding export per bench symbol, which
Windows resolves through the executable's export table (mirrors the macOS
-undefined dynamic_lookup chaining to the python executable).
usage: gen_win32_shim.py <nm -g --defined-only output> <out.c>
"""
import re, sys
nm_text = open(sys.argv[1], errors='replace').read()
names = set()
for line in nm_text.splitlines():
    parts = line.split()
    if len(parts) >= 3 and parts[1] in ('T', 'D', 'B', 'R') and parts[2] in ('__iob_func', '__imp___iob_func'):
        pass
    if len(parts) >= 3 and parts[1] in ('T', 'D', 'B') and not parts[2].startswith('_'):
        n = parts[2]
        if re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', n):
            names.add(n)
pe = set()
try:
    pe = set(l.strip() for l in open(sys.argv[1].replace('.nm', '.headers'), errors='replace') if l.strip())
except OSError:
    pass
out = ['#include <windows.h>', 'BOOL WINAPI DllMain(HINSTANCE h, DWORD r, LPVOID p) { (void)h; (void)r; (void)p; return TRUE; }']
n = 0
for name in sorted(names):
    if 'WINAPI' in pe or name.startswith('_') or name in ('DllMain',):
        continue
    out.append('#pragma comment(linker, "/export:%s=__imp_%s")' % (name, name))
    n += 1
open(sys.argv[2], 'w').write('\n'.join(out) + '\n')
sys.stderr.write('win32 shim: %d exports\n' % n)
