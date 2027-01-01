#!/bin/sh
# 15R4A-4 host harness build: compiles the UNMODIFIED firmware/main/main.c and
# the firmware's pure-C UI modules against the header-level LVGL stand-in in
# this directory, and links the shared bench library that the Python tests
# load with ctypes (bench.py).
# usage: compile.sh <out_dir> [sim|default]
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
# Repository root: walk up from this directory until firmware/main exists
# (the harness lives under tests/fixtures/esp32_finder/bench in the repo).
ROOT="$HERE"
while [ ! -d "$ROOT/firmware/main" ]; do
  if [ "$ROOT" = "/" ] || [ "$ROOT" = "." ]; then
    echo "compile.sh: repository root (firmware/main) not found above $HERE" >&2
    exit 2
  fi
  ROOT="$(cd "$ROOT/.." && pwd)"
done
OUT="${1:-/tmp/p15r4a4_build}"
VARIANT="${2:-sim}"
mkdir -p "$OUT/$VARIANT"
OUT="$OUT/$VARIANT"
# Library suffix by host OS: macOS uses Mach-O .dylib (dyld namespaces) and
# Linux an ELF shared object (.so); both are loaded through the p15_ns.c
# shim, one private copy per boot (bench.py).  Windows/MSYS/MinGW has no
# dlopen/LM_ID_NEWLM: the bench library is a PE DLL exporting the bench
# symbols (bench.dll) and bench.py loads one private per-boot copy of it
# with ctypes.WinDLL, so every boot still starts from fresh firmware state.
case "$(uname -s)" in
  Darwin) LIBEXT="dylib" ;;
  Linux) LIBEXT="so" ;;
  MINGW*|MSYS*|CYGWIN*|Windows_NT) LIBEXT="dll" ;;
  *) echo "compile.sh: unsupported host $(uname -s) (Darwin, Linux or MSYS/MinGW only)" >&2; exit 2 ;;
esac
# 15R4A-4: dlopen caches by path, so several boots inside one Python process
# (several tests) would otherwise share the first boot's static firmware state.
# A tiny C shim (p15_ns.c) dlopen()s this build's unique library file under a
# fresh link-map namespace and exposes its bench_api symbols as thin C
# wrappers; the Python side loads one shim per boot (bench.py).
BUILD_ID="$(date +%s)-$$-${RANDOM:-0}"
BENCH_LIB="$OUT/bench-$BUILD_ID.$LIBEXT"
CC="${CC:-cc}"
# 15R4B-7: $CC may carry several words (bench.py find_compiler() returns the
# $CC env value split into argv items); expand it unquoted, never as one word.
# shellcheck disable=SC2086
set -- $CC
CC="$*"
INC="-I $OUT -I $HERE -I $HERE/cJSON -I $ROOT/firmware/main"
if [ "$VARIANT" = "default" ]; then
  # product default: CONFIG_TOUCHUI_FINDER_SIM_STOP unset
  cp "$HERE/sdkconfig_default.h" "$OUT/sdkconfig.h"
else
  # SIM build: CONFIG_TOUCHUI_FINDER_SIM_STOP 1
  cp "$HERE/sdkconfig_sim.h" "$OUT/sdkconfig.h"
fi
INC="-I $OUT $INC"
# app_main is renamed ONLY for the main.c translation units (main_runner,
# glue) so that the trampoline in app_main_return.c owns the C symbol.
# the SIM sdkconfig.h in the harness dir shadows the variant default; put the
# variant sdkconfig first
CFLAGS="-std=gnu17 -O0 -g -w $INC"
# 15R4B-7: the Linux bench library is a shared object loaded with dlmopen();
# every object linked into it must be position independent.  Ubuntu's gcc
# defaults to -fPIE for executables, which ld.bfd refuses to link into a
# shared object (R_X86_64_PC32 against lv_font_montserrat_20 etc.).
case "$LIBEXT" in
  so|dylib) CFLAGS="$CFLAGS -fPIC" ;;
  # MinGW-w64 gcc may default to PIE executables; a PE DLL wants PIC objects.
  dll) CFLAGS="$CFLAGS -fPIC" ;;
esac
OBJS=""
compile() { # name src extra...
  name="$1"; src="$2"; shift 2
  # -MMD/-MF: the bench build is not re-run when only an included firmware
  # header changed; compile.sh records nothing, so each build is fresh (as
  # before).  (no incremental objects)
  $CC $CFLAGS "$@" -c "$src" -o "$OUT/$name.o"
  OBJS="$OBJS $OUT/$name.o"
}
# 15R4B-7: the macOS bench library is loaded by the dlopen() shim (p15_ns.c);
# Linux and Windows/MSYS load the library directly (no dlfcn.h on MSYS).
GLUE_EXTRA=""
if [ "$LIBEXT" = "dylib" ]; then
  GLUE_EXTRA="-DP15_BENCH_USE_DLOPEN=1"
fi
compile glue "$HERE/bench_glue.c" -DP15_MAIN_UNDER_TEST -Dapp_main=p15_fw_app_main -DvTaskDelay=p15_fw_vTaskDelay $GLUE_EXTRA
# 15R4B-3 host-only STOP render probe wrapper (bench_glue.c) wraps the product
# finder_stop_view_eval at the call sites inside the real main.c (the wrapper
# itself reaches the product judge in finder_stop.c by its plain name)
compile standin_fw "$HERE/standin.c" -Dfinder_stop_view_eval=p15_bench_stop_view_eval_wrapper
compile standin_rt "$HERE/standin_rt.c"
compile fw_bridge "$HERE/fw_bridge.c"
compile fw_bridge_lock "$HERE/fw_bridge_lock.c"
compile appret "$HERE/app_main_return.c"
compile cJSON "$HERE/cJSON/cJSON.c"
for m in finder_tap finder_coords finder_overlay finder_freshness finder_calibration \
         finder_orientation finder_image_transform finder_validity finder_poll_policy \
         finder_preview_policy finder_fov finder_reticle finder_gain finder_perf finder_lock \
         finder_diag finder_camera finder_camera_store finder_health finder_stop \
         finder_sync_ui finder_red_preview finder_obs finder_prefs_core finder_prefs \
         finder_rx_policy finder_link_tx; do
  if [ ! -f "$ROOT/firmware/main/$m.c" ]; then
    echo "compile.sh: firmware/main/$m.c missing (bench module list out of date)" >&2
    exit 2
  fi
  compile "$m" "$ROOT/firmware/main/$m.c"
done
if [ "$LIBEXT" = "dylib" ]; then
  # 15R4A-4: macOS keeps the unique per-build library and loads it through
  # the p15_ns.c shim (one shim + build-library copy per boot, bench.py).
  $CC -dynamiclib -Wl,-install_name,"$BENCH_LIB" -o "$BENCH_LIB" $OBJS -lm -lpthread -undefined dynamic_lookup
elif [ "$LIBEXT" = "so" ]; then
  # 15R4B-7: Linux loads bench.so directly (a private copy per boot, bench.py
  # sets P15_BENCH_LIB); every object is PIC (-fPIC above) for ld.bfd
  # -shared.  No p15_ns.c shim.
  $CC -shared -Wl,-soname,"$BENCH_LIB" -o "$BENCH_LIB" $OBJS -lm -lpthread -ldl
  rm -f "$OUT/bench.so"
  cp "$BENCH_LIB" "$OUT/bench.so"
else
  # 15R4B-7: Windows/MSYS/MinGW.  No dlopen/LM_ID_NEWLM: the bench library
  # is a PE DLL exporting the harness symbols (bench_api.h + globals) and
  # bench.py loads a private copy per boot with ctypes.WinDLL.
  cat > "$OUT/bench_exports.def" <<'DEF'
LIBRARY bench.dll
EXPORTS
DEF
  # 15R4B-7: the export list keeps only symbols the objects define
  # (header-only declarations forwarded by the macOS shim p15_ns.c are not
  # defined in the PE DLL and made ld refuse the export), plus the harness
  # entry points that are exported by name (app_main, the renamed app_main of
  # the real main.c, is called as lib.app_main() by the tests; --exclude-libs
  # ALL keeps a symbol of the same name from a static library out of the
  # export).  NM is optional; the generator falls back to nm on PATH.
  if [ -n "${NM:-}" ]; then
    CC_NM="$NM" python3 "$HERE/gen_win32_shim.py" "$HERE/bench_api.h" "$OUT/bench_exports.def" $OBJS
  else
    python3 "$HERE/gen_win32_shim.py" "$HERE/bench_api.h" "$OUT/bench_exports.def" $OBJS
  fi
  printf '  %s\n' app_main >> "$OUT/bench_exports.def"
  $CC -shared -Wl,"$OUT/bench_exports.def" -Wl,--exclude-libs,ALL -o "$BENCH_LIB" $OBJS -lm -lpthread -lws2_32
  rm -f "$OUT/bench.dll"
  cp "$BENCH_LIB" "$OUT/bench.dll"
fi
# 15R4B-7: the macOS path-namespaced dlopen shim (p15_ns.c) is Darwin-only;
# Linux loads the unique bench-*.so directly and Windows the PE DLL.
if [ "$LIBEXT" = "dylib" ]; then
python3 - "$HERE/p15_ns.c" "$OUT/p15_ns_gen.c" "$BENCH_LIB" "$HERE" <<'PY'
import sys
import re, subprocess
src = open(sys.argv[1]).read()
src = src.replace('const char *p = LIBPATH;', 'const char *p = getenv("P15_BENCH_LIB") ? getenv("P15_BENCH_LIB") : "%s";' % sys.argv[3])
# forward every remaining harness export (p15_* and g_p15_*) that the
# header does not declare, using its prototype from the harness sources.
import platform
nm_args = ['nm', '-gU', sys.argv[3]] if platform.system() == 'Darwin' else ['nm', '-D', '--defined-only', sys.argv[3]]
extra = subprocess.run(nm_args, capture_output=True, text=True).stdout
if not extra.strip():
    extra = subprocess.run(['nm', '-g', '--defined-only', sys.argv[3]], capture_output=True, text=True).stdout
names = sorted(set(m.group(0)[1:] if m.group(0).startswith('_') else m.group(0) for m in re.finditer(r'p15_[A-Za-z0-9_]+', extra)))
srcs = ''
for fn in ['bench_glue.c', 'standin_rt.c', 'standin.c']:
    srcs += open(sys.argv[4] + '/' + fn).read() + '\n'
base_src = src
lines = []
for n in names:
    if ((n + '(') in base_src) or ((n + ' (') in base_src) or n == 'p15_ns_selftest_impl' or n == 'p15_bench_stop_view_eval_wrapper':
        # p15_bench_stop*: STOP render probe (bench_glue.c) whose signatures use firmware types not visible to the shim; the probe is called from C (main.c) only
        continue
    m = re.search(r'^[A-Za-z_][A-Za-z0-9_ \*]*\b' + n + r'\s*\(([^()]*)\)\s*\{', srcs, re.M)
    if not m:
        continue
    pm = re.search(r'^([A-Za-z_][A-Za-z0-9_ \*]*?)\*?\b' + n + r'\s*\(', srcs, re.M)
    ret = (pm.group(1).strip() if pm else 'void').strip() or 'void'
    params = m.group(1).strip()
    if params in ('void', ''):
        lines.append('%s %s(void) { %s (*f)(void) = (%s (*)(void))sym("%s"); return f(); }' % (ret, n, ret, ret, n))
        continue
    segs = [x.strip() for x in params.split(',')]
    if any('...' in x for x in segs) or n.startswith('p15_fw_'):
        continue
    ptypes = []
    for i, seg in enumerate(segs):
        mm = re.match(r'^(.*?)([A-Za-z_][A-Za-z0-9_]*)\s*(\[.*\])?$', seg)
        if mm and mm.group(1).strip() and mm.group(3) is None:
            ptypes.append(mm.group(1).strip() + ' a%d' % i)
        elif mm and mm.group(3) is not None:
            ptypes.append(mm.group(1).strip() + ' * a%d' % i)
        else:
            ptypes.append(seg + ' a%d' % i)
    sig = ', '.join(ptypes)
    args = ', '.join('a%d' % i for i in range(len(ptypes)))
    lines.append('%s %s(%s) { %s (*f)(%s) = (%s (*)(%s))sym("%s"); return f(%s); }' % (ret, n, sig, ret, sig, ret, sig, n, args))
src += '\n'.join(lines) + '\n'
sys.stderr.write('p15_ns_gen: %d extra wrappers from %d names\n' % (len(lines), len(names)))

# exported data symbols (counters): expose pointers
for n in sorted(set(re.findall(r'\b(g_p15_[A-Za-z0-9_]+)\b', extra))):
    src += 'int *%s_ptr(void) { return (int *)sym("%s"); }\n' % (n, n)
open(sys.argv[2], 'w').write(src)
PY
$CC -O0 -g -w -I "$HERE" -c "$OUT/p15_ns_gen.c" -o "$OUT/p15_ns.o"
if [ "$LIBEXT" = "dylib" ]; then
  $CC -dynamiclib -undefined dynamic_lookup -o "$OUT/bench.dylib" "$OUT/p15_ns.o"
elif [ "$LIBEXT" = "so" ]; then
  $CC -shared -o "$OUT/bench.so" "$OUT/p15_ns.o" -ldl
fi
fi
echo "built $OUT/bench.$LIBEXT ($BENCH_LIB)"
